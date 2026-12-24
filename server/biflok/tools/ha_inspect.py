"""Find exposed Home Assistant entities and read their recent state history."""

import difflib
import json
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from pydantic import Field, StringConstraints, model_validator

from .. import images, lists
from .builtin import Entity
from .registry import Tool, ToolArguments, ToolOutput

MAX_RESULTS = 100
STATE_LIMIT = 4000
SENSOR_KEYWORDS = ("sensor", "sensors", "temperature", "humidity", "reading", "measure",
                   "indoor", "inside", "how warm", "how cold", "how hot", "co2", "air quality",
                   "battery", "power", "energy", "consumption", "door", "doors", "window", "windows",
                   "motion", "movement", "garage", "presence", "occupancy", "smoke", "leak",
                   "locked", "unlocked", "devices", "entities", "heater", "radiator", "boiler", "fan",
                   "ventilation", "air conditioner", "illuminance", "lux", "pressure", "signal")


DeviceClass = Literal["temperature", "humidity", "motion", "occupancy", "door", "window", "opening", "lock",
                      "power", "energy", "battery", "illuminance", "carbon_dioxide", "pressure", "moisture",
                      "smoke", "gas"]
FIND_LIMIT = 12


class FindArguments(ToolArguments):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = Field(
        default=None, description="Words from the entity's name; every word must appear.")
    area: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = Field(
        default=None, description="A room as Home Assistant names it (office, living room).")
    device_class: DeviceClass | None = Field(default=None, description="What the sensor measures or detects.")
    domain: Annotated[str, StringConstraints(pattern=r"^[a-z_]+$", max_length=32)] | None = Field(
        default=None, description="sensor, binary_sensor, climate, light, cover, lock, switch, media_player…")

    @model_validator(mode="after")
    def something_asked(self):
        if not (self.query or self.area or self.device_class or self.domain):
            raise ValueError("Give at least one of query, area, device_class or domain.")
        return self


FIND_HELP = ("Find Home Assistant entities. For a room's readings pass area and device_class "
             "(area=office, device_class=temperature) rather than guessing names; query matches words in the "
             f"entity's name. device_class door or window also finds opening sensors named for them, and "
             f"opening finds every door and window. Unavailable entities sort last; at most {FIND_LIMIT} come back.")


def words_of(text) -> set[str]:
    return set(str(text or "").casefold().replace("_", " ").replace(".", " ").split())


# Doors and windows are one family in Home Assistant: a window contact is often a
# binary_sensor of class "opening" (binary_sensor.kids_room_window), so asking for class
# "window" found nothing at all (turn 2060). The house snapshot reads the same family.
OPENINGS = frozenset({"door", "window", "opening", "garage_door"})


def class_matches(row: dict, asked: str, *, family: bool = False) -> bool:
    """Whether a row has the asked device class; an opening sensor named for it counts."""
    actual = row.get("device_class")
    if actual == asked:
        return True
    if asked not in OPENINGS or actual not in OPENINGS:
        return False
    if family or asked == "opening":
        return True
    if asked == "door" and actual == "garage_door":
        return True
    named = f"{row.get('entity') or ''} {row.get('name') or ''}".replace("_", " ").replace(".", " ").casefold()
    return any(word.startswith(asked) for word in named.split())


def found(rows: list[dict], arguments: FindArguments, areas: dict[str, str]) -> dict:
    """The rows a find asks for, available ones first, with each row's area.

    A door or window class that matches nothing falls back to every opening sensor, marked
    ``widened`` so the answer can say how the rows were found.
    """
    result = _found(rows, arguments, areas)
    if not result["entities"] and arguments.device_class in OPENINGS - {"opening"}:
        wider = _found(rows, arguments, areas, family=True)
        if wider["entities"]:
            return {**wider, "widened": "opening"}
    if not result["entities"] and arguments.domain == "lock":
        # Locks are named after their make, so "front door" matches none of them (turn 2581).
        wider = _found(rows, arguments.model_copy(update={"query": None, "area": None, "device_class": None}), areas)
        if wider["entities"]:
            return {**wider, "widened": "lock"}
    return result


def _found(rows: list[dict], arguments: FindArguments, areas: dict[str, str], *, family: bool = False) -> dict:
    asked_area = words_of(arguments.area)
    asked = words_of(arguments.query)
    matches = []
    for row in rows:
        entity = row["entity"]
        area = areas.get(entity) or ""
        if arguments.domain and not entity.startswith(arguments.domain + "."):
            continue
        if arguments.device_class and not class_matches(row, arguments.device_class, family=family):
            continue
        if asked_area and not asked_area <= words_of(area):
            continue
        text = " ".join(str(row.get(key) or "") for key in ("entity", "name", "device_class")) + " " + area
        if asked and not all(word in text.replace("_", " ").casefold() for word in asked):
            continue
        matches.append({**row, "area": area or None})
    matches.sort(key=lambda row: row.get("state") in UNSEEN)
    result = {"entities": matches[:FIND_LIMIT]}
    if len(matches) > FIND_LIMIT:
        result["more"] = len(matches) - FIND_LIMIT
    return result


