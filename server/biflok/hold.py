"""Hold updates: what the person hears or reads while a turn runs long.

A turn says nothing while it works. Only when no reply has started after the saved
``hold_after_seconds`` (T) does one brief update go out, naming what is being done: the
tool the turn is running, from the tool-call stage, or one sentence the model writes
("Checking the forecast for you, give me just a second here."). Later updates come
further apart, at T, 3T, 6T, 10T…, and never while the last one is still being spoken.
An update is dropped if the reply arrives first, and once one has been given the next
model round is told so, so the reply can pick up from it ("There we go…"). An update
due while the model is already writing the reply waits :data:`HOLD_REPLY_GRACE_SECONDS`
for it, at most :data:`HOLD_REPLY_DEFERRALS` times, so it does not talk over the answer
(turn 1974). Updates are fixed or tool lines unless the backend has room to spare: a
model-written update must never queue beside the answer it is describing (turn 1591).

A voice turn that is still working at ``handoff_after_seconds`` says it will get back
to the person and carries on in the background; the note then asks the reply to name
what it is about, since it arrives later on its own.

Spoken updates are sent as their own utterance (see :data:`UTTERANCE_BREAK`), so one is
heard as soon as it is written rather than when the words after it arrive.

A person who says "never mind" or "stop" at the satellite that is still working cancels
the turn it belongs to (see :class:`Turns`) and hears :data:`CANCEL_REPLY` instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import asyncio
import json
import re
from time import perf_counter
from typing import TYPE_CHECKING
from uuid import UUID

from . import llm

if TYPE_CHECKING:
    from .delegation import Delegation

TIMEOUT_SECONDS = 2.5
MAX_TOKENS = 60
# A reply the model has started writing is usually a second or two from done: an update
# due then waits this long for it instead of interrupting it (turn 1974), at most this often.
HOLD_REPLY_GRACE_SECONDS = 2.0
HOLD_REPLY_DEFERRALS = 2
# A model-written update spends a backend slot. Below this many streams, or with fewer than
# two slots free, the update is a fixed line, so the answer never waits behind it (turn 1591).
HOLD_MODEL_MIN_STREAMS = 4
HOLD_MODEL_FREE_SLOTS = 2
# Assist only starts streaming TTS past 60 characters, so a shorter spoken update is never
# heard. Each line in the pool is a whole sentence that names the work, so the threshold is
# met by what the person hears rather than by an apology on the end.
MIN_SPOKEN = 61
MAX_SPOKEN = 160
# A spoken update says what is being done, not that the person should be patient. The topics
# are matched against the tool call in flight and the words of the request, so the line fits
# the work even before the first tool call is made.
SPOKEN_LINES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("web_search", "search"), "Searching the web for that now, give me a moment to find it for you."),
    (("web.fetch", "web", "browser", "page", "link"),
     "Reading through that page for you now, one moment please while I look."),
    (("weather", "forecast", "rain"), "Checking the forecast for you now, give me just a second here."),
    (("news", "headlines"), "Pulling up the latest news on that for you, one moment please."),
    (("mail", "email", "emails", "inbox"), "Reading through your mail for that now, give me a moment to look."),
    (("calendar", "appointment", "appointments", "meeting", "meetings"),
     "Looking through your calendar for that now, one moment please."),
    (("reminders", "reminder", "timers", "timer"),
     "Sorting out your reminders for that now, give me just a moment."),
    (("lists", "list", "shopping"), "Checking through your shopping lists for that, one moment please."),
    (("packages", "package", "parcel", "parcels"),
     "Tracking that parcel down for you now, one moment please while I look."),
    (("music", "song", "songs", "spotify"), "Getting the music sorted out for you now, give me just a moment."),
    (("ha", "light", "lights", "lamp", "lamps", "thermostat"),
     "Sorting the house out for you now, give me just a moment please."),
    (("hf", "model", "models"), "Looking up the latest models for you now, give me one moment please."),
    (("units", "convert", "conversion"), "Working out that conversion for you, give me just a second now."),
    (("date", "time", "day", "weekday"), "Working out the date for you now, give me just a moment please."),
    (("calculator", "math", "maths", "sum"), "Working that sum out for you now, give me just a moment please."),
    (("memory", "remember", "memories"), "Looking back through what I know, give me just a moment please."),
    (("watches", "watch", "monitor"), "Checking on that watch for you now, give me just a moment please."),
    (("messaging", "broadcast", "announce"),
     "Getting that message out for you now, give me just a moment please."),
    ((), "Working on that for you now, I'll have an answer in a moment."),
    ((), "Just a moment please, I'm looking into that for you right now."),
)
# Said the moment a look-up is accepted, before any model has answered: short, true whatever
# the answer turns out to be, and always the same words, so the speech server can keep them
# ready as audio. Each is at least 20 characters, the least OmniVoice starts speaking on.
# Topics are the router's capabilities, then its experts. What is missing here says nothing:
# device commands, music, timers, lists and small talk are done, not looked up.
ACKNOWLEDGEMENTS: dict[str, dict[str, str]] = {
    "en": {
        "weather": "Checking the forecast.",
        "calendar": "Checking the calendar.",
        "research": "Let me look that up.",
        "history": "Let me look back at that.",
        "nutrition": "Let me check that for you.",
        "generalist": "Let me think about that.",
    },
    "da": {
        "weather": "Jeg tjekker lige vejret.",
        "calendar": "Jeg tjekker lige kalenderen.",
        "research": "Det slår jeg lige op.",
        "history": "Jeg kigger lige tilbage.",
        "nutrition": "Det tjekker jeg lige for dig.",
        "generalist": "Det tænker jeg lige over.",
    },
}
# Work the person asked to have done: saying "let me look that up" about it would be wrong.
UNACKNOWLEDGED = frozenset({"lists", "timers", "notes", "messaging", "watches", "memory", "chitchat"})
ACKNOWLEDGED_CONTEXT = (
    "\n\nThe person has already heard a short spoken acknowledgement. Start directly with the answer: "
    "no opening such as \"Let me check\" or \"Sure\"."
)
WORD = re.compile(r"[a-z0-9_]+")
# Speech runs at roughly this many characters a second; a new update waits for the last.
# Measured on the console voice: 110 characters came back as 11 seconds of audio.
SPOKEN_CHARS_PER_SECOND = 10
SPOKEN_GAP_SECONDS = 2.0
# A hold update is a whole utterance, not the start of a longer reply. The voice pipeline
# speaks nothing until its sentence splitter sees what follows the full stop, so an update
# followed by silence would be held back until the answer began, and then it and every
# later one would play together. A blank line ends the utterance outright.
UTTERANCE_BREAK = "\n\n"
ARGUMENTS_CHARS = 200
QUOTES = "\"'“”‘’"
CANCEL_REPLY = "Stopped."
# A cancel command is the whole utterance, not a word in a longer request: "stop the music"
# and "cancel my meeting" name something to act on and are left to the router.
CANCEL_COMMAND = re.compile(
    r"(?:(?:ok|okay|oh|ah|no|hey|mycroft|please|now|then)[ .,!]+)*"
    r"(?:never ?mind|forget (?:it|that)|stop(?: (?:it|that))?|cancel(?: (?:that|it|the rest))?"
    r"|that(?:'s| is) enough)"
    r"(?:[ .,!]+(?:then|now|please|thanks|thank you|okay|ok|no|mycroft))*"
)
HANDOFF_FALLBACK = ("This is taking longer than I expected, so I'll keep working on it "
                    "and let you know as soon as I'm done.")
DELEGATION_FALLBACK = "I'm still checking the details and will have an answer when those checks finish."


@dataclass
class Activity:
    """What the turn is doing right now, as the hold prompt and the final note read it."""

    request: str
    voice: bool = False
    tools: list[dict] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    spoken: list[str] = field(default_factory=list)
    noted: int = 0
    handed_off: bool = False
    handoff_noted: bool = False
    log: list[dict] = field(default_factory=list)
    delegation: Delegation | None = None
    # Monotonic time the model began writing a round with no tool call, i.e. the reply itself;
    # None while it is choosing or running tools.
    reply_writing_since: float | None = None
    # Set by the model stream (llm.Liveness, time.monotonic()): when the last chunk of any
    # kind, reasoning included, arrived, so a silent but thinking model reads as working.
    model_alive_at: float | None = None

    def working_on(self, calls) -> None:
        self.reply_writing_since = None
        self.tools = [{"name": call.function.name or "",
                       "arguments": (call.function.arguments or "")[:ARGUMENTS_CHARS]} for call in calls]

    def note(self) -> str | None:
        """The instruction for the next model round, once per newly given update."""
        notes = []
        if self.handed_off and not self.handoff_noted:
            self.handoff_noted = True
            notes.append(
                "\n\nThe person was told you would keep working and get back to them, so your answer "
                "arrives later on its own. Start by naming what it is about (for example \"About the "
                "invoices you asked for: …\"), then answer. Do not ask a question at the end."
            )
        if len(self.spoken) > self.noted:
            self.noted = len(self.spoken)
            for entry in self.log:
                if entry.get("played"):
                    entry["noted"] = True
            if not self.handed_off:
                said = " ".join(self.spoken)
                notes.append(
                    "\n\nWhile you worked, the person already got this update from you: "
                    f"\"{said}\". Do not repeat it. Open your answer with a brief, natural acknowledgement "
                    "that the wait is over (for example \"There we go,\" or \"Found it,\") and then answer."
                )
        return "".join(notes) or None


def acknowledgement(expert: str | None, capabilities, language: str | None) -> str | None:
    """The line for a turn the router accepted as a look-up, or None when it should just act."""
    lines = ACKNOWLEDGEMENTS.get((language or "en").lower().replace("_", "-").split("-")[0])
    named = set(capabilities or ())
    if lines is None or expert in {None, "home", "media", "chat"} or named & UNACKNOWLEDGED:
        return None
    return next((line for topic, line in lines.items() if topic in named or topic == expert), None)


def utterance(text: str) -> str:
    """A spoken update as it is sent: closed off, and long enough for Assist to start on it.

    Assist counts spaces towards the length it waits for; the speech server drops them.
    """
    return text.ljust(MIN_SPOKEN) + UTTERANCE_BREAK


def speaking_seconds(text: str | None, voice: bool) -> float:
    """Roughly how long saying this text aloud takes, so the next one can wait for it."""
    if not (voice and text):
        return 0.0
    return len(text) / SPOKEN_CHARS_PER_SECOND + SPOKEN_GAP_SECONDS


def next_gap(hold_after: float, given: int, last_text: str | None, voice: bool) -> float:
    """Seconds from one update to the next: T, 2T, 3T… and never over the last one spoken."""
    return max(hold_after * (given + 1), speaking_seconds(last_text, voice))


def cancel_command(text: str | None) -> bool:
    """Say whether the utterance is only a cancel command, as speech or as it was typed."""
    said = " ".join(str(text or "").split()).casefold().strip(" .!?,;:-")
    return bool(CANCEL_COMMAND.fullmatch(said))


@dataclass
class Running:
    """One turn still working on a satellite, which a cancel command may stop."""

    turn_id: UUID
    stopped: asyncio.Event = field(default_factory=asyncio.Event)
    work: asyncio.Task | None = None

    @property
    def is_stopped(self) -> bool:
        return self.stopped.is_set()

    def cancel(self) -> None:
        """Mark the turn stopped and drop the work behind it, so nothing more is said."""
        self.stopped.set()
        if self.work is not None and not self.work.done():
            self.work.cancel()


class Turns:
    """The turns still working on each satellite, so a cancel reaches the one it means.

    Kept on the app beside the background tasks: a satellite turn registers when it starts
    and leaves when it is done, and a cancel command arriving at the same satellite stops
    every turn that is still there.
    """

    def __init__(self) -> None:
        self.running: dict[str, dict[UUID, Running]] = {}

    def begin(self, satellite_id: str, turn_id: UUID) -> Running:
        running = Running(turn_id)
        self.running.setdefault(satellite_id, {})[turn_id] = running
        return running

    def end(self, satellite_id: str | None, turn_id: UUID) -> None:
        if satellite_id is None:
            return
        running = self.running.get(satellite_id) or {}
        running.pop(turn_id, None)
        if not running:
            self.running.pop(satellite_id, None)

    def cancel(self, satellite_id: str) -> list[UUID]:
        """Stop every turn still working on the satellite; return the turns that were stopped."""
        stopped = self.running.get(satellite_id) or {}
        for running in stopped.values():
            running.cancel()
        return list(stopped)


def prompt(activity: Activity, language: str | None, earlier: list[str], *,
           handoff: bool = False) -> list[dict[str, str]]:
    doing = ", ".join(f"{tool['name']}({tool['arguments']})" for tool in activity.tools) or "thinking it over"
    lines = [
        f"The person asked: {json.dumps(activity.request[:500], ensure_ascii=False)}",
        f"You are currently doing: {doing}",
    ]
    if activity.delegation is not None and activity.delegation.pending:
        lines.append("Independent parts of the request are still being checked.")
    if activity.failed:
        lines.append(f"These steps failed and you are trying another way: {', '.join(activity.failed)}")
    if earlier:
        lines.append(f"You already said: {json.dumps(' '.join(earlier), ensure_ascii=False)}. Say something different.")
    medium = "speaking aloud" if activity.voice else "writing a short chat message"
    if handoff:
        task = ("Write ONE short sentence (12 to 30 words) telling the person, in first person, that this "
                "is taking longer than expected, what you are working on, and that you will keep at it "
                "and let them know when you are done.")
    else:
        task = ("Write ONE short sentence (10 to 25 words) telling the person, in first person, what you "
                "are still doing for them, in plain words, and asking them to hang on.")
    return [
        {"role": "system", "content": (
            f"You are a personal assistant {medium} while a request takes longer than expected. {task} "
            "Do not answer the request, do not guess results, do not mention tools, functions or code, "
            f"no lists, no emoji. Reply in {language or 'the language of the request'}. "
            "Output only the sentence."
        )},
        {"role": "user", "content": "\n".join(lines)},
    ]


def tool_names(activity: Activity | None) -> set[str]:
    """The calls in flight, by full id and by their group, as topics a line can name."""
    names: set[str] = set()
    for tool in (activity.tools if activity else ()):
        if name := str(tool.get("name") or ""):
            names.update({name, name.partition(".")[0]})
    return names


def request_words(activity: Activity | None) -> set[str]:
    """The words of the request, so a line can name the area before the first tool call."""
    return set(WORD.findall(activity.request.casefold())) if activity else set()


def spoken_line(activity: Activity | None, given: int = 0) -> str:
    """A sentence naming the work, long enough for Assist to start speaking it.

    The pool is drawn on by topic — the tool call in flight, then the words of the request —
    and rotated by how many updates a turn has already given, so one turn never repeats a
    line while a general one is left for a turn that names nothing in particular.
    """
    names, words = tool_names(activity), request_words(activity)
    chosen = [text for topics, text in SPOKEN_LINES if any(topic in names or topic in words for topic in topics)]
    pool = chosen or [text for topics, text in SPOKEN_LINES if not topics]
    return pool[given % len(pool)]


def tool_line(activity: Activity | None) -> str | None:
    """The line for the tool call in flight, or None while the turn is running none.

    The tool-call stage names the work by itself, so what the person hears does not depend
    on how the model chose to describe it.
    """
    names = tool_names(activity)
    for topics, text in SPOKEN_LINES:
        if any(topic in names for topic in topics):
            return text
    return None


def cleaned(text: str, *, voice: bool, activity: Activity | None = None) -> str | None:
    """The model's sentence tidied; for speech also long enough to start Assist's TTS."""
    line = " ".join(str(text or "").split())
    line = re.sub(r"^\W*(?:update|assistant)\s*:\s*", "", line, flags=re.IGNORECASE).strip(QUOTES + " ")
    if not line:
        return None
    if len(line) > MAX_SPOKEN:
        cut = line[:MAX_SPOKEN]
        line = cut[:cut.rfind(" ")].rstrip(",;: ") + "…" if " " in cut else cut
    if line[-1] not in ".!?…":
        line += "."
    if voice and len(line) < MIN_SPOKEN:
        # Too short to be spoken at all, so say a whole line about the work instead.
        line = spoken_line(activity, len(activity.spoken) if activity else 0)
    return line


def spoken(text: str, activity: Activity | None = None) -> str | None:
    return cleaned(text, voice=True, activity=activity)


async def generate(state, settings, activity: Activity, language: str | None, record, *,
                   handoff: bool = False) -> str | None:
    """Use current tool activity or an immediate first voice cue, then try the model.

    A tool call in flight names the work by itself, so no model round is spent on saying it
    again. Otherwise any failure means saying nothing: a second attempt would land after the
    moment the update was for. A hand-off must still tell the person, so it falls back to a
    fixed sentence.
    """
    started = perf_counter()
    if not handoff and (text := tool_line(activity)) is not None and text not in activity.spoken:
        record("progress.tool", started, "ok")
        return text
    # The first cue must not queue behind the model request it is describing.
    locale = (language or "en").lower().replace("_", "-").split("-")[0]
    if activity.voice and not handoff and not activity.spoken and locale in {"en", "da"}:
        record("progress.fixed", started, "ok")
        if locale == "da":
            return "Jeg er stadig i gang med at finde ud af det. Det tager lidt tid."
        return "I'm working on that now and will give you an answer in a moment."
    order = llm.backends(settings)
    backend = order[0][1]
    slots = llm.endpoint_slots(backend)
    if (any(llm.rests(each) for _, each in order) or slots.capacity < HOLD_MODEL_MIN_STREAMS
            or slots.capacity - slots.in_use < HOLD_MODEL_FREE_SLOTS):
        # A backend is failing, or it has no slot to spare: asking for an update would compete
        # with the answer for the backend still working (turns 610, 1591), so a fixed line says it.
        record("progress.fixed", started, "ok")
        if handoff:
            return HANDOFF_FALLBACK
        return spoken_line(activity, len(activity.spoken))
    try:
        # The backend a turn would use first: a resting primary is passed over here too.
        text = await llm.complete(state.client, backend,
                                  prompt(activity, language, activity.spoken, handoff=handoff),
                                  TIMEOUT_SECONDS, max_tokens=MAX_TOKENS, thinking=False)
    except llm.ModelError as error:
        record("progress.model", started, error.reason)
        if handoff:
            return HANDOFF_FALLBACK
        return DELEGATION_FALLBACK if activity.delegation and activity.delegation.pending else None
    record("progress.model", started, "ok")
    return cleaned(text, voice=activity.voice, activity=activity) or (HANDOFF_FALLBACK if handoff else None)
