"""Handle deterministic intents through a narrow, policy-checked adapter set."""

import asyncio
from copy import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import re
from time import perf_counter
from typing import cast

from sqlalchemy.exc import SQLAlchemyError
from pydantic import ValidationError

from . import (
    arithmetic, capture, climate, followup_window, home_control, home_scripts, lights, now_playing, person_message,
    pipeline, speech_format, spoken,
)
from .jobs import JobConflict, JobQueue, NewJob
from .routing.devices import IntentCandidate
from .routing.engine import MULTI, Persona, RoutingInput, fast_candidate, intake
from .routing.personal import personal_candidate
from .routing.timers import NUMBER, UNITS, number, timer_parameters
from .tools.execution import Budget, Decision
from .tools.lists import recent_addition
from .tools.messaging import MAX_TEXT
from .tools.scheduling import ReminderCreateArguments

STATE = re.compile(r"^(?:(?:what is|what's) the state of|(?:get|read|check) (?:the )?state of) ([a-z0-9_]+\.[a-z0-9_]+)[?.!]?$")
CANCEL_TIMER = re.compile(r"^cancel (?:the |my )?timer (?:number )?([1-9][0-9]{0,18})[?.!]?$")
RELATIVE_TIMER = re.compile(
    rf"^(?:set|start|put|make) (?:a |an |the )?(?:[\w-]+ ){{0,3}}(?:timer|alarm)"
    rf" (?:for|in) (?:{NUMBER})\s*(?:{UNITS})[?.!]?$"
)
# "Set a 10-minute meatball timer", the duration before the word timer (turn 985).
DURATION_FIRST_TIMER = re.compile(
    rf"^(?:set|start|put|make) (?:a |an |the )?(?:{NUMBER})[\s-]*(?:{UNITS}) (?:[\w-]+ ){{0,3}}?(?:timer|alarm)[?.!]?$"
)
# What a speaker says before the request itself: "It's Hugo.", "I said", "please", "ok".
TIMER_PREAMBLE = re.compile(
    r"^(?:(?:it'?s|this is) [\w'-]+(?: [\w'-]+)?[.,!]\s*|(?:i said|ok(?:ay)?|please|hey)[, ]+)+"
)


# A short sentence before the request that asks nothing of a timer: "I'm a guest." (turn 1742)
LEADING_SENTENCE = re.compile(r"^(?P<lead>[^.!?]{1,40}[.!?])\s+(?P<rest>.+)$")
LEAD_ASKS = re.compile(r"\b(?:timers?|alarms?|cancel|stop|remind\w*|delete|remove|and)\b")


def room_timer_phrase(phrase: str) -> str | None:
    """A plain room-timer request, said any of the usual ways, normalised to "set …"; else None."""
    phrase = phrase.strip()
    for _ in range(3):
        body = TIMER_PREAMBLE.sub("", phrase).strip()
        if body.startswith(("a ", "an ")) and re.search(r"\b(?:timer|alarm)\b", body):
            body = "set " + body  # "I said a meatball timer for 10 minutes" (turn 984)
        if RELATIVE_TIMER.fullmatch(body) or DURATION_FIRST_TIMER.fullmatch(body):
            return body
        # "I'm a guest. Please set a timer for 10 minutes.": a lead-in that asks nothing of
        # its own is dropped; one that cancels, stops or adds something stays with the model.
        lead = LEADING_SENTENCE.match(body)
        if lead is None or LEAD_ASKS.search(lead["lead"]):
            return None
        phrase = lead["rest"]
    return None


TIMER_WITHOUT_DURATION = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?(?:set|start|make) "
    r"(?:a |an |the |my )?timer(?: for me)?(?: please)?"
)
TIMER_DURATION_PROMPT = "For how long should I set the timer?"
TIMER_DURATION_REPLY = re.compile(
    rf"(?:(?:i(?:'d| would) like (?:it|the timer) to run|let it run) for |for )?"
    rf"({NUMBER})\s*({UNITS})(?:,? please)?"
)
REMINDER_PREFIX = re.compile(r"remind me (.+?) to (.+)", re.IGNORECASE)
REMINDER_SUFFIX = re.compile(
    r"remind me to (.+?) ((?:at |in |on |every |tomorrow\b|tonight\b|next week\b).*)",
    re.IGNORECASE,
)
REMINDER_DELAY = re.compile(rf"in ({NUMBER}) (minutes?|hours?|days?)")

# A clock question, the whole utterance and nothing else, English and Danish. A time in
# another city or a question about opening hours asks something the clock alone cannot
# answer, and stays with the model.
TIME_QUESTION = re.compile(
    r"^(?:(?:hey|ok|okay|so)[ ,]+)?(?:(?:mycroft|jarvis|biflok)[ ,]+)?"
    r"(?:what time is it|what(?:'s| is) the time|what time do we have|have you got the time"
    r"|got the time|tell me the time|hvad er klokken|hvad tid er det)"
    r"(?: now| right now| please| then)*[?.!]*$"
)


def asked_the_time(text: str) -> bool:
    """Whether the turn asks for the clock and nothing more."""
    return TIME_QUESTION.fullmatch(" ".join(text.casefold().split())) is not None


def part_of_day(hour: int) -> str:
    """Which part of the day an hour sits in, as a clock time is said aloud."""
    if 5 <= hour < 12:
        return "in the morning"
    if 12 <= hour < 17:
        return "in the afternoon"
    if 17 <= hour < 22:
        return "in the evening"
    return "at night"


def clock_reply(now: datetime) -> str:
    """The time the way a person says it: a twelve-hour clock and the part of the day."""
    return f"It's {now.hour % 12 or 12}:{now.minute:02d} {part_of_day(now.hour)}."


house_zone = pipeline.house_zone


# Short spoken playback commands, the whole utterance and nothing else, English and Danish.
MEDIA_COMMANDS = (
    ("next", re.compile(r"(?:skip|next)(?: (?:this|the|that))?(?: (?:track|song|one|tune))?"
                        r"|spring(?: den)? over(?: (?:den|sangen|nummeret))?|n\u00e6ste(?: (?:sang|nummer))?")),
    ("previous", re.compile(r"(?:previous|last) (?:track|song)|go back(?: a| one)? (?:track|song)"
                            r"|forrige(?: (?:sang|nummer))?")),
    ("stop", re.compile(r"(?:stop|turn off|switch off|kill)(?: the)? (?:music|song|playback|audio)|music off"
                        r"|(?:turn|switch) the music off|stop playing(?: (?:the )?music)?|stop musikken")),
    ("pause", re.compile(r"pause(?: (?:the|this))?(?: (?:music|song|track))?|pause musikken|s\u00e6t musikken p\u00e5 pause")),
    ("resume", re.compile(r"(?:resume|unpause|continue)(?: (?:the|playing))?(?: (?:music|song))?|play again"
                          r"|forts\u00e6t(?: musikken)?")),
)
MEDIA_FILLER = re.compile(r"^(?:(?:hey|ok|okay)\s+)?(?:(?:mycroft|jarvis|biflok|bob|archer)\s+)?"
                          r"(?:(?:please|can you|could you)\s+)?|(?:\s+please)$")


# "Volume 20%", "set the volume to forty": a level is a number, so no model has to read it.
VOLUME = re.compile(rf"(?:(?:set|turn|put) )?(?:the )?(?:music )?volume (?:(?:up|down) )?(?:(?:to|at) )?"
                    rf"(?P<level>{NUMBER}) ?(?:%|percent)?")
# "Decrease the kitchen volume by 10%": how far to go, not where to end (19 December: it went up to 90%).
VOLUME_BY = re.compile(rf"(?P<verb>turn|decrease|lower|reduce|drop|increase|raise) (?:the )?"
                       rf"(?:(?!the |music |tv |television )(?P<before>[^\W\d][^\W\d ]*(?: [^\W\d]+){{0,2}}?) )?(?:music )?volume"
                       rf"(?: (?P<way>up|down))?(?: in (?:the )?(?P<after>[^\W\d]+(?: [^\W\d]+){{0,2}}?))?"
                       rf" by (?P<by>{NUMBER}) ?(?:%|percent)?")
