"""A fake HealthHub agent API for the Biflok tests (HB-06b, HB-06c, HB-06r).

``FakeHealthHub.handler`` is an ``httpx.MockTransport`` app: it answers every
02 §2.3/§2.4 route (``ROUTES``) and every 02 §2.5 route (``ROUTES_25``) from
the lane-H contract fixtures in ``fixtures/healthhub/<method>.json`` (HH-14) —
records every call, and keeps in-memory state for the writes the tests read
back. No network and no real HealthHub are involved (07 §7.7); the token never
enters a call record.

On a fresh fake every route answers exactly its fixture, so one test case per
client method can assert method, path and answer together. Once a write has
stored a row, the matching read answers from that state instead.

State notes (HB-06r): ``GET /profile`` and ``PATCH /profile`` share the contract
32-key shape; a PATCH merges sent keys and lets an explicit null clear a field
(HH-08d). Reminders round-trip through add/list/delete; adding a reminder
without ``next_due``/``due_at`` defaults it to due now, a claim moves due
reminders into permanent dispatch rows (a second claim returns none) using
86_agent_reminders.sql's window ``now - GREATEST(grace_min, 1) min < due <=
now`` (grace is a look-back; future occurrences are never due), rows start with
status ``claimed``, and ``sent`` stores the status on the dispatch row and
answers ``{id, status}``. ``POST /cycle/auto-log`` logs only when tracking is
active (the ``get_cycle_settings`` answer) and no cycle log exists that day;
``GET /cycle`` answers the contract's ``did`` and ``logs_that_day`` fields.
Ingested workouts follow 82_agent_ingest.sql: Garmin-source rows with a
non-null ``garmin_activity_id`` insert ON CONFLICT DO NOTHING (rule 26) and
count as ``inserted``, Garmin-source rows with a NULL id are skipped, and every
non-Garmin source row counts as ``inserted_pebble`` unless a stored workout
already has that non-null ``started_at`` (NULL never dedupes). Ingested rows
show in the workout list; ``/weigh-ins/latest`` answers from the weight log
once a weight is logged — a simplification of scales.py's HA snapshot, in the
contract's four-key snapshot shape. The fake ignores query filters other than
``limit`` (fixture data is one seeded person); tests pin the recorded query
values. HH-13/HG-03 Life Hub routes (``ROUTES_LIFEHUB``) keep in-memory rows
keyed per person (from query/body ``person``) and date/timepoint: mood and
water upsert per day (water adds), energy upserts per (date, timepoint), and
symptoms/medications/insight append or upsert; list reads return stored rows.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from biflok.health.client import API_PREFIX

FIXTURES = Path(__file__).parent / "healthhub"

# method, path pattern, fixture stem (= the client method name), collection, op, arg.
# op: "" fixture only · "add" append the body with a new id (arg = the answer's id key)
#     "put" upsert · "patch" merge the body · "decide" proposal decision ·
#     "check" set checked · "del" drop (row key = the arg's path captures, else body
#     fields, "+" joins several) · "fill"/"fill_date" answer the fixture's arg list
#     from the collection · "note_put"/"note_get" the chat note (with the stale rule) ·
#     "profile_put"/"profile_get" · §2.5 (HB-06c/HB-06r): "ingest_workouts"
#     DO-NOTHING upsert per garmin_activity_id · "weigh_in_latest" the newest weight
#     row · "claim" due reminders → dispatch rows · "sent" store the status on a
#     dispatch row · "auto_log" a cycle row when tracking is active and none exists
ROUTES: list[tuple[str, str, str, str, str, str]] = [
    ("GET", "/me", "me", "", "", ""),
    ("GET", "/people", "people", "", "", ""),
    ("GET", "/context", "context", "", "", ""),
    ("GET", "/profile", "get_profile", "", "profile_get", ""),
    ("PATCH", "/profile", "set_profile", "", "profile_put", ""),
    ("POST", "/weight", "log_weight", "weight", "put", "date"),
    ("GET", "/weight/trend", "get_weight_trend", "weight", "fill", "trend"),
    ("POST", "/food-log", "log_food", "food_log", "add", "entry_id"),
    ("PATCH", "/food-log/{id}", "amend_food_log", "food_log", "patch", "id"),
    ("GET", "/days/{date}/log", "get_day_log", "food_log", "fill_date", "entries"),
    ("DELETE", "/food-log/{id}", "delete_food_log", "food_log", "del", "id"),
    ("GET", "/foods/search", "search_nutrition", "", "", ""),
    ("POST", "/foods/resolve", "resolve_nutrition", "", "", ""),
    ("POST", "/days/{date}/recompute", "upsert_daily_summary", "", "", ""),
    ("GET", "/days", "get_daily_summaries", "", "", ""),
    ("GET", "/days/{date}/plan", "day_plan", "", "", ""),
    ("PUT", "/meal-plan/{date}/{meal}", "set_meal_plan", "meal_plan", "put", "date+meal"),
    ("GET", "/meal-plan", "get_meal_plan", "meal_plan", "fill", "board"),
    ("DELETE", "/meal-plan/{date}/{meal}", "clear_meal_plan", "meal_plan", "del", "date+meal"),
    ("PUT", "/dinners/{date}", "set_family_dinner", "dinners", "put", "date"),
    ("GET", "/dinners", "get_family_dinners", "dinners", "fill", "dinners"),
    ("DELETE", "/dinners/{date}", "clear_family_dinner", "dinners", "del", "date"),
    ("GET", "/dinners/recent", "recent_dinners", "", "", ""),
    ("POST", "/dinners/proposals", "dinner_propose", "proposals", "add", "id"),
    ("POST", "/dinners/proposals/{id}/decision", "dinner_decide", "proposals", "decide", "id"),
    ("GET", "/dinners/proposals", "proposals_list", "proposals", "fill", "proposals"),
    ("GET", "/board", "week_board", "", "", ""),
    ("POST", "/plan/week", "plan_week", "", "", ""),
    ("GET", "/shopping/gap", "shopping_gap", "", "", ""),
    ("POST", "/shopping", "shopping_add", "shopping", "add", "id"),
    ("GET", "/shopping", "shopping_list", "shopping", "fill", "items"),
    ("POST", "/shopping/{id}/check", "shopping_check", "shopping", "check", "id"),
    ("DELETE", "/shopping/{id}", "shopping_remove", "shopping", "del", "id"),
    ("POST", "/pantry-notes", "pantry_update", "pantry", "add", "id"),
    ("GET", "/pantry-notes", "pantry_list", "pantry", "fill", "items"),
    ("DELETE", "/pantry-notes/{id}", "pantry_remove", "pantry", "del", "id"),
    ("GET", "/preferences", "prefs_list", "preferences", "fill", "mine"),
    ("POST", "/preferences", "pref_set", "preferences", "add", "id"),
    ("DELETE", "/preferences/{id}", "pref_forget", "preferences", "del", "id"),
    ("GET", "/repertoire", "repertoire_list", "repertoire", "fill", "repertoire"),
    ("POST", "/repertoire", "repertoire_add", "repertoire", "add", "id"),
    ("DELETE", "/repertoire/{id}", "repertoire_retire", "repertoire", "del", "id"),
    ("POST", "/memories", "remember", "memories", "put", "key"),
    ("GET", "/memories", "recall", "memories", "fill", "memories"),
    ("DELETE", "/memories/{key}", "forget", "memories", "del", "key"),
    ("POST", "/thoughts", "log_thought", "", "", ""),
    ("POST", "/experiments", "log_experiment", "experiments", "add", "id"),
    ("GET", "/experiments", "get_experiments", "experiments", "fill", "experiments"),
    ("POST", "/experiments/{id}/close", "close_experiment", "experiments", "patch", "id"),
    ("POST", "/reports", "save_report", "reports", "add", "id"),
    ("GET", "/reports", "get_recent_reports", "reports", "fill", "reports"),
    ("POST", "/workouts", "log_workout", "workouts", "add", "id"),
    ("GET", "/workouts", "get_workouts", "workouts", "fill", "workouts"),
    ("PATCH", "/workouts/{id}", "amend_workout", "workouts", "patch", "id"),
    ("DELETE", "/workouts/{id}", "delete_workout", "workouts", "del", "id"),
    ("GET", "/training/load", "get_training_load", "", "", ""),
    ("POST", "/training/plan", "set_workout_plan", "training_plan", "add", "id"),
    ("GET", "/training/plan", "get_workout_plan", "training_plan", "fill", "plan"),
    ("PATCH", "/training/plan/{id}", "update_workout_plan", "training_plan", "patch", "id"),
    ("GET", "/wellness", "get_wellness", "", "", ""),
    ("POST", "/saved-foods", "save_food", "saved_foods", "put", "name"),
    ("GET", "/saved-foods", "list_foods", "saved_foods", "fill", "foods"),
    ("DELETE", "/saved-foods/{name}", "delete_saved_food", "saved_foods", "del", "name"),
    ("GET", "/micronutrients", "get_micronutrients", "", "", ""),
    ("POST", "/cycle/log", "log_period", "cycle", "add", "id"),
    ("DELETE", "/cycle/log/{id}", "delete_period_log", "cycle", "del", "id"),
    ("GET", "/cycle", "get_cycle", "cycle", "fill", "logs_that_day"),
    ("GET", "/chat/turns", "get_chat_turns", "chat_turns", "fill", "turns"),
    ("POST", "/chat/turns", "save_chat_turn", "chat_turns", "add", "id"),
    ("GET", "/chat/note", "get_chat_note", "", "note_get", ""),
    ("PUT", "/chat/note", "put_chat_note", "", "note_put", ""),
    ("PUT", "/insights/{tab}/{date}", "put_insight", "", "", ""),
    ("POST", "/photos", "stash_photo", "", "", ""),
]

# 02 §2.5 routes (HB-06c), same tuple shape as ROUTES. Kept in their own list so
# HB-06b's route-count test (len(ROUTES) == its case list) keeps meaning exactly the
# §2.3/§2.4 set; the handler scans ROUTES first, then this list, and no pattern
# overlaps across the two.
ROUTES_25: list[tuple[str, str, str, str, str, str]] = [
    ("GET", "/sync/config", "get_sync_config", "", "", ""),
    ("POST", "/ingest/workouts", "ingest_workouts", "workouts", "ingest_workouts", "workouts"),
    ("POST", "/ingest/movement", "ingest_movement", "", "", ""),
    ("POST", "/ingest/wellness", "ingest_wellness", "", "", ""),
    ("POST", "/ingest/pebble", "ingest_pebble", "", "", ""),
    ("POST", "/ingest/manual/bp", "ingest_manual_bp", "", "", ""),
    ("POST", "/ingest/manual/body-comp", "ingest_manual_body_comp", "", "", ""),
    ("POST", "/ingest/manual/symptom", "ingest_manual_symptom", "", "", ""),
    ("GET", "/weigh-ins/latest", "get_latest_weigh_in", "weight", "weigh_in_latest", ""),
    ("POST", "/finalise", "finalise", "", "", ""),
    ("POST", "/maintenance/refresh-nutrient-cache", "refresh_nutrient_cache", "", "", ""),
    ("GET", "/reminders", "get_reminders", "reminders", "fill", "reminders"),
    ("POST", "/reminders", "add_reminder", "reminders", "add", "id"),
    ("DELETE", "/reminders/{id}", "delete_reminder", "reminders", "del", "id"),
    ("POST", "/reminders/claim", "claim_reminders", "dispatches", "claim", ""),
    ("POST", "/reminders/{dispatch_id}/sent", "mark_reminder_sent", "dispatches", "sent", "dispatch_id"),
    ("PUT", "/cycle/advice/{date}", "put_cycle_advice", "cycle_advice", "put", "date"),
    ("GET", "/cycle/settings", "get_cycle_settings", "", "", ""),
    ("POST", "/cycle/auto-log", "cycle_auto_log", "cycle", "auto_log", ""),
    ("GET", "/activity/hourly", "get_activity_hourly", "", "", ""),
    ("GET", "/oxygen", "get_oxygen", "", "", ""),
    ("GET", "/derived", "get_derived", "", "", ""),
]

# HH-13 Life Hub routes (11 §11.5), same tuple shape; kept out of ROUTES and
# ROUTES_25 so the earlier route-count tests keep their exact meaning.
ROUTES_LIFEHUB: list[tuple[str, str, str, str, str, str]] = [
    ("GET", "/lifehub/mood", "lifehub_mood_list", "lifehub_mood", "lifehub_list", "mood"),
    ("POST", "/lifehub/mood", "lifehub_mood_log", "lifehub_mood", "lifehub_mood_log", "date"),
    ("GET", "/lifehub/water", "lifehub_water_list", "lifehub_water", "lifehub_list", "water"),
    ("POST", "/lifehub/water", "lifehub_water_add", "lifehub_water", "lifehub_water_add", "date"),
    ("GET", "/lifehub/symptoms", "lifehub_symptom_list", "lifehub_symptoms", "lifehub_list",
     "symptoms"),
    ("POST", "/lifehub/symptoms", "lifehub_symptom_add", "lifehub_symptoms", "lifehub_add",
     "id"),
    ("GET", "/lifehub/medications", "lifehub_medication_list", "lifehub_medications",
     "lifehub_list", "medications"),
    ("POST", "/lifehub/medications", "lifehub_medication_add", "lifehub_medications",
     "lifehub_add", "id"),
    ("GET", "/lifehub/energy-events", "lifehub_energy_list", "lifehub_energy", "lifehub_list",
     "energy_events"),
    ("POST", "/lifehub/energy-events", "lifehub_energy_add", "lifehub_energy",
     "lifehub_energy_add", "id"),
    ("PUT", "/lifehub/daily-insight", "lifehub_insight_put", "lifehub_insight",
     "lifehub_insight_put", "date"),
]

# The scope the 02 §2.5 table requires per §2.5 route. The fake answers without auth,
# so this pins the contract expectation as data for the tests. Note: the table marks
# POST /cycle/auto-log "write".
ROUTE_SCOPES_25: dict[tuple[str, str], str] = {
    ("GET", "/sync/config"): "ingest",
    ("POST", "/ingest/workouts"): "ingest",
    ("POST", "/ingest/movement"): "ingest",
    ("POST", "/ingest/wellness"): "ingest",
    ("POST", "/ingest/pebble"): "ingest",
    ("POST", "/ingest/manual/bp"): "write",
    ("POST", "/ingest/manual/body-comp"): "write",
    ("POST", "/ingest/manual/symptom"): "write",
    ("GET", "/weigh-ins/latest"): "read",
    ("POST", "/finalise"): "ingest",
    ("POST", "/maintenance/refresh-nutrient-cache"): "ingest",
    ("GET", "/reminders"): "read",
    ("POST", "/reminders"): "write",
    ("DELETE", "/reminders/{id}"): "write",
    ("POST", "/reminders/claim"): "ingest",
    ("POST", "/reminders/{dispatch_id}/sent"): "ingest",
    ("PUT", "/cycle/advice/{date}"): "write",
    ("GET", "/cycle/settings"): "read",
    ("POST", "/cycle/auto-log"): "write",
    ("GET", "/activity/hourly"): "read",
    ("GET", "/oxygen"): "read",
    ("GET", "/derived"): "read",
}


def _match(pattern: str, path: str) -> dict[str, str] | None:
    """The captured ``{segments}`` when path matches pattern, else None."""
    wanted, given = pattern.split("/"), path.split("/")
    if len(wanted) != len(given):
        return None
    captures: dict[str, str] = {}
    for want, got in zip(wanted, given):
        if want.startswith("{") and want.endswith("}"):
            captures[want[1:-1]] = got
        elif want != got:
            return None
    return captures


def _row_key(captures: dict[str, str], body: dict[str, Any], arg: str) -> str:
    """The state key of a row: the arg's path captures, else its body fields."""
    parts = []
    for name in arg.split("+"):
        value = captures.get(name)
        parts.append(str(value if value is not None else body.get(name)))
    return "|".join(parts)


