"""Garmin sync routine (HB-25a, 05 §5.8): the n8n ``dietcoachGarmin1`` port.

One model-free routine per tick. It reads the person's entity map with HealthHub
``GET /sync/config``, builds the two Home Assistant templates the n8n ``Build
Template`` node renders (activities/movement and wellness), renders them through
Biflok's saved Home Assistant connection with ``POST /api/template`` only, ports
``Parse Garmin``/``Parse Wellness`` and posts ``POST /ingest/workouts``,
``/ingest/movement`` and ``/ingest/wellness`` through the person's HealthHub
client. The nutrient cache is refreshed at most once per 60 minutes.

Home Assistant is a soft dependency (survey rule 32): a missing connection,
timeout, 401 or 500 returns ``RoutineResult("skipped", reason="Home Assistant is
not reachable")`` (or "not connected") and writes nothing. No Home Assistant
service call is ever made. Payload mapping follows n8n exactly: the template
strings are its ``Build Template`` output, and the parsers keep its JS coercions,
timezones (the sync config's, live Europe/Copenhagen), sleep-source rules and
field bounds. Wellness is posted through ``client.request`` with the exact
02 §2.5 ``{date, fields, source}`` body plus HH-09a's optional ``sleep_state``,
``garmin_freshness`` and ``raw`` (n8n ``Upsert Wellness`` parity): the existing
``HealthHubClient.ingest_wellness`` helper flattens ``fields`` into the body
(``_clean(date=..., fields=..., source=...)``), which is outside this ticket's
file scope and needs a client follow-up. The sync config's
``wellness_entity_map`` also accepts the contract fixture's plain entity
strings as ``{entity: ...}``. Only exception class names and skip reasons are
logged, never sensor text or tokens.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from datetime import UTC, datetime, time as dtime, timedelta
from typing import Any, Mapping
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from .. import lists, settings_store
from ..env_aliases import resolve_setting
from . import routines

LOGGER = logging.getLogger(__name__)
HA_UNAVAILABLE = "Home Assistant is not reachable"
HA_NOT_CONNECTED = "Home Assistant is not connected"
SYNC_CONFIG_UNAVAILABLE = "HealthHub sync config is unavailable"
GARMIN_NOT_CONFIGURED = "Garmin sync is not configured"
HEALTHHUB_NOT_CONNECTED = "HealthHub account is not connected"
REFRESH_INTERVAL_MS = 60 * 60 * 1000
_last_cache_refresh: float | None = None
_MISSING = object()

def fallback_prefix(prefix: str) -> str | None:
    """Older sensor names of the same watch, from ``BIFLOK_GARMIN_FALLBACK``
    ("garmin_connect_hugo=garmin_connect"). Never guessed: plain names may be another person's watch."""
    pairs = (entry.split("=", 1) for entry in os.environ.get("BIFLOK_GARMIN_FALLBACK", "").split(",") if "=" in entry)
    return {new.strip(): old.strip() for new, old in pairs}.get(prefix)


SENSOR = re.compile(r"^sensor\.[a-z0-9_]+$")
ATTR = re.compile(r"^[a-z0-9_]+$")
PREFIX = re.compile(r"^[a-z0-9_]+$")
MAP_KEYS = (
    "sleep_total", "sleep_deep", "sleep_rem", "sleep_light", "sleep_awake", "bedtime",
    "wake_time", "resting_hr", "hrv_last_night", "respiration", "vo2_max",
    "bp_systolic", "bp_diastolic", "bp_pulse", "fat_ratio", "fat_mass", "fat_free_mass",
    "body_weight", "muscle_mass", "bone_mass", "body_water",
)
STAMPED = frozenset({"bp_systolic", "fat_ratio", "fat_mass", "fat_free_mass",
                     "body_weight", "muscle_mass", "bone_mass", "body_water"})
W_KEYS = (
    "sleep_score", "total_sleep_duration", "sleep_duration", "sleeping_time",
    "deep_sleep", "light_sleep", "rem_sleep", "awake_duration", "awake_time",
    "bedtime", "wake_time", "body_battery_highest", "body_battery_lowest",
    "body_battery_charged", "body_battery_drained", "body_battery_most_recent",
    "body_battery", "hrv_status", "hrv_last_night_average", "hrv_baseline",
    "resting_heart_rate", "latest_respiration", "avg_stress_level",
    "average_stress_level", "max_stress_level", "high_stress_duration",
    "rest_stress_duration", "vo2_max", "fitness_age", "training_status",
    "intensity_minutes", "moderate_intensity_minutes", "moderate_intensity",
    "floors_ascended", "sedentary_time",
)
TYPE_MAP = {
    "walking": "walking", "hiking": "walking", "casual_walking": "walking",
    "speed_walking": "walking", "running": "running", "treadmill_running": "running",
    "trail_running": "running", "track_running": "running", "indoor_cycling": "cycling",
    "cycling": "cycling", "road_biking": "cycling", "mountain_biking": "cycling",
    "strength_training": "strength", "indoor_cardio": "hiit", "hiit": "hiit",
    "cardio": "hiit", "lap_swimming": "swimming", "open_water_swimming": "swimming",
    "yoga": "mobility", "pilates": "mobility", "stretching": "mobility",
    "tennis": "sport", "tennis_v2": "sport", "multi_sport": "sport", "pickleball": "sport",
}
SESSION_TYPE = {
    "walk": "walking", "walking": "walking", "hike": "walking", "hiking": "walking",
    "run": "running", "running": "running", "treadmill": "running", "bike": "cycling",
    "ride": "cycling", "cycling": "cycling", "swim": "swimming", "swimming": "swimming",
    "strength": "strength", "strength_training": "strength",
    "functional_strength_training": "strength", "hiit": "hiit", "yoga": "mobility",
    "workout": "other", "open_workout": "other", "other": "other",
}
def name_fixups() -> dict[str, str]:
    """Watch activities a household records under another name, from ``BIFLOK_ACTIVITY_NAMES``
    ("tennis=High Intensity BeatSaber, other=Name"): a watch has no profile for every sport."""
    pairs = (entry.split("=", 1) for entry in os.environ.get("BIFLOK_ACTIVITY_NAMES", "").split(",") if "=" in entry)
    return {old.strip().casefold(): new.strip() for old, new in pairs if old.strip() and new.strip()}



DEAD = frozenset({"", "unknown", "unavailable", "none", "null"})
DUR_MIN = {
    "s": 1 / 60, "sec": 1 / 60, "secs": 1 / 60, "second": 1 / 60, "seconds": 1 / 60,
    "m": 1.0, "min": 1.0, "mins": 1.0, "minute": 1.0, "minutes": 1.0,
    "h": 60.0, "hr": 60.0, "hrs": 60.0, "hour": 60.0, "hours": 60.0,
}
PEB = {"pMean": 0.5752, "pSd": 0.1163, "gMean": 0.4154, "gSd": 0.1276, "lo": 0.10, "hi": 0.65}
MAPPED_NIGHT_MAX_MS = 36 * 3600 * 1000  # a mapped night that ended longer ago is not last night
MAPPED_NIGHT_KEYS = ("sleep_total", "sleep_deep", "sleep_rem", "sleep_light", "sleep_awake",
                     "bedtime", "wake_time", "hrv_last_night", "hrv_baseline", "resting_hr",
                     "respiration", "vo2_max")
MAX_RESTORATIVE_SHARE = 0.75
RESTART_MS = 10 * 60 * 1000