class StateArguments(ToolArguments):
    entity: Entity


class CameraArguments(ToolArguments):
    camera: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] = Field(
        description="A camera entity (camera.hallway) or words from its name (hallway, front door).")


# A snapshot as wide as this is plenty to say who is at the door, and small enough to send.
CAMERA_WIDTH = 1024
CAMERA_TIMEOUT = 10.0
CAMERA_KEYWORDS = ("camera", "cameras", "see", "look", "looking", "show me", "picture", "photo", "snapshot",
                   "doorbell", "who is at", "who's at", "anyone at", "anybody at", "someone at",
                   "front door", "outside", "driveway", "hallway", "garden", "yard", "porch")
SIMILAR = 8
# Each camera's area, read in one template call: "the hallway camera" is often a camera
# named after its make, sitting in an area called Hallway.
CAMERA_AREAS = ("[{% for s in states.camera %}{\"entity\": {{ s.entity_id | tojson }}, "
                "\"area\": {{ (area_name(s.entity_id) or '') | tojson }}}"
                "{% if not loop.last %},{% endif %}{% endfor %}]")
UNSEEN = {"unavailable", "unknown"}
# Every entity's area in one template call, as [entity, area] pairs: a list is written as it
# goes, where a growing dict would be copied once per entity.
ENTITY_AREAS = ("[{% for s in states %}{% set area = area_name(s.entity_id) %}"
                "{% if area %}[{{ s.entity_id | tojson }}, {{ area | tojson }}],{% endif %}{% endfor %}null]")
AREA_SECONDS = 60


async def entity_areas(state, client: httpx.AsyncClient) -> dict[str, str]:
    """Entity to Home Assistant area name, read at most once a minute and kept on the app.

    A failed read keeps the last good map, so a slow template never empties a room.
    """
    cached = getattr(state, "home_areas", None)
    if cached is not None and cached[0] > monotonic():
        return cached[1]
    found = cached[1] if cached is not None else {}
    try:
        response = await client.post("/api/template", json={"template": ENTITY_AREAS})
        response.raise_for_status()
        rows = json.loads(response.text)
        if isinstance(rows, list):
            found = {row[0]: row[1] for row in rows
                     if isinstance(row, list) and len(row) == 2 and all(isinstance(part, str) for part in row)}
    except (httpx.HTTPError, ValueError):
        pass
    try:
        state.home_areas = (monotonic() + AREA_SECONDS, found)
    except AttributeError:
        pass
    return found


async def camera_areas(client: httpx.AsyncClient) -> dict[str, str]:
    """Camera entity to area name; empty when Home Assistant will not say."""
    try:
        response = await client.post("/api/template", json={"template": CAMERA_AREAS})
        response.raise_for_status()
        rows = json.loads(response.text)
    except (httpx.HTTPError, ValueError):
        return {}
    if not isinstance(rows, list):
        return {}
    return {row["entity"]: row["area"] for row in rows
            if isinstance(row, dict) and isinstance(row.get("entity"), str) and isinstance(row.get("area"), str)}


def pick_camera(rows: list[dict], asked: str) -> list[dict]:
    """The cameras a request names, by entity, name or area; a working one beats a dead one."""
    if asked.startswith("camera."):
        return [row for row in rows if row["entity"] == asked]
    words = asked.replace("_", " ").split()
    def text(row: dict) -> str:
        return f"{row['entity']} {row.get('name') or ''} {row.get('area') or ''}".replace("_", " ").casefold()
    chosen = [row for row in rows if all(word in text(row) for word in words)]
    working = [row for row in chosen if row.get("state") not in UNSEEN]
    return working if len(chosen) > 1 and working else chosen


def similar(entity: str, rows: list[dict]) -> list[dict]:
    """The entities nearest a name that does not exist, so the next guess is a real one."""
    domain = entity.split(".")[0]
    words = entity.split(".")[-1].replace("_", " ").split()
    def score(row: dict) -> float:
        name = f"{row['entity']} {row.get('name') or ''}".replace("_", " ").casefold()
        hits = sum(word in name for word in words)
        return hits + (.5 if row["entity"].startswith(domain + ".") else 0) + difflib.SequenceMatcher(
            None, entity, row["entity"]).ratio()
    ranked = sorted(rows, key=score, reverse=True)[:SIMILAR]
    return [{key: row.get(key) for key in ("entity", "name", "state", "unit")} for row in ranked]


