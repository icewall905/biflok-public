"""Handle explicit entity commands from the authenticated Biflok console."""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
import re
from difflib import SequenceMatcher
from time import monotonic

import httpx
from pydantic import Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import lights
from .config import SatelliteLightPilot
from .tools.builtin import LightArguments
from .tools.registry import Tool, ToolOutput
from .settings_store import (
    ENTITY_ID, KEY, HomeAssistantSettings, HomeControlSettings, SecretStorageUnavailable,
    home_assistant_from_value,
)

UNAVAILABLE = "I couldn't make that change. Device controls are unavailable in this conversation."

# The names a light may be asked for. They are checked against
# :mod:`biflok.lights` in the tests, so the two lists cannot drift apart.
LevelName = Literal["max", "bright", "normal", "dim", "cosy", "relax", "read", "focus",
                    "energise", "night", "min"]
RelativeName = Literal["down", "up", "a_little_down", "a_little_up", "much_down", "much_up",
                       "too_bright"]
WarmthName = Literal["warmest", "warm", "neutral", "cool", "coolest"]
WarmthStep = Literal["warmer", "cooler"]
ColorName = Literal["red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink", "white"]

GREETING = re.compile(r"^(?:hey|hi|hello|good (?:morning|afternoon|evening))\s*[,–—:]\s*", re.IGNORECASE)

# "Trying this again: turn off the kitchen" or "Okay — turn off the kitchen". A lead-in that
# could change the command (a condition, a negation, a verb of its own) is kept, so the
# whole message stays out of the deterministic path.
LEAD_IN = re.compile(r"(?P<lead>[^:\u2013\u2014]{1,40}?)\s*(?::|\s[\u2013\u2014-])\s+(?P<rest>.+)", re.DOTALL)
LEAD_IN_BLOCKED = re.compile(
    r"\b(?:if|unless|until|when|while|once|after|before|turn|switch|power|open|close|lock|unlock"
    r"|not|don'?t|never|no|except|but|and|or)\b", re.IGNORECASE)


def strip_lead_in(text: str) -> str:
    match = LEAD_IN.fullmatch(text)
    if match and len(match["lead"].split()) <= 5 and not LEAD_IN_BLOCKED.search(match["lead"]):
        return match["rest"]
    return text


# Spoken filler around a command: "please go ahead and, uh, turn off the bathroom light" (turn
# 767), "turn off Wesley as well" (turn 742). None of it changes what is asked.
DISFLUENCY = re.compile(r"\s*,?\s*\b(?:u+h+|u+m+|uhm|erm)\b[,.]?\s*", re.IGNORECASE)
GO_AHEAD = re.compile(r"\b(?:go ahead and|just)\s+(?=(?:turn|switch|power|shut|open|close|lock|unlock)\b)",
                      re.IGNORECASE)
# "Turn off the kids room ceiling though", "please turn it off then" (turns 2169 and 2170).
TRAILING_FILLER = re.compile(
    r"(?:,?\s+(?:as well|too|also|now|right now|for me|though|then|anyway|instead))+"
    r"(?=(?:,?\s+please)?[.!?]*$)",
    re.IGNORECASE)


def tidy(text: str) -> str:
    """The command with spoken filler taken out; anything else is left exactly as said."""
    tidied = DISFLUENCY.sub(" ", text)
    tidied = GO_AHEAD.sub("", tidied)
    tidied = TRAILING_FILLER.sub("", tidied)
    tidied = re.sub(r"\s{2,}", " ", tidied).strip(" ,")
    return tidied or text


def similar_word(spoken: str, known: str) -> bool:
    """One word speech to text may have misspelt: "Wisley" for Wesley (turn 741)."""
    if spoken == known:
        return True
    if min(len(spoken), len(known)) < 5 or abs(len(spoken) - len(known)) > 2 or spoken[0] != known[0]:
        return False
    return SequenceMatcher(None, spoken, known).ratio() >= 0.75


def words_cover(wanted: set[str], have: set[str]) -> bool:
    """Every wanted word is one of ``have``, or a close misspelling of one."""
    return all(any(similar_word(word, known) for known in have) for word in wanted)