VOLUME_STEPS = (
    ("up", re.compile(r"(?:louder|turn (?:the )?(?:volume|music) up|turn up the (?:volume|music)|volume up"
                      r"|(?:make|play) (?:it|the music) louder)(?: a (?:bit|little))?")),
    ("down", re.compile(r"(?:quieter|softer|turn (?:the )?(?:volume|music) down|turn down the (?:volume|music)"
                        r"|volume down|(?:make|play) (?:it|the music) (?:quieter|softer))(?: a (?:bit|little))?")),
)


def volume_command(text: str) -> dict | None:
    """The volume a short command asks for, as music.control arguments."""
    said = " ".join(re.sub(r"[.,!?]", " ", text.casefold()).split())
    said = MEDIA_FILLER.sub("", MEDIA_FILLER.sub("", said).strip()).strip()
    if match := VOLUME.fullmatch(said):
        level = number(match["level"])
        return {"action": "volume", "level": float(level) / 100} if level <= 100 else None
    if match := VOLUME_BY.fullmatch(said):
        way = match["way"] or {"turn": None, "increase": "up", "raise": "up"}.get(match["verb"], "down")
        by = number(match["by"])
        if way is None or not 0 < by <= 100:
            return None
        room = match["before"] or match["after"]
        return {"action": f"volume_{way}", "by": float(by) / 100, **({"room": room} if room else {})}
    for direction, pattern in VOLUME_STEPS:
        if pattern.fullmatch(said):
            return {"action": f"volume_{direction}"}
    return None


def media_command(text: str) -> str | None:
    """The playback action a short command asks for, or nothing for anything longer."""
    spoken_text = re.sub(r"[.,!?]", " ", text.casefold())
    spoken_text = " ".join(spoken_text.split())
    spoken_text = MEDIA_FILLER.sub("", spoken_text).strip()
    spoken_text = MEDIA_FILLER.sub("", spoken_text).strip()
    for action, pattern in MEDIA_COMMANDS:
        if pattern.fullmatch(spoken_text):
            return action
    return None


ROOM_PLAYBACK_QUESTION = re.compile(
    r"(?:what(?:'s| is) playing|what (?:song|track) is playing) (?:in )?here[?.!]?"
)


def room_playback_reply(state, turn, mode, record, started) -> str | None:
    """Answer an explicit local playback question from one fresh, matching player."""
    area = turn.area_id
    if not area or not ROOM_PLAYBACK_QUESTION.fullmatch(turn.text.strip().casefold().replace("’", "'")):
        return None
    local = [
        player for player in now_playing.current(state)
        if player.state == "playing" and player.area and player.area.casefold() == area.casefold()
    ]
    if len(local) != 1 or not local[0].title:
        return None
    stage = "route.fast.media.now_playing"
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    player = local[0]
    record(stage, started, "ok")
    return f"{player.title} by {player.artist}." if player.artist else f"{player.title}."


# "Play some relaxing jazz": plainly music, so the search starts at once. A title alone may be a
# film, a show or a game, which the model tells apart.
PLAY_MUSIC = re.compile(
    r"(?:(?:please|can you|could you)[ ,]+)*(?:play|put on)(?: me)?(?: (?:some|a bit of|a little))? "
    r"(?P<what>(?:[\w'&-]+ ){0,4}?(?:music|songs|tunes|jazz|blues|rock|pop|classical|piano|lo-?fi|hip-?hop|techno|"
    r"house music|folk|country|metal|reggae|soul|funk|ambient|christmas (?:music|songs)|playlist))"
    r"(?:,? please)?[.!?]*", re.IGNORECASE)
NOT_MUSIC = re.compile(r"\b(?:movie|film|show|episode|video|tv|game|news|podcast|sound|noise|on|in|and|then|at)\b", re.I)


def play_request(text: str) -> str | None:
    match = PLAY_MUSIC.fullmatch(" ".join(text.replace("\u2019", "'").split()))
    if match is None or NOT_MUSIC.search(match["what"]) or match["what"].casefold() in {"music", "the music"}:
        return None
    return match["what"]


async def play_reply(state, turn, mode, record, started) -> str | None:
    """Start music the words name plainly, without a model to read them."""
    what = play_request(turn.text)
    if (what is None or mode != "active" or not turn.satellite_id or not state.settings.tools_enabled
            or not pipeline.may_control_house(getattr(turn, "_principal", None), turn)):
        return None
    runtime = pipeline.runtime_for(state, turn)
    if "music.play" not in runtime.registry.tools:
        return None
    decision = await runtime.executor.invoke("music.play", {"what": what},
                                             pipeline.turn_context(state, turn), runtime.budget)
    record("route.fast.media.play", started, decision.status)
    if decision.status == "uncertain":
        return pipeline.UNCERTAIN
    data = decision.data or {}
    if data.get("outcome") in {"not_found", "unknown_room"}:
        # The model may know another name for it.
        return None
    return data.get("echo") or data.get("message") or "I couldn't reach the music just now."


async def media_reply(state, turn, mode, record, started) -> str | None:
    """Skip, pause or resume whatever is playing without asking a model."""
    action = media_command(turn.text)
    arguments = {"action": action} if action is not None else volume_command(turn.text)
    if arguments is None or not state.settings.tools_enabled:
        return None
    principal = getattr(turn, "_principal", None)
    if not pipeline.may_control_house(principal, turn):
        return None
    shown = [player for player in now_playing.current(state) if player.state in {"playing", "paused"}]
    stage = "route.fast.media." + arguments["action"]
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    runtime = pipeline.runtime_for(state, turn)
    if "music.control" not in runtime.registry.tools:
        record(stage, started, "unavailable")
        return None
    decision = await runtime.executor.invoke("music.control", arguments,
                                             pipeline.turn_context(state, turn), runtime.budget)
    record(stage, started, decision.status)
    if decision.status == "uncertain":
        return pipeline.UNCERTAIN
    data = decision.data or {}
    if data.get("outcome") == "unknown_room":
        # The model may know another name for it.
        return None
    if not shown and data.get("outcome") == "nothing_playing":
        # The cached snapshot lags a song that just started, so the players are asked first. When
        # they play nothing either, a television may: the model answers with <now_playing>.
        return None
    if echo := data.get("echo"):
        return str(echo)
    return data.get("message") or "I couldn't reach the music just now."


# A request that is one clause and no more: a script named inside a longer sentence is left to
# the model, which reads the rest of it ("turn on the TV and excuse my wife", turn 604).
ONE_CLAUSE = re.compile(r"(?<=[.!?])\s|[;\r\n]|\b(?:if|unless|until|when|or|and|except|but|then)\b", re.IGNORECASE)
SCRIPT_FAILED = {
    "refused": "Home Assistant refused to start {name}.",
    "target_forbidden": "Biflok's Home Assistant settings don't allow {name}.",
    "unreachable": "I couldn't reach Home Assistant, so {name} wasn't started.",
    "timeout": "I asked Home Assistant to start {name}, but it didn't answer in time.",
    "ha_error": "Home Assistant reported an error starting {name}.",
    "connection_unavailable": home_control.UNAVAILABLE,
}


def commanded_script(state, turn, text: str) -> list[home_scripts.Script]:
    """The exposed scripts this one-clause request switches by an on or off phrase, if the caller
    may run the house."""
    scripts = getattr(turn, "_home_scripts", None) or {}
    if not scripts or getattr(state, "db", None) is None \
            or not pipeline.may_control_house(getattr(turn, "_principal", None), turn):
        return []
    return home_scripts.commanded_scripts(text, scripts)


SWITCHED = re.compile(r"^(?:.*?\b)?(?:turn|switch|power|put)\s+(?:(on|off)\s+)?((?:the|my|our)\s+[\w' -]+?)"
                      r"(?:\s+(on|off))?(?:\s+(?:again|now|please|thanks|thank you))*$", re.I)


def switching(request: str, script: home_scripts.Script) -> str:
    """"Turning off the TV" for "Turn off the TV": the script's own name ("Cinema OFF") is the
    household's label for it. It was started, not seen to finish, so nothing says it is done."""
    if (line := home_scripts.tv_line(script)) is not None:
        return line
    match = SWITCHED.match(home_control.tidy(request).strip().rstrip(".!? "))
    if match is None or bool(match[1]) == bool(match[3]):
        return f"{script.name} started"
    thing = re.sub(r"^(?:my|our)\b", "your", match[2], flags=re.I)
    return f"Turning {(match[1] or match[3]).lower()} {thing}"