class _Skip(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _js_number(value: Any) -> float:
    if value is _MISSING:
        return math.nan
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except ValueError:
            return math.nan
    return math.nan


def _js_string(value: Any) -> str:
    if value is _MISSING:
        return "undefined"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _num(value: Any) -> float | None:
    number = _js_number(value)
    return number if math.isfinite(number) else None


def _round(value: float) -> int:
    return math.floor(value + 0.5) if math.isfinite(value) else value


def _dec1(value: float) -> float | int:
    return _round(value * 10) / 10


def _parse_date(value: str) -> float | None:
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp() * 1000


def _iso_utc(millis: float) -> str:
    return (datetime.fromtimestamp(millis / 1000, UTC)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def _local_day(value: str, zone: str) -> str | None:
    millis = _parse_date(value) if value else None
    if millis is None:
        return None
    return (datetime.fromtimestamp(millis / 1000, UTC).astimezone(ZoneInfo(zone))
            .date().isoformat())


def _zone_for(config: Mapping[str, Any], fallback: str) -> str:
    candidate = config.get("timezone") or fallback or "Europe/Copenhagen"
    try:
        ZoneInfo(str(candidate))
        return str(candidate)
    except (ZoneInfoNotFoundError, ValueError):
        return "Europe/Copenhagen"


def _entity(value: Any, fallback: str) -> str:
    text = _js_string(value or fallback or "").strip().lower()
    return text if SENSOR.fullmatch(text) else fallback


def _opt_entity(value: Any) -> str | None:
    text = _js_string(value or "").strip().lower()
    return text if SENSOR.fullmatch(text) else None


def _opt_ref(value: Any) -> dict[str, str | None] | None:
    text = _js_string(value or "").strip().lower()
    parts = text.split("#")
    entity = parts[0]
    attribute = parts[1] if len(parts) > 1 else None
    if not SENSOR.fullmatch(entity or ""):
        return None
    if attribute is not None and not ATTR.fullmatch(attribute):
        return None
    return {"entity": entity, "attribute": attribute or None}


def build_templates(config: Mapping[str, Any]) -> dict[str, Any]:
    """Port the n8n ``Build Template`` node for one sync-config row."""
    prefix = _js_string(config.get("garmin_prefix"))
    fb = fallback_prefix(prefix) or prefix
    provider = config.get("movement_provider") or "garmin"
    steps_entity = _entity(config.get("movement_steps_entity"),
                           f"sensor.{prefix}_total_steps")
    kcal_entity = _entity(config.get("movement_active_kcal_entity"),
                          f"sensor.{prefix}_active_kilocalories")
    sleep_entity = _opt_entity(config.get("sleep_total_entity"))
    restful_entity = _opt_entity(config.get("sleep_restful_entity"))
    wo_type = _opt_entity(config.get("workout_last_type_entity"))
    wo_dur = _opt_entity(config.get("workout_last_duration_entity"))
    wo_start = _opt_ref(config.get("workout_last_start_entity"))
    wo_count = _opt_entity(config.get("workout_count_entity"))
    wo_dist = _opt_entity(config.get("workout_last_distance_entity"))
    wo_cal = _opt_entity(config.get("workout_last_calories_entity"))
    raw_map = config.get("wellness_entity_map")
    if not isinstance(raw_map, Mapping):
        raw_map = {}
    parts: list[str] = []
    mapped: dict[str, Any] = {}
    for key in MAP_KEYS:
        raw = raw_map.get(key)
        items = raw if isinstance(raw, list) else [raw]
        cfgs = []
        for item in items:
            if isinstance(item, str):
                item = {"entity": item}
            if isinstance(item, Mapping) and item.get("entity"):
                cfgs.append(item)
        for idx, cfg in enumerate(cfgs):
            entity = cfg.get("entity")
            attribute = cfg.get("attribute")
            ref = _opt_ref(f"{entity}#{attribute}" if attribute else entity)
            if ref is None:
                continue
            mapped.setdefault(key, ref)
            mk = f"m_{key}" + (f"__{idx}" if idx else "")
            read = (f"state_attr('{ref['entity']}','{ref['attribute']}')|string"
                    if ref["attribute"] else f"states('{ref['entity']}')")
            unit = (f"'{str(cfg.get('unit')).replace(chr(39), '')}'"
                    if cfg.get("unit") else
                    f"state_attr('{ref['entity']}','unit_of_measurement')")
            parts.append(f"'{mk}': {read}")
            parts.append(f"'{mk}_unit': {unit}")
            if key in STAMPED and not ref["attribute"]:
                state_ref = f"states['{ref['entity']}']"
                parts.append(f"'{mk}_at': ({state_ref}.last_changed if "
                             f"{state_ref} is not none else '')|string")
    parts.append("'ha_started': (states | map(attribute='last_changed') | min)|string")
    wparts = "".join(
        f"'{key}': states('sensor.{prefix}_{key}'),"
        f"'fb_{key}': states('sensor.{fb}_{key}')," for key in W_KEYS)
    extra: list[str] = []

    def add_w(key: str, entity: str | None) -> None:
        if not entity:
            return
        extra.append(f"'{key}': states('{entity}')")
        extra.append(f"'{key}_unit': state_attr('{entity}','unit_of_measurement')")

    add_w("sleep_primary", sleep_entity)
    add_w("restful_primary", restful_entity)
    extra.extend(parts)
    wellness_template = ("{{ {" + wparts[:-1]
                         + ("," + ",".join(extra) if extra else "")
                         + "} | to_json }}")

    def wo_part(key: str, entity: str | None, with_unit: bool) -> str:
        if not entity:
            return ""
        part = f"'{key}': states('{entity}'),"
        if with_unit:
            part += f"'{key}_unit': state_attr('{entity}','unit_of_measurement'),"
        return part

    wo = wo_part("wo_type", wo_type, False) + wo_part("wo_dur", wo_dur, True)
    if wo_start:
        if wo_start["attribute"]:
            wo += (f"'wo_start': state_attr('{wo_start['entity']}',"
                   f"'{wo_start['attribute']}')|string,")
        else:
            wo += f"'wo_start': states('{wo_start['entity']}'),"
    wo += (wo_part("wo_dist", wo_dist, False) + wo_part("wo_cal", wo_cal, False)
           + wo_part("wo_count", wo_count, False))

    template = (
        "{% set acts = state_attr('sensor." + prefix + "_last_activities','last_activities') or "
        "state_attr('sensor." + fb + "_last_activities','last_activities') or [] %}"
        "{% set ns = namespace(rows=[]) %}"
        "{% for a in acts %}"
        "{% set ns.rows = ns.rows + [{"
        "'id': a.get('activityId','')|string,"
        "'name': a.get('activityName','')|string,"
        "'type': a.get('activityType','')|string,"
        "'start': a.get('startTime','')|string,"
        "'duration': a.get('duration',0)|float(0),"
        "'distance': a.get('distance',0)|float(0),"
        "'calories': a.get('calories',0)|float(0),"
        "'avg_hr': a.get('averageHR',0)|float(0),"
        "'max_hr': a.get('maxHR',0)|float(0),"
        "'load': a.get('activityTrainingLoad',0)|float(0),"
        "'aer': a.get('aerobicTrainingEffect',0)|float(0),"
        "'anaer': a.get('anaerobicTrainingEffect',0)|float(0)"
        "}] %}{% endfor %}"
        "{{ {'activities': ns.rows,"
        "'steps_primary': states('" + steps_entity + "'),"
        "'kcal_primary': states('" + kcal_entity + "'),"
        "'steps_a': states('sensor." + prefix + "_total_steps'),"
        "'steps_b': states('sensor." + prefix + "_steps'),"
        "'fb_steps': states('sensor." + fb + "_total_steps'),"
        "'kcal_a': states('sensor." + prefix + "_active_kilocalories'),"
        "'kcal_b': states('sensor." + prefix + "_active_calories'),"
        "'fb_kcal': states('sensor." + fb + "_active_kilocalories'),"
        + wo + "} | to_json }}")

    factor_value = config.get("movement_credit_factor")
    factor = 1.0 if factor_value is None else _js_number(factor_value)
    baseline = _js_number(config.get("movement_baseline_kcal"))
    if not math.isfinite(baseline) or baseline == 0:
        baseline = 0.0
    return {
        "matrix_user_id": config.get("matrix_user_id") or config.get("person"),
        "garmin_prefix": prefix,
        "movement_provider": provider,
        "movement_steps_entity": steps_entity,
        "movement_active_kcal_entity": kcal_entity,
        "movement_baseline_kcal": baseline,
        "movement_credit_factor": factor,
        "sleep_total_entity": sleep_entity,
        "sleep_restful_entity": restful_entity,
        "workout_feed": provider if wo_start else None,
        "wellness_mapped": list(mapped),
        "pebble": config.get("pebble") or None,
        "template": template,
        "wellness_template": wellness_template,
    }


def _decode_rendered(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        if isinstance(value.get("data"), str):
            value = value["data"]
        elif isinstance(value.get("body"), str):
            value = value["body"]
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _pick_number(*values: Any) -> float | None:
    for value in values:
        if value is None or value is _MISSING:
            continue
        text = _js_string(value)
        if text in ("", "unknown", "unavailable"):
            continue
        number = _js_number(text)
        if math.isfinite(number):
            return number
    return None


def _pick_text(v: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        for name in (key, "fb_" + key):
            value = v.get(name, _MISSING)
            if value is None or value is _MISSING:
                continue
            text = _js_string(value).strip()
            if text.lower() not in DEAD:
                return text
    return None


def _well_num(v: Mapping[str, Any], *keys: str) -> float | None:
    text = _pick_text(v, *keys)
    if text is None:
        return None
    number = _js_number(text)
    return number if math.isfinite(number) and number >= 0 else None


def _well_int(v: Mapping[str, Any], *keys: str) -> int | None:
    number = _well_num(v, *keys)
    return None if number is None else _round(number)


def _well_ts(v: Mapping[str, Any], *keys: str) -> str | None:
    text = _pick_text(v, *keys)
    if not text:
        return None
    millis = _parse_date(text)
    return _iso_utc(millis) if millis is not None and math.isfinite(millis) else None


def _map_num(v: Mapping[str, Any], key: str) -> float | None:
    text = _pick_text(v, key)
    if text is None:
        return None
    number = _js_number(text)
    return number if math.isfinite(number) and number >= 0 else None


def _map_int(v: Mapping[str, Any], key: str) -> int | None:
    number = _map_num(v, key)
    return None if number is None else _round(number)


def _map_ts(v: Mapping[str, Any], key: str) -> str | None:
    text = _pick_text(v, key)
    if not text:
        return None
    millis = _parse_date(text)
    return _iso_utc(millis) if millis is not None and math.isfinite(millis) else None


def _primary_minutes(v: Mapping[str, Any], key: str) -> int | None:
    raw = _pick_text(v, key)
    if raw is None:
        return None
    number = _js_number(raw)
    if not math.isfinite(number) or number <= 0:
        return None
    unit = _js_string(_pick_text(v, key + "_unit") or "").strip().lower()
    factor = DUR_MIN.get(unit)
    if factor is None:
        factor = 1 / 60 if number >= 1000 else 1.0
    minutes = _round(number * factor)
    return minutes if 0 < minutes <= 1440 else None


def _alive(value: Any) -> str | None:
    if value is None or value is _MISSING:
        return None
    text = _js_string(value).strip()
    return None if text.lower() in DEAD else text


def parse_garmin(rendered: Any, meta: Mapping[str, Any], *, now: datetime,
                 zone: str = "Europe/Copenhagen") -> dict[str, Any]:
    """Port the n8n ``Parse Garmin`` node: activities, Pebble session, movement."""
    v = _decode_rendered(rendered)
    pebble = meta.get("pebble")
    pebble = pebble if isinstance(pebble, Mapping) else None
    via_pebble = bool(pebble and pebble.get("steps") is not None)
    if via_pebble and pebble is not None:
        v["steps_primary"] = pebble.get("steps")
        if pebble.get("active_kcal") is not None:
            v["kcal_primary"] = pebble.get("active_kcal")
    raw_list: list[Any] = []
    if isinstance(v.get("activities"), list) and v["activities"]:
        raw_list = v["activities"]
    elif isinstance(v.get("fb_activities"), list):
        raw_list = v["fb_activities"]
    renames = name_fixups()
    seen: set[str] = set()
    activities: list[dict[str, Any]] = []
    for raw in raw_list:
        if not isinstance(raw, Mapping):
            continue
        gid = raw.get("id")
        if not gid or _js_string(gid) in seen:
            continue
        seen.add(_js_string(gid))
        start = raw.get("start") or None
        if not start:
            continue
        name = raw.get("name") or raw.get("type") or "Activity"
        name = renames.get(_js_string(name).strip().casefold(), name)
        raw_type = _js_string(raw.get("type") or "").lower()
        duration = _num(raw.get("duration", _MISSING))
        activities.append({
            "source": "garmin",
            "garmin_activity_id": _js_string(gid),
            "date": _js_string(start)[:10],
            "started_at": _js_string(start).replace(" ", "T"),
            "activity_type": TYPE_MAP.get(raw_type, "other"),
            "activity_name": _js_string(name)[:120],
            "duration_min": None if duration is None else _dec1(duration / 60),
            "distance_m": _num(raw.get("distance", _MISSING)),
            "calories": _num(raw.get("calories", _MISSING)),
            "avg_hr": _num(raw.get("avg_hr", _MISSING)),
            "max_hr": _num(raw.get("max_hr", _MISSING)),
            "training_load": _num(raw.get("load", _MISSING)),
            "aerobic_te": _num(raw.get("aer", _MISSING)),
            "anaerobic_te": _num(raw.get("anaer", _MISSING)),
        })
    now_aware = now if now.tzinfo else now.replace(tzinfo=UTC)
    now_ms = now_aware.astimezone(UTC).timestamp() * 1000
    sessions: list[dict[str, Any]] = []
    wo_start = _alive(v.get("wo_start"))
    wo_type = _alive(v.get("wo_type"))
    wo_dur = _alive(v.get("wo_dur"))
    if wo_start and wo_dur is not None:
        start_ms = _parse_date(wo_start)
        dur_unit = _js_string(_alive(v.get("wo_dur_unit")) or "min").lower()
        dur_num = _js_number(wo_dur)
        dur_min = (dur_num / 60 if dur_unit.startswith("s")
                   else dur_num * 60 if dur_unit.startswith("h") else dur_num)
        too_old = start_ms is not None and (now_ms - start_ms) > 30 * 24 * 60 * 60 * 1000
        if (start_ms is not None and math.isfinite(dur_min) and dur_min > 0
                and not too_old):
            clash = False
            for activity in activities:
                when = _parse_date(str(activity["started_at"]))
                if when is not None and abs(when - start_ms) < 20 * 60 * 1000:
                    clash = True
                    break
            if not clash:
                raw_type = _js_string(wo_type or "workout").lower()
                name = raw_type[:1].upper() + raw_type[1:]
                sessions.append({
                    "source": meta.get("workout_feed") or "watch",
                    "garmin_activity_id": None,
                    "date": (datetime.fromtimestamp(start_ms / 1000, UTC)
                             .astimezone(ZoneInfo(zone)).date().isoformat()),
                    "started_at": _iso_utc(start_ms),
                    "activity_type": SESSION_TYPE.get(raw_type, "other"),
                    "activity_name": name[:120],
                    "duration_min": _dec1(dur_min),
                    "distance_m": _num(_alive(v.get("wo_dist"))),
                    "calories": _num(_alive(v.get("wo_cal"))),
                    "avg_hr": None, "max_hr": None, "training_load": None,
                    "aerobic_te": None, "anaerobic_te": None,
                })
    steps = _pick_number(v.get("steps_primary"), v.get("steps_a"), v.get("steps_b"),
                         v.get("fb_steps"))
    active_kcal = _pick_number(v.get("kcal_primary"), v.get("kcal_a"), v.get("kcal_b"),
                               v.get("fb_kcal"))
    baseline = _js_number(meta.get("movement_baseline_kcal"))
    if not math.isfinite(baseline) or baseline == 0:
        baseline = 0.0
    factor_value = meta.get("movement_credit_factor")
    factor_raw = 1.0 if factor_value is None else _js_number(factor_value)
    factor = min(1.0, max(0.0, factor_raw)) if math.isfinite(factor_raw) else 1.0
    credit = _round(max(0.0, (active_kcal or 0.0) - baseline) * factor)
    wo_count = _js_number(_alive(v.get("wo_count")))
    return {
        "workouts": activities + sessions,
        "activity_count": len(activities) + len(sessions),
        "pebble_activity_count": len(sessions),
        "pebble_sessions_today": wo_count if math.isfinite(wo_count) else None,
        "steps": steps,
        "active_kcal": active_kcal,
        "baseline": baseline,
        "factor": factor,
        "credit": credit,
        "raw_ok": bool(v),
    }


def _score_from_logit(z: float) -> int:
    return max(0, min(100, _round(100 / (1 + math.exp(-z)))))


def _pebble_scale(total: int | None, restful: int | None) -> int | None:
    if total is None or restful is None or total <= 0:
        return restful
    share = PEB["gMean"] + (restful / total - PEB["pMean"]) * PEB["gSd"] / PEB["pSd"]
    return _round(total * min(PEB["hi"], max(PEB["lo"], share)))


def _drop_old_mapped_night(v: dict[str, Any], now: datetime) -> None:
    """A mapped watch that is no longer worn keeps its last night in Home Assistant forever.

    Its wake time tells: when that is too old, every value from that watch is moved to
    ``mapped_night_old`` (kept in raw), so the Garmin block counts again.
    """
    end = _map_ts(v, "m_wake_time") or _map_ts(v, "m_bedtime")
    end_ms = _parse_date(end) if end else None
    if end_ms is None or now.timestamp() * 1000 - end_ms <= MAPPED_NIGHT_MAX_MS:
        return
    old = {key: v.pop(key) for key in list(v) if key.startswith("m_") and any(
        key[2:] == name or key[2:].startswith((name + "_unit", name + "_at", name + "__"))
        for name in MAPPED_NIGHT_KEYS)}
    v["mapped_night_old"] = {"ended_at": end, "values": old}


def parse_wellness(rendered: Any, meta: Mapping[str, Any], *, now: datetime,
                   zone: str = "Europe/Copenhagen") -> dict[str, Any]:
    """Port the n8n ``Parse Wellness`` node: sleep rules, BP, body comp, fields."""
    v = _decode_rendered(rendered)
    pebble = meta.get("pebble")
    pebble = pebble if isinstance(pebble, Mapping) else None
    on_pebble = bool(pebble and pebble.get("sleep_min") is not None)
    if pebble is not None:
        v["pebble_health"] = True
        v["m_sleep_total"] = (pebble.get("sleep_min")
                              if pebble.get("sleep_min") is not None else "unknown")
        v["m_sleep_total_unit"] = "min"
        if pebble.get("restful_min") is not None:
            v["m_sleep_deep"] = pebble["restful_min"]
            v["m_sleep_deep_unit"] = "min"
        if pebble.get("bedtime"):
            v["m_bedtime"] = pebble["bedtime"]
        if pebble.get("wake_time"):
            v["m_wake_time"] = pebble["wake_time"]
        if pebble.get("resting_hr") is not None:
            v["m_resting_hr"] = pebble["resting_hr"]
        if pebble.get("hrv_rmssd_ms") is not None:
            v["m_hrv_last_night"] = pebble["hrv_rmssd_ms"]
            if pebble.get("hrv_baseline_ms") is not None:
                v["m_hrv_baseline"] = pebble["hrv_baseline_ms"]
    now_aware = now if now.tzinfo else now.replace(tzinfo=UTC)
    today = now_aware.astimezone(ZoneInfo(zone)).date().isoformat()
    if pebble is None:
        _drop_old_mapped_night(v, now_aware)
    garmin_wake = _well_ts(v, "wake_time")
    garmin_bed = _well_ts(v, "bedtime")
    stamp = garmin_wake or garmin_bed
    block_alive = any(_pick_text(v, key) is not None for key in (
        "resting_heart_rate", "total_sleep_duration", "sleep_duration",
        "body_battery_highest", "hrv_last_night_average", "sleep_score"))
    garmin_fresh = (block_alive if stamp is None else _local_day(stamp, zone) == today)

    def fresh(value: Any) -> Any:
        return value if garmin_fresh else None

    map_sleep = _primary_minutes(v, "m_sleep_total")
    on_map = map_sleep is not None
    map_deep = _primary_minutes(v, "m_sleep_deep")
    map_rem = _primary_minutes(v, "m_sleep_rem")
    map_light = _primary_minutes(v, "m_sleep_light")
    map_awake = _primary_minutes(v, "m_sleep_awake")
    sleep_primary = map_sleep if on_map else _primary_minutes(v, "sleep_primary")
    restful_primary = _primary_minutes(v, "restful_primary")
    deep_final = map_deep if on_map else restful_primary
    restorative = ((None if map_deep is None and map_rem is None
                    else (map_deep or 0) + (map_rem or 0))
                   if on_map else restful_primary)
    restorative_bad = (sleep_primary is not None and restorative is not None
                       and restorative > sleep_primary * MAX_RESTORATIVE_SHARE)
    restorative_final = None if restorative_bad else restorative

    def estimate_from_total(total: int | None) -> int | None:
        if total is None:
            return None
        return _score_from_logit(-3.045576 + 0.010427 * total)

    def estimate_score(total: int | None, restful: int | None) -> int | None:
        if total is None or restful is None:
            return None
        return _score_from_logit(-2.600232 + 0.005771 * total + 0.008831 * restful)

    deep_out = None if restorative_bad else deep_final
    on_primary = sleep_primary is not None
    has_primary = ("sleep_primary" in v) or ("m_sleep_total" in v)
    sleep_state = ("primary" if on_primary else
                   ("reject" if (not garmin_fresh and has_primary) else "garmin"))

    bp_at = _map_ts(v, "m_bp_systolic_at")
    bp_today = bp_at is not None and _local_day(bp_at, zone) == today
    sys_raw = _map_int(v, "m_bp_systolic")
    dia_raw = _map_int(v, "m_bp_diastolic")
    pulse_raw = _map_int(v, "m_bp_pulse")
    bp_ok = (bp_today and sys_raw is not None and dia_raw is not None
             and 60 <= sys_raw <= 260 and 30 <= dia_raw <= 200 and sys_raw > dia_raw)
    bp_pulse = (pulse_raw if bp_ok and pulse_raw is not None and 25 <= pulse_raw <= 220
                else None)
    if bp_ok:
        v["bp_measured_at"] = bp_at
    elif bp_at is not None and sys_raw is not None:
        v["bp_last_seen"] = bp_at

    ha_start = _map_ts(v, "ha_started")
    ha_start_ms = _parse_date(ha_start) if ha_start else None
    body_sources: dict[str, str] = {}

    def body_num(key: str, lo: float, hi: float) -> float | None:
        idx = 0
        while True:
            name = "m_" + key + (f"__{idx}" if idx else "")
            if name not in v:
                break
            at = _map_ts(v, name + "_at")
            at_ms = _parse_date(at) if at else None
            if (at is None or _local_day(at, zone) != today
                    or (ha_start_ms is not None and at_ms is not None
                        and at_ms - ha_start_ms < RESTART_MS)):
                idx += 1
                continue
            number = _map_num(v, name)
            if number is None or number < lo or number > hi:
                idx += 1
                continue
            body_sources[key] = name
            return number
        return None

    def r1(number: float) -> float:
        return _round(number * 10) / 10

    body_weight = body_num("body_weight", 30, 400)
    fat_pct = body_num("fat_ratio", 2, 70)
    fat_mass = body_num("fat_mass", 1, 150)
    fat_free = body_num("fat_free_mass", 20, 150)
    if fat_mass is None and fat_pct is not None and body_weight is not None:
        fat_mass = r1(body_weight * fat_pct / 100)
        body_sources["fat_mass"] = "derived"
    if fat_free is None and fat_mass is not None and body_weight is not None:
        fat_free = r1(body_weight - fat_mass)
        body_sources["fat_free_mass"] = "derived"
    muscle_mass = body_num("muscle_mass", 10, 120)
    bone_mass = body_num("bone_mass", 0.5, 15)
    body_water = body_num("body_water", 20, 80)
    if body_sources:
        v["body_sources"] = body_sources
    mapped_names = meta.get("wellness_mapped")
    mapped_names = mapped_names if isinstance(mapped_names, (list, tuple)) else []
    if sleep_state == "reject":
        sleep_source = "reject"
    elif on_map:
        sleep_source = ("pebble_health"
                        if pebble is not None and pebble.get("sleep_min") is not None
                        else ("mapped" if "sleep_total" in mapped_names else "primary"))
    else:
        sleep_source = ((meta.get("sleep_total_entity") or "primary")
                        if on_primary else "garmin")
    v["sleep_source"] = sleep_source
    score_model = (("total" if restorative_final is None else "total+restorative")
                   if on_primary else "measured")
    v["score_model"] = score_model
    v["restorative_rejected"] = restorative if restorative_bad else None
    if on_pebble and restorative_final is not None:
        v["restorative_scaled"] = _pebble_scale(sleep_primary, restorative_final)
    v["restorative_rejected_of"] = sleep_primary if restorative_bad else None

    def coalesce(first: Any, second: Any) -> Any:
        return first if first is not None else second

    fields = {
        "sleep_score": (
            (estimate_from_total(sleep_primary) if restorative_final is None
             else estimate_score(sleep_primary,
                                 _pebble_scale(sleep_primary, restorative_final)
                                 if on_pebble else restorative_final))
            if on_primary else fresh(_well_int(v, "sleep_score"))),
        "sleep_minutes": (sleep_primary if on_primary else
                          fresh(_well_int(v, "total_sleep_duration", "sleep_duration",
                                          "sleeping_time"))),
        "deep_sleep_min": deep_out if on_primary else fresh(_well_int(v, "deep_sleep")),
        "light_sleep_min": (map_light if on_map else
                            (None if on_primary else fresh(_well_int(v, "light_sleep")))),
        "rem_sleep_min": (map_rem if on_map else
                          (None if on_primary else fresh(_well_int(v, "rem_sleep")))),
        "awake_min": (map_awake if on_map else
                      (None if on_primary else
                       # awake_duration counts the time since getting up, not the night.
                       fresh(_well_int(v, "awake_time")))),
        "bedtime": (_map_ts(v, "m_bedtime") if on_map else
                    (None if on_primary else fresh(_well_ts(v, "bedtime")))),
        "wake_time": (_map_ts(v, "m_wake_time") if on_map else
                      (None if on_primary else fresh(_well_ts(v, "wake_time")))),
        "body_battery_high": fresh(_well_int(v, "body_battery_highest")),
        "body_battery_low": fresh(_well_int(v, "body_battery_lowest")),
        "body_battery_charged": fresh(_well_int(v, "body_battery_charged")),
        "body_battery_drained": fresh(_well_int(v, "body_battery_drained")),
        "hrv_status": fresh(_pick_text(v, "hrv_status")),
        "hrv_last_night_ms": coalesce(_map_int(v, "m_hrv_last_night"),
                                      fresh(_well_int(v, "hrv_last_night_average"))),
        "hrv_baseline_ms": coalesce(_map_int(v, "m_hrv_baseline"),
                                    fresh(_well_int(v, "hrv_baseline"))),
        "resting_hr": coalesce(_map_int(v, "m_resting_hr"),
                               fresh(_well_int(v, "resting_heart_rate"))),
        "respiration_avg": coalesce(_map_num(v, "m_respiration"),
                                    fresh(_well_num(v, "latest_respiration"))),
        "stress_avg": fresh(_well_int(v, "avg_stress_level", "average_stress_level")),
        "stress_max": fresh(_well_int(v, "max_stress_level")),
        "stress_high_min": fresh(_well_int(v, "high_stress_duration")),
        "stress_rest_min": fresh(_well_int(v, "rest_stress_duration")),
        "vo2_max": coalesce(_map_num(v, "m_vo2_max"), _well_num(v, "vo2_max")),
        "fitness_age": _well_num(v, "fitness_age"),
        "training_status": _pick_text(v, "training_status"),
        "intensity_minutes": fresh(_well_int(v, "intensity_minutes",
                                             "moderate_intensity_minutes",
                                             "moderate_intensity")),
        "floors": fresh(_well_int(v, "floors_ascended")),
        "sedentary_min": fresh(_well_int(v, "sedentary_time")),
        "bp_systolic": sys_raw if bp_ok else None,
        "bp_diastolic": dia_raw if bp_ok else None,
        "bp_pulse": bp_pulse,
        "bp_measured_at": bp_at if bp_ok else None,
        "body_fat_pct": fat_pct,
        "fat_mass_kg": (None if fat_mass is None or fat_mass < 1 or fat_mass > 150
                        else fat_mass),
        "fat_free_mass_kg": (None if fat_free is None or fat_free < 20 or fat_free > 150
                             else fat_free),
        "muscle_mass_kg": muscle_mass,
        "bone_mass_kg": bone_mass,
        "body_water_pct": body_water,
    }
    return {
        "date": today,
        "sleep_state": sleep_state,
        "garmin_freshness": "fresh" if garmin_fresh else "stale",
        "sleep_source": sleep_source,
        "score_model": score_model,
        "fields": fields,
        "raw": v,
    }


async def _home_assistant(state: Any):
    try:
        settings = await settings_store.read_home_assistant(
            state.db, getattr(state, "secret_box", None))
    except Exception as error:
        LOGGER.info("Garmin sync skipped: Home Assistant settings unavailable (%s)",
                    type(error).__name__)
        raise _Skip(HA_NOT_CONNECTED) from None
    if not settings.url or settings.token is None:
        raise _Skip(HA_NOT_CONNECTED)
    return settings


async def _render(client: httpx.AsyncClient, template: str) -> str:
    try:
        response = await client.post("/api/template", json={"template": template})
    except (httpx.HTTPError, UnicodeError) as error:
        LOGGER.info("Garmin sync skipped: Home Assistant render failed (%s)",
                    type(error).__name__)
        raise _Skip(HA_UNAVAILABLE) from None
    if not response.is_success:
        LOGGER.info("Garmin sync skipped: Home Assistant answered %s",
                    response.status_code)
        raise _Skip(HA_UNAVAILABLE)
    return response.text


async def _maybe_refresh_cache(client: Any, now: datetime, person: str) -> None:
    global _last_cache_refresh
    stamp = now.astimezone(UTC).timestamp() * 1000
    if _last_cache_refresh is not None and stamp - _last_cache_refresh < REFRESH_INTERVAL_MS:
        return
    _last_cache_refresh = stamp
    try:
        await client.refresh_nutrient_cache(person=person)
    except Exception as error:
        LOGGER.warning("Garmin sync nutrient cache refresh failed (%s)",
                       type(error).__name__)


@routines.handler("sync_garmin")
async def sync_garmin(ctx: routines.RoutineContext) -> routines.RoutineResult:
    """Run one Garmin sync (05 §5.8); Home Assistant failures skip, never fail."""
    state = ctx.state
    try:
        client = await ctx.healthhub()
    except Exception as error:
        LOGGER.info("Garmin sync skipped: HealthHub account unavailable (%s)",
                    type(error).__name__)
        return routines.RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        config = await client.get_sync_config(person=ctx.person_key)
    except Exception as error:
        LOGGER.info("Garmin sync skipped: sync config unavailable (%s)",
                    type(error).__name__)
        return routines.RoutineResult("skipped", reason=SYNC_CONFIG_UNAVAILABLE)
    prefix = config.get("garmin_prefix") if isinstance(config, Mapping) else None
    if (not isinstance(config, Mapping) or config.get("active") is False
            or not isinstance(prefix, str) or not PREFIX.fullmatch(prefix)):
        return routines.RoutineResult("skipped", reason=GARMIN_NOT_CONFIGURED)
    try:
        meta = build_templates(config)
    except Exception as error:
        LOGGER.info("Garmin sync skipped: template build failed (%s)",
                    type(error).__name__)
        return routines.RoutineResult("skipped", reason=GARMIN_NOT_CONFIGURED)
    zone = _zone_for(config, ctx.zone)
    now = ctx.now if ctx.now.tzinfo else ctx.now.replace(tzinfo=UTC)
    transport = getattr(state, "ha_transport", None) or getattr(state, "list_transport", None)
    try:
        settings = await _home_assistant(state)
        async with lists.client_for(settings, transport=transport) as ha:
            main_text = await _render(ha, meta["template"])
            wellness_text = await _render(ha, meta["wellness_template"])
    except _Skip as skip:
        LOGGER.info("Garmin sync skipped: %s", skip.reason)
        return routines.RoutineResult("skipped", reason=skip.reason)
    try:
        parsed_garmin = parse_garmin(main_text, meta, now=now, zone=zone)
        parsed_wellness = parse_wellness(wellness_text, meta, now=now, zone=zone)
    except Exception as error:
        LOGGER.warning("Garmin sync mapping failed (%s)", type(error).__name__)
        return routines.RoutineResult("skipped", reason=HA_UNAVAILABLE)
    today = now.astimezone(ZoneInfo(zone)).date().isoformat()
    workouts = parsed_garmin["workouts"]
    steps, active_kcal = parsed_garmin["steps"], parsed_garmin["active_kcal"]
    movement = None
    if steps is not None and active_kcal is not None:
        movement = {
            "day": today,
            "steps": int(_round(steps)),
            "active_kcal": float(active_kcal),
            "source": meta["movement_provider"],
            "baseline_kcal": float(meta["movement_baseline_kcal"]),
            "credit_factor": float(meta["movement_credit_factor"]),
        }
    fields = parsed_wellness["fields"]
    send_wellness = any(value is not None for value in fields.values())
    if ctx.dry_run:
        summary = (f"{len(workouts)} workouts, movement {steps} steps / {active_kcal} kcal, "
                   f"wellness {today}" if movement or send_wellness
                   else "nothing to ingest")
        return routines.RoutineResult("ok", text=f"Dry run: {summary}")
    try:
        if workouts:
            await client.ingest_workouts(workouts, person=ctx.person_key)
        if movement is not None:
            await client.ingest_movement(
                movement["day"], movement["steps"], movement["active_kcal"],
                movement["source"], baseline_kcal=movement["baseline_kcal"],
                credit_factor=movement["credit_factor"], person=ctx.person_key)
        if send_wellness:
            await client.request(
                "POST", "/ingest/wellness", params={"person": ctx.person_key},
                body={"date": today, "fields": fields, "source": "garmin",
                      "sleep_state": parsed_wellness["sleep_state"],
                      "garmin_freshness": parsed_wellness["garmin_freshness"],
                      "raw": parsed_wellness["raw"]})
    except Exception as error:
        reason = str(getattr(error, "kind", None) or type(error).__name__)
        LOGGER.warning("Garmin sync write failed (%s)", reason)
        return routines.RoutineResult("failed", reason=reason)
    await _maybe_refresh_cache(client, now, ctx.person_key)
    return routines.RoutineResult("ok")


PEBBLE_URL_ENV = "BIFLOK_PEBBLE_URL"
PEBBLE_UNAVAILABLE = "Pebble Health is not reachable"
PEBBLE_NOT_CONFIGURED = "Pebble sync is not configured"
FINALISE_INVALID_DAYS = "Finalise days must be between 1 and 31"
PEBBLE_DAYS = 35
PEBBLE_SESSION_TYPE = {
    "walk": "walking", "walking": "walking", "run": "running", "running": "running",
    "strength": "strength", "cycle": "cycling", "cycling": "cycling", "bike": "cycling",
    "ride": "cycling", "hiit": "hiit", "yoga": "mobility", "mobility": "mobility",
    "swim": "swimming", "swimming": "swimming", "hike": "hiking",
}
PEBBLE_SESSION_NAME = {
    "walking": "Walk", "running": "Run", "strength": "Strength", "cycling": "Ride",
    "hiit": "HIIT", "mobility": "Mobility", "swimming": "Swim", "hiking": "Hike",
}
PEBBLE_SESSION_PATTERNS = (
    (re.compile(r"strength|weights?|lift|gym"), "strength"),
    (re.compile(r"run|jog"), "running"),
    (re.compile(r"walk"), "walking"),
    (re.compile(r"cycl|bike|ride"), "cycling"),
    (re.compile(r"hiit|interval|circuit"), "hiit"),
    (re.compile(r"yoga|stretch|mobility|pilates"), "mobility"),
    (re.compile(r"swim"), "swimming"),
    (re.compile(r"hike"), "hiking"),
    (re.compile(r"beat ?saber|tennis|squash|padel|football|sport"), "sport"),
)


def _pebble_num(value: Any) -> int | float | None:
    """n8n Shape ``num``: only finite JSON numbers, never strings or booleans."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    if isinstance(value, str):
        return value != ""
    return True


def _pebble_iso(ts: int | float, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, UTC).astimezone(tz).isoformat(timespec="milliseconds")


def _pebble_items(body: Any) -> list[Any]:
    if not isinstance(body, Mapping):
        return []
    items = body.get("items")
    return items if isinstance(items, list) else []


def pebble_plan_calls(now: datetime, zone: str = "Europe/Copenhagen") -> list[tuple[str, str, dict[str, str]]]:
    """The five n8n Plan Calls requests over the 35-day window before ``now``'s local date."""
    tz = ZoneInfo(zone)
    moment = now if now.tzinfo else now.replace(tzinfo=UTC)
    today = moment.astimezone(tz).date()
    from_day = today - timedelta(days=PEBBLE_DAYS)
    from_midnight = datetime.combine(from_day, dtime(0), tzinfo=tz)
    start_epoch = math.floor(from_midnight.timestamp())
    sleep_start = start_epoch - 12 * 60 * 60
    end_epoch = math.floor(moment.timestamp()) + 60
    return [
        ("daily", "/api/v1/daily", {"from": from_day.isoformat(), "to": today.isoformat()}),
        ("sleep", "/api/v1/sleep",
         {"start": str(sleep_start), "end": str(end_epoch), "limit": "1000"}),
        ("workouts", "/api/v1/workouts",
         {"start": str(start_epoch), "end": str(end_epoch), "limit": "1000"}),
        ("insights", "/api/v1/insights", {}),
        ("summary", "/api/v1/summary", {}),
    ]


def shape_pebble(answers: Mapping[str, Any], *, from_date: str, today: str,
                 zone: str = "Europe/Copenhagen") -> dict[str, list[dict[str, Any]]]:
    """Port n8n ``Shape``: five Pebble Health answers -> ``{days, sessions}`` rows."""
    tz = ZoneInfo(zone)
    got = answers if isinstance(answers, Mapping) else {}
    rows: dict[str, dict[str, Any]] = {}

    def row(day: str) -> dict[str, Any]:
        return rows.setdefault(day, {"date": day})

    for item in _pebble_items(got.get("daily")):
        if not isinstance(item, Mapping) or not isinstance(item.get("date"), str):
            continue
        r = row(item["date"])
        r["steps"] = _pebble_num(item.get("steps"))
        r["active_kcal"] = _pebble_num(item.get("active_kcal"))
        r["resting_kcal"] = _pebble_num(item.get("resting_kcal"))
        r["resting_hr"] = _pebble_num(item.get("resting_hr"))
        r["hr_avg"] = _pebble_num(item.get("hr_avg"))
        minutes = item.get("minutes")
        if _truthy(minutes):
            value = _js_number(minutes)
            r["coverage_pct"] = _round(100 * value / 1440) if math.isfinite(value) else None
        else:
            r["coverage_pct"] = 0

    nights: dict[str, dict[str, Any]] = {}
    for item in _pebble_items(got.get("sleep")):
        if not isinstance(item, Mapping):
            continue
        start = _pebble_num(item.get("start"))
        seconds = _pebble_num(item.get("seconds"))
        if start is None or seconds is None:
            continue
        end_ts = start + seconds
        end = datetime.fromtimestamp(end_ts, UTC).astimezone(tz)
        key = ((end.date() + timedelta(days=1)).isoformat()
               if end.hour >= 16 else end.date().isoformat())
        night = nights.setdefault(key, {"asleep": 0, "restful": 0, "start": None, "end": None})
        if item.get("kind") == "sleep":
            night["asleep"] += seconds
            night["start"] = start if night["start"] is None else min(night["start"], start)
            night["end"] = end_ts if night["end"] is None else max(night["end"], end_ts)
        elif item.get("kind") == "restful_sleep":
            night["restful"] += seconds
    for key, night in nights.items():
        if key < from_date or key > today or not _truthy(night["asleep"]):
            continue
        r = row(key)
        r["sleep_min"] = _round(night["asleep"] / 60)
        r["restful_min"] = _round(night["restful"] / 60)
        r["bedtime"] = _pebble_iso(night["start"], tz)
        r["wake_time"] = _pebble_iso(night["end"], tz)

    insights = got.get("insights") if isinstance(got.get("insights"), Mapping) else {}
    metrics = insights.get("metrics") if isinstance(insights.get("metrics"), Mapping) else {}
    rmssd_metric = (metrics.get("rmssd_ms")
                    if isinstance(metrics.get("rmssd_ms"), Mapping) else {})
    baseline = _pebble_num(rmssd_metric.get("baseline_median"))
    insight_days = insights.get("days") if isinstance(insights.get("days"), list) else []
    for item in insight_days:
        if not isinstance(item, Mapping) or not isinstance(item.get("date"), str):
            continue
        day = item["date"]
        if day < from_date or day > today:
            continue
        rmssd = _pebble_num(item.get("rmssd_ms"))
        pulse = _pebble_num(item.get("overnight_pulse"))
        if rmssd is None and pulse is None:
            continue
        r = row(day)
        r["hrv_rmssd_ms"] = rmssd
        r["overnight_pulse"] = pulse
        if rmssd is not None:
            r["hrv_baseline_ms"] = baseline

    summary = got.get("summary") if isinstance(got.get("summary"), Mapping) else {}
    smetrics = summary.get("metrics") if isinstance(summary.get("metrics"), Mapping) else {}
    today_row = row(today)
    hrv = smetrics.get("hrv_rmssd")
    if isinstance(hrv, Mapping) and hrv.get("value") is not None:
        today_row["hrv_rmssd_ms"] = hrv.get("value")
        today_row["hrv_baseline_ms"] = baseline
    pulse = smetrics.get("overnight_pulse")
    if isinstance(pulse, Mapping) and pulse.get("value") is not None:
        today_row["overnight_pulse"] = pulse.get("value")
    spo2 = smetrics.get("spo2")
    if isinstance(spo2, Mapping) and spo2.get("value") is not None:
        observed = _pebble_num(spo2.get("observed_at"))
        if (observed is not None
                and datetime.fromtimestamp(observed, UTC).astimezone(tz).date().isoformat() == today):
            today_row["spo2_pct"] = spo2.get("value")

    sessions: list[dict[str, Any]] = []
    for item in _pebble_items(got.get("workouts")):
        if not isinstance(item, Mapping):
            continue
        start = _pebble_num(item.get("start"))
        seconds = _pebble_num(item.get("seconds"))
        if start is None or seconds is None or not seconds > 0:
            continue
        raw_kind = item.get("kind")
        kind = _js_string(raw_kind if _truthy(raw_kind) else "").lower().strip()
        activity_type = PEBBLE_SESSION_TYPE.get(kind)
        if activity_type is None:
            for pattern, mapped in PEBBLE_SESSION_PATTERNS:
                if pattern.search(kind):
                    activity_type = mapped
                    break
            else:
                activity_type = "other"
        label = (_js_string(raw_kind)[:120]
                 if kind and kind not in PEBBLE_SESSION_TYPE else None)
        rpe_value = item.get("rpe")
        rpe = None
        if (not isinstance(rpe_value, bool) and isinstance(rpe_value, (int, float))
                and math.isfinite(rpe_value) and float(rpe_value).is_integer()
                and 1 <= rpe_value <= 10):
            rpe = int(rpe_value)
        moment = datetime.fromtimestamp(start, UTC).astimezone(tz)
        sessions.append({
            "pebble_id": item.get("id"),
            "date": moment.date().isoformat(),
            "started_at": _pebble_iso(start, tz),
            "activity_type": activity_type,
            "activity_name": label or PEBBLE_SESSION_NAME.get(activity_type) or activity_type,
            "duration_min": _round(seconds / 6) / 10,
            "rpe": rpe,
            "ignored": _truthy(item.get("ignored")),
            "origin": item.get("source") if _truthy(item.get("source")) else None,
        })
    return {"days": list(rows.values()), "sessions": sessions}


def _pebble_base(config: Any) -> str:
    raw = config.get("base_url") if isinstance(config, Mapping) else None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = os.environ.get(PEBBLE_URL_ENV, "")
        if not raw.strip():
            raise ValueError("Set the Pebble base URL in the routine or in BIFLOK_PEBBLE_URL")
    if not isinstance(raw, str):
        raise ValueError("Pebble base URL must be text")
    text = raw.strip()
    parsed = urlsplit(text)
    if (len(text) > 255 or parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.query or parsed.fragment or parsed.username is not None
            or parsed.password is not None):
        raise ValueError("Pebble base URL is invalid")
    try:
        parsed.port
    except ValueError:
        raise ValueError("Pebble base URL is invalid") from None
    return text.rstrip("/")


def _pebble_zone(value: Any) -> str:
    name = str(value or "Europe/Copenhagen")
    try:
        ZoneInfo(name)
        return name
    except (ZoneInfoNotFoundError, ValueError):
        return "Europe/Copenhagen"


def _pebble_headers(state: Any) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    token = getattr(state, "pebble_token", None)
    if not isinstance(token, str) or not token.strip():
        token = resolve_setting(os.environ, "PEBBLE_TOKEN", "") or ""
    if isinstance(token, str) and token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"
    return headers


async def _fetch_pebble(base: str, plan: list[tuple[str, str, dict[str, str]]],
                        headers: Mapping[str, str], transport: Any
                        ) -> tuple[dict[str, Any] | None, bool]:
    timeout = httpx.Timeout(30.0)
    answers: dict[str, Any] = {}
    bad = False
    async with httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False,
                                 follow_redirects=False) as http:
        for kind, path, params in plan:
            try:
                response = await http.get(base + path, params=params or None, headers=headers)
            except (httpx.HTTPError, UnicodeError) as error:
                LOGGER.info("Pebble Health unreachable (%s)", type(error).__name__)
                return None, False
            if response.status_code >= 400:
                LOGGER.info("Pebble Health answered %s", response.status_code)
                bad = True
                continue
            try:
                answers[kind] = response.json()
            except ValueError as error:
                LOGGER.info("Pebble Health answer unreadable (%s)", type(error).__name__)
                bad = True
    return answers, not bad


def _slot_key(ctx: routines.RoutineContext, name: str) -> str | None:
    slot = getattr(ctx, "slot", None)
    if not isinstance(slot, str) or not slot:
        return None
    return uuid5(NAMESPACE_URL, f"health:{name}:{ctx.person_key}:{slot}").hex


def _finalise_days(ctx: routines.RoutineContext) -> int | None:
    for source in (getattr(ctx, "extra", None),
                   getattr(getattr(ctx, "routine", None), "config", None)):
        if isinstance(source, Mapping) and "days" in source and source["days"] is not None:
            value = source["days"]
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 31:
                return None
            return value
    return 3


@routines.handler("sync_pebble")
async def sync_pebble(ctx: routines.RoutineContext) -> routines.RoutineResult:
    """Run one Pebble Health sync (05 §5.8, n8n 2pqHDNWPC0ZXCfS7); never raises."""
    try:
        client = await ctx.healthhub()
    except Exception as error:
        LOGGER.info("Pebble sync skipped: HealthHub account unavailable (%s)",
                    type(error).__name__)
        return routines.RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        base = _pebble_base(getattr(ctx.routine, "config", None))
    except ValueError:
        LOGGER.info("Pebble sync skipped: invalid base URL")
        return routines.RoutineResult("skipped", reason=PEBBLE_NOT_CONFIGURED)
    zone = _pebble_zone(getattr(ctx, "zone", "Europe/Copenhagen"))
    now = ctx.now if ctx.now.tzinfo else ctx.now.replace(tzinfo=UTC)
    try:
        plan = pebble_plan_calls(now, zone)
        from_date, today = plan[0][2]["from"], plan[0][2]["to"]
        answers, ok = await _fetch_pebble(base, plan, _pebble_headers(ctx.state),
                                          getattr(ctx.state, "pebble_transport", None))
    except Exception as error:
        LOGGER.warning("Pebble sync failed (%s)", type(error).__name__)
        return routines.RoutineResult("failed", reason=PEBBLE_UNAVAILABLE)
    if not ok or answers is None:
        return routines.RoutineResult("failed", reason=PEBBLE_UNAVAILABLE)
    try:
        shaped = shape_pebble(answers, from_date=from_date, today=today, zone=zone)
    except Exception as error:
        LOGGER.warning("Pebble sync mapping failed (%s)", type(error).__name__)
        return routines.RoutineResult("failed", reason=PEBBLE_UNAVAILABLE)
    days, sessions = shaped["days"], shaped["sessions"]
    if ctx.dry_run:
        return routines.RoutineResult(
            "ok", text=f"Dry run: {len(days)} days, {len(sessions)} sessions")
    try:
        await client.ingest_pebble(days=days, sessions=sessions, person=ctx.person_key,
                                   idempotency_key=_slot_key(ctx, "sync_pebble"))
    except Exception as error:
        reason = str(getattr(error, "kind", None) or type(error).__name__)
        LOGGER.warning("Pebble sync write failed (%s)", reason)
        return routines.RoutineResult("failed", reason=reason)
    return routines.RoutineResult("ok")


@routines.handler("finalise")
async def finalise(ctx: routines.RoutineContext) -> routines.RoutineResult:
    """Finalise recent days and refresh the nutrient cache (05 §5.8/dietcoachFinal01)."""
    days = _finalise_days(ctx)
    if days is None:
        LOGGER.info("Finalise skipped: invalid days")
        return routines.RoutineResult("skipped", reason=FINALISE_INVALID_DAYS)
    try:
        client = await ctx.healthhub()
    except Exception as error:
        LOGGER.info("Finalise skipped: HealthHub account unavailable (%s)",
                    type(error).__name__)
        return routines.RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    if ctx.dry_run:
        return routines.RoutineResult("ok", text=f"Dry run: would finalise {days} days")
    try:
        await client.finalise(days=days, person=ctx.person_key,
                              idempotency_key=_slot_key(ctx, "finalise"))
    except Exception as error:
        reason = str(getattr(error, "kind", None) or type(error).__name__)
        LOGGER.warning("Finalise failed (%s)", reason)
        return routines.RoutineResult("failed", reason=reason)
    try:
        await client.refresh_nutrient_cache(
            person=ctx.person_key, idempotency_key=_slot_key(ctx, "finalise-refresh"))
    except Exception as error:
        reason = str(getattr(error, "kind", None) or type(error).__name__)
        LOGGER.warning("Finalise nutrient cache refresh failed (%s)", reason)
    return routines.RoutineResult("ok")


__all__ = ["PEBBLE_URL_ENV", "build_templates", "finalise", "parse_garmin",
           "parse_wellness", "pebble_plan_calls", "shape_pebble", "sync_garmin", "sync_pebble"]