class HistoryArguments(ToolArguments):
    entity: Entity
    hours: Annotated[int, Field(ge=1, le=168)] = 24


async def history(client: httpx.AsyncClient, entity: str, now: datetime, hours: int) -> list[dict]:
    start = now - timedelta(hours=hours)
    try:
        response = await client.get(
            "/api/history/period/" + quote(start.isoformat(), safe=""),
            params={"filter_entity_id": entity, "end_time": now.isoformat(),
                    "minimal_response": "true", "no_attributes": "true"},
        )
        response.raise_for_status()
        groups = response.json()
    except (httpx.HTTPError, ValueError):
        raise LookupError("Home Assistant history is unavailable.") from None
    if not isinstance(groups, list):
        raise LookupError("Home Assistant returned unreadable history.")
    if not groups or not isinstance(groups[0], list):
        return []
    return [{
        "state": row.get("state"), "at": row.get("last_changed") or row.get("last_updated"),
    } for row in groups[0][-MAX_RESULTS:] if isinstance(row, dict)]


def state_view(entity_id: str, row: dict) -> dict:
    """One state, cut down to what an answer needs, with its unit and its name."""
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    return {
        "entity": entity_id,
        "name": attributes.get("friendly_name"),
        "state": row.get("state"),
        "unit": attributes.get("unit_of_measurement"),
        "device_class": attributes.get("device_class"),
        "changed": row.get("last_changed") or row.get("last_updated"),
    }


async def live_state(client: httpx.AsyncClient, entity: str) -> dict:
    try:
        response = await client.get("/api/states/" + quote(entity, safe=""))
        if response.status_code == 404:
            raise LookupError("Home Assistant does not have that entity.")
        response.raise_for_status()
        row = response.json()
    except (httpx.HTTPError, ValueError):
        raise LookupError("Home Assistant did not answer for that entity.") from None
    if not isinstance(row, dict):
        raise LookupError("Home Assistant answered with something unreadable.")
    return state_view(entity, row)


async def live_states(client: httpx.AsyncClient) -> list[dict]:
    try:
        response = await client.get("/api/states")
        response.raise_for_status()
        rows = response.json()
    except (httpx.HTTPError, ValueError):
        raise LookupError("Home Assistant did not answer with its states.") from None
    if not isinstance(rows, list):
        raise LookupError("Home Assistant answered with something unreadable.")
    return [state_view(row["entity_id"], row) for row in rows
            if isinstance(row, dict) and isinstance(row.get("entity_id"), str)]


def live_tools(state, *, transport: httpx.AsyncBaseTransport | None = None) -> list[Tool]:
    """Home Assistant reads for a turn with no live bridge (the console and Matrix).

    The stored connection answers, so a sensor can be read without a satellite or an
    integration holding a snapshot open. Writes still belong to the bridge.
    """

    async def connected():
        if getattr(state, "db", None) is None:
            raise LookupError(lists.MISSING)
        settings = await lists.read_connection(state.db, getattr(state, "secret_box", None))
        return lists.client_for(settings, transport=transport)

    async def read(arguments: StateArguments) -> ToolOutput:
        client = await connected()
        async with client:
            try:
                return ToolOutput(await live_state(client, arguments.entity))
            except LookupError as error:
                if "does not have" not in str(error):
                    raise
                # A guessed name (climate.office) gets the real ones to pick from.
                rows = await live_states(client)
                return ToolOutput({"entity": arguments.entity, "found": False,
                                   "similar": similar(arguments.entity, rows)})

    async def find(arguments: FindArguments) -> ToolOutput:
        # Every word has to appear somewhere, in any order: "bedroom temperature" names no
        # single string. An area and a device class are matched exactly, so "office
        # temperature" no longer finds a lamp's colour-temperature setting (turn 427).
        client = await connected()
        async with client:
            rows = await live_states(client)
            areas = await entity_areas(state, client)
        return ToolOutput(found(rows, arguments, areas))

    async def recent(arguments: HistoryArguments) -> ToolOutput:
        client = await connected()
        async with client:
            results = await history(client, arguments.entity, datetime.now(timezone.utc), arguments.hours)
        return ToolOutput({"entity": arguments.entity, "events": results})

    # No target_field here: a live read is bounded by what the saved connection may see, and
    # a turn without a bridge has no snapshot to scope it to.
    return [
        Tool("ha.state", "Read one Home Assistant entity's current state and unit.",
             StateArguments, read, "read",
             keywords=("state", "status", "thermostat", "device", *SENSOR_KEYWORDS)),
        Tool("ha.find", FIND_HELP,
             FindArguments, find, "read", keywords=("find entity", "find entities", "find", "where is",
                                                    "which entity", "what entities", "search entities",
                                                    "list devices", "which sensors", "which devices",
                                                    *SENSOR_KEYWORDS)),
        Tool("ha.history", "Read recent states for one Home Assistant entity.",
             HistoryArguments, recent, "read", frozenset({"adult"}),
             keywords=("history", "when did", "last open", "last opened", "last close", "last closed",
                       "last change", "last changed", "last turned", "last time", "log",
                       "recent states", "how long has", "since when", "history of")),
    ]