def script_outcome(decision, script: home_scripts.Script, request: str = "") -> str | None:
    if decision.status in {"applied", "duplicate"}:
        return switching(request, script) + "."
    reason = (decision.data or {}).get("reason")
    if decision.status == "unverified" and reason in SCRIPT_FAILED:
        return SCRIPT_FAILED[reason].format(name="the TV" if home_scripts.tv_line(script) else script.name)
    return None


async def script_reply(state, turn, text: str, record) -> str | home_control.Unresolved | None:
    """"Turn on the TV" runs the household's "Tv on" script before any entity is matched (turn 1913).

    Two scripts named alike go to the model, which can ask; a failure it cannot explain does too.
    It is a fast-path write, so fast_path_mode holds: "off" never looks, "shadow" only records.
    """
    mode = getattr(getattr(state, "settings", None), "fast_path_mode", "active")
    if mode == "off":
        return None
    body = home_control.tidy(text).strip().rstrip(".!?")
    if ONE_CLAUSE.search(body) or home_control.sweep_request(text) is not None \
            or home_control.room_sweep(text) is not None or home_control.room_level(text) is not None:
        return None
    named = commanded_script(state, turn, text)
    if not named:
        return None
    started = perf_counter()
    if mode == "shadow":
        record("route.fast.script", started, "observed")
        return None
    if len(named) > 1:
        record("route.fast.script", started, "ambiguous")
        return home_control.Unresolved(
            "More than one Home Assistant script matches: " + ", ".join(script.name for script in named) + ".")
    runtime = pipeline.house_runtime(state, turn, text)
    if runtime is None:
        record("route.fast.script", started, "unavailable")
        return None
    script = named[0]
    decision = await runtime.executor.invoke("ha.script", {"entity_id": script.id},
                                             pipeline.turn_context(state, turn), runtime.budget)
    record("route.fast.script", started, decision.status)
    return aloud(turn, script_outcome(decision, script, text))


async def compound_reply(state, turn, mode, record, started) -> str | None:
    """"Turn off the TV and also set the kids' nightlight to 20%" (turns 1895 and 2168): every
    clause a script or one lamp, run in order without a model. One clause the house cannot place
    sends the whole request to the model, before anything is written."""
    text = pipeline.decay_light_request(state, turn, turn.text)
    parts = home_control.compound_parts(text)
    if parts is None:
        return None
    steps: list[tuple[str, object]] = []
    for part in parts:
        named = commanded_script(state, turn, part)
        if len(named) > 1:
            return None
        if named:
            steps.append((part, named[0]))
        elif (clause := home_control.light_clause(part)) is not None:
            steps.append((part, clause))
        else:
            return None
    stage = "route.fast.house.sequence"
    clauses = [step for _, step in steps if isinstance(step, home_control.LightClause)]
    snapshot = state.bridge.read(turn.bridge_id) if turn.bridge_id else {}
    lamps = home_control.clause_lamps(state, clauses, pipeline.bound_lights(state, turn), snapshot) \
        if clauses else []
    if lamps is None:
        record(stage, started, "unplaced")
        return None
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    context = pipeline.turn_context(state, turn)
    lamp_of = dict(zip(map(id, clauses), lamps))
    said, failed, light_decisions = [], [], []
    for part, step in steps:
        runtime = pipeline.house_runtime(state, turn, part)
        if runtime is None:
            record(stage, started, "unavailable")
            return None
        if isinstance(step, home_scripts.Script):
            decision = await runtime.executor.invoke("ha.script", {"entity_id": step.id}, context, runtime.budget)
            if decision.status in {"applied", "duplicate"}:
                said.append(switching(part, step))
            else:
                failed.append(step.name)
            continue
        assert isinstance(step, home_control.LightClause)
        entity = lamp_of[id(step)]
        arguments: dict[str, object] = {"entity_id": entity, "action": step.action}
        if step.percent is not None:
            arguments["percent"] = step.percent
        decision = await runtime.executor.invoke("light_control", arguments, context, runtime.budget)
        light_decisions.append(decision)
        name = (decision.data or {}).get("name") or entity
        if decision.status not in {"applied", "duplicate"}:
            failed.append(name)
        elif step.percent is not None:
            said.append(f"{name} at {step.percent:g} percent")
        else:
            said.append(f"{name} {step.action}")
    pipeline.record_light_results(state, turn, light_decisions)
    if not said:
        record(stage, started, "failed")
        return None
    record(stage, started, "partial" if failed else "applied")
    reply = "; ".join(said)
    reply = reply[:1].upper() + reply[1:] + "."
    if failed:
        reply += f" I couldn't confirm {', '.join(failed)}."
    return reply


SWEEP_PARALLEL = 4


async def sweep_reply(state, turn, mode, record, started) -> str | None:
    """Switch every lamp on or off, or off but one room's, one checked write per lamp, without a model.

    Anything it cannot do itself returns None, so the model takes the request instead.
    """
    text = pipeline.decay_light_request(state, turn, turn.text)
    request = home_control.sweep_request(text)
    if request is None:
        return (await room_sweep_reply(state, turn, mode, record, started, text)
                or await room_level_reply(state, turn, mode, record, started, text))
    action, room = request
    stage = "route.fast.light.sweep"
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    runtime = pipeline.light_runtime(state, turn)
    if runtime is None:
        record(stage, started, "unavailable")
        return None
    snapshot = state.bridge.read(turn.bridge_id) if turn.bridge_id else {}
    plan = home_control.sweep_plan(state, room, pipeline.bound_lights(state, turn), snapshot)
    if plan is None or not plan[0]:
        record(stage, started, "unknown_room" if plan is None else "no_lamps")
        return None
    off, _ = plan
    # A lamp the snapshot already shows in that state needs no write; without one, the tool checks.
    off = [entity for entity in off if getattr(snapshot.get(entity), "state", None) != action]
    runtime = replace(runtime, budget=Budget(remaining=len(off)))
    context = pipeline.turn_context(state, turn)
    # A few lamps at a time: each write holds a database connection while Home Assistant answers.
    gate = asyncio.Semaphore(SWEEP_PARALLEL)

    async def switch(entity):
        async with gate:
            return entity, await runtime.executor.invoke(
                "light_control", {"entity_id": entity, "action": action}, context, runtime.budget)

    results = await asyncio.gather(*(switch(entity) for entity in off))
    pipeline.record_light_results(state, turn, [decision for _, decision in results])
    failed = [(decision.data or {}).get("name") or entity for entity, decision in results
              if decision.status not in {"applied", "duplicate"}]
    if off and len(failed) == len(off):
        # Nothing worked (refused, unreachable): the model may still find a way, or explain.
        record(stage, started, "failed")
        return None
    record(stage, started, "partial" if failed else "applied")
    if room is None:
        reply = f"All the lights are {action}."
        if failed:
            reply = f"I turned the lights {action}, but couldn't confirm {', '.join(failed)}."
        return reply
    reply = f"Everything is off except the {room}."
    if failed:
        reply = (f"I turned off the lights except the {room}, but couldn't confirm "
                 f"{', '.join(failed)}.")
    return reply


