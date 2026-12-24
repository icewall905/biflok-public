"""Where a person's phone last was, and who may see it (docs/location.md).

A person's phone reports a point while ``sharing`` is on; Biflok keeps only the newest one.
Each use of the point is its own switch: ``share_assistant`` for the assistant's ``<person>``
block, ``share_ha`` for Home Assistant's ``GET /v1/locations``, and the viewer list for the
Tracker page. Nothing here gives an administrator a view of anybody else's point.

``home`` is Home Assistant's ``zone.home``, read through the saved connection and kept for
ten minutes. Any failure means no home, never an error.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import math
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import lists

LOGGER = logging.getLogger("biflok.locations")
HOME_TTL_SECONDS = 600.0
HOME_FAILED_TTL_SECONDS = 60.0
HOME_TIMEOUT_SECONDS = 3.0
FUTURE_SLACK = timedelta(minutes=5)
MAX_VIEWERS = 32
# A fix this vague still counts towards "at home", but never by more than this.
ACCURACY_CAP_M = 100.0
EARTH_RADIUS_M = 6_371_008.8
SHARING_OFF = "Location sharing is off."
POINT_FIELDS = ("lat", "lon", "accuracy_m", "altitude_m", "speed_mps", "battery_pct", "recorded_at")


@dataclass(frozen=True)
class Home:
    lat: float
    lon: float
    radius_m: float

    def as_json(self) -> dict:
        return {"lat": self.lat, "lon": self.lon, "radius_m": self.radius_m}


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def number(value) -> float | None:
    return None if value is None else float(value)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def relative_to_home(point: dict, home: Home | None) -> tuple[bool | None, int | None]:
    """``(at_home, distance_home_m)``, both None without a home."""
    if home is None:
        return None, None
    distance = haversine_m(point["lat"], point["lon"], home.lat, home.lon)
    slack = min(max(float(point.get("accuracy_m") or 0.0), 0.0), ACCURACY_CAP_M)
    return distance <= home.radius_m + slack, round(distance)


def parsed_home(state: object) -> Home | None:
    if not isinstance(state, dict):
        return None
    attributes = state.get("attributes") or {}
    try:
        lat, lon = float(attributes["latitude"]), float(attributes["longitude"])
        radius = float(attributes.get("radius", 100))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (lat, lon, radius)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or radius < 0:
        return None
    return Home(lat, lon, radius)


async def read_home(state, *, transport=None) -> Home | None:
    """Ask Home Assistant for ``zone.home`` once; None when it cannot be read."""
    connection = await lists.read_connection(state.db, getattr(state, "secret_box", None))
    async with lists.client_for(connection, transport=transport) as client:
        response = await client.get("/api/states/zone.home")
        response.raise_for_status()
        return parsed_home(response.json())


async def home(state, *, transport=None) -> Home | None:
    """``zone.home``, cached on the app state for ten minutes; any failure is None."""
    cached = getattr(state, "location_home", None)
    now = time.monotonic()
    if isinstance(cached, tuple) and len(cached) == 2 and cached[1] > now:
        return cached[0]
    value: Home | None = None
    ttl = HOME_FAILED_TTL_SECONDS
    try:
        async with asyncio.timeout(HOME_TIMEOUT_SECONDS):
            value = await read_home(state, transport=transport)
        if value is not None:
            ttl = HOME_TTL_SECONDS
    except LookupError:
        ttl = HOME_TTL_SECONDS  # no Home Assistant connection saved
    except Exception as error:  # noqa: BLE001 - a missing home never fails a request
        LOGGER.info("Biflok cannot read zone.home: %s", error)
    try:
        state.location_home = (value, now + ttl)
    except AttributeError:
        pass
    return value


# Storage


async def settings_of(connection: AsyncConnection, key: str) -> dict:
    row = (await connection.execute(text("""
        SELECT sharing, share_assistant, share_ha FROM person_location_settings WHERE person_key = :key
    """), {"key": key})).mappings().first()
    viewers = (await connection.execute(text("""
        SELECT s.viewer_key FROM person_location_shares s JOIN people p ON p.key = s.viewer_key
        WHERE s.owner_key = :key AND p.enabled ORDER BY s.viewer_key
    """), {"key": key})).scalars().all()
    base = dict(row) if row else {"sharing": False, "share_assistant": False, "share_ha": False}
    return {**base, "viewers": list(viewers)}


async def candidates(connection: AsyncConnection, key: str) -> list[dict]:
    """The other enabled people this person may share with, by name."""
    rows = (await connection.execute(text("""
        SELECT key, display_name FROM people WHERE enabled AND key <> :key
        ORDER BY lower(display_name), key
    """), {"key": key})).mappings()
    return [{"key": row["key"], "name": row["display_name"] or row["key"]} for row in rows]


def represent_point(row) -> dict:
    return {"lat": row["lat"], "lon": row["lon"], "accuracy_m": number(row["accuracy_m"]),
            "altitude_m": number(row["altitude_m"]), "speed_mps": number(row["speed_mps"]),
            "battery_pct": row["battery_pct"], "recorded_at": iso(row["recorded_at"]),
            "received_at": iso(row["received_at"])}


async def last_point(connection: AsyncConnection, key: str) -> dict | None:
    row = (await connection.execute(text("""
        SELECT lat, lon, accuracy_m, altitude_m, speed_mps, battery_pct, recorded_at, received_at
        FROM person_locations WHERE person_key = :key
    """), {"key": key})).mappings().first()
    return represent_point(row) if row else None


async def overview(engine: AsyncEngine, state, key: str) -> dict:
    async with engine.connect() as connection:
        settings = await settings_of(connection, key)
        last = await last_point(connection, key)
        people = await candidates(connection, key)
    place = await home(state)
    return {"settings": settings, "last": last, "people": people,
            "home": place.as_json() if place else None}


class UnknownViewers(ValueError):
    pass


async def save_settings(engine: AsyncEngine, key: str, *, sharing: bool, share_assistant: bool,
                        share_ha: bool, viewers: list[str]) -> None:
    wanted = sorted(set(viewers))
    async with engine.begin() as connection:
        allowed = {person["key"] for person in await candidates(connection, key)}
        if unknown := [viewer for viewer in wanted if viewer not in allowed]:
            raise UnknownViewers(unknown)
        await connection.execute(text("""
            INSERT INTO person_location_settings (person_key, sharing, share_assistant, share_ha, updated_at)
            VALUES (:key, :sharing, :assistant, :ha, now())
            ON CONFLICT (person_key) DO UPDATE SET sharing = EXCLUDED.sharing,
                share_assistant = EXCLUDED.share_assistant, share_ha = EXCLUDED.share_ha, updated_at = now()
        """), {"key": key, "sharing": sharing, "assistant": share_assistant, "ha": share_ha})
        await connection.execute(text("""
            DELETE FROM person_location_shares
            WHERE owner_key = :key AND NOT (viewer_key = ANY(CAST(:viewers AS text[])))
        """), {"key": key, "viewers": wanted})
        if wanted:
            await connection.execute(text("""
                INSERT INTO person_location_shares (owner_key, viewer_key)
                SELECT :key, unnest(CAST(:viewers AS text[])) ON CONFLICT DO NOTHING
            """), {"key": key, "viewers": wanted})
        if not sharing:
            await connection.execute(text("DELETE FROM person_locations WHERE person_key = :key"),
                                     {"key": key})


class SharingOff(Exception):
    pass


async def store_point(engine: AsyncEngine, key: str, point: dict) -> bool:
    """Keep the point when it is newer than the stored one; SharingOff when sharing is off."""
    async with engine.begin() as connection:
        sharing = await connection.scalar(text("""
            SELECT sharing FROM person_location_settings WHERE person_key = :key FOR SHARE
        """), {"key": key})
        if not sharing:
            raise SharingOff
        stored = await connection.scalar(text("""
            INSERT INTO person_locations AS existing
                (person_key, lat, lon, accuracy_m, altitude_m, speed_mps, battery_pct, recorded_at, received_at)
            VALUES (:key, :lat, :lon, :accuracy_m, :altitude_m, :speed_mps, :battery_pct, :recorded_at, now())
            ON CONFLICT (person_key) DO UPDATE SET lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                accuracy_m = EXCLUDED.accuracy_m, altitude_m = EXCLUDED.altitude_m,
                speed_mps = EXCLUDED.speed_mps, battery_pct = EXCLUDED.battery_pct,
                recorded_at = EXCLUDED.recorded_at, received_at = now()
            WHERE existing.recorded_at < EXCLUDED.recorded_at
            RETURNING 1
        """), {"key": key, **{field: point.get(field) for field in POINT_FIELDS}})
    return stored is not None


async def delete_point(engine: AsyncEngine, key: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM person_locations WHERE person_key = :key"), {"key": key})


async def find(engine: AsyncEngine, state, key: str) -> dict:
    """The person themself first, then everyone sharing with them, by name."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, p.display_name, p.key = :key AS self, l.lat, l.lon, l.accuracy_m,
                l.battery_pct, l.recorded_at
            FROM person_locations l
            JOIN people p ON p.key = l.person_key
            JOIN person_location_settings s ON s.person_key = l.person_key AND s.sharing
            WHERE p.enabled AND (p.key = :key OR EXISTS (
                SELECT 1 FROM person_location_shares v WHERE v.owner_key = p.key AND v.viewer_key = :key))
            ORDER BY (p.key = :key) DESC, lower(p.display_name), p.key
        """), {"key": key})).mappings().all()
    place = await home(state)
    people = []
    for row in rows:
        at_home, distance = relative_to_home(row, place)
        people.append({"key": row["key"], "name": row["display_name"] or row["key"], "self": row["self"],
                       "lat": row["lat"], "lon": row["lon"], "accuracy_m": number(row["accuracy_m"]),
                       "battery_pct": row["battery_pct"], "recorded_at": iso(row["recorded_at"]),
                       "at_home": at_home, "distance_home_m": distance})
    return {"people": people, "home": place.as_json() if place else None}


async def for_home_assistant(engine: AsyncEngine) -> dict:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, p.display_name, l.lat, l.lon, l.accuracy_m, l.altitude_m, l.speed_mps,
                l.battery_pct, l.recorded_at
            FROM person_locations l
            JOIN people p ON p.key = l.person_key
            JOIN person_location_settings s ON s.person_key = l.person_key AND s.sharing AND s.share_ha
            WHERE p.enabled
            ORDER BY lower(p.display_name), p.key
        """))).mappings().all()
    return {"version": 1, "people": [
        {"key": row["key"], "name": row["display_name"] or row["key"], "lat": row["lat"], "lon": row["lon"],
         "accuracy_m": number(row["accuracy_m"]), "altitude_m": number(row["altitude_m"]),
         "speed_mps": number(row["speed_mps"]), "battery_pct": row["battery_pct"],
         "recorded_at": iso(row["recorded_at"])}
        for row in rows]}


