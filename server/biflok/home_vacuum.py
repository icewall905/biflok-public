"""Send the house's robot vacuum home, stop it, or clean one room (turn 1279).

Only vacuums Home Assistant exposes to Assist are offered, the saved control policy is read
again at the write, and the request has to ask for the action itself: "send the vacuum
home" may dock it, never start it. A room is cleaned through the household's own script
for that room when one is exposed (it carries their passes and retries), else through the
Dreame segment service when the vacuum reports its rooms.
"""

import asyncio
from dataclasses import dataclass, field
import re
from time import monotonic
from typing import Annotated, Literal

import httpx
from pydantic import StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
import websockets

from .home_control import client_for, describe, failure
from .home_scripts import Script, exposed, words
from .settings_store import (
    KEY, HomeControlSettings, SecretStorageUnavailable, home_assistant_from_value,
)
from .tools.registry import Tool, ToolArguments, ToolOutput

VacuumEntity = Annotated[str, StringConstraints(pattern=r"^vacuum\.[a-z0-9_]+$", max_length=255)]
LIST_SECONDS = 60.0
WRITE_TIMEOUT = httpx.Timeout(4, connect=3)
KEYWORDS = ("vacuum", "hoover", "robot", "dock", "mop", "vacuuming", "hoovering")

# What the request must say for each action. Every pattern is a request for that action
# alone: "stop" never docks and "home" never starts.
ASKED = {
    "return_to_base": re.compile(
        r"\b(?:home|dock|docked|base|charg(?:e|er|ing)|return|back)\b", re.IGNORECASE),
    "stop": re.compile(r"\b(?:stop|halt|cancel)\b", re.IGNORECASE),
    "pause": re.compile(r"\b(?:pause|hold on|wait)\b", re.IGNORECASE),
    "start": re.compile(r"\b(?:start|resume|continue|vacuum|hoover|clean)\b", re.IGNORECASE),
    "clean_room": re.compile(r"\b(?:vacuum|hoover|clean|mop)\w*\b", re.IGNORECASE),
}
SERVICES = {"return_to_base": "return_to_base", "stop": "stop", "pause": "pause", "start": "start"}


@dataclass(frozen=True)
class Vacuum:
    id: str
    name: str
    state: str
    # Room name, casefolded, to the segment id the vacuum knows it by.
    rooms: dict[str, int] = field(default_factory=dict)


def rooms_of(attributes: dict) -> dict[str, int]:
    """The rooms a Dreame vacuum reports, as {"Map 1": [{"id": 4, "name": "Living Room"}]}."""
    found: dict[str, int] = {}
    listed = attributes.get("rooms")
    maps = listed.values() if isinstance(listed, dict) else [listed] if isinstance(listed, list) else []
    for rooms in maps:
        for room in rooms if isinstance(rooms, list) else ():
            if isinstance(room, dict) and isinstance(room.get("id"), int) and isinstance(room.get("name"), str):
                found.setdefault(room["name"].strip().casefold(), room["id"])
    return found


async def vacuum_entities(state) -> dict[str, Vacuum]:
    """The vacuums Home Assistant exposes to Assist that the saved policy allows, cached for a minute."""
    cached = getattr(state, "home_vacuums", None)
    if cached is not None and cached[0] > monotonic():
        return cached[1]
    previous = cached[1] if cached is not None else {}
    if getattr(state, "db", None) is None:
        return previous
    try:
        async with state.db.connect() as connection:
            value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY}) or {}
        policy = HomeControlSettings.model_validate(value.get("control", {}))
        settings = home_assistant_from_value(value, state.secret_box)
        found: dict[str, Vacuum] = {}
        if policy.enabled and settings.url and settings.token:
            async with asyncio.timeout(4):
                ids, _ = await exposed(settings, domain="vacuum")
                async with client_for(settings) as client:
                    reply = await client.get("/api/states")
                    reply.raise_for_status()
                    rows = reply.json()
            for row in rows if isinstance(rows, list) else ():
                entity = row.get("entity_id") if isinstance(row, dict) else None
                if entity in ids and row.get("state") not in {"unavailable", ""} and policy.allows(entity):
                    attributes = row.get("attributes") or {}
                    name = str(attributes.get("friendly_name") or entity).strip()
                    found[entity] = Vacuum(entity, name, str(row.get("state")), rooms_of(attributes))
    except (httpx.HTTPError, ValueError, TimeoutError, OSError, SecretStorageUnavailable, ValidationError,
            SQLAlchemyError, websockets.WebSocketException):
        found = previous
    state.home_vacuums = (monotonic() + LIST_SECONDS, found)
    return found


class VacuumArguments(ToolArguments):
    entity_id: VacuumEntity
    action: Literal["return_to_base", "stop", "pause", "start", "clean_room"]
    room: str | None = None


REFUSAL_HINTS = {
    "explicit_command_required": "The request does not ask for this. Do not retry; answer the person.",
    "unknown_room": "This vacuum knows no room by that name. Name one of its rooms or ask.",
    "target_unavailable": "This vacuum is not one this house exposes here. Do not retry.",
    "target_forbidden": "Settings forbid this vacuum. Do not retry.",
    "connection_unavailable": "Home Assistant is not connected. Do not retry.",
    "refused": "Home Assistant refused the command. Do not retry.",
    "unreachable": "Home Assistant could not be reached, so nothing was sent. Do not retry.",
}


