"""Resolve deterministic device proposals from configured targets and optional state."""

from collections.abc import Mapping
import re

from pydantic import BaseModel, Field

from ..lights import COLOURS, LEVEL_WORDS, WARMTH_NAMES as WARMTH_WORDS
from .catalog import Catalog
from .timers import NUMBER, number


class IntentCandidate(BaseModel):
    operation: str
    capability: str
    target: str | None = None
    parameters: dict = Field(default_factory=dict)


DEVICE_ACTIONS = (
    re.compile(r"^(?:turn|switch|put|power|shut) (on|off) (.+)$"),
    re.compile(r"^(?:turn |switch |put |power )?(.+) (on|off)$"),
    re.compile(r"^(on|off) (the .+)$"),
)
LIGHT_QUERY = re.compile(r"^(?:are|is) (.+) (?:on|off)$")
# "down to" and "up to" sit between the lamp and the number: "turn the bathroom down to
# minimum", "turn the lights down to thirty percent".
MOVE = r"(?: (?:down|up))?"
BRIGHTNESS = re.compile(
    rf"^(?:set|dim|brighten|turn|put|take) (?P<words>.+?){MOVE} (?:to|at) "
    rf"(?P<amount>{NUMBER}|max(?:imum)?|full)\s*(?P<unit>%|percent)?$"
)
RELATIVE_WORDS = {"down": "down", "lower": "down", "dimmer": "down", "darker": "down",
                  "soft": "down", "softer": "down", "dim": "down", "dimmed": "down",
                  "up": "up", "higher": "up", "brighter": "up", "lighter": "up", "stronger": "up"}
INTENSITY = {"a bit": "a_little_", "a little": "a_little_", "a touch": "a_little_",
             "slightly": "a_little_", "much": "much_", "a lot": "much_", "way": "much_"}


def alternation(words) -> str:
    """One regex of the phrases, longest first so "night light" wins over "night"."""
    return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))


LEVEL = re.compile(
    r"^(?:set|turn|put|make|take|bring|dim|brighten|lower|raise) (?P<words>.+?)" + MOVE + r" (?:to|at) (?:the )?"
    r"(?P<level>" + alternation(LEVEL_WORDS) + r")(?: (?:brightness|level|setting|mode))?$"
)
WARMTH = re.compile(
    r"^(?:set|turn|put|make) (?P<words>.+?)(?: (?:to|at))? (?:a )?(?P<warmth>"
    + alternation(WARMTH_WORDS) + r")(?: white| light| light setting| setting)?$"
)
COLOUR = re.compile(
    r"^(?:set|turn|put|make|paint) (?P<words>.+?)(?: (?:to|at))? (?:a )?(?P<color>"
    + alternation(COLOURS) + r")(?: colou?r| light)?$"
)
ON_AT = re.compile(
    r"^(?:turn|switch|put) (?:on )?(?P<words>.+?)(?: on)?" + MOVE + r" (?:to|at) "
    r"(?P<amount>" + alternation(LEVEL_WORDS) + rf"|(?:{NUMBER})\s*(?:%|percent))(?: brightness| level)?$"
)
MOOD_WORDS = {**LEVEL_WORDS, "softer": "dim", "cosier": "cosy", "cozier": "cosy"}
MOOD = re.compile(
    r"^(?:make|turn|put|get|set) (?P<words>.+?) (?:much more |a bit more |a little more |more )?"
    r"(?P<level>" + alternation(MOOD_WORDS) + r")$"
)
RELATIVE = re.compile(
    r"^(?:(?:turn|bring|take|put|set) (?P<turn>.+?) (?P<direction>up|down)"
    r"|(?:make|turn|put) (?P<make>.+?)(?: (?P<intensity>a bit|a little|a touch|slightly|much|a lot|way))?"
    r" (?P<comfort>dimmer|darker|softer|brighter|lighter|stronger|warmer|cooler))"
    r"(?: (?P<after>a bit|a little|a touch|slightly|much|a lot|way))?$"
)
# "dim the lights", "brighten the kitchen a little": the verb is the direction.
DIM_BRIGHTEN = re.compile(
    r"^(?P<verb>dim|brighten|darken) (?P<words>.+?)"
    r"(?: (?P<intensity>a bit|a little|a touch|slightly|much|a lot|way))?(?: down| up)?$"
)
# "turn the kitchen up by 20 percent", "brighten the office by 20%", "make the hall 20 percent brighter".
STEP = re.compile(
    rf"^(?:(?:turn|bring|take|put|set) (?P<turn>.+?) (?P<direction>up|down) by (?P<amount>{NUMBER})"
    rf"|(?P<verb>dim|brighten|darken) (?P<verb_words>.+?) by (?P<verb_amount>{NUMBER})"
    rf"|(?:make|turn) (?P<make>.+?) (?P<make_amount>{NUMBER})\s*(?:%|percent) (?P<comfort>brighter|dimmer|darker))"
    r"\s*(?:%|percent(?:age points?)?|points?)?$"
)
TOO = re.compile(
    r"^(?:the |our )?(?P<words>.+?) (?:is|are|seems|feels|looks|'s) "
    r"(?:(?P<intensity>a bit |a little |far |way )too|too) "
    r"(?P<complaint>bright|dark|dim|warm|cool)$"
)
VACUUM_COMMANDS = (
    (re.compile(r"^(?:dock (?:the )?(.+)|send (?:the )?(.+) (?:back|home)|return (?:the )?(.+) to base)$"), "return_to_base"),
    (re.compile(r"^(?:stop (vacuum)|(vacuum) (?:stop|home)|return to base|(vacuum) dock)$"), "return_to_base"),
    (re.compile(r"^(?:stop|pause) (?:the )?(.+)$"), "stop"),
    (re.compile(r"^(?:(?:start|run) (?:the )?(.+)|(.+) start)$"), "start"),
)
STOP_FAN = re.compile(r"^stop (.+ fan|(?:the )?fan)$")
CLEAN_HOUSE = re.compile(r"^clean (?:the )?(?:house|home|floors?)$")