COMMAND = re.compile(
    r"(?:(?:please|(?:can|could|would|will) you)[ ,]+)*"
    r"(?:(?:turn|switch|power) (?:(?P<head>on|off) (?P<head_target>.+?)"
    r"|(?P<tail_target>.+?) (?P<tail>on|off))"
    r"|(?P<verb>open|close|lock|unlock) (?P<target>.+?))(?:,? please)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Command:
    action: str
    target: str


@dataclass(frozen=True)
class Entity:
    id: str
    name: str
    state: str = ""
    members: tuple[str, ...] = ()


@dataclass(frozen=True)
class Unresolved:
    reason: str
    # The command was read from an earlier line ("turn it off", "yes please"), not the turn's
    # own words, so it alone is no reason to skip the room's gates.
    referred: bool = field(default=False, compare=False)


IN_ROOM = re.compile(r"(?:the )?(?P<thing>lights?|lamps?) in (?:the |my |our )?(?P<room>[\w' ]+)", re.IGNORECASE)


def spoken_target(target: str) -> str:
    """"The light in the kitchen" names the kitchen light, the way a lamp is called (turn 507)."""
    if match := IN_ROOM.fullmatch(target.strip()):
        return f"{match['room'].strip()} {match['thing']}"
    return target.strip()


def commands(message: str) -> list[Command]:
    result = []
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", message):
        command = strip_lead_in(GREETING.sub("", clause.strip().rstrip(".!?;"), count=1))
        if match := COMMAND.fullmatch(command):
            action = match["head"] or match["tail"] or match["verb"]
            target = match["head_target"] or match["tail_target"] or match["target"]
            result.append(Command(action.casefold(), spoken_target(target)))
    return result


def standalone_command(message: str) -> list[Command]:
    # A recognized clause in a larger request is not enough to dispatch a write.
    # Dots inside entity IDs are accepted.
    message = tidy(message)
    body = message.rstrip(".!?;")
    if re.search(r"(?<=[.!?])\s|[;\r\n]|\b(?:if|unless|until|when|or|and|except)\b", body, re.IGNORECASE):
        return []
    return commands(message)


# Accept a command followed by a clearly separate request for information.
# A conjunction in a device target, a condition, or a second write stays intact.
INFORMATION = re.compile(
    r"(?:(?:and|then)\s+)*(?:please\s+)?"
    r"(?:tell (?:me|us)\b|what(?:'s|\b)|how\b|will it\b|is it\b|look up\b|find out\b)",
    re.IGNORECASE,
)
CONDITION = re.compile(r"\b(?:if|unless|until|when|except|depending)\b", re.IGNORECASE)
SEPARATOR = re.compile(r"(?<=[.!?;])\s+|\s*,?\s+and\s+(?=(?:then\s+)?(?:please\s+)?(?:tell|what|how|will|is|look|find)\b)", re.IGNORECASE)


def mixed_request(message: str) -> tuple[list[Command], str] | None:
    for separator in SEPARATOR.finditer(message):
        remaining = message[separator.end():].strip()
        match = INFORMATION.match(remaining)
        if not match or CONDITION.search(remaining) or commands(remaining):
            continue
        if requested := standalone_command(message[:separator.start()].rstrip()):
            remaining = re.sub(r"^(?:(?:and|then)\s+)+", "", remaining, flags=re.IGNORECASE)
            return requested, remaining
    # "And also" explicitly introduces a separate request. Recognize one standalone
    # device action there, with an information request before and optionally after it.
    if not CONDITION.search(message):
        parts = re.split(r"\s*,?\s+and also\s+", message, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) == 2 and INFORMATION.match(parts[0]):
            first, rest = parts
            command, *question = re.split(
                r"\s*,?\s+and\s+(?=(?:please\s+)?(?:give me|tell me|find out|look up)\b)",
                rest, maxsplit=1, flags=re.IGNORECASE,
            )
            if not commands(first) and not any(commands(part) for part in question):
                requested = standalone_command(command)
                if requested:
                    return requested, ". ".join([first.rstrip("?.!;, "), *question])
    return None


def client_for(settings: HomeAssistantSettings, *, transport: httpx.AsyncBaseTransport | None = None):
    return httpx.AsyncClient(
        base_url=settings.url, headers={"Authorization": f"Bearer {settings.token.get_secret_value()}"},
        verify=settings.verify_tls, trust_env=False, timeout=httpx.Timeout(5, connect=3), transport=transport,
    )


async def entities(client: httpx.AsyncClient) -> list[Entity]:
    reply = await client.get("/api/states")
    reply.raise_for_status()
    rows = reply.json()
    if not isinstance(rows, list):
        raise ValueError("Invalid Home Assistant entity list")
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entity_id = row.get("entity_id")
        if not isinstance(entity_id, str) or not ENTITY_ID.fullmatch(entity_id):
            continue
        attributes = row.get("attributes")
        friendly_name = attributes.get("friendly_name") if isinstance(attributes, dict) else None
        name = friendly_name.strip() if isinstance(friendly_name, str) else ""
        members = attributes.get("entity_id") if isinstance(attributes, dict) else None
        state = row.get("state")
        result.append(Entity(
            entity_id, name or entity_id, state if isinstance(state, str) else "",
            tuple(member for member in members if isinstance(member, str)) if isinstance(members, list) else (),
        ))
    return sorted(result, key=lambda entity: (entity.name.casefold(), entity.id))


def spoken_name(name: str) -> str:
    """Compare names as speech-to-text writes them: "the kids' room light" matches "Kids room light"."""
    name = re.sub(r"['\u2019`]", "", name.casefold())
    return " ".join(re.sub(r"[^\w\s]", " ", name).split())


def joined_name(name: str) -> str:
    """A name with its words run together: "kids nightlight" is "Kids night light" (turn 2941)."""
    return spoken_name(name).replace(" ", "")


def roomless(name: str) -> str:
    """A room light's name without the word room: "the kids light" is "Kids room light" (turn 2944)."""
    return re.sub(r"\broom (?=(?:lights?|lamps?)$)", "", spoken_name(name))


def light_named(said: str, names: dict[str, set[str]]) -> set[str]:
    """The lights ``said`` names: exactly, then with words run together, then without "room"."""
    for heard in (spoken_name, joined_name, roomless):
        if found := {entity for entity, known in names.items() if heard(said) in {heard(name) for name in known}}:
            return found
    return set()


DEAD = {"unavailable", "unknown"}


# Automations, scripts and scenes are often named after the device they drive: "Kitchen light"
# is both light.kitchen and automation.kitchen_light (turn 610). In a name tie a spoken command
# means the device, not what drives it.
NOT_DEVICES = ("automation.", "script.", "scene.")
# Helpers hold the house's own state and switch nothing: "Turn on the TV" flipped
# input_boolean.tv, named "TV", read it back as on and said so while the projector stayed dark
# (turns 1413 and 1913). A spoken name never reaches one; its entity ID still does.
HELPERS = ("input_boolean.", "input_select.", "input_number.", "input_text.", "input_button.", "counter.",
           "timer.")


def settle(matches: list[Entity]) -> list[Entity]:
    """Break a name tie: prefer a device over what drives it, skip devices Home Assistant cannot
    reach, then prefer a group of the rest."""
    matches = [entity for entity in matches if not entity.id.startswith(HELPERS)]
    matches = [entity for entity in matches if not entity.id.startswith(NOT_DEVICES)] or matches
    alive = [entity for entity in matches if entity.state not in DEAD] or matches
    ids = {entity.id for entity in alive}
    groups = [entity for entity in alive if entity.members and ids - {entity.id} <= set(entity.members)]
    return groups if len(groups) == 1 else alive


def find_entity(target: str, candidates: list[Entity]) -> tuple[Entity | None, str | None]:
    proposed = target.casefold()
    ids = {entity.id: entity for entity in candidates}
    if proposed in ids:
        return ids[proposed], None
    candidates = [entity for entity in candidates if not entity.id.startswith(HELPERS)]
    for name in dict.fromkeys((proposed, proposed.removeprefix("the "))):
        matches = [entity for entity in candidates if entity.name.casefold() == name]
        if not matches:
            matches = [entity for entity in candidates if spoken_name(entity.name) == spoken_name(name)]
        if len(matches) > 1:
            matches = settle(matches)
        if len(matches) > 1:
            return None, "More than one entity has that name. Please use its Home Assistant entity ID."
        if matches:
            return matches[0], None
    lamps = [entity for entity in candidates if entity.id.startswith("light.")]
    if found := light_named(proposed.removeprefix("the "), {entity.id: {entity.name} for entity in lamps}):
        matches = settle([entity for entity in lamps if entity.id in found])
        if len(matches) == 1:
            return matches[0], None
    return None, "I couldn't find that entity in Home Assistant."


def behind(entity: Entity, known: list[Entity]) -> set[str]:
    """Every entity a command to this one reaches: itself, its members and theirs."""
    members = {item.id: item.members for item in known} | {entity.id: entity.members}
    found: set[str] = set()
    waiting = [entity.id]
    while waiting:
        if (item := waiting.pop()) not in found:
            found.add(item)
            waiting.extend(members.get(item, ()))
    return found


def service_for(command: Command, entity: Entity) -> tuple[str, str, str] | None:
    action = command.action
    if action in ("on", "off"):
        return "homeassistant", f"turn_{action}", action
    domain = entity.id.split(".", 1)[0]
    if action in ("open", "close") and domain == "cover":
        return domain, f"{action}_cover", "open" if action == "open" else "closed"
    if action in ("lock", "unlock") and domain == "lock":
        return domain, action, "locked" if action == "lock" else "unlocked"
    return None


# A service call can block in Home Assistant until the device answers (its REST API waits
# up to ten seconds). Past WRITE_TIMEOUT the request has been delivered, so the state is
# polled instead of giving up: turn 567 said "couldn't confirm" after a five second stall
# with nothing in the trace to say which call had stalled.
WRITE_TIMEOUT = httpx.Timeout(4, connect=3)
READ_TIMEOUT = httpx.Timeout(2, connect=2)
CONFIRM_SECONDS = 3.0
POLL_SECONDS = .35
# Span outcomes that mean a command may not have done what the reply needed it to.
FAILED_OUTCOMES = ("unconfirmed", "timeout", "unreachable", "ha_error")


def failure(error: Exception) -> str:
    """How a Home Assistant call failed, in the words the trace uses."""
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return "unreachable"
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    return "ha_error"


def describe(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return type(error).__name__


@dataclass
class Write:
    """What one service call and the reads after it showed."""
    status: str  # confirmed | unconfirmed | timeout | unreachable | refused | ha_error
    sent: bool | None  # None: the request left, but Home Assistant never said it took it
    observed: str | None = None
    http_status: int | None = None
    error: str | None = None
    polls: int = 0
    service_ms: float = 0
    confirm_ms: float = 0
    group: bool = False

    def detail(self) -> dict:
        return {key: value for key, value in {
            "write": self.status, "sent": self.sent, "observed": self.observed, "http_status": self.http_status,
            "error": self.error, "polls": self.polls, "service_ms": round(self.service_ms),
            "confirm_ms": round(self.confirm_ms),
        }.items() if value is not None or key == "sent"}


async def write_and_confirm(client: httpx.AsyncClient, domain: str, service: str, entity_id: str,
                            expected: str) -> Write:
    """Call a service once, then read the entity until it shows ``expected`` or time runs out.

    The call is never repeated: a request that timed out may still be running in Home
    Assistant, and only a read can say whether it landed.
    """
    started = monotonic()
    sent: bool | None
    http_status = error = None
    trouble = None
    try:
        reply = await client.post(f"/api/services/{domain}/{service}", json={"entity_id": entity_id},
                                  timeout=WRITE_TIMEOUT)
    except httpx.HTTPError as caught:
        trouble, error = failure(caught), describe(caught)
        if trouble == "unreachable":
            return Write("unreachable", False, error=error, service_ms=(monotonic() - started) * 1000)
        sent = None
    else:
        http_status = reply.status_code
        if reply.is_client_error:
            return Write("refused", False, http_status=http_status, service_ms=(monotonic() - started) * 1000)
        sent = True if reply.is_success else None
        if not reply.is_success:
            trouble, error = "ha_error", f"HTTP {http_status}"
    service_ms = (monotonic() - started) * 1000
    confirming = monotonic()
    deadline = confirming + CONFIRM_SECONDS
    observed, polls = None, 0
    group = False
    while True:
        polls += 1
        try:
            row = await client.get(f"/api/states/{entity_id}", timeout=READ_TIMEOUT)
            row.raise_for_status()
            current = row.json()
            observed = current.get("state") if isinstance(current, dict) else None
            if isinstance(current, dict) and ROOM_MEMBERS in (current.get("attributes") or {}):
                group = True
        except (httpx.HTTPError, ValueError) as caught:
            error = error or f"read: {describe(caught)}"
        if observed == expected:
            return Write("confirmed", sent, observed, http_status, error, polls, service_ms,
                         (monotonic() - confirming) * 1000, group=group)
        if monotonic() + POLL_SECONDS >= deadline:
            break
        await asyncio.sleep(POLL_SECONDS)
    return Write(trouble or "unconfirmed", sent, observed, http_status, error, polls, service_ms,
                 (monotonic() - confirming) * 1000, group=group)


def write_reply(write: Write, name: str, action: str, expected: str) -> str:
    if write.status == "confirmed":
        return f"{name} is {expected}."
    if write.status == "refused":
        return f"Home Assistant refused the command for {name}."
    if write.status == "unreachable":
        return f"I couldn't reach Home Assistant, so nothing was sent to {name}."
    if write.status == "timeout":
        asked = f"turn {action}" if action in ("on", "off") else action
        return f"I asked Home Assistant to {asked} {name}, but it didn't answer in time, so I can't confirm it."
    if write.status == "ha_error":
        return f"Home Assistant reported an error for {name}, and I can't confirm the change."
    if write.observed in DEAD:
        return f"Home Assistant took the command, but {name} is {write.observed}."
    if write.observed:
        return f"Home Assistant took the command, but {name} still reads {write.observed}."
    return f"I couldn't confirm the change for {name}."


async def apply_control(
    client: httpx.AsyncClient, command: Command, policy: HomeControlSettings, *, defer: bool = False,
    satellite: SatelliteLightPilot | None = None, report: dict | None = None,
) -> str | Unresolved:
    """Carry out one command. ``report``, when given, is filled with what happened, for the trace:
    the status, the entity, the step that failed and how long each call took."""
    if report is None:
        report = {}
    report.update(status="answered", step="resolve", action=command.action)
    target = command.target.casefold().removeprefix("the ")
    candidates: list[Entity] = []
    if satellite and target in pilot_names(satellite.policy_alias):
        if policy.mode == "blocklist" and satellite.policy_alias in policy.blocklist:
            return "Biflok's Home Assistant settings block control of that light."
        target = satellite.target

    def unplaced(problem: str) -> str | Unresolved:
        return Unresolved(problem) if defer else problem

    try:
        if satellite and ENTITY_ID.fullmatch(target):
            candidate, problem = Entity(target, target), None
        else:
            report["step"] = "entities"
            started = monotonic()
            candidates = await entities(client)
            report["entities_ms"] = round((monotonic() - started) * 1000)
            candidate, problem = find_entity(command.target, candidates)
            if satellite and problem == "I couldn't find that entity in Home Assistant." and target.endswith(" light"):
                candidate, problem = find_entity(target.removesuffix(" light"), [
                    entity for entity in candidates if entity.id.startswith("light.")
                ])
    except (httpx.HTTPError, ValueError) as error:
        report.update(status=failure(error) if isinstance(error, httpx.HTTPError) else "ha_error",
                      error=describe(error), sent=False)
        return "I couldn't read the Home Assistant entity list. No command was sent."
    if candidate is None:
        if defer and problem:
            return Unresolved(problem)
        return problem or UNAVAILABLE
    report["entity"] = candidate.id
    report["group"] = bool(candidate.members)
    # A group moves its members, so one blocked member blocks the group ("lock.front_door" is the lock).
    if not policy.allows(candidate.id) or (
            policy.mode == "blocklist" and policy.blocklist & behind(candidate, candidates)):
        return f"Biflok's Home Assistant settings don't allow control of {candidate.name}."
    service = service_for(command, candidate)
    if service is None:
        return unplaced(f"That command isn't supported for {candidate.name}.")
    domain, operation, expected = service
    name = candidate.name
    if satellite:
        if candidate.id.split(".", 1)[0] not in {"light", "switch", "fan", "input_boolean", "cover", "lock"}:
            return unplaced(f"That command isn't supported for {name}.")
        report["step"] = "before"
        started = monotonic()
        try:
            before = await client.get(f"/api/states/{candidate.id}")
            before.raise_for_status()
            current = before.json()
        except (httpx.HTTPError, ValueError) as error:
            report.update(status=failure(error) if isinstance(error, httpx.HTTPError) else "ha_error",
                          error=describe(error), sent=False,
                          before_ms=round((monotonic() - started) * 1000))
            return f"Home Assistant didn't answer, so I didn't send the command for {name}."
        report["before_ms"] = round((monotonic() - started) * 1000)
        friendly = (current.get("attributes") or {}).get("friendly_name")
        if candidate.name == candidate.id and isinstance(friendly, str) and friendly.strip():
            name = friendly.strip()
        if "entity_id" in current.get("attributes", {}):
            return unplaced("That is a group of devices; switch its members one by one.")
        if current.get("state") == expected:
            report.update(status="already", sent=False, observed=expected)
            return f"{name} is {expected}."
    report["step"] = "service"
    write = await write_and_confirm(client, domain, operation, candidate.id, expected)
    report["group"] = bool(report.get("group")) or write.group
    report.update(status=write.status, **write.detail())
    if write.status != "confirmed" and write.sent is not False:
        report["step"] = "confirm"
    return write_reply(write, name, command.action, expected)


LIGHT_LIST_SECONDS = 60.0


async def light_entities(state) -> tuple[str, ...]:
    """The lights Home Assistant reports and the saved policy lets Biflok write.

    The state bridge is optional: without one, the light tool still needs to know which
    lamps exist. The list is read from Home Assistant at most once a minute and kept on
    the app; a failed read keeps the last good list rather than offering nothing.
    """
    cached = getattr(state, "home_lights", None)
    if cached is not None and cached[0] > monotonic():
        return cached[1]
    previous = cached[1] if cached is not None else ()
    if getattr(state, "db", None) is None:
        return previous
    try:
        async with state.db.connect() as connection:
            value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY}) or {}
        policy = HomeControlSettings.model_validate(value.get("control", {}))
        settings = home_assistant_from_value(value, state.secret_box)
        if not policy.enabled or not settings.url or not settings.token:
            found: tuple[str, ...] = ()
        else:
            async with client_for(settings) as client:
                async with asyncio.timeout(4):
                    rows = await entities(client)
                usable = [entity for entity in rows if entity.id.startswith("light.")
                          and entity.state not in {"unavailable", ""} and policy.allows(entity.id)]
                found = tuple(sorted(entity.id for entity in usable))
                state.home_light_areas = await light_areas(client, found)
            state.home_light_aliases = light_aliases(usable)
            state.home_light_groups = {entity.id: entity.members for entity in usable if entity.members}
    except (httpx.HTTPError, ValueError, TimeoutError, SecretStorageUnavailable, ValidationError,
            SQLAlchemyError):
        found = previous
    state.home_lights = (monotonic() + LIGHT_LIST_SECONDS, found)
    return found