# The assistant's line


def age(recorded_at: datetime, now: datetime) -> str:
    seconds = max(0, (now - recorded_at).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 48 * 3600:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} days ago"


def distance_words(metres: int) -> str:
    if metres < 1000:
        return f"{metres} m from home"
    return f"{metres / 1000:.1f} km from home"


def assistant_line(point: dict, place: Home | None, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    line = f"Location (shared by them): {point['lat']:.4f}, {point['lon']:.4f}"
    if point.get("accuracy_m") is not None:
        line += f" ±{round(float(point['accuracy_m']))} m"
    line += f", {age(point['recorded_at'], now)}"
    at_home, distance = relative_to_home(point, place)
    if at_home:
        line += " — at home"
    elif distance is not None:
        line += f" — {distance_words(distance)}"
    return line


async def assistant_point(engine: AsyncEngine, key: str) -> dict | None:
    """The point the assistant may see: sharing and share_assistant on, and a point stored."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT l.lat, l.lon, l.accuracy_m, l.recorded_at
            FROM person_locations l
            JOIN person_location_settings s ON s.person_key = l.person_key AND s.sharing AND s.share_assistant
            WHERE l.person_key = :key
        """), {"key": key})).mappings().first()
    return dict(row) if row else None


async def line_for(state, key: str) -> str | None:
    """The ``<person>`` line for this person, or None; never raises."""
    engine = getattr(state, "db", None)
    if engine is None:
        return None
    try:
        point = await assistant_point(engine, key)
    except Exception as error:  # noqa: BLE001 - a turn never fails over the location line
        LOGGER.warning("Biflok cannot read the location line: %s", type(error).__name__)
        return None
    if point is None:
        return None
    return assistant_line(point, await home(state))