def inspection_tools(state, snapshot: dict) -> list[Tool]:
    async def find(arguments: FindArguments) -> ToolOutput:
        # The snapshot carries no device class, so one asked for narrows nothing here.
        rows = [{"entity": entity, "state": item.state} for entity, item in sorted(snapshot.items())]
        areas = {entity: (item.area_id or "").replace("_", " ") for entity, item in snapshot.items()}
        result = found(rows, arguments.model_copy(update={"device_class": None}), areas)
        for row in result["entities"]:
            row["area_id"] = snapshot[row["entity"]].area_id
            row.pop("area", None)
        return ToolOutput(result)

    async def recent(arguments: HistoryArguments) -> ToolOutput:
        settings = await lists.read_connection(state.db, getattr(state, "secret_box", None))
        async with lists.client_for(settings) as client:
            results = await history(client, arguments.entity, datetime.now(timezone.utc), arguments.hours)
        return ToolOutput({"entity": arguments.entity, "events": results})

    return [
        Tool("ha.find", FIND_HELP.replace("Home Assistant entities", "exposed Home Assistant entities"),
             FindArguments, find, "read", keywords=("find entity", "find entities", "find", "where is",
                                                    "which entity", "what entities", "search entities",
                                                    "list devices", "which sensors", "which devices",
                                                    *SENSOR_KEYWORDS)),
        Tool("ha.history", "Read recent states for one exposed Home Assistant entity.",
             HistoryArguments, recent, "read", frozenset({"adult"}), target_field="entity",
             keywords=("history", "when did", "last open", "last opened", "last close", "last closed",
                       "last change", "last changed", "last turned", "last time", "log",
                       "recent states", "how long has", "since when", "history of")),
    ]


def camera_tools(state, *, transport: httpx.AsyncBaseTransport | None = None) -> list[Tool]:
    """A snapshot from a Home Assistant camera, read through the saved connection.

    The picture goes to the model beside the tool's answer (see ``images.attach``), so it
    can say what it sees; the tool's own answer only names the camera and when it looked.
    """

    async def snapshot(arguments: CameraArguments) -> ToolOutput:
        if getattr(state, "db", None) is None:
            raise LookupError(lists.MISSING)
        settings = await lists.read_connection(state.db, getattr(state, "secret_box", None))
        async with lists.client_for(settings, transport=transport) as client:
            asked = arguments.camera.casefold()
            rows = [row for row in await live_states(client) if row["entity"].startswith("camera.")]
            areas = await camera_areas(client)
            rows = [{**row, "area": areas.get(row["entity"]) or None} for row in rows]
            chosen = pick_camera(rows, asked)
            cameras = [{key: row.get(key) for key in ("entity", "name", "area", "state")} for row in rows]
            if len(chosen) != 1:
                return ToolOutput({"reason": "no_such_camera" if not chosen else "several_cameras",
                                   "cameras": cameras})
            camera = chosen[0]
            if camera.get("state") in UNSEEN:
                return ToolOutput({"entity": camera["entity"], "name": camera.get("name"),
                                   "state": camera.get("state"), "reason": "camera_unavailable"})
            try:
                response = await client.get("/api/camera_proxy/" + quote(camera["entity"], safe=""),
                                            params={"width": CAMERA_WIDTH}, timeout=CAMERA_TIMEOUT)
                response.raise_for_status()
                url = images.data_url(response.content, response.headers.get("content-type", "image/jpeg"))
            except (httpx.HTTPError, ValueError):
                return ToolOutput({"entity": camera["entity"], "name": camera.get("name"),
                                   "reason": "snapshot_failed"})
        attached = images.attach(url)
        return ToolOutput({
            "entity": camera["entity"], "name": camera.get("name"), "area": camera.get("area"),
            "state": camera.get("state"),
            "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "picture": "follows this result" if attached else "could not be shown this turn",
        })

    return [Tool("camera.snapshot",
                 "Look through a Home Assistant camera now. Name the camera (hallway, front door) or its "
                 "camera.* entity; the picture follows the result. Describe only what it shows.",
                 # A camera shows the house: only someone Biflok knows may look.
                 CameraArguments, snapshot, "read", frozenset({"adult", "child"}), keywords=CAMERA_KEYWORDS,
                 timeout=CAMERA_TIMEOUT + 5)]