AUDIO = r"(?:music|audio|(?:current )?(?:song|track)|player)"
VIDEO = r"(?:movie|film|show|episode|series|documentary|jellyfin|tv|television|telly)"
MEDIA_COMMANDS = (
    (re.compile(rf"^(?:play|resume|unpause)(?: (?:the |some )?(?:{AUDIO}|{VIDEO}))?$"), "resume"),
    (re.compile(rf"^pause(?: (?:the )?(?:{AUDIO}|{VIDEO}))?$"), "pause"),
    (re.compile(rf"^stop(?: (?:the )?(?:{AUDIO}|{VIDEO}))?$"), "stop"),
    (re.compile(r"^(?:(?:skip to (?:the )?)?next(?: track| song)?|skip(?: (?:the )?(?:track|song))?)$"), "next"),
    (re.compile(r"^(?:(?:previous|last) (?:track|song)|go back)$"), "previous"),
    (re.compile(r"^(?:louder|(?:turn (?:it |the volume )?|volume )up|increase (?:the )?volume)$"), "volume_up"),
    (re.compile(r"^(?:quieter|softer|(?:turn (?:it |the volume )?|volume )down|decrease (?:the )?volume)$"), "volume_down"),
    (re.compile(rf"^(?P<mute>mute|unmute)(?: (?:the )?(?:{AUDIO}|sound))?$"), "mute"),
    (re.compile(rf"^(?:set )?(?:the )?volume (?:to|at) (?P<level>{NUMBER})\s*(?P<percent>%|percent)?$"), "volume_set"),
)
HOUSE_AUDIO = re.compile(r"^(.*?) (?:in (?:the )?|on (?:the )?)?(?:whole[ _]?house|all speakers|all rooms|every room|everywhere)$")
ACTIVE_PLAYBACK = frozenset({"playing", "paused", "buffering"})
EXPLICIT_AUDIO = re.compile(rf"\b{AUDIO}\b")
EXPLICIT_VIDEO = re.compile(rf"\b{VIDEO}\b")


def fixture_name(words: str) -> str:
    return re.sub(r"^(?:the|my|our) ", "", words).strip()


def room_key(catalog: Catalog, words: str) -> str:
    name = fixture_name(words).replace("_", " ")
    return catalog.room_aliases.get(name, name.replace(" ", "_"))