async def room_level_reply(state, turn, mode, record, started, text) -> str | None:
    """"Set the bedroom brightness to maximum": every lamp in one room at one level, checked,
    so the change is made by a tool and never only described (turn 542)."""
    wanted = home_control.room_level(text)
    if wanted is None:
        return None
    stage = "route.fast.light.level"
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    runtime = pipeline.light_runtime(state, turn)
    if runtime is None:
        record(stage, started, "unavailable")
        return None
    snapshot = state.bridge.read(turn.bridge_id) if turn.bridge_id else {}
    lamps, _ = home_control.room_sweep_plan(state, home_control.RoomSweep("on", wanted.room),
                                            pipeline.bound_lights(state, turn), snapshot)
    if not lamps or (wanted.single and len(lamps) != 1):
        # No lamp there, or "the kitchen light" in a room of several: the model asks which.
        record(stage, started, "no_lamps" if not lamps else "ambiguous")
        return None
    runtime = replace(runtime, budget=Budget(remaining=len(lamps)))
    context = pipeline.turn_context(state, turn)
    gate = asyncio.Semaphore(SWEEP_PARALLEL)

    async def level(entity):
        async with gate:
            return entity, await runtime.executor.invoke(
                "light_control", {"entity_id": entity, "action": "on", "percent": wanted.percent},
                context, runtime.budget)

    results = await asyncio.gather(*(level(entity) for entity in lamps))
    pipeline.record_light_results(state, turn, [decision for _, decision in results])
    failed = [(decision.data or {}).get("name") or entity for entity, decision in results
              if decision.status not in {"applied", "duplicate"}]
    if len(failed) == len(lamps):
        record(stage, started, "failed")
        return None
    record(stage, started, "partial" if failed else "applied")
    noun = "light is" if len(lamps) == 1 else "lights are"
    amount = "full brightness" if wanted.percent == 100 else f"{wanted.percent:g} percent"
    reply = f"The {wanted.room} {noun} at {amount}."
    if failed:
        reply += f" I couldn't confirm {', '.join(failed)}."
    return reply


async def room_sweep_reply(state, turn, mode, record, started, text) -> str | None:
    """"Turn on all the living room lights except the ceiling light": every lamp in one room,
    one checked write each, so a model never spends its tool budget finding them (turn 530)."""
    sweep = home_control.room_sweep(text)
    if sweep is None:
        return None
    stage = "route.fast.light.room"
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    runtime = pipeline.light_runtime(state, turn)
    if runtime is None:
        record(stage, started, "unavailable")
        return None
    snapshot = state.bridge.read(turn.bridge_id) if turn.bridge_id else {}
    lamps, kept = home_control.room_sweep_plan(state, sweep, pipeline.bound_lights(state, turn), snapshot)
    if not lamps or (sweep.kept and not kept):
        # No lamp in that room, or the one to keep out is not one of them: the model asks.
        record(stage, started, "no_lamps" if not lamps else "unknown_kept")
        return None
    pending = [entity for entity in lamps if getattr(snapshot.get(entity), "state", None) != sweep.action]
    runtime = replace(runtime, budget=Budget(remaining=len(pending)))
    context = pipeline.turn_context(state, turn)
    gate = asyncio.Semaphore(SWEEP_PARALLEL)

    async def switch(entity):
        async with gate:
            return entity, await runtime.executor.invoke(
                "light_control", {"entity_id": entity, "action": sweep.action}, context, runtime.budget)

    results = await asyncio.gather(*(switch(entity) for entity in pending))
    pipeline.record_light_results(state, turn, [decision for _, decision in results])
    failed = [(decision.data or {}).get("name") or entity for entity, decision in results
              if decision.status not in {"applied", "duplicate"}]
    if pending and len(failed) == len(pending):
        record(stage, started, "failed")
        return None
    record(stage, started, "partial" if failed else "applied")
    reply = f"The {sweep.room} lights are {sweep.action}"
    if sweep.kept:
        reply += f", except the {' and '.join(sweep.kept)}"
    reply += "."
    if failed:
        reply += f" I couldn't confirm {', '.join(failed)}."
    return reply


def reminder_arguments(text: str) -> dict | None:
    """Extract one clear time and reminder body, leaving compound requests to the model."""
    if match := REMINDER_PREFIX.fullmatch(text):
        when, body = match.groups()
    elif match := REMINDER_SUFFIX.fullmatch(text):
        body, when = match.groups()
    else:
        return None
    when = when.casefold()
    if delay := REMINDER_DELAY.fullmatch(when):
        amount = number(delay[1])
        if amount == int(amount):
            when = f"in {int(amount)} {delay[2]}"
    repeat = when if when.startswith("every ") else None
    if repeat:
        when = repeat[6:]
        if when in {"day", "weekday", "hour", "week"} or when[:1].isdigit():
            return None
    try:
        args = ReminderCreateArguments(text=body, when=when, repeat=repeat)
    except ValidationError:
        return None
    return args.model_dump(exclude_none=True)


def match_intent(state, turn) -> tuple[IntentCandidate | None, str | None]:
    catalog = state.router.catalog
    snapshot = state.bridge.read(turn.bridge_id) if turn.bridge_id else {}
    bound = set(snapshot) | set(getattr(turn, "_home_lights", ()) or ())
    if bound:
        # The lamps Home Assistant reported, by their own names, whether or not the bridge
        # shares them: the union is what the light tool is offered for.
        heard = {name: entity for name, entity in (getattr(state, "home_light_aliases", None) or {}).items()
                 if entity in bound and name not in catalog.entities}
        if heard:
            catalog = copy(catalog)
            catalog.entities = {**heard, **catalog.entities}
    persona = cast(Persona, turn.persona) if turn.persona in ("bob", "archer") else "mycroft"
    normalized = intake(RoutingInput(text=turn.text, area=turn.area_id, persona=persona), catalog)
    if MULTI.search(normalized.text):
        return None, None
    person = pipeline.scheduling_owner(state, turn)
    if person and (arguments := reminder_arguments(normalized.raw.strip().rstrip(".!?"))):
        return IntentCandidate(operation="reminder.schedule", capability="timers",
                               parameters=arguments), None
    if match := STATE.fullmatch(normalized.text):
        return IntentCandidate(operation="ha.state", capability="home_status", target=match[1]), None
    if match := CANCEL_TIMER.fullmatch(normalized.text):
        return IntentCandidate(operation="timer.cancel", capability="timers",
                               parameters={"timer_id": int(match[1])}), None
    if personal := personal_candidate(normalized.raw, catalog, person):
        return personal.candidate, personal.reason if personal.candidate is None else None
    playback = {entity_id: entity.state for entity_id, entity in snapshot.items() if entity_id.startswith("media_player.")}
    candidate = fast_candidate(normalized.text, turn.area_id, catalog, playback)
    if candidate and state.settings.fast_path_mode == "active":
        if candidate.operation == "reminder.create" or (
            candidate.operation == "timer.create" and not RELATIVE_TIMER.fullmatch(normalized.text)
        ):
            return None, None
        if candidate.target is None and candidate.operation not in {"timer.read", "timer.create"}:
            return None, None
    return candidate, None


def tool_call(candidate: IntentCandidate) -> tuple[str, dict] | str | None:
    params = candidate.parameters
    match candidate.operation:
        case "reminder.schedule":
            return "reminders.create", params
        case "ha.state" | "light.read":
            if candidate.target:
                return "ha.state", {"entity_id": candidate.target}
            return "Which entity should I check?"
        case "light.set" | "light.brightness":
            if not candidate.target:
                return "Which light should I change?"
            return "light_control", {"entity_id": candidate.target, "action": "set", **params}
        case "timer.read":
            return "timers.list", {}
        case "timer.cancel":
            if timer_id := params.get("timer_id"):
                return "timers.cancel", {"timer_id": timer_id}
            return "Which timer ID should I cancel?"
        case "timer.create" | "reminder.create":
            duration = params.get("duration_seconds")
            reminder = candidate.operation == "reminder.create"
            if type(duration) is not int or not (60 if reminder else 1) <= duration <= (604800 if reminder else 86400):
                return "Give me a relative delay in whole seconds or minutes within the supported scheduling range."
            label = params.get("label")
            if reminder:
                if not label:
                    return "What should I remind you to do?"
                return "reminders.create", {"message": label, "duration_seconds": duration}
            return "timers.start", {"label": label or "Timer", "duration_seconds": duration}
        case "timer.cancel_all":
            return "I can cancel one timer at a time. Tell me the timer ID."
        case "broadcast.request":
            text = params.get("text")
            if not isinstance(text, str) or not text.strip():
                return "What should I announce?"
            return "messaging.broadcast", {"text": text}
        case _:
            return None


LIGHT_AXES = {"color": "colour", "warmth": "its warmth"}


def next_confirmation(state, turn) -> int:
    """Which of the five light confirmations this room has reached.

    Back-to-back commands to one room are answered one after another, so the count is kept
    per satellite where there is one and per room otherwise.
    """
    room = turn.satellite_id or turn.area_id or ""
    counts = getattr(state, "light_replies", None)
    if counts is None:
        counts = {}
        state.light_replies = counts
    counts[room] = counts.get(room, 0) + 1
    return counts[room] - 1


