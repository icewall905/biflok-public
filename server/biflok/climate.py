"""Answer "how warm is it in the office" from the house's own sensors, without a model.

A model asked this searched for entities by name, found a colour-temperature setting and
spent its whole tool budget (turns 419, 423, 427). The sensors that answer are the ones Home
Assistant places in the room by area and marks with a temperature or humidity device class.
"""

import re
from statistics import median

import httpx

from . import lists
from .tools.ha_inspect import UNSEEN, entity_areas

ROOM = r"(?:the |my |our )?(?P<room>[\w' ]+?)"
WHEN = r"(?: right now| now| at the moment| currently| today)?"
QUESTIONS = (
    re.compile(rf"(?:what(?:'s| is) )?(?:the )?(?P<kind>temperature|temp|humidity)(?: like)? (?:in|at|inside) {ROOM}{WHEN}"),
    re.compile(rf"how (?P<kind>warm|hot|cold|humid) is (?:it )?(?:in |at |inside )?{ROOM}{WHEN}"),
    re.compile(rf"(?:what(?:'s| is) )?(?:the )?{ROOM} (?P<kind>temperature|temp|humidity){WHEN}"),
)
LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and)[, ]+)*(?:(?:can|could) you (?:tell me|check) )?", re.IGNORECASE)
HOUSE = {"home", "house", "the house", "inside", "indoors", "the flat", "flat", "apartment"}
OUTSIDE = re.compile(r"\b(?:outside|outdoors?|garden|balcony|terrace|yard|patio)\b", re.IGNORECASE)
NOT_A_ROOM = {"it", "there", "here", "this", "that"}


def question(text: str) -> tuple[str, str] | None:
    """("temperature" or "humidity", the room or "home") when the words ask exactly that."""
    body = LEAD.sub("", text.strip().rstrip("?.!").casefold())
    for pattern in QUESTIONS:
        if match := pattern.fullmatch(body):
            room = match["room"].strip()
            if room in NOT_A_ROOM or len(room.split()) > 3:
                return None
            kind = "humidity" if match["kind"] in {"humidity", "humid"} else "temperature"
            return kind, "home" if room in HOUSE else room
    return None


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold().replace("_", " ")))


def number(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result else None


def said(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def readings(rows: list[dict], areas: dict[str, str], kind: str) -> dict[str, dict]:
    """Per area: the sensor values, the sensors that are down, and a thermostat's own reading."""
    found: dict[str, dict] = {}
    climate_field = "current_temperature" if kind == "temperature" else "current_humidity"
    for row in rows:
        entity = row.get("entity_id")
        area = areas.get(entity) if isinstance(entity, str) else None
        if not area:
            continue
        attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
        slot = found.setdefault(area, {"values": [], "offline": [], "thermostat": None})
        if entity.startswith("sensor.") and attributes.get("device_class") == kind:
            if row.get("state") in UNSEEN:
                slot["offline"].append(attributes.get("friendly_name") or entity)
            elif (value := number(row.get("state"))) is not None:
                slot["values"].append(value)
        elif entity.startswith("climate.") and (value := number(attributes.get(climate_field))) is not None:
            slot["thermostat"] = value
    return {area: slot for area, slot in found.items() if slot["values"] or slot["offline"] or slot["thermostat"]}


def value_of(slot: dict) -> float | None:
    if slot["values"]:
        return round(median(slot["values"]), 1)
    return slot["thermostat"]


def reply_for(kind: str, room: str, found: dict[str, dict]) -> str | None:
    unit = " degrees" if kind == "temperature" else " percent"
    if room == "home":
        spoken = [(area, value) for area, slot in sorted(found.items())
                  if not OUTSIDE.search(area) and (value := value_of(slot)) is not None]
        if not spoken:
            return None
        listed = ", ".join(f"{area.casefold()} {said(value)}" for area, value in spoken[:8])
        noun = "Temperatures" if kind == "temperature" else "Humidity"
        return f"{noun}: {listed}{unit}."
    asked = words(room)
    matching = {area: slot for area, slot in found.items() if asked <= words(area)}
    if len(matching) != 1:
        # No room of that name, or several: the model can ask which.
        return None
    area, slot = next(iter(matching.items()))
    label = area[:1].upper() + area[1:]
    if slot["values"]:
        if kind == "temperature":
            return f"The {area.casefold()} is {said(value_of(slot))}{unit}."
        return f"Humidity in the {area.casefold()} is {said(value_of(slot))}{unit}."
    if slot["thermostat"] is not None:
        return (f"The {area.casefold()} sensor is offline; the thermostat reads "
                f"{said(slot['thermostat'])}{unit}.")
    return f"{label}'s {kind} sensor is offline, so I can't read it right now."


async def reply(state, text: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str | None:
    asked = question(text)
    if asked is None or getattr(state, "db", None) is None:
        return None
    kind, room = asked
    try:
        settings = await lists.read_connection(state.db, getattr(state, "secret_box", None))
        async with lists.client_for(settings, transport=transport) as client:
            response = await client.get("/api/states")
            response.raise_for_status()
            rows = response.json()
            areas = await entity_areas(state, client)
    except (LookupError, httpx.HTTPError, ValueError):
        return None
    if not isinstance(rows, list) or not areas:
        return None
    return reply_for(kind, room, readings([row for row in rows if isinstance(row, dict)], areas, kind))