def _sort_key(row: dict[str, Any]) -> str:
    """Newest-last ordering by the row's date or sent_at."""
    return str(row.get("date") or row.get("sent_at") or "")


def _totals(rows: list[dict[str, Any]]) -> dict[str, float]:
    """A day's totals summed from its entries (02 §2.4 get_day_log, survey rule 45)."""
    keys = ("kcal", "protein_g", "carbs_g", "fat_g", "fiber_g")
    return {key: round(sum(float(row.get(key) or 0) for row in rows), 1) for key in keys}


def _is_due(reminder: dict[str, Any], now: datetime, grace_min: int) -> bool:
    """Whether a reminder's next_due/due_at is in 86_agent_reminders.sql's window.

    Due when ``occ <= now`` and ``occ > now - GREATEST(grace_min, 1) minutes``:
    grace is a look-back for missed occurrences, and future occurrences are
    never due.
    """
    raw = reminder.get("next_due") or reminder.get("due_at")
    if not raw:
        return True
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return now - timedelta(minutes=max(grace_min, 1)) < when <= now


def _instant(raw: Any) -> str | None:
    """A timestamp in UTC for timestamptz equality (SQL compares instants)."""
    if raw is None:
        return None
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return str(raw)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat()


def _error(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": "no such route in the fake"}})


class FakeHealthHub:
    """The fake: call records plus in-memory state, answered through ``handler``."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.collections: dict[str, dict[str, dict[str, Any]]] = {}
        self.note: dict[str, Any] | None = None
        self.profile: dict[str, Any] = {}
        self.cycle_settings: dict[str, Any] | None = None
        # When set, GET /dinners/proposals behaves like HealthHub: open rows dated
        # today..today+days (default 10, max 30) only, and open=false is refused.
        self.today: date | None = None
        self._seq = 0

    def fixture(self, stem: str) -> dict[str, Any]:
        """One route's contract answer (HH-14 fixtures carry no private markers)."""
        return json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))

    def rows(self, collection: str) -> list[dict[str, Any]]:
        """The stored rows of one collection, for the read-back tests."""
        return list(self.collections.get(collection, {}).values())

    def handler(self, request: httpx.Request) -> httpx.Response:
        # Route on the raw (still percent-encoded) path, query stripped, so an
        # encoded %2F inside a free-text segment never becomes a separator; the
        # captures are unquoted before they key the in-memory state.
        raw = request.url.raw_path.decode("ascii").split("?", 1)[0]
        if not raw.startswith(API_PREFIX):
            return _error(404, "not_found")
        route = raw[len(API_PREFIX):] or "/"
        body = json.loads(request.content) if request.content else {}
        self.calls.append({
            "method": request.method, "path": request.url.path[len(API_PREFIX):] or "/",
            "url": str(request.url), "query": dict(request.url.params), "body": body,
            "idempotency_key": request.headers.get("idempotency-key"),
        })
        for method, pattern, stem, collection, op, arg in ROUTES + ROUTES_25 + ROUTES_LIFEHUB:
            if method != request.method:
                continue
            captures = _match(pattern, route)
            if captures is not None:
                captures = {key: unquote(value) for key, value in captures.items()}
                return self._answer(stem, collection, op, arg, captures, body, request)
        return _error(404, "not_found")

    def _added_row(
        self, collection: str, payload: dict[str, Any], body: dict[str, Any], seq: int,
    ) -> dict[str, Any]:
        """The row an "add" op stores (contract shapes where the tests read back)."""
        row: dict[str, Any] = {**body, "id": seq}
        if collection == "reminders":
            template = (payload.get("reminders") or [{}])[0]
            row = {**template, **body, "id": seq}
            if "next_due" in body:
                row["next_due"] = body["next_due"]
            elif "due_at" in body:
                row["next_due"] = body["due_at"]
            else:
                row["next_due"] = datetime.now(timezone.utc).isoformat()
            row.pop("due_at", None)
        elif collection == "cycle":
            row = {"id": seq, "date": body.get("date"),
                   "flow": body.get("flow_intensity"),
                   "symptoms": body.get("symptoms") or [],
                   "mood": body.get("mood"), "notes": body.get("notes")}
        elif collection == "shopping":
            row.setdefault("checked", False)
            row.setdefault("source", "agent")
        elif collection == "proposals":
            row.setdefault("status", "open")
        elif collection == "chat_turns":
            writes = row.get("writes")
            if isinstance(writes, list):
                row["writes"] = "\n".join(writes) if writes else None
        return row

    def _public_row(self, collection: str, row: dict[str, Any]) -> dict[str, Any]:
        """A stored row in its route's contract shape for read-back answers."""
        if collection == "food_log":
            data = {key: value for key, value in row.items() if key != "id"}
            if "id" in row:
                data["entry_id"] = row["id"]
            return data
        if collection == "weight":
            return {"avg_28d": None, "avg_7d": None, "date": row.get("date"),
                    "delta_1d": None, "delta_28d": None, "delta_7d": None,
                    "n_readings": 1, "weight_kg": row.get("weight_kg")}
        if collection == "cycle":
            return {"id": row.get("id"), "flow": row.get("flow"),
                    "symptoms": row.get("symptoms", []), "mood": row.get("mood"),
                    "notes": row.get("notes")}
        if collection == "workouts":
            data = {key: value for key, value in row.items() if key != "id"}
            if "id" in row:
                data["workout_id"] = row["id"]
            return data
        if collection == "preferences":
            return {"kind": row.get("kind"), "note": row.get("note") or row.get("value"),
                    "stance": row.get("stance"), "strength": row.get("strength"),
                    "what": row.get("what") or row.get("subject") or row.get("key")}
        return row

    def _answer(
        self, stem: str, collection: str, op: str, arg: str, captures: dict[str, str],
        body: dict[str, Any], request: httpx.Request,
    ) -> httpx.Response:
        payload = self.fixture(stem)
        if stem == "get_cycle_settings" and self.cycle_settings is not None:
            payload = dict(self.cycle_settings)
        rows = self.collections.setdefault(collection, {}) if collection else None
        if stem == "proposals_list" and self.today is not None and rows is not None:
            days = int(request.url.params.get("days") or 10)
            if request.url.params.get("open") == "false" or not 1 <= days <= 30:
                return _error(400, "invalid")
            last = self.today + timedelta(days=days)
            return httpx.Response(200, json={"proposals": [
                self._public_row(collection, row) for row in sorted(rows.values(), key=_sort_key)
                if row.get("status", "open") == "open"
                and self.today <= date.fromisoformat(str(row.get("date"))[:10]) <= last]})
        if op == "add" and rows is not None:
            self._seq += 1
            rows[str(self._seq)] = self._added_row(collection, payload, body, self._seq)
        elif op == "put" and rows is not None:
            key = _row_key(captures, body, arg)
            rows[key] = {**rows.get(key, {}), **body}
        elif op == "patch" and rows is not None:
            row = rows.get(_row_key(captures, body, arg))
            if row is not None:
                row.update({key: value for key, value in body.items() if value is not None})
                if collection == "experiments" and "outcome" in body:
                    row["status"] = "closed"
        elif op == "decide" and rows is not None:
            row = rows.get(_row_key(captures, body, arg))
            if row is not None:
                decision = body.get("decision")
                if decision in ("accept", "decline"):
                    row["status"] = "accepted" if decision == "accept" else "declined"
        elif op == "check" and rows is not None:
            row = rows.get(_row_key(captures, body, arg))
            if row is not None:
                row["checked"] = True
        elif op == "del" and rows is not None:
            rows.pop(_row_key(captures, body, arg), None)
        elif op in ("fill", "fill_date") and rows is not None:
            values = sorted(rows.values(), key=_sort_key)
            if op == "fill_date":
                values = [row for row in values if row.get("date") == captures.get("date")]
            limit = request.url.params.get("limit")
            if limit and limit.isdigit():
                values = values[-int(limit):]
            if values and arg in payload:
                payload = {**payload, arg: [self._public_row(collection, row) for row in values]}
                if collection == "food_log" and "totals" in payload:
                    payload["totals"] = {**payload["totals"], **_totals(values),
                                         "entries": len(values)}
        elif op == "note_put":
            fresh = self.note is None
            through = body.get("through_turn_id")
            stored = self.note.get("through_turn_id", 0) if self.note else 0
            if self.note is not None and isinstance(through, int) and through <= stored:
                payload = {**payload, "stale": True, "summary": self.note.get("summary"),
                           "through_turn_id": stored, "updated_at": self.note.get("updated_at")}
            else:
                self.note = {"summary": body.get("summary"), "through_turn_id": through,
                             "updated_at": payload.get("updated_at")}
                if not fresh:
                    payload = {**payload, "stale": False, "summary": body.get("summary"),
                               "through_turn_id": through}
        elif op == "note_get":
            if self.note is not None:
                payload = {**payload, "note": {**payload.get("note", {}), **self.note}}
        elif op == "profile_put":
            fresh = not self.profile
            for key, value in body.items():
                if key == "person":
                    continue
                if key == "mark_onboarded":
                    if value:
                        self.profile["onboarded"] = True
                    continue
                self.profile[key] = value  # explicit null clears (HH-08d PATCH)
            if not fresh:
                payload = {**payload, **self.profile}
        elif op == "profile_get":
            if self.profile:
                payload = {**payload, **self.profile}
        elif op == "ingest_workouts" and rows is not None:
            # 82_agent_ingest.sql: Garmin-source rows (source NULL or 'garmin')
            # insert only with a non-null garmin_activity_id, ON CONFLICT
            # (garmin_activity_id) DO NOTHING (rule 26); Garmin rows with a NULL
            # id are skipped. Every non-Garmin source row inserts unless a stored
            # row has that non-null started_at (NULL never matches, and the SQL
            # NOT EXISTS reads the pre-statement snapshot), and all non-Garmin
            # inserts count as inserted_pebble.
            inserted = inserted_pebble = seen = 0
            known_garmin = {str(row.get("garmin_activity_id"))
                            for row in rows.values() if row.get("garmin_activity_id") is not None}
            known_started = {_instant(row.get("started_at"))
                             for row in rows.values() if row.get("started_at") is not None}
            for item in body.get("workouts") or []:
                seen += 1
                source = item.get("source") or "garmin"
                gid = item.get("garmin_activity_id")
                if source == "garmin":
                    if gid is None or str(gid) in known_garmin:
                        continue
                    known_garmin.add(str(gid))
                    self._seq += 1
                    rows[f"garmin:{gid}"] = {**item, "source": "garmin"}
                    inserted += 1
                else:
                    started = _instant(item.get("started_at"))
                    if started is not None and started in known_started:
                        continue
                    self._seq += 1
                    rows[f"pebble:{self._seq}"] = dict(item)
                    inserted_pebble += 1
            payload = {**payload, "inserted": inserted,
                       "inserted_pebble": inserted_pebble, "seen": seen}
        elif op == "weigh_in_latest" and rows is not None:
            # The fake answers the contract's four-key snapshot from the weight log
            # (POST /weight), a simplification of scales.py's HA snapshot (HB-06r).
            values = sorted(rows.values(), key=_sort_key)
            if values:
                latest = values[-1]
                payload = {**payload, "date": latest.get("date"),
                           "weight_kg": latest.get("weight_kg"), "source": latest.get("source")}
                if latest.get("recorded_at"):
                    payload["measured_at"] = latest["recorded_at"]
        elif op == "claim" and rows is not None:
            # 02 §2.5 / 86_agent_reminders.sql: one permanent dispatch row per due
            # reminder, so a second claim returns none. Due = stored reminders not
            # yet dispatched whose next_due is <= now and inside the look-back
            # window now - GREATEST(grace_min, 1) minutes. The stored dispatch row
            # starts in status 'claimed'; the answer keeps the contract's due keys.
            # A fresh fake (no reminders) answers its fixture unchanged.
            reminders = self.collections.get("reminders", {})
            if reminders:
                claimed = {str(row.get("reminder_id")) for row in rows.values()}
                grace = body.get("grace_min", 2)
                grace_min = grace if isinstance(grace, int) else 2
                now = datetime.now(timezone.utc)
                template = (payload.get("due") or [{}])[0]
                due = []
                for reminder in sorted(reminders.values(), key=_sort_key):
                    if str(reminder.get("id")) in claimed or not _is_due(reminder, now, grace_min):
                        continue
                    self._seq += 1
                    dispatch = {
                        **template, "body": reminder.get("body"),
                        "dispatch_id": self._seq, "reminder_id": reminder.get("id"),
                        "matrix_user_id": reminder.get("matrix_user_id", template.get("matrix_user_id")),
                        "display_name": reminder.get("display_name", template.get("display_name")),
                        "due_at": reminder.get("next_due") or reminder.get("due_at")
                        or template.get("due_at"),
                        "recurrence": reminder.get("recurrence", template.get("recurrence")),
                        "status": "claimed",
                    }
                    rows[str(self._seq)] = dispatch
                    due.append({key: value for key, value in dispatch.items() if key != "status"})
                payload = {**payload, "due": due}
            elif rows:
                payload = {**payload, "due": []}
        elif op == "sent" and rows is not None:
            key = _row_key(captures, body, arg)
            row = rows.get(key)
            if row is not None:
                row["status"] = body.get("status")
                if body.get("error") is not None:
                    row["error"] = body["error"]
                payload = {"id": int(key), "status": row["status"]}
        elif op == "auto_log" and rows is not None:
            # n8n rule (02 §2.5): log only when tracking is active and no cycle log
            # exists that day; the server stamps flow Medium, mood Neutral and the
            # note 'Auto-logged by Hale'.
            day = body.get("date")
            settings = (self.cycle_settings if self.cycle_settings is not None
                        else self.fixture("get_cycle_settings"))
            active = bool(settings.get("period_tracking_active"))
            if not active or any(row.get("date") == day for row in rows.values()):
                payload = {"logged": False, "id": None, "date": day}
            else:
                fresh = not rows
                self._seq += 1
                rows[str(self._seq)] = {
                    "id": self._seq, "date": day, "flow": "Medium", "symptoms": [],
                    "mood": "Neutral", "notes": "Auto-logged by Hale",
                }
                if not fresh:
                    payload = {**payload, "logged": True, "id": self._seq, "date": day}
        elif op == "lifehub_mood_log" and rows is not None:
            who = request.url.params.get("person") or body.get("person") or ""
            day = body.get("date") or ""
            rows[f"{who}|{day}"] = {"date": day, "mood": body.get("mood")}
        elif op == "lifehub_water_add" and rows is not None:
            who = request.url.params.get("person") or body.get("person") or ""
            day = body.get("date") or ""
            key = f"{who}|{day}"
            total = int((rows.get(key) or {}).get("water_intake_ml") or 0) + int(body.get("amount") or 0)
            rows[key] = {"date": day, "water_intake_ml": total}
        elif op == "lifehub_add" and rows is not None:
            who = request.url.params.get("person") or body.get("person") or ""
            self._seq += 1
            row = {**body, "id": str(self._seq)}
            rows[f"{who}|{self._seq}"] = row
        elif op == "lifehub_energy_add" and rows is not None:
            who = request.url.params.get("person") or body.get("person") or ""
            day, timepoint = body.get("date") or "", body.get("timepoint")
            key = f"{who}|{day}|{timepoint}"
            if key in rows:
                row = {**rows[key], **body}
            else:
                self._seq += 1
                row = {**body, "id": str(self._seq)}
            row["had_crash"] = bool(body.get("had_crash", False))
            row["source"] = body.get("source") or "agent:fake"
            rows[key] = row
        elif op == "lifehub_insight_put" and rows is not None:
            day = body.get("date") or ""
            if day not in rows:
                self._seq += 1
            existing = rows.get(day) or {"id": self._seq}
            rows[day] = {**existing, **body}
        elif op == "lifehub_list" and rows is not None:
            who = request.url.params.get("person") or ""
            values = [row for key, row in rows.items()
                      if not who or key.startswith(f"{who}|")]
            if values:
                payload = {**payload, arg: values}
        return httpx.Response(200, json=payload)
