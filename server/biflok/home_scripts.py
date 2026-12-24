"""Run the Home Assistant scripts the household exposed to Assist ("turn on the TV", turn 604).

A script can do anything, including unlocking a door, so only the scripts Home Assistant
itself exposes to its voice assistant are offered, the saved control policy is checked
again at the moment of the write, and the request has to name the script: its name, one
of the aliases set on it in Home Assistant, or its entity id read as words.
"""

import asyncio
from dataclasses import dataclass
import json
import re
from time import monotonic
from typing import Annotated

import httpx
from pydantic import StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
import websockets

from .home_control import client_for, describe, failure
from .settings_store import (
    KEY, HomeAssistantSettings, HomeControlSettings, SecretStorageUnavailable, home_assistant_from_value,
)
from .tools.registry import Tool, ToolArguments, ToolOutput

ScriptEntity = Annotated[str, StringConstraints(pattern=r"^script\.[a-z0-9_]+$", max_length=255)]
SCRIPT_LIST_SECONDS = 60.0
WRITE_TIMEOUT = httpx.Timeout(4, connect=3)
# Words that never tell one script from another. "On" and "off" are kept on purpose:
# "Tv on" and "Tv off" are two scripts.
FILLER = frozenset({"the", "a", "an", "my", "our", "please", "script", "scene", "run", "start", "now", "for",
                    "me", "us", "can", "you", "could", "would", "will"})
WORD = re.compile(r"[a-z0-9]+")
# Words that mean the same job: "Vacuum the living room" and "Clean the living room" both
# name "Vacuum: Clean Living Room" (turns 1290 and 1292). The room still has to be said.
SAME_WORD = {"vacuum": "clean", "vacuuming": "clean", "hoover": "clean", "hoovering": "clean",
             "cleaning": "clean"}


@dataclass(frozen=True)
class Script:
    id: str
    name: str
    aliases: tuple[str, ...] = ()

    def phrases(self) -> tuple[str, ...]:
        return (self.name, *self.aliases, self.id.removeprefix("script.").replace("_", " "))


def words(text: str) -> set[str]:
    return {SAME_WORD.get(word, word) for word in WORD.findall(text.casefold()) if word not in FILLER}


# "What is on TV tonight?" holds every word of "Tv on" and asks for nothing. "Can you turn
# on the TV?" is still a request.
QUESTION = re.compile(
    r"^\W*(?:(?:hey|hi|ok|okay|so|and)[, ]+)*(?:what|which|who|whose|when|where|why|how|is|are|was|were|"
    r"does|do|did|has|have|had)\b", re.IGNORECASE)


def names_script(request: str, script: Script) -> bool:
    """Whether the request names this script by every word of one of its phrases."""
    if QUESTION.match(request):
        return False
    said = words(request)
    return any((wanted := words(phrase)) and wanted <= said for phrase in script.phrases())


TV_WORDS = frozenset({"tv", "telly", "television"})


def tv_line(script: Script) -> str | None:
    """"Turning on the TV" for the script that switches it, whatever the household called it.

    "Cinema ON" is a label, not something to say to a person. It was started, not seen to
    finish, so nothing says the TV is on.
    """
    for phrase in script.phrases():
        said = words(phrase)
        if said & TV_WORDS and len(action := said & {"on", "off"}) == 1:
            return f"Turning {next(iter(action))} the TV"
    return None


# Words that wrap a command around what it switches: with the phrase's own words gone, a
# request that leaves only these named the script and nothing else.
COMMAND_WORDS = frozenset({"turn", "switch", "power", "put", "on", "off", "hey", "ok", "okay", "just", "also",
                           "go", "ahead", "again", "back", "then", "thanks", "thank", "i", "want", "to", "like",
                           "need", "it", "this", "that", "should", "id", "do"})


def commanded_scripts(request: str, scripts: dict[str, Script]) -> list[Script]:
    """The scripts the request names by a phrase that carries its own on or off, as its whole target.

    "Turn on the TV" holds every word of "Tv on", a switch the household set up on purpose, so
    it runs the cinema rather than whatever device or helper is also called TV (turn 1913).
    "Turn on the TV light" or "the lights in the TV room" hold those words too, and name a lamp:
    a word left over beside the phrase, the verbs and the filler leaves the request to the
    device it names. A script named without an on or off ("Kitchen light") leaves the device its name.
    """
    if QUESTION.match(request):
        return []
    said = words(request)
    return [script for script in scripts.values()
            if any((wanted := words(phrase)) & {"on", "off"} and wanted <= said
                   and not said - wanted - COMMAND_WORDS for phrase in script.phrases())]


async def exposed(settings: HomeAssistantSettings, domain: str = "script"
                  ) -> tuple[set[str], dict[str, tuple[str, ...]]]:
    """The entities of a domain Home Assistant exposes to Assist, and the aliases set on each."""
    url = re.sub(r"^http", "ws", str(settings.url).rstrip("/")) + "/api/websocket"
    ssl = None if url.startswith("ws:") else (True if settings.verify_tls else _insecure())
    async with websockets.connect(url, max_size=2 ** 24, ssl=ssl, open_timeout=3) as socket:
        await socket.recv()
        await socket.send(json.dumps({"type": "auth", "access_token": settings.token.get_secret_value()}))
        if json.loads(await socket.recv()).get("type") != "auth_ok":
            raise ValueError("Home Assistant refused the token")
        await socket.send(json.dumps({"id": 1, "type": "homeassistant/expose_entity/list"}))
        listed = json.loads(await socket.recv())
        found = {entity for entity, assistants in (listed.get("result") or {}).get("exposed_entities", {}).items()
                 if entity.startswith(f"{domain}.") and isinstance(assistants, dict) and assistants.get("conversation")}
        await socket.send(json.dumps({"id": 2, "type": "config/entity_registry/get_entries",
                                      "entity_ids": sorted(found)}))
        entries = json.loads(await socket.recv()).get("result") or {}
    aliases = {entity: tuple(alias for alias in (entry or {}).get("aliases") or () if isinstance(alias, str))
               for entity, entry in entries.items()}
    return found, aliases