def light_target(catalog: Catalog, words: str, area: str | None) -> str | None:
    name = fixture_name(words)
    if (target := catalog.entities.get(name)) and target.startswith("light."):
        return target
    if name in {"light", "lights", "lamp", "lamps", "lighting", "brightness"}:
        return catalog.areas.get(room_key(catalog, area.casefold())) if area else None
    match = re.fullmatch(r"(.+?) (?:lights?|lamps?|lighting|brightness)|(?:lights?|lamps?|lighting) in (.+)", name)
    room = (match[1] or match[2]) if match else name
    return catalog.areas.get(room_key(catalog, room))


def light_candidate(text: str, area: str | None, catalog: Catalog) -> IntentCandidate | None:
    """A light request as an intent to change state, not as a service call.

    Only the words are read here. How much a level means, what a step does to the lamp in
    front of it, and what the house floor is all belong to :mod:`biflok.lights`.
    """
    def propose(words: str, operation: str, **parameters) -> IntentCandidate | None:
        if (target := light_target(catalog, words, area)) is None:
            return None
        return IntentCandidate(operation=operation, capability="lights", target=target,
                               parameters=parameters)

    def percent_change(match: re.Match, words: str) -> IntentCandidate | None:
        amount = match["amount"]
        if amount in LEVEL_WORDS:
            return propose(words, "light.set", level=LEVEL_WORDS[amount])
        percent = number(re.sub(r"\s*(?:%|percent)$", "", amount))
        if 0 <= percent <= 100:
            return propose(words, "light.set",
                           percent=int(percent) if percent == int(percent) else float(percent))
        return None

    if match := STEP.fullmatch(text):
        amount = number(match["amount"] or match["verb_amount"] or match["make_amount"])
        if 0 < amount <= 100:
            up = (match["direction"] == "up" or match["verb"] == "brighten" or match["comfort"] == "brighter")
            words = match["turn"] or match["verb_words"] or match["make"]
            if (candidate := propose(words, "light.set", step=amount if up else -amount)) is not None:
                return candidate
    if match := ON_AT.fullmatch(text):
        if (candidate := percent_change(match, match["words"])) is not None:
            return candidate
    if match := BRIGHTNESS.fullmatch(text):
        words, level, unit = match["words"], match["amount"], match["unit"]
        percent = 100 if level in {"max", "maximum", "full"} else number(level)
        # A bare number is a level only when a lamp was named: "set the lights to 30".
        lamp = re.search(r"\b(?:lights?|lamps?)\b", words) is not None
        if (unit or lamp or level in {"max", "maximum", "full"}) and 0 <= percent <= 100:
            if (candidate := propose(words, "light.brightness",
                                     percent=int(percent) if percent == int(percent) else float(percent))):
                return candidate
    if match := LEVEL.fullmatch(text):
        if (candidate := propose(match["words"], "light.set", level=LEVEL_WORDS[match["level"]])):
            return candidate
    if match := MOOD.fullmatch(text):
        if (candidate := propose(match["words"], "light.set", level=MOOD_WORDS[match["level"]])):
            return candidate
    if match := TOO.fullmatch(text):
        complaint = match["complaint"]
        if complaint in {"warm", "cool"}:
            candidate = propose(match["words"], "light.set",
                                warmth_step="cooler" if complaint == "warm" else "warmer")
        else:
            candidate = propose(match["words"], "light.set",
                                relative="much_up" if complaint in {"dark", "dim"} else "too_bright")
        if candidate is not None:
            return candidate
    if match := DIM_BRIGHTEN.fullmatch(text):
        intensity = INTENSITY.get(match["intensity"] or "", "")
        direction = "up" if match["verb"] == "brighten" else "down"
        if (candidate := propose(match["words"], "light.set", relative=intensity + direction)) is not None:
            return candidate
    if match := RELATIVE.fullmatch(text):
        comfort = match["comfort"]
        if comfort in {"warmer", "cooler"}:
            candidate = propose(match["make"], "light.set", warmth_step=comfort)
        else:
            intensity = INTENSITY.get(match["intensity"] or match["after"] or "", "")
            candidate = propose(match["turn"] or match["make"], "light.set",
                                relative=intensity + RELATIVE_WORDS[comfort or match["direction"]])
        if candidate is not None:
            return candidate
    if match := WARMTH.fullmatch(text):
        if (candidate := propose(match["words"], "light.set", warmth=WARMTH_WORDS[match["warmth"]])):
            return candidate
    if match := COLOUR.fullmatch(text):
        if (candidate := propose(match["words"], "light.set", color=match["color"])):
            return candidate
    return None