def spoken_span(seconds: int) -> str:
    """Say a span the way a person would: "4 minutes 20 seconds", "1 hour 5 minutes"."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [(hours, "hour"), (minutes, "minute")] + ([(secs, "second")] if not hours else [])
    words = [f"{count} {unit}{'' if count == 1 else 's'}" for count, unit in parts if count]
    return " ".join(words) or "0 seconds"


def timer_name(label: str, duration: int | None = None) -> str:
    """ "the pasta timer", or "10-minute timer" for one that was never named."""
    if label and label.strip().lower() != "timer":
        return f"{label.strip()} timer"
    if duration:
        hours, rest = divmod(duration, 3600)
        if not hours and rest % 60 == 0:
            return f"{rest // 60}-minute timer"
        if hours and not rest:
            return f"{hours}-hour timer"
        return f"{spoken_span(duration)} timer"
    return "the timer"


def response_text(tool: str, decision: Decision, *, count: int = 0) -> str:
    data = decision.data or {}
    if tool == "light_control":
        name = data.get("name") or decision.target or "The light"
        if decision.status == "applied":
            reply = lights.confirmation(
                name, lights.describe(lights.State(data.get("state") == "on", data.get("percent"),
                                                  data.get("kelvin"), data.get("color")),
                                      data.get("previous_kelvin")), count)
            if dropped := data.get("dropped"):
                reply += f" It can't change {' or '.join(LIGHT_AXES.get(axis, axis) for axis in dropped)}."
            return reply
        if decision.status == "duplicate":
            return "I already handled that light change."
        # A refusal the policy made carries its reason on the decision, not in the data.
        reason = str(decision.reason or data.get("reason") or "")
        if reason == "unsupported" and data.get("requested_color"):
            return (f"{name} can't do {data['requested_color']} — "
                    f"want it {data.get('offer') or 'dim'} instead?")
        return {
            "identity_required": "I need to know who's asking to change that.",
            "writes_disabled": "I can't change lights in this conversation.",
            "target_forbidden": "Biflok's Home Assistant settings don't allow control of that light.",
            "target_unavailable": "I can't reach that light from this conversation.",
            "explicit_command_required": "I need a clearer instruction before I change a light.",
            "light_off": f"{name} is off. Say turn it on first, or give me a level.",
            "unsupported": f"{name} can't change {' or '.join(LIGHT_AXES.get(axis, axis) for axis in data.get('dropped', []))}.",
            "nothing_to_change": "Tell me how you'd like the light: a level, warmer or cooler, or a colour.",
            "light_group_forbidden": "That is a group of lights, and I can only change one light here.",
            "connection_unavailable": "I can't reach Home Assistant right now, so nothing changed.",
            "ha_refused": f"Home Assistant refused that change for {name}, so nothing changed.",
            "requested_target_mismatch": "I'm not sure which light you meant, so nothing changed.",
            "excluded_light": f"You asked me to leave {name} out, so I did.",
            "out_of_order": f"{name} would undo a later part of your request, so I left it.",
        }.get(reason, "I couldn't confirm the light change.")
    if tool == "ha.state":
        value = data.get("state")
        if decision.status == "read" and value and value not in {"unknown", "unavailable"}:
            return f"{decision.target} is {value}."
        return "I can't see a current state for that entity in the Assist snapshot."
    if decision.status == "read" and tool == "timers.list":
        timers = data.get("timers", [])
        now = datetime.now(timezone.utc)
        if not timers:
            if finished := data.get("finished"):
                ago = max(0, round((now - datetime.fromisoformat(finished["went_off_at"])).total_seconds()))
                return (f"Your {timer_name(finished['label'], finished['duration_seconds'])} went off "
                        f"{'just now' if ago < 60 else spoken_span(ago) + ' ago'}.")
            return "You don't have any timers running."
        entries = [
            f"{timer_name(item['label'])} has "
            f"{spoken_span(max(0, round((datetime.fromisoformat(item['due_at']) - now).total_seconds())))} left"
            for item in timers
        ]
        suffix = ". There are more timers running." if data.get("next_after") is not None else "."
        spoken = ", and ".join(filter(None, (", ".join(entries[:-1]), entries[-1])))
        return spoken[0].upper() + spoken[1:] + suffix
    if tool == "messaging.broadcast":
        if echo := data.get("echo"):
            return str(echo)
        if decision.status == "denied":
            return ("I need to know who is asking before I can announce to the house."
                    if decision.reason == "identity_required" else
                    "I can't announce to the whole house for this caller.")
        return "I couldn't announce that in the house."
    if decision.status == "applied":
        if tool == "timers.start":
            return f"Biflok timer {data['timer_id']} is scheduled."
        if tool == "timers.cancel":
            return f"Biflok timer {data['timer_id']} is canceled."
        return data.get("echo") or f"Biflok reminder {data['job_id']} is scheduled."
    if data.get("outcome") == "timer_not_found":
        return "I couldn't find that Biflok timer in your jobs."
    if data.get("outcome") == "already_finished":
        return "That timer has already finished."
    if decision.status == "duplicate":
        if decision.reason == "applied":
            return "Biflok already applied that request."
        if decision.reason in {"running", "uncertain"}:
            return "Biflok already tried that request. Check Jobs for its current status."
        return "Biflok already processed that request. Check Jobs for its outcome."
    if decision.status == "uncertain":
        return "I couldn't confirm that job change. Check Jobs before retrying."
    return "Scheduling is unavailable for this caller."


EXTEND_TIMER = re.compile(
    rf"add ({NUMBER})\s*({UNITS})(?: to ((?:the |my )?timer)(?: (?:number )?([1-9][0-9]{{0,18}}))?)?[.!?]?"
)
TIMER_REPLY = re.compile(r"(?:Biflok timer [a-z0-9 -]+ is scheduled|(?:Your .* timer|[^.]* timer|Timer) set for .*|I added .* to your timer)\.", re.I)


# "Actually make it ten minutes", "change the pasta timer to 12 minutes": the running timer gets a
# new time in one step. A model that cancels it and then runs out of steps leaves no timer at all.
CHANGE_TIMER = re.compile(
    rf"(?:(?:no|oh|wait|sorry|actually|please|can you|could you)[ ,]+)*(?:make|change|set|reset) "
    rf"(?P<what>it|that|(?:the |my )?(?:(?P<label>(?!an? |the |my )[a-z][a-z' -]{{0,30}}?) )?timer) (?P<to>(?:to|for|be) )?"
    rf"(?P<amount>{NUMBER})[ -]*(?P<unit>{UNITS})(?: (?:instead|please|long))*[.!?]?"
)


async def change_timer_reply(state, turn, mode, record, started) -> str | None:
    match = CHANGE_TIMER.fullmatch(turn.text.casefold().replace("\u2019", "'").strip()) if turn.satellite_id else None
    if match is None or mode != "active" or not state.settings.tools_enabled or state.db is None:
        return None
    label = match["label"]
    if match["what"] in {"it", "that"}:
        if not TIMER_REPLY.fullmatch(getattr(turn, "previous_assistant_reply", None) or ""):
            return None
    elif not re.match(r".*\b(?:change|reset|make)\b", turn.text.casefold()):
        # "Set the pasta timer for ten minutes" starts one.
        return None
    if not (owner := pipeline.scheduling_owner(state, turn) or room_timer_owner(turn)):
        return None
    seconds = number(match["amount"]) * {"h": 3600, "m": 60, "s": 1}[match["unit"][0]]
    if not 1 <= seconds <= 86400 or seconds != int(seconds):
        return None
    try:
        job, ambiguous = await JobQueue(state.db).extend_timer(
            owner, int(seconds), timer_id=None, satellite=turn.satellite_id, area=turn.area_id,
            restart=True, label=label)
    except SQLAlchemyError:
        record("route.fast.timer.change", started, "error")
        return "I couldn't confirm the timer update. Check your timers before trying again."
    if ambiguous or job is None:
        # Several timers, or none: the model reads the list and asks.
        record("route.fast.timer.change", started, "ambiguous" if ambiguous else "none")
        return None
    record("route.fast.timer.change", started, "applied")
    return timer_started(job.message, int(seconds))


# "Cancel it" right after a timer was set, or "cancel the timer": the only one running needs no ID.
CANCEL_THE_TIMER = re.compile(r"(?:(?:actually|no|ok|okay|please|can you)[ ,]+)*(?:cancel|stop|delete|remove) "
                              r"(?P<what>it|that|that timer|(?:the |my )?timer)(?:,? please)?[.!?]*")
TIMER_TALK = re.compile(r"\btimer\b", re.I)


def timers_spoken_of(timers: list[dict], previous: str | None) -> list[dict]:
    """The timers the reply just before this turn was about, by the name it gave them."""
    def named(item: dict) -> bool:
        label = str(item.get("label") or "timer").strip()
        name = r"(?:^|\bthe )timer" if label.casefold() == "timer" else rf"(?<![\w-]){re.escape(label)} timer"
        return re.search(rf"{name}\b", previous or "", re.I) is not None

    return [item for item in timers if named(item)]


async def cancel_timer_reply(state, turn, mode, record, started) -> str | None:
    match = CANCEL_THE_TIMER.fullmatch(turn.text.casefold().strip()) if turn.satellite_id else None
    if match is None or mode != "active" or not state.settings.tools_enabled or state.db is None:
        return None
    if match["what"] in {"it", "that"} and not TIMER_TALK.search(getattr(turn, "previous_assistant_reply", None) or ""):
        return None
    runtime = pipeline.runtime_for(state, turn)
    if not {"timers.list", "timers.cancel"} <= set(runtime.registry.tools):
        return None
    context = pipeline.turn_context(state, turn)
    listed = await runtime.executor.invoke("timers.list", {}, context, runtime.budget)
    timers = (listed.data or {}).get("timers") or []
    if match["what"] in {"it", "that"} or len(timers) > 1:
        # "It" is the timer just named: with that one gone, the only timer left is somebody
        # else's rice pudding, which nobody asked to cancel.
        timers = timers_spoken_of(timers, getattr(turn, "previous_assistant_reply", None))
    if len(timers) != 1:
        # None or several: the model says so, or asks which.
        return None
    decision = await runtime.executor.invoke("timers.cancel", {"timer_id": timers[0]["timer_id"]}, context,
                                             runtime.budget)
    record("route.fast.timer.cancel", started, decision.status)
    if decision.status == "uncertain":
        return pipeline.UNCERTAIN
    if decision.status not in {"applied", "duplicate"}:
        return None
    label = str(timers[0].get("label") or "Timer")
    return "Timer cancelled." if label.casefold() == "timer" else f"{label[:1].upper()}{label[1:]} timer cancelled."


# "Also add pecan nuts, please." and "Take it back off again." just after something went on the
# shopping list. Neither names the list, so the first was answered without a write (turns 2318 and
# 2319) and the second, said at another speaker, was taken for the room talking (turn 2271).
ALSO_ADD = re.compile(
    r"(?:(?:and|oh|ok|okay|please|then|yes)[ ,]+)*(?:also[ ,]+(?:please )?add|add)[ ,]+(?P<item>.+?)"
    r"(?P<too>[ ,]+(?:too|as well|also))?(?:,? please)?[.!]*", re.IGNORECASE)
TAKE_BACK = re.compile(
    r"(?:(?:oh|no|wait|sorry|actually|ok|okay|please)[ ,]+)*(?:"
    r"take (?:it|that|them|those)(?: back)? off(?: again)?"
    r"|(?:take|remove|delete) (?:it|that|them|those)(?: back)?(?: again)? (?:from|off|off of) "
    r"(?:the |my |our )?(?:shopping |grocery )?list(?: again)?"
    r")(?:,? please)?[.!]*", re.IGNORECASE)
NOT_AN_ITEM = re.compile(
    r"\b(?:timer|alarm|reminder|remind|calendar|appointment|event|meeting|note|minutes?|hours?|seconds?|light|"
    r"lamp|list|playlist|queue|song|to|it|that|this|them|those|if|when|me)\b|\d+ ?(?:plus|\+)", re.IGNORECASE)


def shopping_followup(text: str) -> tuple[str, tuple[str, ...]] | None:
    """("add", items) or ("remove", ()) for words that carry on with the shopping list."""
    said = " ".join(text.split())
    if TAKE_BACK.fullmatch(said):
        return "remove", ()
    match = ALSO_ADD.fullmatch(said)
    if match is None or NOT_AN_ITEM.search(match["item"]) or re.search(r"[.!?;:]", match["item"]):
        return None
    items = tuple(item for part in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", match["item"], flags=re.IGNORECASE)
                  if (item := part.strip()))
    return ("add", items) if items and all(len(item.split()) <= 5 for item in items) and len(items) <= 10 else None


async def shopping_followup_reply(state, turn, mode, record, started) -> str | None:
    change = recent_addition(state)
    if change is None or mode != "active" or not state.settings.tools_enabled:
        return None
    if (asked := shopping_followup(turn.text)) is None:
        return None
    action, items = asked
    items = items or (change.item,)
    runtime = pipeline.runtime_for(state, turn)
    if f"lists.{action}" not in runtime.registry.tools:
        return None
    context = pipeline.turn_context(state, turn)
    done = []
    for item in items:
        decision = await runtime.executor.invoke(
            f"lists.{action}", {"list": "shopping", "item": item}, context, runtime.budget)
        if decision.status not in {"applied", "duplicate"}:
            break
        done.append(item)
    record(f"route.fast.lists.{action}", started, "applied" if len(done) == len(items) else decision.status)
    if not done:
        if decision.status == "uncertain":
            return pipeline.UNCERTAIN
        return (f"I couldn't add {items[0]} to the shopping list." if action == "add" else
                f"I couldn't take {items[0]} off the shopping list.")
    said = " and ".join(filter(None, (", ".join(done[:-1]), done[-1])))
    reply = f"Added {said}." if action == "add" else f"{said[:1].upper()}{said[1:]} is off the shopping list."
    if len(done) < len(items):
        reply += f" I couldn't add {items[len(done)]}."
    return reply


# "Thanks" right after a reply is manners, not a request.
THANKS = re.compile(r"(?:(?:ok|okay|great|perfect|nice|cool|awesome|lovely)[ ,]+)?(?:thanks|thank you|cheers|tak)"
                    r"(?: (?:a lot|so much|very much|you|for that|buddy|mate|bob|archer|biflok|mycroft))*[.! ]*", re.I)
WELCOMES = ("You're welcome.", "Any time.", "No problem.", "Sure thing.")


def thanks_reply(turn) -> str | None:
    previous = getattr(turn, "previous_assistant_reply", None)
    if not turn.satellite_id or not previous or not THANKS.fullmatch(turn.text.strip()):
        return None
    return WELCOMES[len(previous) % len(WELCOMES)]


def closing_reply(turn) -> str | None:
    """The goodbye to "that's all", when it follows an answer in this room.

    It came through the open microphone, it talked over the answer, or the answer asked nothing.
    A model told that its answer was cut off says that answer again (turn 2803). After a
    question the same words may be the answer to it, and those the model reads.
    """
    said = turn.text.strip()
    if not followup_window.CLOSING.fullmatch(said):
        return None
    previous = (getattr(turn, "previous_assistant_reply", None) or "").strip()
    if (getattr(turn, "_window", None) is None and getattr(turn, "_cut", None) is None
            and (not turn.satellite_id or not previous or previous.endswith("?"))):
        return None
    if re.search(r"\bgood ?night\b", said, re.I):
        return "Good night."
    if re.search(r"\bbye\b", said, re.I):
        return "Bye."
    return "Any time." if re.search(r"\bthank", said, re.I) else "Okay."


async def extend_timer_reply(state, turn, mode, record, started) -> str | None:
    if not turn.satellite_id or not (match := EXTEND_TIMER.fullmatch(turn.text.casefold().strip())):
        return None
    amount, unit, named, spoken_id = match.groups()
    if not named and not TIMER_REPLY.fullmatch(getattr(turn, "previous_assistant_reply", None) or ""):
        return None
    seconds = number(amount) * {"h": 3600, "m": 60, "s": 1}[unit[0]]
    timer_id = int(spoken_id) if spoken_id else None
    if mode == "shadow":
        record("route.fast.timer.extend", started, "observed")
        return None
    if not state.settings.tools_enabled:
        return "Scheduling is switched off."
    if not (owner := pipeline.scheduling_owner(state, turn) or room_timer_owner(turn)):
        return pipeline.IDENTITY_REPLY
    if not 1 <= seconds <= 86400 or seconds != int(seconds) or (timer_id and timer_id > 2**63 - 1):
        return "Give me a whole number of seconds or minutes, up to one day, and a valid timer number."
    if state.db is None:
        return "I couldn't reach your timers just now."
    try:
        job, ambiguous = await JobQueue(state.db).extend_timer(
            owner, int(seconds), timer_id=timer_id, satellite=turn.satellite_id, area=turn.area_id,
        )
    except SQLAlchemyError:
        record("route.fast.timer.extend", started, "error")
        return "I couldn't confirm the timer update. Check your timers before trying again."
    if ambiguous:
        return "Which timer should I extend? Say the time to add and the timer number."
    if job is None:
        return "I couldn't find a running timer to extend."
    record("route.fast.timer.extend", started, "applied")
    return f"I added {amount if amount[0].isdigit() else number(amount)} {unit} to your timer."


async def acknowledge_reminder(
    state, turn, phrase: spoken.Phrase, mode: str, record, started: float,
) -> str | None:
    """Answer a spoken snooze, done or repeat from the jobs table, not from RecentTurns.

    The worker speaks a reminder in its own process, so the API never sees that
    delivery in memory. Scheduling is not device control either, so the
    acknowledgement goes straight to JobQueue and works with tools switched off.
    """
    stage = "route.fast.reminder.ack"
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    person = pipeline.scheduling_owner(state, turn)
    if person is None or state.db is None:
        record(stage, started, "identity_required" if person is None else "unavailable")
        return None
    try:
        answer = await spoken.acknowledge(state.db, turn, phrase, person)
    except SQLAlchemyError:
        # The turn keeps going rather than failing a voice request on a busy database.
        record(stage, started, "error")
        return None
    record(stage, started, answer.outcome)
    return answer.reply


# What somebody says to a room timer that just went off and is still asking to be heard,
# read the way spoken.normalise reads it (no apostrophes or punctuation).
ROOM_TIMER_ACK = re.compile(
    r"^(?:(?:ok(?:ay)?|yes|yeah|thanks|thank you)\s+)?(?:"
    r"stop(?: it| that)?(?: please)?|stop (?:the )?(?:timer|alarm)(?: please)?|"
    r"turn (?:it|the (?:timer|alarm)) off|turn off (?:the )?(?:timer|alarm)|(?:timer|alarm) off|"
    r"(?:i )?got it|(?:i )?heard (?:it|you)|ok(?:ay)?|thanks|thank you|confirmed|done|"
    r"(?:the )?timer(?: is)? done)(?:\s+(?:thanks|thank you))?$"
)
ROOM_TIMER_ACK_REPLY = "Okay, timer stopped."
# Words that say which alarm is meant. Without them "stop" or "thanks" may be for the music or a
# reminder, so they answer a timer only while it is still asking to be heard.
ROOM_TIMER_NAMED = re.compile(r"\b(?:timer|alarm)\b")


async def acknowledge_room_timer(state, turn, mode: str, record, started: float) -> str | None:
    """Answer "stop" or "got it" for a room timer that went off at this speaker.

    The room's timer belongs to whoever stands there, so it needs no scheduling owner
    (turns 1741, 1742); a turn with nothing to answer falls through untouched.
    """
    said = spoken.normalise(turn.text)
    if not (turn.satellite_id and ROOM_TIMER_ACK.fullmatch(said)):
        return None
    if room_timer_owner(turn) is None and pipeline.scheduling_owner(state, turn) is None:
        return None
    stage = "route.fast.timer.ack"
    if state.db is None:
        return None
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    try:
        job = await JobQueue(state.db).acknowledge_room_timer(
            turn.satellite_id, named=bool(ROOM_TIMER_NAMED.search(said)))
    except SQLAlchemyError:
        record(stage, started, "error")
        return None
    if job is None:
        return None
    record(stage, started, "acknowledged")
    return ROOM_TIMER_ACK_REPLY


def aloud(turn, reply: str | None) -> str | None:
    """A reply a satellite will speak, with its numbers said the way a voice says them."""
    return speech_format.numbers(reply) if reply and getattr(turn, "satellite_id", None) else reply


ROOM_TIMER_FOLLOWUP_SECONDS = 30


def room_timer_owner(turn) -> str | None:
    return pipeline.room_timer_owner(turn)


def room_timer_question(state, turn, *, attempt: int = 0, consume: bool = True) -> int:
    conversation = getattr(turn, "conversation_id", None)
    if not conversation or not turn.satellite_id:
        return 0
    pending = getattr(state, "room_timer_questions", None)
    if pending is None:
        pending = state.room_timer_questions = {}
    key = turn.satellite_id, conversation
    now = perf_counter()
    if attempt:
        if len(pending) >= 128:
            pending.pop(next(iter(pending)))
        pending[key] = (now + ROOM_TIMER_FOLLOWUP_SECONDS, attempt)
        return attempt
    deadline, attempt = pending.pop(key, (0, 0)) if consume else pending.get(key, (0, 0))
    return attempt if deadline > now else 0


def duration_with_extra_sentence(text: str) -> bool:
    """Detect a duration followed by a separate sentence, without treating it as a command."""
    parts = re.split(r"[.!?]\s+", text.strip(), maxsplit=1)
    return (
        len(parts) == 2 and bool(parts[1].strip())
        and TIMER_DURATION_REPLY.fullmatch(parts[0].casefold().replace("’", "'")) is not None
    )


def room_timer_duration_pending(state, turn) -> bool:
    return bool(room_timer_question(state, turn, consume=False)) and (
        timer_duration_followup(turn, room_window=True) is not None or duration_with_extra_sentence(turn.text)
    )


def timer_started(label: str, duration: int) -> str:
    subject = "Timer" if label.casefold() == "timer" else f"{label[:1].upper()}{label[1:]} timer"
    return f"{subject} set for {spoken_span(duration)}."


async def start_room_timer(state, turn, owner: str, arguments: dict, record, started: float) -> str:
    label = arguments["label"]
    seconds = arguments["duration_seconds"]
    if state.db is None:
        return "I couldn't reach the room timer just now."
    try:
        job, created = await JobQueue(state.db).create(owner, NewJob(
            kind="timer", message=label, due_at=datetime.now(timezone.utc) + timedelta(seconds=seconds),
            idempotency_key=turn.turn_id, origin_satellite=turn.satellite_id, origin_area=turn.area_id,
        ))
    except (JobConflict, SQLAlchemyError):
        record("route.fast.timer.create", started, "uncertain")
        return "I couldn't confirm the timer. Check if it's running before trying again."
    record("route.fast.timer.create", started, "applied" if created else "duplicate")
    return timer_started(job.message, seconds)


def timer_duration_followup(turn, *, room_window: bool = False) -> IntentCandidate | None:
    if not turn.satellite_id:
        return None
    if not room_window:
        if getattr(turn, "previous_assistant_reply", None) != TIMER_DURATION_PROMPT:
            return None
        history = getattr(turn, "history", ())
        if len(history) < 2:
            return None
        request, reply = history[-2:]
        if (request.role != "user" or reply.role != "assistant" or reply.content != TIMER_DURATION_PROMPT
                or not TIMER_WITHOUT_DURATION.fullmatch(request.content.casefold().strip().rstrip(".!?"))):
            return None
    match = TIMER_DURATION_REPLY.fullmatch(turn.text.casefold().replace("’", "'").strip().rstrip(".!?"))
    if not match:
        return None
    amount, unit = match.groups()
    seconds = number(amount) * {"h": 3600, "m": 60, "s": 1}[unit[0]]
    duration = int(seconds) if seconds == int(seconds) else float(seconds)
    return IntentCandidate(operation="timer.create", capability="timers",
                           parameters={"duration_seconds": duration})


async def person_message_reply(state, turn, mode, record, started) -> str | None:
    """Send "text my wife, ..." to that person as dictated, without waiting for a model (turn 3234)."""
    request = person_message.parse(turn.text)
    if request is None or not state.settings.tools_enabled or getattr(state, "db", None) is None:
        return None
    stage = "route.fast.message.send"
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    sender = pipeline.scheduling_owner(state, turn)
    try:
        people = await person_message.household(state.db)
    except SQLAlchemyError:
        record(stage, started, "error")
        return None
    person = person_message.find(request.recipient, people, sender or "")
    if sender is None:
        # A shared room and a profile that forbids it have their own answers further on.
        if turn.satellite_id and (person is not None or request.recipient.casefold() in person_message.SPOUSE) \
                and getattr(getattr(turn, "_principal", None), "person_key", None) is None:
            record(stage, started, "identity_required")
            return pipeline.IDENTITY_REPLY
        return None
    if person is None or person.key == sender:
        record(stage, started, "target_unresolved")
        return None
    if request.retracted:
        record(stage, started, "retracted")
        return "Okay, not sending it."
    if len(request.body) > MAX_TEXT:
        return None
    runtime = pipeline.runtime_for(state, turn)
    if "messaging.send" not in runtime.registry.tools:
        return None
    decision = await runtime.executor.invoke(
        "messaging.send", {"person": person.key, "text": request.body},
        pipeline.turn_context(state, turn), runtime.budget)
    record(stage, started, decision.status)
    return (decision.data or {}).get("echo") or (
        f"I couldn't confirm the message to {person.name}. Check before sending it again.")


async def respond(state, turn, record) -> str | None:
    mode = state.settings.fast_path_mode
    started = perf_counter()
    # A plain sum has one answer, and a model asked it may guess instead of calculating; a
    # clock has one answer too. Neither acts on anything, so both answer whatever
    # fast_path_mode says; every other intent, and device control above all, waits for it.
    if (total := arithmetic.reply(turn.text, previous=arithmetic.recalled(turn.satellite_id),
                                  source=turn.satellite_id)) is not None:
        record("route.fast.arithmetic", started, "ok")
        return total
    if (later := arithmetic.clock_sum(turn.text)) is not None:
        record("route.fast.arithmetic", started, "clock")
        return aloud(turn, later)
    if asked_the_time(turn.text):
        record("route.fast.time", started, "ok")
        return aloud(turn, clock_reply(datetime.now(house_zone(state))))
    if mode == "off":
        return None
    if (welcome := thanks_reply(turn)) is not None:
        record("route.fast.thanks", started, "ok")
        return aloud(turn, welcome)
    if (goodbye := closing_reply(turn)) is not None:
        record("route.fast.closing", started, "ok")
        return aloud(turn, goodbye)
    if (changed := await change_timer_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, changed)
    if (cancelled := await cancel_timer_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, cancelled)
    if (extension := await extend_timer_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, extension)
    if (listed := await shopping_followup_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, listed)
    if (stopped := await acknowledge_room_timer(state, turn, mode, record, started)) is not None:
        return stopped
    if (phrase := spoken.parse(turn.text)) is not None:
        return aloud(turn, await acknowledge_reminder(state, turn, phrase, mode, record, started))
    # A sentence that states a rule never reaches the router: it is kept as written and
    # answered in one line, so it works with tools switched off and without a model.
    if (captured := await capture.reply(state, turn, mode, record, started)) is not None:
        return captured
    if (texted := await person_message_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, texted)
    if (playing := room_playback_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, playing)
    if (music := await play_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, music)
    if (media := await media_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, media)
    if (sequence := await compound_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, sequence)
    if (sweep := await sweep_reply(state, turn, mode, record, started)) is not None:
        return aloud(turn, sweep)
    if climate.question(turn.text) is not None:
        # A reading has one answer in the house's own sensors (turns 419, 423, 427).
        if mode == "shadow":
            record("route.fast.climate", started, "observed")
        elif (reading := await climate.reply(state, turn.text)) is not None:
            record("route.fast.climate", started, "ok")
            return aloud(turn, reading)
        else:
            record("route.fast.climate", started, "unplaced")
    # A person the house knows keeps their own timers; the room's are for everyone else.
    room_owner = (room_timer_owner(turn) if mode == "active" and turn.satellite_id
                  and pipeline.scheduling_owner(state, turn) is None else None)
    pending_duration = room_timer_question(state, turn) if turn.satellite_id else False
    room_window = bool(pending_duration)
    phrase = turn.text.casefold().strip()
    if mode == "active" and turn.satellite_id and TIMER_WITHOUT_DURATION.fullmatch(phrase.rstrip(".!?")):
        if not state.settings.tools_enabled:
            return "Scheduling is switched off."
        if not room_owner and not pipeline.scheduling_owner(state, turn):
            return pipeline.IDENTITY_REPLY
        room_timer_question(state, turn, attempt=1)
        record("route.fast.timer.clarify", started, "duration")
        return TIMER_DURATION_PROMPT
    if mode == "active" and pending_duration and duration_with_extra_sentence(turn.text):
        record("route.fast.timer.clarify", started, "extra_speech")
        if pending_duration == 1:
            room_timer_question(state, turn, attempt=2)
            return "I heard some extra words. How long should I set the timer for?"
        return "I couldn't make out the duration. Please start again with the full timer request."
    candidate = timer_duration_followup(turn, room_window=room_window)
    if candidate is None and room_owner and (room_phrase := room_timer_phrase(phrase)):
        candidate = IntentCandidate(operation="timer.create", capability="timers",
                                    parameters=timer_parameters(room_phrase))
    if candidate is not None:
        if not room_owner and not pipeline.scheduling_owner(state, turn):
            return pipeline.IDENTITY_REPLY if mode == "active" else None
        withheld = None
    else:
        candidate, withheld = match_intent(state, turn)
    if candidate is None and withheld is None:
        record("route.fast", started, "no_match")
        return None

    stage = "route.fast." + (candidate.operation if candidate else "withheld")
    if mode == "shadow":
        record(stage, started, "observed")
        return None
    if candidate is None:
        record(stage, started, "fallback")
        return None
    if candidate.operation in {"light.turn_on", "light.turn_off"} and state.settings.tools_enabled:
        record(stage, started, "deferred_to_tools")
        return None
    action = tool_call(candidate)
    if action is None:
        # No deterministic adapter exists for this intent. Let the normal turn
        # (tools, MCP or the model) handle it instead of refusing.
        record(stage, started, "unsupported")
        return None
    if isinstance(action, str):
        record(stage, started, "unavailable")
        return aloud(turn, action)

    tool, arguments = action
    if tool == "light_control":
        # A level is decided by the house, not the model, so the narrow light runtime is
        # enough and the turn never waits for a provider that is not needed.
        runtime = pipeline.light_runtime(state, turn)
        if runtime is None:
            # No bound light here; the conversation may still reach it another way.
            record(stage, started, "unavailable")
            return None
    elif tool != "ha.state" and not state.settings.tools_enabled:
        record(stage, started, "tools_disabled")
        return ("Announcements are switched off in this Biflok deployment."
                if tool == "messaging.broadcast" else
                "Scheduling is switched off in this Biflok deployment.")
    else:
        if room_owner and tool == "timers.start":
            return aloud(turn, await start_room_timer(state, turn, room_owner, arguments, record, started))
        runtime = pipeline.runtime_for(state, turn)
    decision = await runtime.executor.invoke(tool, arguments, pipeline.turn_context(state, turn), runtime.budget)
    record(stage, started, decision.status)
    if tool == "light_control":
        pipeline.record_light_results(state, turn, [decision])
    if tool == "timers.list" and decision.status == "read" and turn.satellite_id and "timers" not in turn.text.casefold():
        # "How long is left?" right after the rice timer was set is about the rice.
        data = decision.data or {}
        if spoken_of := timers_spoken_of(data.get("timers") or [], getattr(turn, "previous_assistant_reply", None)):
            decision = decision.model_copy(update={"data": data | {"timers": spoken_of, "next_after": None}})
    if tool == "timers.start" and decision.status == "applied":
        return aloud(turn, timer_started(arguments["label"], arguments["duration_seconds"]))
    count = next_confirmation(state, turn) if tool == "light_control" and decision.status == "applied" else 0
    return aloud(turn, response_text(tool, decision, count=count))