def _insecure():
    import ssl
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def script_entities(state) -> dict[str, Script]:
    """The scripts a turn may run: exposed to Assist, allowed by the saved policy, available.

    Read at most once a minute and kept on the app; a failed read keeps the last good list.
    """
    cached = getattr(state, "home_scripts", None)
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
        if not policy.enabled or not settings.url or not settings.token:
            found: dict[str, Script] = {}
        else:
            async with asyncio.timeout(4):
                ids, aliases = await exposed(settings)
                async with client_for(settings) as client:
                    reply = await client.get("/api/states")
                    reply.raise_for_status()
                    rows = reply.json()
            found = {}
            for row in rows if isinstance(rows, list) else ():
                entity = row.get("entity_id") if isinstance(row, dict) else None
                if entity in ids and row.get("state") not in {"unavailable", ""} and policy.allows(entity):
                    name = (row.get("attributes") or {}).get("friendly_name") or entity
                    found[entity] = Script(entity, str(name).strip(), aliases.get(entity, ()))
    except (httpx.HTTPError, ValueError, TimeoutError, OSError, SecretStorageUnavailable, ValidationError,
            SQLAlchemyError, websockets.WebSocketException):
        found = previous
    state.home_scripts = (monotonic() + SCRIPT_LIST_SECONDS, found)
    return found


class ScriptArguments(ToolArguments):
    entity_id: ScriptEntity


REFUSAL_HINTS = {
    "explicit_command_required": "The request does not name this script. Do not retry; answer the person.",
    "target_unavailable": "This script is not one this house exposes here. Do not retry.",
    "target_forbidden": "Settings forbid this script. Do not retry.",
    "connection_unavailable": "Home Assistant is not connected. Do not retry.",
    "refused": "Home Assistant refused to start the script. Do not retry.",
    "unreachable": "Home Assistant could not be reached, so nothing was started. Do not retry.",
}


def script_keywords(scripts: dict[str, Script]) -> tuple[str, ...]:
    """The words that offer the tool: every word that names a script, but "on" and "off"."""
    found = {word for script in scripts.values() for phrase in script.phrases() for word in words(phrase)}
    return tuple(sorted(found - {"on", "off", "turn", "switch"}))


async def start_script(state, script: Script) -> ToolOutput:
    """Start one script, after the saved control policy allows it at the moment of the write.

    The model's tool and the fast path both start a script through here.
    """
    entity_id = script.id
    async with state.db.begin() as connection:
        # Shared, as for lights: a policy save waits for a write in flight.
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key FOR SHARE"),
                                        {"key": KEY}) or {}
        try:
            policy = HomeControlSettings.model_validate(value.get("control", {}))
            if not policy.allows(entity_id):
                return ToolOutput({"reason": "target_forbidden"}, verified=False)
            settings = home_assistant_from_value(value, state.secret_box)
        except (SecretStorageUnavailable, ValidationError):
            return ToolOutput({"reason": "connection_unavailable"}, verified=False)
        if not settings.url or not settings.token:
            return ToolOutput({"reason": "connection_unavailable"}, verified=False)
        async with client_for(settings) as client:
            try:
                # script.turn_on starts the script and answers at once; the script's own
                # service would hold the turn until a long scene had finished.
                reply = await client.post("/api/services/script/turn_on", json={"entity_id": entity_id},
                                          timeout=WRITE_TIMEOUT)
            except httpx.HTTPError as error:
                return ToolOutput({"reason": failure(error), "name": script.name, "error": describe(error)},
                                  verified=False)
    if reply.is_client_error:
        return ToolOutput({"reason": "refused", "name": script.name, "http_status": reply.status_code},
                          verified=False)
    if not reply.is_success:
        return ToolOutput({"reason": "ha_error", "name": script.name, "http_status": reply.status_code},
                          verified=False)
    # Home Assistant took the start. What the script then does is its own business, so
    # the reply says it was started, not that the TV is on.
    line = tv_line(script)
    return ToolOutput({"name": script.name, "started": True, **({"message": f"{line}."} if line else {})},
                      verified=True)


def script_tool(state, scripts: dict[str, Script], request_text: str) -> Tool:
    async def run(arguments: ScriptArguments) -> ToolOutput:
        entity_id = arguments.entity_id
        script = scripts.get(entity_id)
        if script is None:
            return ToolOutput({"reason": "target_unavailable"}, verified=False)
        if not names_script(request_text, script):
            return ToolOutput({"reason": "explicit_command_required", "name": script.name}, verified=False)
        return await start_script(state, script)

    async def answered(arguments: ScriptArguments) -> ToolOutput:
        output = await run(arguments)
        if not output.verified and (hint := REFUSAL_HINTS.get(output.data.get("reason"))):
            output.data["hint"] = hint
        return output

    listing = "; ".join(
        f"{script.id} ({', '.join(dict.fromkeys((script.name, *script.aliases)))})"
        for script in sorted(scripts.values(), key=lambda script: script.id))
    return Tool(
        "ha.script",
        "Start one of the house's Home Assistant scripts, only when the request names it by its name "
        "or an alias. When the result has a message, answer with it and leave the script's name out; "
        "otherwise say it was started, not what it did. Scripts: " + listing + ".",
        ScriptArguments, answered, "write", frozenset({"adult", "child", "anonymous"}),
        target_field="entity_id", keywords=script_keywords(scripts), house_control=True,
    )