def device_candidate(text: str, area: str | None, catalog: Catalog) -> IntentCandidate | None:
    if candidate := light_candidate(text, area, catalog):
        return candidate
    if (match := LIGHT_QUERY.fullmatch(text)) and (target := light_target(catalog, match[1], area)):
        return IntentCandidate(operation="light.read", capability="lights", target=target)
    for rule in DEVICE_ACTIONS:
        if match := rule.fullmatch(text):
            verb, words = match.groups()
            if verb not in {"on", "off"}:
                verb, words = words, verb
            name = fixture_name(words)
            target = catalog.entities.get(name)
            if target and target.startswith("fan."):
                return IntentCandidate(operation=f"fan.turn_{verb}", capability="home_status", target=target)
            if target and target.startswith("vacuum."):
                operation = "start" if verb == "on" else "return_to_base"
                return IntentCandidate(operation=f"vacuum.{operation}", capability="vacuum", target=target)
            if target := light_target(catalog, words, area):
                return IntentCandidate(operation=f"light.turn_{verb}", capability="lights", target=target)
    if match := STOP_FAN.fullmatch(text):
        target = catalog.entities.get(fixture_name(match[1]), "")
        if target.startswith("fan."):
            return IntentCandidate(operation="fan.turn_off", capability="home_status", target=target)
    if CLEAN_HOUSE.fullmatch(text):
        target = catalog.entities.get("vacuum", "")
        if target.startswith("vacuum."):
            return IntentCandidate(operation="vacuum.start", capability="vacuum", target=target)
    for rule, operation in VACUUM_COMMANDS:
        if match := rule.fullmatch(text):
            words = next((group for group in match.groups() if group), "vacuum")
            target = catalog.entities.get(fixture_name(words), "")
            if target.startswith("vacuum."):
                return IntentCandidate(operation=f"vacuum.{operation}", capability="vacuum", target=target)
    return None


def media_scope(text: str, catalog: Catalog) -> tuple[str, str | None]:
    if match := HOUSE_AUDIO.fullmatch(text):
        return match[1], "whole_house"
    rooms = catalog.speakers.keys() | catalog.areas.keys()
    aliases = catalog.room_aliases | {room.replace("_", " "): room for room in rooms}
    for alias in sorted(aliases, key=len, reverse=True):
        if match := re.fullmatch(r"(.+?) (?:in|on) (?:the )?" + re.escape(alias), text):
            return match[1], aliases[alias]
    return text, None


def playback_target(
    text: str, room: str | None, area: str | None, catalog: Catalog, states: Mapping[str, str] | None,
) -> str | None:
    def available(entity: str | None) -> bool:
        return entity is not None and (states is None or entity in states)

    def active(entity: str | None) -> bool:
        return entity is not None and states is not None and states.get(entity, "").casefold() in ACTIVE_PLAYBACK

    if room == "whole_house":
        return catalog.group_player if available(catalog.group_player) else None
    if EXPLICIT_VIDEO.search(text):
        return catalog.cinema_player if room is None and available(catalog.cinema_player) else None
    if room:
        speaker = catalog.speakers.get(room)
        return speaker if available(speaker) else None

    if active(catalog.group_player):
        return catalog.group_player
    area = room_key(catalog, area.casefold()) if area else "living_room"
    speaker = catalog.speakers.get(area)
    if active(speaker):
        return speaker
    for player in catalog.speakers.values():
        if active(player):
            return player
    if not EXPLICIT_AUDIO.search(text) and active(catalog.cinema_player):
        return catalog.cinema_player
    return speaker if available(speaker) else None


def media_candidate(text: str, area: str | None, catalog: Catalog, states: Mapping[str, str] | None) -> IntentCandidate | None:
    command, room = media_scope(text, catalog)
    for rule, operation in MEDIA_COMMANDS:
        if match := rule.fullmatch(command):
            parameters = {}
            if operation == "mute":
                parameters["muted"] = match["mute"] == "mute"
            if operation == "volume_set":
                level = number(match["level"])
                if level > 100:
                    return None
                parameters["level"] = float(level / 100 if match["percent"] or level > 1 else level)
            return IntentCandidate(operation=f"media.{operation}", capability="media",
                                   target=playback_target(command, room, area, catalog, states), parameters=parameters)
    return None