LIGHT_AREAS = (
    "{% set ns = namespace(out={}) %}{% for s in states.light %}{% set area = area_name(s.entity_id) %}"
    "{% if area %}{% set ns.out = dict(ns.out, **{s.entity_id: area}) %}{% endif %}{% endfor %}"
    "{{ ns.out | tojson }}"
)


async def light_areas(client: httpx.AsyncClient, found: tuple[str, ...]) -> dict[str, str]:
    """Each lamp's Home Assistant area, so "the living room lights" reaches a plug named Mood light.

    A turn with no bridge has no area of its own to read; a failed render leaves the map empty.
    """
    try:
        async with asyncio.timeout(3):
            response = await client.post("/api/template", json={"template": LIGHT_AREAS})
        response.raise_for_status()
        value = json.loads(response.text)
    except (httpx.HTTPError, ValueError, TimeoutError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {entity: area for entity, area in value.items() if entity in found and isinstance(area, str)}


def light_aliases(rows: list[Entity]) -> dict[str, str]:
    """Spoken names for each lamp: its own name first, then its entity ID read aloud.

    A name two lamps share names neither, so the fast path never guesses between them.
    """
    aliases: dict[str, str] = {}
    shared: set[str] = set()
    for pass_names in (True, False):
        claimed: dict[str, str] = {}
        for entity in rows:
            slug = entity.id.removeprefix("light.").replace("_", " ")
            names = {entity.name.casefold()} if pass_names else {slug, slug + " light"}
            for name in names:
                if name in aliases:
                    continue
                if name in claimed and claimed[name] != entity.id:
                    shared.add(name)
                claimed.setdefault(name, entity.id)
        aliases.update({name: entity_id for name, entity_id in claimed.items() if name not in shared})
    return aliases


async def reply(state, requested: list[Command] | tuple[Command, ...], *, satellite: SatelliteLightPilot | None = None,
                report: dict | None = None) -> str | Unresolved | None:
    if state.db is None:
        return None
    # Serialize dispatch and edits of the saved policy/credentials. A disable saves
    # after any in-flight call finishes, and the next command sees the new setting.
    async with state.db.begin() as connection:
        row = await connection.scalar(text("SELECT value FROM settings WHERE key = :key FOR UPDATE"),
                                      {"key": KEY})
        value = row or {}
        try:
            policy = HomeControlSettings.model_validate(value.get("control", {}))
            if not policy.enabled:
                return None
            settings = home_assistant_from_value(value, state.secret_box)
        except (SecretStorageUnavailable, ValidationError):
            return UNAVAILABLE
        if not settings.url or not settings.token:
            return UNAVAILABLE
        if len(requested) != 1:
            return "Please give me one Home Assistant command at a time."
        async with client_for(settings) as client:
            try:
                async with asyncio.timeout(12):
                    return await apply_control(client, requested[0], policy, defer=state.settings.conversation_routing,
                                               satellite=satellite, report=report)
            except TimeoutError:
                if report is not None:
                    report.update(status="timeout", error="deadline")
                return "I couldn't confirm the Home Assistant command."


# "Do it again", "same again please": the words name no light, the request before them does.
REPEAT = re.compile(
    r"(?:.{0,40}?[,.!]\s*)?(?:(?:ok(?:ay)?|yes|great|perfect|please)[ ,]+)*"
    r"(?:(?:please|can you|could you)[ ,]+)?"
    r"(?:do (?:it|that|the same) (?:again|once more)|(?:the )?same again|again|one more time|repeat that)"
    r"(?:,? please)?",
    re.IGNORECASE,
)


# "You forgot the cozy light", "and the hallway too": one more lamp for the request before.
# "You forgot <anything>" names a lamp; "and the hallway lamp too" must say it is a light.
FORGOT = re.compile(
    r"(?:(?:oh|hey|but|and|ok(?:ay)?)[, ]+)*"
    r"(?:you (?P<forgot>forgot|missed|left out|skipped) (?!to\b|about\b)"
    r"|(?:and |also |what about |plus )(?=(?:the |my |our )?[\w' ]*\b(?:lights?|lamps?)\b))"
    r"\s*(?P<target>(?:the |my |our )?[\w' ]+?)(?:,? (?:too|as well|also))?(?:,? please)?",
    re.IGNORECASE,
)


def previous_action(history) -> str | None:
    """The on or off the last light request asked for, from the person's own words."""
    for message in reversed(history or []):
        if getattr(message, "role", None) != "user":
            continue
        content = message.content
        if found := light_commands(content) or light_sequence(content):
            return found[0].action
        if sweep := room_sweep(content) or None:
            return sweep.action
        if whole := sweep_request(content):
            return whole[0]
    return None


# A speaker taking back what they just said: "Turn on the Wisley... no, turn off the Wisley
# lamp" (turn 1187). Only what follows the last one is the request.
SELF_CORRECTION = re.compile(
    # Held to a pause on one side, so "turn off the TV no matter what" is no correction.
    r"(?:(?:^|\.{2,}|…|[,;—–-])\s*(?:no+|nope|sorry|wait|actually|i mean|scratch that|rather)\b[,.!…]*"
    r"|\b(?:no+|nope|sorry|wait|actually|i mean|scratch that)[,.!…]+)\s+",
    re.IGNORECASE,
)


def corrected(text: str) -> str:
    """The request after the speaker's last self-correction, when that part is a command on its own."""
    for match in reversed(list(SELF_CORRECTION.finditer(text))):
        rest = text[match.end():].strip()
        if not rest:
            continue
        if light_commands(rest):
            return rest
        # "Turn on the kitchen light, sorry, the hallway light": the same verb, another lamp.
        head = light_commands(text[:match.start()])
        if len(head) == 1 and head[0].action in {"on", "off"} and (
                swapped := light_commands(f"Turn {head[0].action} {rest}")):
            return f"Turn {swapped[0].action} {rest}"
    return text


def light_request(text: str, history) -> str:
    """The words a light change is judged by.

    A bare "do it again" stands for the request before it, and "you forgot the cozy light"
    for the same change to that lamp (turn 528). A self-correction keeps only what was meant.
    """
    text = corrected(text)
    body = text.strip().rstrip(".!?")
    if (match := FORGOT.fullmatch(body)) and not commands(body):
        if (action := previous_action(history)) is not None:
            return f"Turn {action} {match['target'].strip()}"
    if not REPEAT.fullmatch(body):
        return text
    for message in reversed(history or []):
        if getattr(message, "role", None) == "user" and not REPEAT.fullmatch(message.content.strip().rstrip(".!?")):
            return message.content
    return text


# "Turn it off", "shut them down", "please turn it off then": a command whose target is
# whatever the conversation was just about (turns 1412 and 2170).
PRONOUN = r"(?:it|that|this|them|those)"
PRONOUN_COMMAND = re.compile(
    r"(?:(?:ok(?:ay)?|yes|yeah|so|and|now|please|(?:can|could|would|will) you)[ ,]+)*"
    rf"(?P<verb>turn|switch|shut|power)\s+(?:{PRONOUN}\s+(?:back\s+)?(?P<a>on|off|down)"
    rf"|(?P<b>on|off|down)\s+{PRONOUN})"
    r"(?:[ ,]+(?:then|now|please|back|again))*",
    re.IGNORECASE,
)
# How long a reference reaches back, when the caller sends the time each message was said. A
# caller that sends no clock sends the conversation it has open, which is this one.
REFERENCE_SECONDS = 120
OFFER_SECONDS = 60
# "...Want me to shut them down?" (turn 1550): an offer of one device change, closing the reply.
OFFER = re.compile(
    r"(?:(?:want|would you like)(?: me)? to|(?:shall|should|can|may) i) "
    r"(?P<clause>(?:turn|switch|shut|power) [^.!?]+?)\?\s*$",
    re.IGNORECASE,
)
ACCEPT = re.compile(
    r"(?:(?:yes|yeah|yep|sure|ok(?:ay)?)[ ,]+)?(?:sure|sure thing|go ahead|please do|do it|please|yes please)"
    r"(?:[ ,]+please)?",
    re.IGNORECASE,
)
WHOLE_HOUSE = re.compile(r"\b(?:every|each) (?:light|lamp)\b|\ball(?: of)? the (?:lights|lamps)\b"
                         r"|\bthe lights everywhere\b", re.IGNORECASE)
NAMED_LAMP = re.compile(r"\bthe ((?:[\w'-]+ ){0,3}?(?:light|lamp)s?)\b", re.IGNORECASE)
NAMED_SET = re.compile(r"\bthe (tv|telly|television|projector|cinema)\b", re.IGNORECASE)
# Words a question or a command wraps around what it is about: "is the TV on?" is about the TV.
NOT_TARGET = frozenset({
    "on", "off", "turn", "switch", "power", "shut", "please", "is", "are", "was", "were", "what", "whats",
    "which", "does", "do", "did", "can", "could", "would", "will", "you", "still", "it", "that", "this", "them",
    "those", "maybe", "hey", "ok", "okay", "so",
})


def pronoun_action(text: str) -> str | None:
    """"on" or "off" for "turn it off" and its kin, else None. "Turn it down" is a level, not off."""
    body = GREETING.sub("", tidy(text).strip().rstrip(".!?"), count=1)
    match = PRONOUN_COMMAND.fullmatch(body)
    if match is None:
        return None
    action = (match["a"] or match["b"]).casefold()
    if action == "down":
        return "off" if match["verb"].casefold() in {"shut", "power"} else None
    return action


def accepted(text: str) -> bool:
    """A plain yes to what was just offered: "yes please", "sure", "go ahead". Not "yeah thanks"."""
    from .tool_confirmation import intent  # the confirmations module reads the tool layer

    body = " ".join(text.casefold().replace(",", " ").split()).rstrip(".!?")
    return intent(body) == "yes" or bool(ACCEPT.fullmatch(body))


def _fresh(message, now: datetime, seconds: float) -> bool:
    sent = getattr(message, "sent_at", None)
    return sent is None or (now - sent).total_seconds() <= seconds


def _named(target: str) -> bool:
    return bool(target_words(target) - NOT_TARGET)


def previous_target(content: str) -> str | None:
    """What one earlier request switched or set, as words a command can name again."""
    said = tidy(corrected(content))
    if pronoun_action(said) is not None:
        return None
    if (whole := sweep_request(said)) is not None:
        return "all the lights" if whole[1] is None else None
    if (sweep := room_sweep(said)) is not None:
        return None if sweep.kept else f"all the {sweep.room} lights"
    found = light_commands(said)
    if len(found) == 1 and found[0].action in {"on", "off"} and _named(found[0].target):
        return found[0].target
    found = light_sequence(said)
    if found and all(_named(command.target) for command in found):
        return " and ".join(dict.fromkeys(command.target for command in found))
    if (level := level_target(said)) and _named(level):
        return level
    return None


def spoken_about(content: str) -> str:
    """The words of an earlier message that are not on, off or a question's frame."""
    return " ".join(word for word in re.findall(r"\w+", re.sub(r"['\u2019`]", "", content))
                    if word.casefold() not in NOT_TARGET)


# "Is the TV on?", "are the kitchen lights still off": a question about one device's state.
DEVICE_QUESTION = re.compile(
    r"^\W*(?:(?:hey|hi|ok(?:ay)?|so|and)[, ]+)*(?:is|are|was|were)\s+\S.*?\s+(?:still\s+)?(?:on|off)\W*$",
    re.IGNORECASE)
# What a speaker says while settling on a device: "No, wait. Never mind. TV? Maybe TV?" (turn 1412).
HESITATION = frozenset({"the", "a", "an", "no", "wait", "never", "mind", "maybe", "um", "uh", "er", "erm", "hmm",
                        "actually", "sorry", "i", "mean", "oh", "well", "just"})
DEVICE_WORDS = frozenset({"tv", "telly", "television", "projector", "cinema", "light", "lights", "lamp", "lamps"})


def spoken_device(content: str) -> str | None:
    """The device an earlier line asked about or settled on, when no command could be read from it.

    "Is the TV on?" is about the TV, and "Turn off the. No, wait. Never mind. TV? Maybe TV?" settles
    on it. Any other line ("play some jazz in the kitchen", "set a timer for 10 minutes", "open the
    garage door") names no device "turn it off" could mean, so nothing is resolved from it.
    """
    said = tidy(content).strip()
    if DEVICE_QUESTION.match(said):
        return spoken_about(said) or None
    kept = [word for word in spoken_about(said).split() if word.casefold() not in HESITATION]
    if kept and all(word.casefold() in DEVICE_WORDS for word in kept):
        # "TV? Maybe TV?" names the TV once.
        return " ".join({word.casefold(): word for word in kept}.values())
    return None


def offered_command(reply: str) -> str | None:
    """The one command a reply offered at its end, with the target its earlier sentences named."""
    match = OFFER.search(reply.strip())
    if match is None:
        return None
    clause = " ".join(match["clause"].split())
    clause = re.sub(r"^(?:shut|power) (?:down|off) (.+)$", r"turn off \1", clause, flags=re.IGNORECASE)
    clause = re.sub(r"^(?:shut|power) (.+?) (?:down|off)$", r"turn \1 off", clause, flags=re.IGNORECASE)
    found = commands(clause)
    if len(found) != 1 or found[0].action not in {"on", "off"}:
        return None
    action, target = found[0].action, found[0].target
    if _named(target) and target.casefold().removeprefix("the ") not in {"everything", "all of them"}:
        return f"Turn {action} {target}"
    earlier = reply.strip()[:match.start()]
    if WHOLE_HOUSE.search(earlier):
        return f"Turn {action} every light"
    named = {spoken_name(phrase): phrase for phrase in NAMED_LAMP.findall(earlier)}
    named |= {spoken_name(phrase): phrase for phrase in NAMED_SET.findall(earlier)}
    if len(named) == 1:
        return f"Turn {action} the {next(iter(named.values()))}"
    return None


def house_reference(text: str, history, *, previous_reply: str | None = None,
                    previous_reply_at: datetime | None = None, now: datetime | None = None) -> str | None:
    """The command a reply-shaped turn stands for, or None.

    "Turn it off" names what the last request or two of this conversation named, and a bare
    yes accepts the device change the assistant just offered (turn 1551). Only the caller's
    own history is read, which is the conversation this turn belongs to; when it carries
    times, a reference reaches back two minutes and an offer one. A ``previous_reply`` sent
    beside an empty history is an offer only with the time it was said (``previous_reply_at``),
    within the same minute: a caller's bare copy of a reply could be any age.
    """
    history = list(history or ())
    now = now or datetime.now(UTC)
    if (action := pronoun_action(text)) is not None:
        users = [message for message in reversed(history[-4:]) if getattr(message, "role", None) == "user"
                 and _fresh(message, now, REFERENCE_SECONDS)][:2]
        for message in users:
            if (target := previous_target(message.content)) is not None:
                return f"Turn {action} {target}"
        if users and (about := spoken_device(users[0].content)):
            # "Is the TV on?" then "turn it off": the words left name the TV, and only an off.
            return f"Turn {action} {about}"
        return None
    if accepted(text):
        if history:
            last = history[-1]
            if getattr(last, "role", None) != "assistant" or not _fresh(last, now, OFFER_SECONDS):
                return None
            return offered_command(last.content)
        if previous_reply and previous_reply_at is not None \
                and (now - previous_reply_at).total_seconds() <= OFFER_SECONDS:
            return offered_command(previous_reply)
    return None


def house_request(text: str, history, *, previous_reply: str | None = None, recall=None,
                  previous_reply_at: datetime | None = None, now: datetime | None = None) -> str:
    """The words every house gate (lights, scripts, the vacuum and the fast path) judges a turn by.

    A reference to the conversation is resolved first, then the light follow-ups of
    light_request, which read ``recall`` when it is given instead of ``history``.
    """
    referred = house_reference(text, history, previous_reply=previous_reply, previous_reply_at=previous_reply_at,
                               now=now)
    if referred is not None:
        return referred
    return light_request(text, history if recall is None else recall)


FOLLOWUP_LEAD = re.compile(r"^(?:ok|okay)(?:\s+|,\s*)", re.IGNORECASE)
REFERENCE_TARGET = re.compile(r"^(?:it|that|this)(?:\s+back)?$", re.IGNORECASE)
REVERSE_REQUEST = re.compile(
    r"^(?:(?:ok|okay|please)[ ,]+)*(?:(?:reverse|undo)(?:\s+(?:that|this|it))?|do\s+the\s+opposite)"
    r"(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)


def light_followup_command(text: str) -> tuple[str, bool] | None:
    """One narrow follow-up as (action, back), or "reverse" with no action of its own."""
    body = FOLLOWUP_LEAD.sub("", text.strip(), count=1)
    if REVERSE_REQUEST.fullmatch(body):
        return "reverse", False
    found = light_commands(body)
    if len(found) != 1 or found[0].action not in {"on", "off"}:
        return None
    target = found[0].target.strip().rstrip(".!?").casefold()
    if not REFERENCE_TARGET.fullmatch(target):
        return None
    return found[0].action, " back" in target


def light_commands(message: str) -> list[Command]:
    if sweep_request(message) is not None:
        # "Turn off everything but the office" is many lamps, never one named "everything but…".
        return []
    return standalone_command(re.sub(r"\s+for me(?=[.!?]*$)", "", message, flags=re.IGNORECASE))


# "Turn off the TV and also set the kids' nightlight to 20%" (turn 1895): a clause starts at a
# verb of its own, so a level after an on or off is a second clause, never a second target.
CLAUSE_VERB = r"(?:turn|switch|power|shut|set|dim|brighten|make|put)\b"
SEQUENCE_SPLIT = re.compile(
    r"\s*(?:,|;|\band\b|,\s*and\b)\s*(?:(?:also|then)\s+)?(?=(?:please\s+)?" + CLAUSE_VERB + ")"
    r"|\s*,?\s+(?:also|then)\s+(?=(?:please\s+)?" + CLAUSE_VERB + ")",
    re.IGNORECASE,
)
# A target that starts like a clause of its own: "the TV and also set the night light" is two
# requests, not one switch for two lamps.
CLAUSE_START = re.compile(r"^\s*(?:(?:and|also|then|please)\s+)*" + CLAUSE_VERB + r"|^\s*(?:also|then)\b",
                          re.IGNORECASE)
TARGET_FILLER = {"the", "all", "of", "my", "our", "light", "lights", "lamp", "lamps"}


def light_sequence(message: str) -> list[Command]:
    """Plain light commands in a row: "turn on the living room lights and then turn off the ceiling light".

    Every clause must be one standalone on or off on its own; a condition anywhere drops the lot.
    """
    message = tidy(message)
    if CONDITION.search(message) or re.search(r"\b(?:or|but)\b", message, re.IGNORECASE):
        return []
    body = re.sub(r"^\s*let'?s\s+", "", message.strip(), flags=re.IGNORECASE)
    parts = SEQUENCE_SPLIT.split(body)
    if len(parts) < 2:
        return shared_action(body)
    result = []
    for part in parts:
        found = light_commands(re.sub(r"^\s*let'?s\s+", "", part, flags=re.IGNORECASE))
        if len(found) != 1 or found[0].action not in {"on", "off"}:
            return []
        result.extend(found)
    return result


TARGET_SPLIT = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+(?:also\s+)?", re.IGNORECASE)


def shared_action(body: str) -> list[Command]:
    """One verb for several lamps: "turn on the floor lamp and Lord Hugo" (turn 596)."""
    if sweep_request(body) is not None:
        return []
    found = commands(body)
    if len(found) != 1 or found[0].action not in {"on", "off"}:
        return []
    targets = [target for target in TARGET_SPLIT.split(found[0].target) if target.strip()]
    # "Turn on the hall light and tell me the weather" is a command and a question.
    if len(targets) < 2 or any(INFORMATION.match(target) or CLAUSE_START.match(target) for target in targets):
        return []
    return [Command(found[0].action, spoken_target(target)) for target in targets]


def compound_parts(message: str) -> list[str] | None:
    """The clauses of "turn off the TV and also set the night light to 20%", or None for one clause.

    A condition or an alternative anywhere keeps the whole request for the model.
    """
    message = tidy(message)
    if CONDITION.search(message) or re.search(r"\b(?:or|but)\b", message, re.IGNORECASE):
        return None
    body = strip_lead_in(GREETING.sub("", message.strip(), count=1))
    body = re.sub(r"^\s*let'?s\s+", "", body, flags=re.IGNORECASE)
    parts = [part.strip(" ,.!") for part in SEQUENCE_SPLIT.split(body) if part.strip(" ,.!")]
    return parts if len(parts) >= 2 else None


@dataclass(frozen=True)
class LightClause:
    """One clause of a compound request that a single lamp answers: an on or off, or a level."""
    text: str
    target: str
    action: str = "on"
    percent: float | None = None


PERCENT = re.compile(r"\b([0-9]{1,3})\s*(?:%|percent)", re.IGNORECASE)


def light_clause(part: str) -> LightClause | None:
    found = light_commands(part)
    if len(found) == 1 and found[0].action in {"on", "off"} and found[0].target.strip():
        return LightClause(part, found[0].target, found[0].action)
    if (amount := PERCENT.search(part)) and (target := level_target(part)) and 1 <= int(amount[1]) <= 100:
        return LightClause(part, target, "on", float(amount[1]))
    return None


def lamp_vocabulary(state, entity: str, areas: dict[str, str]) -> set[str]:
    """Every word that names a lamp, and each two of them run together ("night light" is "nightlight")."""
    names = [entity.removeprefix("light.").replace("_", " "), areas.get(entity, "")]
    names += [name for name, lamp in (getattr(state, "home_light_aliases", None) or {}).items() if lamp == entity]
    found: set[str] = set()
    for name in names:
        said = spoken_name(name).split()
        found |= set(said) | {first + second for first, second in zip(said, said[1:])}
    return found - TARGET_FILLER


def clause_lamps(state, clauses: list[LightClause], targets, snapshot: dict | None = None) -> list[str] | None:
    """The one lamp each clause names, in order, or None when any clause names none or several.

    "Turn off the light in the kids room and then set the night light in the kids room to 20%"
    (turn 2168): the first clause holds two lamps until the second claims the night light.
    """
    groups = getattr(state, "home_light_groups", None) or {}
    areas = dict(getattr(state, "home_light_areas", None) or {})
    for entity, observed in (snapshot or {}).items():
        if area_id := getattr(observed, "area_id", None):
            areas.setdefault(entity, area_id.replace("_", " "))
    aliases = getattr(state, "home_light_aliases", None) or {}
    lamps = [entity for entity in targets if entity not in groups and not NOT_A_LAMP.search(entity)]
    vocabulary = {entity: lamp_vocabulary(state, entity, areas) for entity in lamps}
    options = []
    for clause in clauses:
        said = spoken_name(spoken_target(clause.target)).removeprefix("the ")
        exact = {aliases.get(said), *(entity for entity in lamps if said in {
            entity, entity.removeprefix("light.").replace("_", " "),
            entity.removeprefix("light.").replace("_", " ") + " light"})} - {None}
        if exact & set(lamps):
            options.append(exact & set(lamps))
            continue
        wanted = target_words(said) - {"in", "at", "to"}
        options.append({entity for entity in lamps if wanted and words_cover(wanted, vocabulary[entity])})
    chosen: list[str | None] = [next(iter(found)) if len(found) == 1 else None for found in options]
    for index, found in enumerate(options):
        if chosen[index] is None:
            rest = found - {lamp for other, lamp in enumerate(chosen) if other != index and lamp}
            if len(rest) != 1:
                return None
            chosen[index] = next(iter(rest))
    return [lamp for lamp in chosen if lamp]


ROOM_SWEEP = re.compile(
    r"(?:(?:let'?s|please|(?:can|could|would|will) you)[ ,]+)*"
    r"(?:turn|switch|shut) (?:(?P<a>on|off) (?P<room_a>(?:all(?: of)? the|every) [\w' ]+?)"
    r"|(?P<room_b>(?:all(?: of)? the|every) [\w' ]+?) (?P<b>on|off))"
    r"(?:,? (?:except(?: for)?|but(?: not)?|apart from|other than|besides|save|not) (?P<kept>[\w' ,]+?))?"
    r"(?:,? please)?",
    re.IGNORECASE,
)
ROOM_LAMPS = re.compile(r"\s+(?:lights?|lamps?)$", re.IGNORECASE)
LIGHTS_IN_ROOM = re.compile(
    r"(?P<all>\ball(?: of)? the|\bevery) (?P<what>lights?|lamps?) in (?:the |my |our )?"
    r"(?P<room>[\w' ]+?)(?=(?:,? (?:on|off|except|but|apart|other|besides|save|not|please)\b)|$)",
    re.IGNORECASE)


@dataclass(frozen=True)
class RoomSweep:
    action: str
    room: str
    kept: tuple[str, ...] = ()


def room_sweep(message: str) -> RoomSweep | None:
    """"Turn on all the living room lights except the ceiling light": one room, minus what is kept.

    The whole house is sweep_request's; a condition anywhere is not a sweep at all.
    """
    body = strip_lead_in(GREETING.sub("", tidy(message).strip().rstrip(".!?"), count=1))
    # "All the lights in the living room" is "all the living room lights" (turn 752).
    body = LIGHTS_IN_ROOM.sub(lambda match: f"{match['all']} {match['room']} {match['what']}", body)
    match = ROOM_SWEEP.fullmatch(body)
    if not match or re.search(r"\b(?:if|unless|until|when|while|then|or)\b", body, re.IGNORECASE):
        return None
    room = match["room_a"] or match["room_b"]
    if not ROOM_LAMPS.search(room):
        return None
    words = re.findall(r"[a-z0-9]+", re.sub(r"^(?:all(?: of)? the|every)\s+", "", ROOM_LAMPS.sub("", room),
                                              flags=re.IGNORECASE).casefold())
    room = [word for word in words if word not in TARGET_FILLER]
    if not room or set(room) & {"house", "home", "everywhere"}:
        return None
    kept = tuple(" ".join(sorted(words)) for part in re.split(r"\s*,\s*|\s+and\s+", match["kept"] or "")
                 if (words := target_words(part)))
    return RoomSweep((match["a"] or match["b"]).casefold(), " ".join(room), kept)


# "Set the bedroom brightness to maximum", "turn the kitchen lights up to 40%": one room,
# one brightness, so no model has to find the lamps or remember to call the tool (turn 542).
LEVEL_WORDS = r"max(?:imum)?|full|min(?:imum)?|half|[0-9]{1,3}\s*(?:%|percent)"
ROOM_LEVEL = re.compile(
    r"(?:(?:please|(?:can|could|would|will) you)[ ,]+)*"
    r"(?:set|turn|put|bring|make)\s+(?:up\s+)?(?:the\s+)?"
    r"(?:(?P<room_a>[\w' ]+?)\s+(?P<what_a>lights?|lamps?|brightness)"
    r"|(?P<what_b>brightness|lights?|lamps?)\s+in\s+the\s+(?P<room_b>[\w' ]+?))"
    r"\s+(?:up\s+|down\s+)?(?:to|at)\s+(?:the\s+)?(?P<level>" + LEVEL_WORDS + r")"
    r"(?:\s+brightness)?(?:,? please)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RoomLevel:
    room: str
    percent: float
    # "the bedroom light" names one lamp; "lights" or "brightness" means every lamp in the room.
    single: bool


def room_level(message: str) -> RoomLevel | None:
    """One room's lamps at one brightness, or None when the sentence is anything else."""
    match = ROOM_LEVEL.fullmatch(" ".join(message.split()).strip(" .!"))
    if match is None:
        return None
    room = (match["room_a"] or match["room_b"]).strip().lower()
    what = (match["what_a"] or match["what_b"]).lower()
    if not room or room.split()[0] in {"all", "every", "my", "your", "a", "the", "it", "them"} or "light" in room:
        return None
    level = match["level"].lower()
    if level.startswith(("max", "full")):
        percent = 100.0
    elif level.startswith("min"):
        percent = 1.0
    elif level == "half":
        percent = 50.0
    else:
        percent = float(re.match(r"[0-9]+", level)[0])
        if not 1 <= percent <= 100:
            return None
    if what in {"light", "lamp"}:
        # "Set the office light to 40%" names one lamp, which the single-light path answers.
        return None
    return RoomLevel(room, percent, single=False)


def room_sweep_plan(state, sweep: RoomSweep, targets, snapshot: dict | None = None) -> tuple[list[str], list[str]]:
    """(lamps to switch, lamps kept out) for "all the <room> lights except ...".

    A lamp is in the room when its entity ID, a spoken name or its Home Assistant area holds
    the room's words. Groups are left alone, their member lamps are switched one by one, and
    indicators are no lamps at all.
    """
    groups = getattr(state, "home_light_groups", None) or {}
    areas = dict(getattr(state, "home_light_areas", None) or {})
    for entity, observed in (snapshot or {}).items():
        if area_id := getattr(observed, "area_id", None):
            areas.setdefault(entity, area_id.replace("_", " "))
    names = {entity: [entity.removeprefix("light.").replace("_", " ")] for entity in targets}
    for name, entity in (getattr(state, "home_light_aliases", None) or {}).items():
        if entity in names:
            names[entity].append(name)
    room = set(sweep.room.split())
    switch, kept = [], []
    for entity in targets:
        if entity in groups or any(NOT_A_LAMP.search(name) for name in [entity, *names[entity]]):
            continue
        words = target_words(" ".join([*names[entity], areas.get(entity, "")]))
        if not room <= words:
            continue
        if any(set(keep.split()) <= words for keep in sweep.kept):
            kept.append(entity)
        else:
            switch.append(entity)
    return switch, kept


def target_words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", text.casefold()) if word not in TARGET_FILLER}


def names_lamp(target: str, lamp_text: str) -> bool:
    """The words name this lamp, run together or not: "Lord Hugo" is light.lordhugo_switch."""
    wanted, lamp = target_words(target), target_words(lamp_text)
    if words_cover(wanted, lamp):
        return True
    joined = "".join(word for word in re.findall(r"[a-z0-9]+", target.casefold()) if word not in TARGET_FILLER)
    return len(wanted) > 1 and joined in lamp


EVERYTHING = r"(?:everything|all(?: (?:of )?the)? lights|all|every light)"
SWEEP = re.compile(
    r"(?:(?:let'?s|please|(?:can|could|would|will) you)[ ,]+)*"
    rf"(?:turn|switch|shut) (?:off {EVERYTHING}|{EVERYTHING} off)"
    r",? (?:but|except(?: for)?|apart from|other than|besides|save) (?:in )?(?:the |my |our )?"
    r"(?P<room>[\w' ]+?)(?: lights?| lamps?)?(?:,? please)?",
    re.IGNORECASE,
)


# "Turn on all the lights", "switch every lamp off": the whole house, no room kept.
ALL_LIGHTS = r"(?:all(?: (?:of )?the)? (?:lights|lamps)|every (?:light|lamp)|the lights everywhere)"
SWEEP_ALL = re.compile(
    r"(?:(?:let'?s|please|(?:can|could|would|will) you)[ ,]+)*"
    rf"(?:turn|switch|shut) (?:(?P<a>on|off) {ALL_LIGHTS}|{ALL_LIGHTS} (?P<b>on|off))"
    r"(?: in the (?:house|home)| everywhere)?(?:,? please)?",
    re.IGNORECASE,
)


def sweep_request(message: str) -> tuple[str, str | None] | None:
    """("on" or "off", the room to leave alone or None) for a whole-house light command."""
    message = tidy(message)
    if (room := sweep_exclusion(message)) is not None:
        return "off", room
    body = strip_lead_in(GREETING.sub("", message.strip().rstrip(".!?"), count=1))
    if match := SWEEP_ALL.fullmatch(body):
        return (match["a"] or match["b"]).casefold(), None
    return None


def sweep_exclusion(message: str) -> str | None:
    """The room to leave alone in "turn off everything but the office", or None."""
    body = strip_lead_in(GREETING.sub("", message.strip().rstrip(".!?"), count=1))
    match = SWEEP.fullmatch(body)
    if not match or len(match["room"].split()) > 3 or re.search(
            r"\b(?:if|unless|until|when|while|and|or|then|too)\b", match["room"], re.IGNORECASE):
        return None
    return spoken_name(match["room"])


# Lights that are not lamps: a satellite's ring or screen, a sensor's status LED, an outdoor
# floodlight, a coordinator's group. "Everything" in a room means its lamps, not these.
NOT_A_LAMP = re.compile(
    r"led[ _]?ring|status[ _]led|screen|indicator|flood[ _]?light|lightlink|connect[ _]zbt|\bgroup\b",
    re.IGNORECASE,
)


def sweep_plan(
    state, room: str | None, targets: list[str] | tuple[str, ...], snapshot: dict | None = None,
) -> tuple[list[str], list[str]] | None:
    """Split the writable lights into lamps to switch off and those the named room keeps.

    A light is kept when the seed's area map, the bridge snapshot's area or its own name
    places it in the room, or when it belongs to a kept group. Indicators, floodlights and
    groups are left alone; a group's member lamps are switched one by one instead.
    A room that names none of them returns None: guessing would darken the room the
    person asked to keep.
    """
    from .routing.devices import room_key  # routing imports the tool layer's neighbours

    groups = getattr(state, "home_light_groups", None) or {}
    if room is None:
        names = {entity: {spoken_name(entity.removeprefix("light.").replace("_", " "))} for entity in targets}
        for name, entity in (getattr(state, "home_light_aliases", None) or {}).items():
            if entity in names:
                names[entity].add(spoken_name(name))
        return [entity for entity in targets if entity not in groups
                and not any(NOT_A_LAMP.search(name) for name in names[entity] | {entity})], []
    catalog = getattr(getattr(state, "router", None), "catalog", None)
    key = room_key(catalog, room) if catalog is not None else room.replace(" ", "_")
    kept = set()
    if catalog is not None and (area := catalog.areas.get(key)):
        kept.add(area)
    for entity, observed in (snapshot or {}).items():
        area_id = getattr(observed, "area_id", None)
        if area_id and spoken_name(area_id.replace("_", " ")) in {room, key.replace("_", " ")}:
            kept.add(entity)
    names = {entity: {spoken_name(entity.removeprefix("light.").replace("_", " "))} for entity in targets}
    for name, entity in (getattr(state, "home_light_aliases", None) or {}).items():
        if entity in names:
            names[entity].add(spoken_name(name))
    word = re.compile(rf"\b{re.escape(room)}\b")
    kept |= {entity for entity, spoken in names.items() if any(word.search(name) for name in spoken)}
    groups = getattr(state, "home_light_groups", None) or {}
    for group in list(kept):
        kept.update(groups.get(group, ()))
    kept &= set(targets)
    if not kept:
        return None
    off = [entity for entity in targets if entity not in kept and entity not in groups
           and not any(NOT_A_LAMP.search(name) for name in names[entity] | {entity})]
    return off, sorted(kept)


INACTIVE_ROOMS = re.compile(
    r"(?:please\s+)?(?:turn|switch) off (?:the )?lights in rooms "
    r"(?:that have|with) no (?:motion|movement)", re.IGNORECASE,
)


def inactive_room_request(message: str) -> tuple[Command, ...] | None:
    body = re.sub(r"^(?:yes|sure|okay)[,.!]\s+", "", message.strip(), flags=re.IGNORECASE)
    clauses = re.split(r"\s*,?\s+and also\s+|(?<=[.!?])\s+", body, flags=re.IGNORECASE)
    if not INACTIVE_ROOMS.fullmatch(clauses[0].rstrip(".!?")):
        return None
    # Dispatch only an independent, unconditional second command.
    if len(clauses) == 2:
        requested = light_commands(clauses[1])
        if len(requested) == 1 and requested[0].action in {"on", "off"}:
            return tuple(requested)
    return ()


def inactive_room_confirmation(message: str, previous_request: str) -> bool:
    return inactive_room_request(previous_request) is not None and bool(re.fullmatch(
        r"(?:yes(?:,? please)?|go ahead|do it)[.!]?(?:\s+as I told you[.!]?)?",
        message.strip(), re.IGNORECASE,
    ))


class LightControlArguments(LightArguments):
    """One light, and what it should be. The house, not the model, owns the numbers."""

    action: Literal["on", "off", "set"] = "set"
    level: LevelName | None = None
    percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    relative: RelativeName | None = None
    step: float | None = Field(default=None, ge=-100, le=100, allow_inf_nan=False,
                               description="Signed percentage points, for 'brighter by 20' (+20).")
    warmth: WarmthName | None = None
    warmth_step: WarmthStep | None = None
    color: ColorName | None = None

    def change(self) -> lights.Change:
        return lights.Change(
            on=False if self.action == "off" else True if self.action == "on" else None,
            level=self.level, percent=self.percent, relative=self.relative, step=self.step,
            warmth=self.warmth, warmth_step=self.warmth_step, color=self.color,
        )


LEVEL_HELP = ", ".join(f"{name} {level.percent:g}" for name, level in lights.LEVELS.items())

# A group entity names its members here, so a room command can reach every lamp in it.
ROOM_MEMBERS = "entity_id"
# What a room reports about itself, taken from the lamps that agree.
ROOM_FIELDS = ("state", "percent", "kelvin", "color")


def room_lights(attributes: dict, targets: list[str], policy: HomeControlSettings) -> list[str]:
    """The lamps a room group stands for, when every one of them may be written here."""
    members = attributes.get(ROOM_MEMBERS)
    if not isinstance(members, list) or len(members) < 2:
        return []
    writable = [member for member in members
                if isinstance(member, str) and member in targets and policy.allows(member)]
    return writable if len(writable) == len(members) else []


def agreed(outputs: list[ToolOutput], field: str):
    """The value every lamp of a room reported, or nothing when they differ."""
    values = {output.data.get(field) for output in outputs}
    return values.pop() if len(values) == 1 else None


LEVEL_TARGET = re.compile(
    r"^\s*(?:please\s+)?(?:(?:set|dim|brighten|make|put|turn)\s+)?(?:the\s+)?(?P<target>.+?)"
    r"\s+(?:to|at|up|down)\b(?:\s+(?:to|at))?\s+\d{1,3}\s*(?:%|percent)",
    re.IGNORECASE,
)


def level_target(text: str) -> str | None:
    """The lamp a level request names: "set the living room floor lamp to 20%"."""
    match = LEVEL_TARGET.match(tidy(text))
    return match["target"].casefold().strip() if match else None


def light_tool(
    state, targets: list[str], keywords: tuple[str, ...], request_text: str,
    *, policy_alias: str | None = None, bridge_id: str | None = None,
) -> Tool:
    requested = light_commands(request_text)
    # "Turn on the living room lights and then turn off the ceiling light": each write is
    # held to the command of its own action, and its lamp to that command's words.
    sequence = [] if requested else light_sequence(request_text)
    # Which clause last set each lamp: an earlier clause may not undo a later one.
    settled: dict[str, int] = {}
    # "Turn off everything but the office" asks for an off on every other light.
    snapshot = state.bridge.read(bridge_id) if bridge_id is not None else None
    whole = sweep_request(request_text)
    scoped = room_sweep(request_text) if not sequence and not whole else None
    if scoped:
        # "All the living room lights" is every lamp in the room, not one named that.
        requested = []
    swept = sweep_plan(state, whole[1], targets, snapshot) if whole else None
    sweep = set(swept[0]) if swept else set()
    # The lamps a single command names exactly; when there are none, a lamp whose name or
    # area holds the command's words may answer instead ("the light in the hallway").
    single = None
    if len(requested) == 1:
        single = re.sub(r"\s+(?:to|at)\s+.*$", "", requested[0].target.casefold().removeprefix("the ")).strip()
    spoken_names: dict[str, set[str]] = {}
    for alias, entity in (getattr(state, "home_light_aliases", None) or {}).items():
        spoken_names.setdefault(entity, set()).add(spoken_name(alias))

    def named_exactly(said: str | None) -> set[str]:
        if said is None:
            return set()
        names = {entity: {entity, entity.removeprefix("light.").replace("_", " "),
                          entity.removeprefix("light.").replace("_", " ") + " light", *spoken_names.get(entity, ())}
                 for entity in targets}
        return {entity for entity, known in names.items() if said in known} or light_named(said, names)

    exact = named_exactly(single)
    groups = getattr(state, "home_light_groups", None) or {}
    if single is None and not sequence and not scoped and not whole and (level := level_target(request_text)):
        # "Set the living room floor lamp to 20%" names the lamp as surely as "turn on" does,
        # but is held to it only when the words are a group's name (turn 1185).
        if (found := named_exactly(level)) and all(entity in groups for entity in found):
            single, exact = level, found
    areas = dict(getattr(state, "home_light_areas", None) or {})
    for entity, observed in (snapshot or {}).items():
        if area_id := getattr(observed, "area_id", None):
            areas.setdefault(entity, area_id.replace("_", " "))
    # A group named like one of its own lamps ("Living room floor lamp" holding "Living room
    # floor lamp 2", the ceiling and Wesley): the words name the lamp, not the group (turn 739).
    redirected = False
    if single is not None and exact and all(entity in groups for entity in exact):
        wanted = target_words(single)
        members = {member for group in exact for member in groups[group] if member in targets and words_cover(
            wanted, target_words(f"{member.removeprefix('light.').replace('_', ' ')} "
                                 f"{' '.join(spoken_names.get(member, ()))}"))}
        if members:
            exact, redirected = members, True

    # Decay may inherit only from one unconditional on/off request, never a batch shape.
    inherit = (len(requested) == 1 and requested[0].action in {"on", "off"}
               and not sequence and not whole and not scoped and not redirected)

    async def control(arguments: LightControlArguments) -> ToolOutput:
        entity_id = arguments.entity_id
        if redirected and entity_id in groups and entity_id not in exact and len(exact) == 1:
            # The group was named for its one lamp: write the lamp, as the fast path's level
            # did not (turn 1185 lit the ceiling and Wesley along with the floor lamp).
            entity_id = next(iter(exact))
        change = arguments.change()
        named = change.axes() - {"power"}
        if arguments.action == "set" and not named:
            return ToolOutput({"reason": "nothing_to_change"}, verified=False)
        # An on or off the request did not ask for is a write nobody asked for. A named
        # level or colour is held to the same rule, one axis at a time.
        justified = lights.justified(request_text)
        if arguments.action in {"on", "off"} and not named:
            if whole and arguments.action == whole[0] and entity_id in sweep:
                pass
            elif sequence:
                if not any(command.action == arguments.action for command in sequence):
                    return ToolOutput({"reason": "explicit_command_required"}, verified=False)
            elif scoped:
                if scoped.action != arguments.action:
                    return ToolOutput({"reason": "explicit_command_required"}, verified=False)
            elif len(requested) != 1 or requested[0].action != arguments.action:
                return ToolOutput({"reason": "explicit_command_required"}, verified=False)
        elif not named <= justified:
            return ToolOutput({"reason": "explicit_command_required"}, verified=False)
        # Darkness is never a side effect of a level: "dim the kitchen" may not turn it off.
        if arguments.action == "off" and "power" not in justified:
            return ToolOutput({"reason": "explicit_command_required"}, verified=False)
        # The targets were settled for this turn: the caller's snapshot unioned with the
        # lights Home Assistant exposes, so a lamp of either is writable here.
        if entity_id not in targets:
            return ToolOutput({"reason": "target_unavailable"}, verified=False)
        async with state.db.begin() as connection:
            # Shared, not exclusive: a sweep's lamps switch side by side, and a policy save
            # still waits for every write in flight.
            row = await connection.scalar(text("SELECT value FROM settings WHERE key = :key FOR SHARE"),
                                          {"key": KEY})
            value = row or {}
            try:
                policy = HomeControlSettings.model_validate(value.get("control", {}))
                if not policy.allows(entity_id) or (policy_alias and not policy.allows(policy_alias)):
                    return ToolOutput({"reason": "target_forbidden"}, verified=False)
                settings = home_assistant_from_value(value, state.secret_box)
            except (SecretStorageUnavailable, ValidationError):
                return ToolOutput({"reason": "connection_unavailable"}, verified=False)
            if not settings.url or not settings.token:
                return ToolOutput({"reason": "connection_unavailable"}, verified=False)
            async with client_for(settings) as client:
                path = f"/api/states/{entity_id}"
                before = await client.get(path)
                before.raise_for_status()
                row_state = before.json()
                attributes = row_state.get("attributes", {})
                if policy_alias and ROOM_MEMBERS in attributes:
                    # The pilot names one bulb, so a group would reach beyond its policy.
                    return ToolOutput({"reason": "light_group_forbidden"}, verified=False)
                name = attributes.get("friendly_name") or entity_id
                slug = entity_id.removeprefix("light.").replace("_", " ")
                # "turn on the kitchen light at 50 percent" names the lamp, then its level.
                target = single
                aliases = {entity_id, str(name).casefold(), f"{slug} light"}
                if policy_alias:
                    aliases.update(pilot_names(policy_alias))
                if target is not None and entity_id not in exact and (redirected or target not in aliases):
                    wanted = target_words(target)
                    lamp_words = target_words(f"{slug} {name} {areas.get(entity_id, '')}")
                    if (policy_alias or exact or not wanted or not words_cover(wanted, lamp_words)
                            or NOT_A_LAMP.search(f"{entity_id} {name}")):
                        return ToolOutput({"reason": "requested_target_mismatch",
                                           **({"named": sorted(exact)} if exact else {})}, verified=False)
                if scoped and not named:
                    lamp_words = target_words(f"{slug} {name} {areas.get(entity_id, '')}")
                    members = attributes.get(ROOM_MEMBERS)
                    members = [member for member in members if isinstance(member, str)] \
                        if isinstance(members, list) else []
                    members += list((getattr(state, "home_light_groups", None) or {}).get(entity_id, ()))
                    if not set(scoped.room.split()) <= lamp_words or NOT_A_LAMP.search(f"{entity_id} {name}"):
                        return ToolOutput({"reason": "requested_target_mismatch"}, verified=False)
                    reach = [lamp_words, *(target_words(f"{member.removeprefix('light.').replace('_', ' ')} "
                                                        f"{areas.get(member, '')}") for member in members)]
                    if any(set(kept.split()) <= words for kept in scoped.kept for words in reach):
                        # The lamp kept out, or a group that holds it.
                        return ToolOutput({"reason": "excluded_light", "name": name}, verified=False)
                clause = None
                if sequence and not named:
                    lamp_text = f"{slug} {name} {areas.get(entity_id, '')} {' '.join(spoken_names.get(entity_id, ()))}"
                    matching = [index for index, command in enumerate(sequence)
                                if command.action == arguments.action and names_lamp(command.target, lamp_text)]
                    if not matching:
                        return ToolOutput({"reason": "requested_target_mismatch"}, verified=False)
                    clause = max(matching)
                    members = attributes.get(ROOM_MEMBERS)
                    reached = {entity_id, *(members if isinstance(members, list) else ())}
                    reached |= set((getattr(state, "home_light_groups", None) or {}).get(entity_id, ()))
                    if any(settled.get(lamp_id, -1) > clause for lamp_id in reached):
                        # "On in the living room, then off the ceiling": a later on for a group
                        # holding the ceiling would undo the clause that came after it.
                        return ToolOutput({"reason": "out_of_order", "name": name}, verified=False)
                def plan_lamp(label: str, state_row: dict):
                    """The service a lamp should be given, or the refusal its own state earns."""
                    current, limits = lights.read(state_row)
                    dropped = lights.unsupported(change, limits)
                    if dropped and not (named - dropped) and arguments.action != "off":
                        # Nothing left that this lamp can show, so nothing is sent; the reply
                        # names the nearest thing it can do instead.
                        return ToolOutput({"reason": "unsupported", "name": label, "dropped": sorted(dropped),
                                           "requested_color": change.color, "offer": lights.offer(limits)},
                                          verified=False)
                    if not current.on and arguments.action != "on" and (
                            change.moves_from_current or (lights.comparative(request_text)
                                                         and "power" not in justified)):
                        # "Turn it down" on a dark lamp has nothing to turn down; lighting it
                        # to do so would be the opposite of what was asked.
                        return ToolOutput({"reason": "light_off", "name": label}, verified=False)
                    if arguments.action == "off":
                        if not current.on and ROOM_MEMBERS not in state_row.get("attributes", {}):
                            # Nothing to do. Sending it anyway asks a lamp that may be powered
                            # down at the wall for an answer it cannot give (turn 459).
                            return ToolOutput({"state": "off", "name": label, "already_set": True}, verified=True)
                        return current, lights.State(False), "turn_off", dropped
                    if not named and arguments.action == "on":
                        # A lamp said to be on is still sent the command: a bulb that missed an
                        # earlier one stays dark while Home Assistant shows it on (turn 2945).
                        return current, lights.State(True), "turn_on", dropped
                    wanted = lights.resolve(change, current, limits)
                    return current, wanted, "turn_on" if wanted.on else "turn_off", dropped

                async def set_lamp(lamp: str, label: str, state_row: dict) -> ToolOutput:
                    def marked(output: ToolOutput, confirmed: dict | None = None) -> ToolOutput:
                        # Decay may inherit only an affirmative single-lamp result. Use the
                        # confirmed readback after a write, or the current row for already-set.
                        row = state_row if confirmed is None else confirmed
                        grouped = ROOM_MEMBERS in row.get("attributes", {}) or lamp in (
                            getattr(state, "home_light_groups", None) or {})
                        return ToolOutput({**output.data, "entity_id": lamp, "group": grouped,
                                           "inherit": inherit and not grouped,
                                           # One lamp asked for by itself, whatever was changed on it.
                                           "alone": not (grouped or sequence or whole or scoped or redirected)},
                                          verified=output.verified)

                    planned = plan_lamp(label, state_row)
                    if isinstance(planned, ToolOutput):
                        return marked(planned) if planned.verified else planned
                    current, wanted, service, dropped = planned
                    payload = {"entity_id": lamp}
                    if service == "turn_on":
                        payload.update(lights.service_data(wanted))
                    reply = await client.post(f"/api/services/light/{service}", json=payload)
                    if 400 <= reply.status_code < 500:
                        # A definite refusal: Home Assistant changed nothing.
                        return ToolOutput({"reason": "ha_refused", "name": label, "status": reply.status_code},
                                          verified=False)
                    reply.raise_for_status()
                    # A fade is not a jump: the lamp reports its ramp while the transition
                    # runs, so the last read is taken well past the 0.4 s the write asked for.
                    # Zigbee groups often report a second or two late, so it is read for 2.8 s.
                    for attempt in range(8):
                        if attempt:
                            await asyncio.sleep(.4)
                        after = await client.get(f"/api/states/{lamp}")
                        after.raise_for_status()
                        confirmed = after.json()
                        observed, _ = lights.read(confirmed)
                        if lights.matches(wanted, observed):
                            return marked(ToolOutput({
                                "name": label, "state": "off" if not wanted.on else "on",
                                "percent": observed.percent if wanted.on else None,
                                "kelvin": observed.kelvin if wanted.on else None,
                                "previous_kelvin": current.kelvin if wanted.on else None,
                                "color": lights.confirmed_colour(wanted, observed) if wanted.on else None,
                                "dropped": sorted(dropped),
                            }, verified=True), confirmed)
                    return ToolOutput({"reason": "state_unconfirmed", "name": label}, verified=False)

                room = room_lights(attributes, targets, policy)

                def settle_clause(output: ToolOutput, lamps) -> ToolOutput:
                    if clause is not None and output.verified:
                        for lamp_id in lamps:
                            settled[lamp_id] = max(settled.get(lamp_id, -1), clause)
                    return output

                if not room:
                    return settle_clause(await set_lamp(entity_id, name, row_state), reached if clause is not None else ())
                # A room stands for several lamps: each is read and checked before the first
                # write, so a room is never half set, and it answers once at the end.
                rows = []
                for member in room:
                    row = await client.get(f"/api/states/{member}")
                    row.raise_for_status()
                    observed = row.json()
                    rows.append((member, (observed.get("attributes") or {}).get("friendly_name") or member,
                                 observed))
                for member, label, state_row in rows:
                    planned = plan_lamp(label, state_row)
                    if isinstance(planned, ToolOutput) and not planned.verified:
                        return planned
                outputs = [await set_lamp(member, label, state_row) for member, label, state_row in rows]
                failed = next((output for output in outputs if not output.verified), None)
                if failed is not None:
                    return failed
                return settle_clause(ToolOutput(
                    {"name": name, "room": room, "entity_id": entity_id, "group": True, "inherit": False,
                     **{field: agreed(outputs, field) for field in ROOM_FIELDS}},
                    verified=True,
                ), [entity_id, *room])

    async def answered(arguments: LightControlArguments) -> ToolOutput:
        output = await control(arguments)
        if not output.verified and (hint := REFUSAL_HINTS.get(output.data.get("reason"))):
            output.data["hint"] = hint
        return output

    return Tool(
        "light_control",
        "Set a light's brightness, colour temperature or colour, or turn it on or off. "
        f"Levels, with the house's own percentages: {LEVEL_HELP}. "
        f"Relative steps: {', '.join(lights.RELATIVE)}. Warmth: {', '.join(lights.WARMTH)}. "
        f"Colours: {', '.join(lights.COLOURS)}. Use step for an amount ('brighter by 20' is step 20). "
        "Percent 0 turns the light off. "
        + light_catalogue(state, targets, areas),
        LightControlArguments, answered, "write", frozenset({"adult", "child", "anonymous"}),
        target_field="entity_id", keywords=keywords, house_control=True,
    )


def light_catalogue(state, targets, areas: dict[str, str]) -> str:
    """The writable lights as the model should see them: lamps by room, then groups and indicators.

    A flat list let the model switch a sensor's status LED and a group that held the lamp it
    was told to leave out (turn 530).
    """
    groups = getattr(state, "home_light_groups", None) or {}
    names: dict[str, list[str]] = {entity: [entity] for entity in targets}
    for name, entity in (getattr(state, "home_light_aliases", None) or {}).items():
        if entity in names:
            names[entity].append(name)
    rooms: dict[str, list[str]] = {}
    grouped, indicators = [], []
    for entity in targets:
        if any(NOT_A_LAMP.search(name) for name in names[entity]):
            indicators.append(entity)
        elif entity in groups:
            members = ", ".join(groups[entity])
            grouped.append(f"{entity} (switches {members})" if members else entity)
        else:
            rooms.setdefault(areas.get(entity) or "No area", []).append(entity)
    parts = [f"{room}: {', '.join(lamps)}" for room, lamps in sorted(rooms.items(), key=lambda item: (
        item[0] == "No area", item[0]))]
    text = "Lamps by area: " + "; ".join(parts) + "." if parts else "Lamps: none."
    if grouped:
        text += " Groups, which switch every lamp listed with them: " + "; ".join(grouped) + "."
    if indicators:
        text += " Indicators, not lamps; leave them alone unless named: " + ", ".join(indicators) + "."
    return text


# What a refused light tells the model to do next, so it neither repeats the call nor guesses.
REFUSAL_HINTS = {
    "explicit_command_required": "The request does not ask for this change. Do not retry; answer the person.",
    "requested_target_mismatch": "This lamp is not the one the request names. Use the lamp in 'named' if "
                                 "given, else one whose name or area holds the request's words, or do not retry.",
    "excluded_light": "The person asked to leave this lamp out. Do not retry it or a group that holds it.",
    "out_of_order": "A later part of the request already set this lamp. Do not retry.",
    "target_forbidden": "Settings forbid this lamp. Do not retry.",
    "target_unavailable": "This lamp cannot be reached from here. Do not retry.",
    "nothing_to_change": "Name a level, warmth, colour, or on/off.",
    "light_group_forbidden": "Name the single lamp instead of the group.",
}


def pilot_names(entity_id: str) -> set[str]:
    return {entity_id, entity_id.removeprefix("light.").replace("_", " ") + " light"}