def asked_room(request: str, vacuum: Vacuum, room: str | None) -> str | None:
    """The vacuum's own name for the room the request names, when the request names it."""
    said = words(request)
    named = [name for name in vacuum.rooms if words(name) and words(name) <= said]
    if room and (exact := [name for name in named if words(name) == words(room)]):
        return exact[0]
    # "Clean the living room" must not also pick "Living Room 2"; the longest name wins.
    return max(named, key=lambda name: len(words(name)), default=None)


def room_script(scripts: dict[str, Script], room: str) -> Script | None:
    """The household's own script that cleans this room: "Vacuum: Clean Living Room"."""
    wanted = words(room) | {"clean"}
    fitting = [script for script in scripts.values()
               if any(words(phrase) == wanted for phrase in script.phrases())]
    return fitting[0] if len(fitting) == 1 else None


def vacuum_tool(state, vacuums: dict[str, Vacuum], request_text: str,
                scripts: dict[str, Script] | None = None) -> Tool:
    scripts = {entity: script for entity, script in (scripts or {}).items() if "clean" in words(script.name)}

    async def run(arguments: VacuumArguments) -> ToolOutput:
        vacuum = vacuums.get(arguments.entity_id)
        if vacuum is None:
            return ToolOutput({"reason": "target_unavailable"}, verified=False)
        if not ASKED[arguments.action].search(request_text):
            return ToolOutput({"reason": "explicit_command_required", "name": vacuum.name}, verified=False)
        if arguments.action == "start" and ASKED["return_to_base"].search(request_text):
            # "Send it home" holds no start, whatever the model read into it.
            return ToolOutput({"reason": "explicit_command_required", "name": vacuum.name}, verified=False)
        service, payload, room = SERVICES.get(arguments.action), {"entity_id": vacuum.id}, None
        script = None
        if arguments.action == "clean_room":
            room = asked_room(request_text, vacuum, arguments.room)
            if room is None:
                return ToolOutput({"reason": "unknown_room", "name": vacuum.name,
                                   "rooms": sorted(vacuum.rooms)}, verified=False)
            script = room_script(scripts, room)
        async with state.db.begin() as connection:
            value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key FOR SHARE"),
                                            {"key": KEY}) or {}
            try:
                policy = HomeControlSettings.model_validate(value.get("control", {}))
                if not policy.allows(vacuum.id) or (script is not None and not policy.allows(script.id)):
                    return ToolOutput({"reason": "target_forbidden"}, verified=False)
                settings = home_assistant_from_value(value, state.secret_box)
            except (SecretStorageUnavailable, ValidationError):
                return ToolOutput({"reason": "connection_unavailable"}, verified=False)
            if not settings.url or not settings.token:
                return ToolOutput({"reason": "connection_unavailable"}, verified=False)
            if script is not None:
                path, body = "/api/services/script/turn_on", {"entity_id": script.id}
            elif room is not None:
                path = "/api/services/dreame_vacuum/vacuum_clean_segment"
                body = {"entity_id": vacuum.id, "segments": vacuum.rooms[room]}
            else:
                path, body = f"/api/services/vacuum/{service}", payload
            async with client_for(settings) as client:
                try:
                    reply = await client.post(path, json=body, timeout=WRITE_TIMEOUT)
                except httpx.HTTPError as error:
                    return ToolOutput({"reason": failure(error), "name": vacuum.name, "error": describe(error)},
                                      verified=False)
        if reply.is_client_error:
            return ToolOutput({"reason": "refused", "name": vacuum.name, "http_status": reply.status_code},
                              verified=False)
        if not reply.is_success:
            return ToolOutput({"reason": "ha_error", "name": vacuum.name, "http_status": reply.status_code},
                              verified=False)
        # Home Assistant took the command; the robot answers in its own time, so the reply
        # says it was sent, not that it is already docked.
        sent = {"name": vacuum.name, "action": arguments.action, "sent": True}
        if room is not None:
            sent["room"] = room
        return ToolOutput(sent, verified=True)

    async def answered(arguments: VacuumArguments) -> ToolOutput:
        output = await run(arguments)
        if not output.verified and (hint := REFUSAL_HINTS.get(output.data.get("reason"))):
            output.data["hint"] = hint
        return output

    listing = "; ".join(
        f"{vacuum.id} ({vacuum.name}, now {vacuum.state}"
        + (f", rooms: {', '.join(sorted(vacuum.rooms))}" if vacuum.rooms else "") + ")"
        for vacuum in sorted(vacuums.values(), key=lambda vacuum: vacuum.id))
    return Tool(
        "vacuum_control",
        "Control the house's robot vacuum: return_to_base sends it home to its dock, stop, pause, "
        "start resumes, clean_room cleans one room it knows (give room). Only what the request asks for. "
        "Say the command was sent, not that it is done. A vacuum's own area is where it is kept, not "
        "where it is cleaning. Vacuums: " + listing + ".",
        VacuumArguments, answered, "write", frozenset({"adult", "child", "anonymous"}),
        target_field="entity_id", house_control=True,
        # "Send Dreamy home" names the robot, not the word vacuum.
        keywords=tuple(sorted(set(KEYWORDS) | {word for vacuum in vacuums.values() for word in words(vacuum.name)})),
    )
