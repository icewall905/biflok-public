"""The chat model and its optional fallback."""

import asyncio
import functools
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import re
from time import monotonic, perf_counter
from uuid import uuid4
from weakref import WeakKeyDictionary, WeakValueDictionary

import httpx
from pydantic import BaseModel, ValidationError

from . import images, speech_format, textual_calls, usage
from .config import Backend, Settings

LOGGER = logging.getLogger(__name__)

# Statuses a backend uses to say it will not take a response schema at all.
REFUSED_SCHEMA = frozenset({400, 404, 405, 415, 422, 501})
_slots: WeakValueDictionary = WeakValueDictionary()
_limits: WeakKeyDictionary = WeakKeyDictionary()

# "Still denied — the lamp is off" answers a repetition instead of the question. The
# second alternative catches the same opener standing as a sentence of its own, which is
# how it arrives when the reply goes on after it: "Still nothing. The lamp is off."
REPEAT_WORDS = r"still|again|same (?:story|wall|as before)"
REPEAT_OPENER = re.compile(
    rf"(?:{REPEAT_WORDS})[^.—]*?[—,;:]\s*"
    rf"|(?:{REPEAT_WORDS})(?: (?:nothing|denied|the same|no change|nothing new|not there))?\s*[.!]\s*",
    re.IGNORECASE,
)
# Words that fill the start of a spoken reply without saying anything about the answer.
# Each one is only dropped with the mark that closes it, so "Let me check that for you"
# keeps its meaning and "Let me check. It's raining." does not read the wait aloud.
FILLERS = (
    "there we go", "here we go", "there we are", "let me check", "let me look",
    "let me have a look", "let me see", "let's see", "let’s see", "ha ha", "haha", "honestly",
    "right then", "well then", "okay then", "alright then", "all right", "alright", "okay",
    "right", "ha", "ah", "oh", "so", "well", "hmm",
)
FILLER = re.compile(
    rf"(?:{'|'.join(re.escape(word) for word in sorted(FILLERS, key=len, reverse=True))})\s*[.,;:!?—]+\s*",
    re.IGNORECASE,
)
# A full stop after a digit is a decimal point, not the end of a sentence.
SENTENCE_END = re.compile(r"(?<!\d)[.!?](?=\s|$)")
# Characters of a reply held back at most, so a reply that never ends its first
# sentence still starts being spoken.
OPENING_HOLD = 160
# A spoken reply longer than this keeps its first two sentences and offers the rest.
# Nobody wants a monologue read out in the kitchen, and the answer is in the first lines.
VOICE_WORD_LIMIT = 45
VOICE_SENTENCES = 2
VOICE_MORE = " Want more?"
# The last resort the profiles give a specialist: the utterance was not for Mycroft at
# all, so the reply is this marker rather than words and the turn says nothing.
SILENT_MARKER = "[IGNORE]"

# A reply may nod back at something said earlier the same day, but the house is not a
# chat show: one such nod per conversation, and never straight after a refusal, which is
# answered plainly instead.
CALLBACKS = (
    r"like (?:you|we) (?:said|mentioned|found|noticed|discussed|had)",
    r"as (?:you|we) (?:said|mentioned|found|noticed|discussed)",
    r"(?:like|as) (?:earlier|before|last time|yesterday)",
    r"remember (?:when|the time|your|what you|that)",
    r"earlier (?:you|we|today|tonight|on)",
    r"(?:you|we) (?:asked|mentioned|tried) (?:that|this|it) (?:earlier|before|already)",
    r"speaking of (?:earlier|before|your)",
    r"same (?:as|thing as) (?:earlier|before|last time)",
)
CALLBACK_HEAD = re.compile(rf"(?:{'|'.join(CALLBACKS)})\b", re.IGNORECASE)
# The whole clause that carries the nod, so one the conversation may not make is dropped
# rather than half said, and the answer behind it is said plainly.
CALLBACK = re.compile(
    rf"{CALLBACK_HEAD.pattern}[^.?!—]*?(?:[—,;:]\s*|[.!?]\s+(?=\S))", re.IGNORECASE
)
# A reply that opens by turning something down; nothing charming follows one.
REFUSAL = re.compile(
    r"(?:i can't\b|i cannot\b|i won't\b|i'm not able\b|i'm not allowed\b|i need to know\b|"
    r"i don't have (?:permission|access)\b|not allowed\b|does not allow\b|can't do that\b)",
    re.IGNORECASE,
)


def refers_back(text: str) -> bool:
    """Whether a reply opens by pointing at an exchange from earlier the same day."""
    return CALLBACK_HEAD.match(text.lstrip()) is not None


def refuses(text: str) -> bool:
    """Whether a reply opens by turning the request down."""
    return REFUSAL.match(text.lstrip()) is not None


class Callbacks:
    """What is left of a conversation's licence to nod back at an earlier exchange."""

    def __init__(self, *, refused: bool = False) -> None:
        self.used = False
        self.refused = refused

    def allows(self) -> bool:
        """Whether the next reply may still open with a nod, rather than the plain answer."""
        return not self.used and not self.refused

    def spend(self) -> None:
        self.used = True


def ignores(text: str) -> bool:
    """Whether a reply says the utterance was not addressed to Mycroft at all."""
    return text.lstrip().startswith(SILENT_MARKER)


FENCE = re.compile(r"^\s*```[\w-]*\s*\n?(.*?)\n?\s*```\s*$", re.S)


def unfenced(text: str) -> str:
    """A JSON answer without the Markdown code fence a local model likes to wrap it in."""
    match = FENCE.match(text)
    return match.group(1) if match else text


def json_schema(name: str, model: type[BaseModel]) -> dict:
    """The ``response_format`` that holds an answer to a Pydantic model's shape."""
    return {"type": "json_schema", "json_schema": {"name": name, "schema": model.model_json_schema()}}


def strip_openers(text: str) -> str:
    """The reply without the opener it starts with, when a reply follows that opener."""
    changed = True
    while changed:
        changed = False
        for pattern in (REPEAT_OPENER, FILLER):
            if (match := pattern.match(text)) and text[match.end():].strip():
                text = text[match.end():]
                changed = True
    return text


TOLD_WHOLE = re.compile(
    r"\b(?:jokes?|riddles?|stor(?:y|ies)|fairy ?tales?|poems?|rhymes?|limericks?|sing|recite|"
    r"read (?:it|that|them|the (?:whole|rest))|everything|all of (?:it|them)|step by step|word for word)\b", re.I)


def told_whole(request: str) -> bool:
    """Whether the request is for something that loses its point when it is cut short."""
    return TOLD_WHOLE.search(request) is not None


class VoiceFilter:
    """Shape a streamed reply into what a satellite should say out loud.

    ``feed`` returns the text that may be spoken now and ``finish`` the rest. The words
    are held back until their first sentence is complete, so an opener the speaker does
    not need is dropped before anyone hears it, and a reply that runs long keeps the two
    sentences that carry the answer.
    """

    def __init__(self, callbacks: Callbacks | None = None, *, whole: bool = False) -> None:
        # A joke or a story is what was asked for: cut before its end it is no answer.
        self.whole = whole
        self.buffer = ""
        self.tail = ""
        self.sentences = 0
        self.words = 0
        self.started = False
        self.capped = False
        self.silent = False
        self.callbacks = callbacks
        self.begun = False

    def feed(self, part: str) -> str:
        if self.capped or self.silent:
            return ""
        safe, self.tail = speech_format.split_markdown(self.tail + part)
        safe = speech_format.plain(safe)
        if not self.started:
            self.buffer += safe
            if self.ignored(self.buffer):
                return ""
            opening = self.callback(strip_openers(self.buffer))
            if opening is None:
                # The nod is still being streamed; wait for the mark that ends it.
                return ""
            if SENTENCE_END.search(opening) is None and len(self.buffer) < OPENING_HOLD:
                return ""
            if not opening.strip():
                # Nothing but the opener so far: the rest of the sentence is still coming.
                return ""
            self.buffer = ""
            self.started = True
            return self.release(opening)
        return self.release(safe)

    def release(self, text: str) -> str:
        """Speak whole sentences up to the limit and hold back whatever follows them."""
        self.buffer += text
        said = ""
        while (self.whole or self.sentences < VOICE_SENTENCES) and (end := SENTENCE_END.search(self.buffer)):
            said += self.buffer[:end.end()]
            self.buffer = self.buffer[end.end():]
            self.sentences += 1
        self.words += len(said.split())
        self.note(said)
        if (not self.whole and self.sentences >= VOICE_SENTENCES and self.buffer.strip()
                and self.words + len(self.buffer.split()) > VOICE_WORD_LIMIT):
            # The reply has already said more than a person wants to stand and listen to;
            # the rest is offered rather than spoken.
            self.capped = True
            self.buffer = ""
        return speech_format.numbers(said)

    def callback(self, opening: str) -> str | None:
        """The opening with a nod the conversation may no longer make taken out of it.

        ``None`` means the nod has not finished streaming yet, so the opening is not
        spoken and the next part decides what it was.
        """
        if self.callbacks is None or not refers_back(opening):
            return opening
        if self.callbacks.allows():
            self.callbacks.spend()
            return opening
        clause = CALLBACK.match(opening)
        return opening[clause.end():] if clause else None

    def note(self, said: str) -> None:
        """Remember a refusal, so nothing in this conversation nods back at one."""
        if self.callbacks is None or self.begun:
            return
        self.begun = True
        self.callbacks.refused = refuses(said)

    def ignored(self, text: str) -> bool:
        """Note a reply that opens with the marker; the turn then stays silent."""
        if not ignores(text):
            return False
        self.silent = True
        return True

    def finish(self) -> str:
        self.started = True
        rest, self.buffer = self.buffer + speech_format.plain(self.tail), ""
        self.tail = ""
        if self.silent or self.ignored(rest):
            return ""
        if self.capped:
            return VOICE_MORE
        if self.sentences:
            if not self.whole and rest.strip() and self.words + len(rest.split()) > VOICE_WORD_LIMIT:
                self.capped = True
                return VOICE_MORE
            return self.ending(rest)
        # No sentence ever ended: the reply is one sentence with no second to cut at.
        return self.ending(strip_openers(rest) or rest)

    def ending(self, rest: str) -> str:
        """The last of the reply, without a nod the conversation may not make."""
        said = self.callback(rest) if rest.strip() else rest
        if said is None or not said.strip():
            # Nowhere left to stream to, and a reply that is only the nod still gets said.
            said = rest
        said = speech_format.numbers(said)
        self.note(said)
        return said


# A process-wide mark for model calls nobody is waiting on: Hive bees, agents, standing
# tasks. They give way to live conversation turns (turns 1545, 1895: a Researcher board
# turn with 13.5k-token prompts and Pop's pet activity filled the primary while a room
# waited, and every attempt of the turn timed out with nothing written).
_background: ContextVar[bool] = ContextVar("biflok_background_model", default=False)
# The worker's probe for live turns in the API process, set in the worker's own context.
_remote_probe: ContextVar["Callable[[], Awaitable[bool]] | None"] = ContextVar(
    "biflok_interactive_probe", default=None)
# How long a background call waits for live turns to finish before it goes ahead anyway,
# one stream at a time per endpoint. Every request waits afresh.
BACKGROUND_MAX_WAIT_SECONDS = 45.0
# After a live turn found the model stalled, background work stays out this long: whatever
# filled the server is still draining, and the person usually asks again at once.
STALL_QUIET_SECONDS = 30.0
GATE_POLL_SECONDS = 0.25
# A turn's model rounds are seconds apart while its tools run; the gate stays closed that
# long after the last interactive request so a bee does not slip in between two rounds.
INTERACTIVE_LINGER_SECONDS = 2.0
# How long the worker trusts what it last read about the API's live turns.
REMOTE_CACHE_SECONDS = 1.0


def mark_background_process(remote: "Callable[[], Awaitable[bool]] | None" = None) -> None:
    """Every model call from here on in this context (and the tasks it starts) is background
    work that asks ``remote`` about live turns elsewhere: the jobs worker calls it first."""
    _background.set(True)
    _remote_probe.set(remote)


class _TurnMark:
    """The live turn a piece of work runs inside; ``live`` drops when the turn ends."""

    __slots__ = ("live",)

    def __init__(self) -> None:
        self.live = True


# Set by :meth:`InteractiveGate.turn` for the work the turn awaits. Background work the turn
# runs itself (a dry run of an automation, a board mention, a delegated agent) is the turn's
# own work: it must not wait for the very turn that is waiting on it.
_turn_mark: ContextVar[_TurnMark | None] = ContextVar("biflok_turn_mark", default=None)


def inside_live_turn() -> bool:
    mark = _turn_mark.get()
    return mark is not None and mark.live


def is_background() -> bool:
    """Whether model calls here give way to live turns: marked background and not part of
    a live turn's own work."""
    return _background.get() and not inside_live_turn()


@contextmanager
def in_background():
    """Model calls in this block give way to live conversation turns."""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


def background_work(function):
    """Run an async function's model calls as background work (a decorator). Awaited inside a
    live turn they stay the turn's own interactive calls until that turn ends."""
    @functools.wraps(function)
    async def wrapper(*args, **kwargs):
        with in_background():
            return await function(*args, **kwargs)
    return wrapper


class InteractiveGate:
    """Whether a person is waiting on the model right now, and a way for background work to wait.

    Live turns enter with :meth:`turn` (or :meth:`during`) for their whole life, the
    background part after a hand-off included; any other interactive model request counts
    while it is in flight and for a moment after. Another process (the jobs worker runs the
    bees) learns the same through ``remote``, an async probe :mod:`biflok.interactive`
    installs; it answers True while the API process has a live turn.
    """

    def __init__(self) -> None:
        self.turns = 0
        self.requests = 0
        self.linger_until = 0.0
        self.remote: Callable[[], Awaitable[bool]] | None = None
        self._remote_busy = False
        self._remote_read = 0.0
        self.waited = 0.0

    @contextmanager
    def turn(self):
        self.turns += 1
        mark = _TurnMark()
        token = _turn_mark.set(mark)
        try:
            yield
        finally:
            mark.live = False
            _turn_mark.reset(token)
            self.turns -= 1
            self.linger_until = max(self.linger_until, monotonic() + INTERACTIVE_LINGER_SECONDS)

    async def during(self, work):
        """Await ``work`` as one live turn."""
        with self.turn():
            return await work

    def begin_request(self) -> None:
        self.requests += 1

    def end_request(self) -> None:
        self.requests = max(0, self.requests - 1)
        self.linger_until = max(self.linger_until, monotonic() + INTERACTIVE_LINGER_SECONDS)

    def stalled(self) -> None:
        """A live request found the model stalled: background work keeps out for a while."""
        self.linger_until = max(self.linger_until, monotonic() + STALL_QUIET_SECONDS)

    def local_busy(self) -> bool:
        return self.turns > 0 or self.requests > 0 or monotonic() < self.linger_until

    def busy(self) -> bool:
        """Live turns here or, as last read, in another process."""
        return self.local_busy() or self._remote_busy

    async def refresh(self) -> bool:
        remote = self.remote or _remote_probe.get()
        if remote is not None and monotonic() - self._remote_read >= REMOTE_CACHE_SECONDS:
            try:
                self._remote_busy = bool(await remote())
            except Exception:  # noqa: BLE001 - a lost signal never stops background work
                LOGGER.debug("Could not read the interactive signal", exc_info=True)
                self._remote_busy = False
            self._remote_read = monotonic()
        return self.busy()

    async def idle(self, max_wait: float = BACKGROUND_MAX_WAIT_SECONDS) -> float:
        """Wait until no turn is live, at most ``max_wait`` seconds; returns how long it waited.

        Each call waits afresh: a long busy spell lets one request through per full wait."""
        started = monotonic()
        while await self.refresh():
            if monotonic() - started >= max_wait:
                LOGGER.info("Background model work waited %.0f s for live turns and goes on, "
                            "one stream at a time", max_wait)
                break
            await asyncio.sleep(GATE_POLL_SECONDS)
        waited = monotonic() - started
        self.waited += waited
        return waited


interactive_gate = InteractiveGate()


async def yield_to_turns() -> bool:
    """Before a background request: let live turns have the model first. Returns whether the
    request waited the full time and turns are still live (it may then go on, one stream)."""
    if not is_background():
        return False
    await interactive_gate.idle()
    return interactive_gate.busy()


def background_limit(capacity: int, overdue: bool = False) -> int:
    """Streams background work may hold on one endpoint: one fewer than it has, so a turn
    always finds a slot, and none while a turn is live. Once a request has waited its full
    time (``overdue``) it may go on, one stream at a time."""
    if interactive_gate.busy():
        return 1 if overdue else 0
    return max(1, capacity - 1)


class EndpointSlots:
    """Keep waiting and in-flight requests on one limiter across a settings change."""

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self.in_use = 0
        self.background_in_use = 0
        self.available = asyncio.Event()
        self.available.set()

    def resize(self, capacity: int) -> None:
        self.capacity = capacity
        if self.in_use < self.capacity:
            self.available.set()
        else:
            self.available.clear()

    async def acquire(self, background: bool = False, overdue: bool = False) -> None:
        started = monotonic()
        while True:
            if background:
                # The worker reads the API's live turns here too (cached), and a wait that
                # began here is bounded like the one before it.
                await interactive_gate.refresh()
                overdue = overdue or monotonic() - started >= BACKGROUND_MAX_WAIT_SECONDS
            if self.in_use >= self.capacity:
                await self.available.wait()
            elif background and self.background_in_use >= background_limit(self.capacity, overdue):
                # The background share moves with the live turns, which set no event here.
                await asyncio.sleep(GATE_POLL_SECONDS)
            else:
                break
        self.in_use += 1
        if background:
            self.background_in_use += 1
        if self.in_use >= self.capacity:
            self.available.clear()

    def free(self) -> bool:
        """Whether a request could start now without waiting for another to finish."""
        return self.in_use < self.capacity

    def release(self, background: bool = False) -> None:
        self.in_use -= 1
        if background:
            self.background_in_use = max(0, self.background_in_use - 1)
        if self.in_use < self.capacity:
            self.available.set()

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(self, *exc) -> None:
        self.release()


def endpoint_slots(backend: Backend) -> EndpointSlots:
    loop = asyncio.get_running_loop()
    url = str(backend.url).rstrip("/")
    key = loop, url
    capacity = _limits.get(loop, {}).get(url, backend.max_streams)
    slots = _slots.get(key)
    if slots is None:
        slots = _slots[key] = EndpointSlots(capacity)
    elif slots.capacity != capacity:
        slots.resize(capacity)
    return slots


@asynccontextmanager
async def request_slot(backend: Backend, overdue: bool = False):
    """One request's place on its endpoint: background work takes only its share, and an
    interactive request keeps the gate closed while it runs."""
    background = is_background()
    slots = endpoint_slots(backend)
    await slots.acquire(background, overdue)
    if not background:
        interactive_gate.begin_request()
    try:
        yield
    finally:
        if not background:
            interactive_gate.end_request()
        slots.release(background)


def configure_endpoint(backend: Backend) -> None:
    loop = asyncio.get_running_loop()
    url = str(backend.url).rstrip("/")
    _limits.setdefault(loop, {})[url] = backend.max_streams
    if slots := _slots.get((loop, url)):
        slots.resize(backend.max_streams)


class ModelError(Exception):
    def __init__(self, reason: str, *, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable
        self.status = status


OUTPUT_BUDGET_EXCEEDED = "output_budget_exceeded"


@dataclass
class OutputBudget:
    """Reserve generation allowance for every request, including retries."""

    remaining: int
    exhausted: bool = False

    def reserve(self, requested: int) -> int:
        allowed = min(requested, self.remaining)
        if allowed <= 0:
            self.exhausted = True
            raise ModelError(OUTPUT_BUDGET_EXCEEDED)
        self.remaining -= allowed
        return allowed


# Extra max_tokens a thinking call may spend on reasoning, by effort (``None``: the model's default).
THINKING_ALLOWANCE: dict[str | None, int] = {None: 2048, "low": 1024, "high": 4096, "xhigh": 8192}

_output_budget: ContextVar[OutputBudget | None] = ContextVar("biflok_output_budget", default=None)
# Per-call token cap for tool-loop completions; ``None`` keeps the voice-sized default.
_tool_call_tokens: ContextVar[int | None] = ContextVar("biflok_tool_call_tokens", default=None)
# Request options for streamed plain answers in this context, e.g. a lean round with
# thinking off and a short cap (``{"thinking": False, "max_tokens": 150}``).
stream_options: ContextVar[dict | None] = ContextVar("biflok_stream_options", default=None)
# The temperature of every call in this context that names none itself; ``None`` leaves it to
# the server. A Desktop turn runs at 0.
model_temperature: ContextVar[float | None] = ContextVar("biflok_model_temperature", default=None)


@contextmanager
def tool_call_tokens(tokens: int | None):
    """Let each tool-loop completion in this block write up to ``tokens`` (for long answers)."""
    previous = _tool_call_tokens.set(tokens)
    try:
        yield
    finally:
        _tool_call_tokens.reset(previous)


@contextmanager
def limit_model_output(tokens: int):
    budget = OutputBudget(tokens)
    previous = _output_budget.set(budget)
    try:
        yield budget
    finally:
        _output_budget.reset(previous)


# A model alias that is missing while the server swaps models (404), a request it timed out
# (408) and one it turned away for load (429) all pass in a moment, like a 5xx.
RETRYABLE_STATUS = frozenset({404, 408, 429})


def status_error(code: int) -> ModelError:
    """A backend that answered with an error, named by its status so the trace says which."""
    return ModelError(f"upstream_{code}", retryable=code >= 500 or code in RETRYABLE_STATUS, status=code)


def transport_failure(error: BaseException, sent: bool) -> ModelError:
    """Why an attempt got no answer: it never left the queue, the server was not there, or it
    was there and too slow. Each is retried, but each points somewhere else."""
    if not sent:
        return ModelError("slot_wait", retryable=True)
    if isinstance(error, httpx.ConnectError):
        return ModelError("connect_error", retryable=True)
    return ModelError("transport_error", retryable=True)


class Function(BaseModel):
    name: str | None = None
    arguments: str | None = None


class ToolCall(BaseModel):
    id: str | None = None
    index: int | None = None
    function: Function


class Message(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    # What a reasoning model thinks before it answers: proof the reply is coming, never said.
    reasoning_content: str | None = None
    reasoning: str | None = None


class ToolCompletion(BaseModel):
    text: str
    tool_calls: list[ToolCall] = []
    finish_reason: str | None = None


class Choice(BaseModel):
    message: Message
    finish_reason: str | None = None


class Usage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    prompt_tokens_details: dict | None = None

    @property
    def cached_tokens(self) -> int | None:
        value = (self.prompt_tokens_details or {}).get("cached_tokens")
        return value if isinstance(value, int) else None


class Completion(BaseModel):
    choices: list[Choice]
    usage: Usage | None = None


class StreamChoice(BaseModel):
    delta: Message
    finish_reason: str | None = None


class StreamChunk(BaseModel):
    choices: list[StreamChoice] = []
    # Sent once at the end when the request asked for ``stream_options.include_usage``.
    usage: Usage | None = None


class Meter:
    """One model call's usage: the server's counts when it gives them, an estimate otherwise."""

    def __init__(self, messages: list[dict]):
        self.messages = messages
        self.started: float | None = None
        self.prompt: int | None = None
        self.completion: int | None = None
        self.cached: int | None = None
        self.written = 0

    def start(self) -> None:
        if self.started is None:
            self.started = perf_counter()

    def counted(self, counts: "Usage") -> None:
        """The server's own counts, which replace the estimate."""
        self.prompt = counts.prompt_tokens
        self.completion = counts.completion_tokens
        self.cached = counts.cached_tokens

    def read(self, completion: "Completion", *written) -> None:
        if completion.usage is not None:
            self.counted(completion.usage)
        if self.completion is None:
            self.written += sum(usage.estimate_tokens(
                [item.model_dump() if isinstance(item, BaseModel) else item for item in part]
                if isinstance(part, list) else part) for part in written)

    def wrote(self, value: object) -> None:
        if isinstance(value, list):
            value = [item.model_dump() if isinstance(item, BaseModel) else item for item in value]
        self.written += usage.estimate_tokens(value)


@contextmanager
def metered(backend: Backend, mode: str, messages: list[dict]):
    meter = Meter(messages)
    error: str | None = None
    try:
        yield meter
    except ModelError as failure:
        error = failure.reason
        raise
    except GeneratorExit:
        # The reader stopped early (a hold, a handoff): what was written still counts.
        raise
    except asyncio.CancelledError:
        error = "cancelled"
        raise
    except BaseException as failure:
        error = type(failure).__name__
        raise
    finally:
        if meter.started is not None:
            estimated = meter.prompt is None or meter.completion is None
            try:
                usage.record_call(
                    backend, mode,
                    prompt_tokens=meter.prompt if meter.prompt is not None else usage.estimate_tokens(
                        [message.get("content") for message in messages if isinstance(message, dict)]),
                    completion_tokens=meter.completion if meter.completion is not None else meter.written,
                    estimated=estimated, ms=(perf_counter() - meter.started) * 1000,
                    ok=error is None, error=error,
                )
            except Exception:  # noqa: BLE001 - bookkeeping never breaks a call
                LOGGER.debug("Usage could not be recorded", exc_info=True)


def completion_request(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict], *, stream: bool,
    tools: list[dict] | None = None, max_tokens: int = 384,
    response_format: dict | None = None, thinking: bool | None = None, tool_choice: str = "auto",
    thinking_room: bool = True, stream_usage: bool = False, temperature: float | None = None,
) -> httpx.Request:
    headers = {}
    if backend.api_key:
        headers["Authorization"] = f"Bearer {backend.api_key.get_secret_value()}"
    # A caller that must have JSON says so here, and turns thinking off explicitly: a
    # reasoning model would spend the token budget thinking and answer with no JSON at all.
    thinks = thinking is True or (thinking is None and not backend.disable_thinking)
    # Thinking tokens count against max_tokens, so a thinking call gets room to think on top
    # of the reply's cap: a 384-token voice cap alone ended replies before they began.
    if thinks and thinking_room:
        max_tokens += THINKING_ALLOWANCE[backend.thinking_effort]
    if (budget := _output_budget.get()) is not None:
        max_tokens = budget.reserve(max_tokens)
    payload = {"model": backend.model, "messages": images.wire(messages), "max_tokens": max_tokens, "stream": stream}
    # Unset leaves it to the server; 0 makes a reader give the same answer to the same text.
    if temperature is None:
        temperature = model_temperature.get()
    if temperature is not None:
        payload["temperature"] = temperature
    if stream and stream_usage:
        payload["stream_options"] = {"include_usage": True}
    if not thinks:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    elif backend.thinking_effort:
        payload["reasoning_effort"] = backend.thinking_effort
    if response_format is not None:
        payload["response_format"] = response_format
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
        payload["parallel_tool_calls"] = False
    return client.build_request(
        "POST", f"{str(backend.url).rstrip('/')}/chat/completions", headers=headers, json=payload
    )


def refund_output(response: httpx.Response, completion: "Completion") -> None:
    """Give back the reserved tokens a completion did not use, so a long Hive run is held to
    the tokens it wrote, not to max_tokens for every call (each reserved 384 of 4096)."""
    budget = _output_budget.get()
    if budget is None or completion.usage is None or completion.usage.completion_tokens is None:
        return
    try:
        reserved = int(json.loads(response.request.content)["max_tokens"])
    except (RuntimeError, ValueError, KeyError, TypeError):
        return
    budget.remaining += max(0, reserved - max(0, completion.usage.completion_tokens))


def note_output_length(finish_reason: str | None) -> None:
    if finish_reason == "length" and (budget := _output_budget.get()) is not None and budget.remaining == 0:
        budget.exhausted = True


async def complete(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict[str, str]], timeout: float,
    *, max_tokens: int = 384, response_format: dict | None = None, thinking: bool | None = None,
    temperature: float | None = None,
) -> str:
    with metered(backend, "complete", messages) as meter:
        return await _complete(client, backend, messages, timeout, meter, max_tokens=max_tokens,
                               response_format=response_format, thinking=thinking, temperature=temperature)


async def _complete(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict[str, str]], timeout: float, meter: "Meter",
    *, max_tokens: int = 384, response_format: dict | None = None, thinking: bool | None = None,
    temperature: float | None = None,
) -> str:
    sent = False
    # Background work waits for live turns before its own clock starts.
    overdue = await yield_to_turns()
    try:
        async with asyncio.timeout(timeout):
            async with request_slot(backend, overdue):
                sent = True
                meter.start()
                response = await client.send(
                    completion_request(client, backend, messages, stream=False, max_tokens=max_tokens,
                                       response_format=response_format, thinking=thinking, temperature=temperature),
                )
    except (TimeoutError, httpx.TransportError) as error:
        raise transport_failure(error, sent) from error

    if not response.is_success:
        raise status_error(response.status_code)

    try:
        completion = Completion.model_validate_json(response.content)
        choice = completion.choices[0]
    except (ValidationError, IndexError) as error:
        raise ModelError("invalid_response") from error

    note_output_length(choice.finish_reason)
    refund_output(response, completion)
    meter.read(completion, choice.message.content)
    answer = textual_calls.strip(choice.message.content or "")
    if not answer:
        raise ModelError("empty_response", retryable=choice.finish_reason == "length")
    return answer


# A backend that just failed in a way worth retrying (refused, timed out, 5xx) rests this long:
# the next turns try the other one first instead of paying the same timeout every round.
REST_SECONDS = 30.0
resting: dict[str, float] = {}


def rests(backend: Backend) -> bool:
    until = resting.get(str(backend.url))
    return until is not None and monotonic() < until


def failed(backend: Backend, error: "ModelError") -> None:
    if error.retryable:
        resting[str(backend.url)] = max(resting.get(str(backend.url), 0.0), monotonic() + REST_SECONDS)
        if not is_background():
            interactive_gate.stalled()


def recovered(backend: Backend) -> None:
    resting.pop(str(backend.url), None)


# The fallback may be a machine that comes and goes (a laptop): it is asked for its model list
# every minute, and one that does not answer rests until the probe after next.
PROBE_SECONDS = 60.0
PROBE_TIMEOUT_SECONDS = 2.0


async def reachable(client: httpx.AsyncClient, backend: Backend) -> bool:
    """Whether a model server answers its model list in time. It runs no model."""
    headers = {"Authorization": f"Bearer {backend.api_key.get_secret_value()}"} if backend.api_key else {}
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            response = await client.get(f"{str(backend.url).rstrip('/')}/models", headers=headers)
        return response.status_code < 500
    except (TimeoutError, httpx.HTTPError):
        return False


async def probe_fallback(client: httpx.AsyncClient, settings) -> bool | None:
    """Rest a fallback that is gone before a turn needs it; None when there is none."""
    fallback = getattr(settings, "fallback", None)
    if fallback is None or endpoint_url(fallback) == endpoint_url(settings.primary):
        return None
    if await reachable(client, fallback):
        return True
    resting[str(fallback.url)] = max(resting.get(str(fallback.url), 0.0), monotonic() + 2 * PROBE_SECONDS)
    return False


async def watch_fallback(client: httpx.AsyncClient, settings: Callable[[], Settings]) -> None:
    """Probe the fallback for as long as the process runs."""
    known: bool | None = None
    while True:
        try:
            state = await probe_fallback(client, settings())
            if state is not None and state != known:
                LOGGER.info("The fallback model is %s", "available" if state else "away; skipping it")
                if state and known is False and (fallback := settings().fallback) is not None:
                    recovered(fallback)
            known = state
        except Exception:  # noqa: BLE001 - a failed probe must not end the watching
            LOGGER.warning("Could not check the fallback model", exc_info=True)
        await asyncio.sleep(PROBE_SECONDS)


def backends(settings) -> list[tuple[str, Backend]]:
    """Primary then fallback, unless the primary is resting and the fallback is not."""
    order = [("model.primary", settings.primary)]
    fallback = getattr(settings, "fallback", None)
    if fallback is not None:
        order.append(("model.fallback", fallback))
        if rests(settings.primary) and not rests(fallback):
            order.reverse()
    return order


def worth_retrying(error: "ModelError") -> bool:
    """An empty answer is asked again: the next attempt usually answers (turns 726, 737).

    It is not a reason to rest the backend, which ``failed`` leaves to ``retryable``.
    """
    return error.retryable or error.reason == "empty_response"


# One more attempt after every backend failed in a way that passes (a timeout, a refusal, a
# model swap), on the backend tried first, when the turn still has room for it.
RETRY = "model.retry"
RETRY_PAUSE_SECONDS = 0.5


def endpoint_url(backend: Backend) -> str:
    return str(backend.url).rstrip("/")


def attempt_order(settings) -> list[tuple[str, Backend, str]]:
    """Each attempt: the role it is recorded as, its backend, and the role whose budget it has.

    A fallback on the primary's own server waits in the same queue as the attempt that
    just stalled there, so it is skipped (turn 1895: 12 s primary, 9 s fallback, then the
    hand-off); the retry still goes.
    """
    order = [(role, backend, role) for role, backend in backends(settings)]
    if len(order) > 1 and (endpoint_url(order[0][1]) == endpoint_url(order[1][1])
                           or rests(order[1][1])):
        # The second one failed moments ago (or its probe found it gone): asking it again
        # only spends the turn's time. The retry still goes to the first.
        order = order[:1]
    return [*order, (RETRY, order[0][1], order[0][0])]


# A voice turn starts no new attempt this long after its first: with the watchdog on each
# attempt, a room hears an answer or an apology within about 12 s instead of 20.
VOICE_GIVE_UP_SECONDS = 7.5
# By then a voice turn has begun to answer or says that it cannot.
VOICE_ANSWER_BY_SECONDS = 12.0


def voice_gave_up(first_started: float) -> bool:
    """Whether a room that is still waiting has waited long enough to be told."""
    return first_chunk_seconds() is not None and perf_counter() - first_started >= VOICE_GIVE_UP_SECONDS


def first_chunk_wait(first_started: float, *, last: bool) -> float | None:
    """The first-chunk watchdog of one attempt. An attempt with nothing after it has nothing
    to fail over to, so it gets all that is left of the room's patience."""
    usual = first_chunk_seconds()
    if usual is None:
        return None
    waited = perf_counter() - first_started
    if last or waited + usual >= VOICE_GIVE_UP_SECONDS:
        return max(usual, VOICE_ANSWER_BY_SECONDS - waited)
    return usual


# Set for turns no room waits on (Matrix, the console): they may give a slow backend longer.
patient: ContextVar[bool] = ContextVar("biflok_patient_model", default=False)
# The live turn's activity (``hold.Activity``). It is mutable, so what changes during the
# turn reaches the model calls already under way: once the room was told the answer comes
# later (``handed_off``) nobody waits on it and the next attempts get the patient budget
# (turn 1545 kept spending 12/9/12 s attempts after its hand-off). Its voice flag arms the
# first-chunk watchdog, and the stream marks ``model_alive_at`` on it.
turn_activity: ContextVar[object | None] = ContextVar("biflok_turn_activity", default=None)


def is_patient() -> bool:
    return patient.get() or bool(getattr(turn_activity.get(), "handed_off", False))


def fallback_timeout(settings) -> float:
    return settings.fallback_attempt_timeout or settings.attempt_timeout


def backend_timeout(settings, role: str) -> float:
    if is_patient():
        return (settings.text_fallback_attempt_timeout if role == "model.fallback"
                else settings.text_attempt_timeout)
    return fallback_timeout(settings) if role == "model.fallback" else settings.attempt_timeout


# A voice stream that has sent nothing at all, not even reasoning, this long after its
# request is stalled behind other work on the server: it fails over while the room still
# waits, instead of spending the whole attempt budget and handing off (turn 1895).
# On 22 December 2026 95 of 100 first chunks came within 4.9 s under load and 1.5 s without.
FIRST_CHUNK_SECONDS = 4.0
STALLED = "stalled"


def first_chunk_seconds() -> float | None:
    """The watchdog for a voice turn nobody has been told to wait for, else none."""
    activity = turn_activity.get()
    if activity is None or not getattr(activity, "voice", False) or getattr(activity, "handed_off", False):
        return None
    return FIRST_CHUNK_SECONDS


class Liveness:
    """What one model round shows of itself while it streams: its first chunk of any kind
    (reasoning included) and its first words, recorded per round, and ``model_alive_at`` on
    the live turn's activity at every chunk, so the hold logic can see the model is working.
    ``reply_writing_since`` stays with pipeline.stream_tool_turn."""

    def __init__(self, record: Callable[[str, float, str], None] | None = None) -> None:
        self.record = record
        self.started = perf_counter()
        self.role = ""
        self.chunked = False
        self.texted = False
        self.calling = False
        # How long this attempt may take to its first chunk; None sets no watchdog.
        self.wait: float | None = None

    def attempt(self, role: str, started: float) -> None:
        self.role, self.started, self.calling = role, started, False

    def _set(self, name: str, value) -> None:
        if (activity := turn_activity.get()) is not None:
            try:
                setattr(activity, name, value)
            except (AttributeError, TypeError):
                pass

    def chunk(self) -> None:
        self._set("model_alive_at", monotonic())
        if not self.chunked:
            self.chunked = True
            if self.record is not None:
                self.record("model.first_chunk", self.started, self.role.rsplit(".", 1)[-1] or "ok")

    def tool_call(self) -> None:
        self.calling = True

    def text(self) -> None:
        if self.texted:
            return
        self.texted = True
        if self.record is not None:
            self.record("model.first_text", self.started, self.role.rsplit(".", 1)[-1] or "ok")


# Servers that turned down ``stream_options``: asked again without it, and not asked again.
_no_stream_usage: set[str] = set()
# After the last token, how long a stream may take to send the usage it was asked for.
USAGE_GRACE_SECONDS = 0.5


def without_stream_usage(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Request:
    payload = json.loads(request.content)
    payload.pop("stream_options", None)
    headers = {key: value for key, value in request.headers.items()
               if key.lower() not in {"content-length", "host"}}
    return client.build_request(request.method, request.url, headers=headers, json=payload)


async def open_stream(client: httpx.AsyncClient, backend: Backend, request: httpx.Request) -> httpx.Response:
    """Send a streamed request; a server that refuses ``stream_options`` is asked plainly."""
    response = await client.send(request, stream=True)
    if response.status_code in {400, 422} and "stream_options" in json.loads(request.content):
        # Only an error that names the option is a refusal of it; any other 400 stands.
        body = await response.aread()
        if b"stream_options" not in body and b"include_usage" not in body:
            return response
        await response.aclose()
        _no_stream_usage.add(endpoint_url(backend))
        response = await client.send(without_stream_usage(client, request), stream=True)
    return response


async def read_usage(lines, meter: "Meter", deadline: float) -> None:
    """Read the usage chunk that follows the last token, if the server sends one soon."""
    try:
        async with asyncio.timeout_at(min(deadline, asyncio.get_running_loop().time() + USAGE_GRACE_SECONDS)):
            while (line := await anext(lines, None)) is not None:
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = StreamChunk.model_validate_json(data)
                except ValidationError:
                    return
                if chunk.usage is not None:
                    meter.counted(chunk.usage)
                    return
    except (TimeoutError, httpx.TransportError):
        return


# An attempt that starts with less than this left is not worth the timeout it would pay:
# the turn is over before its answer could be spoken.
MIN_ATTEMPT_SECONDS = 1.5
# The turn ran out of its own clock rather than the backend running out of time. It says
# nothing about the backend, so nothing is rested for it.
NO_TIME = "no_time"


def deadline_in(seconds: float) -> float:
    """When the model work of one turn must be done, in this module's clock."""
    return monotonic() + max(0.0, seconds)


def attempt_window(budget: float, deadline: float | None) -> float | None:
    """How long this attempt may take: its own budget, or what the turn has left.

    A turn's wall clock is usually shorter than the sum of the backend budgets (a satellite
    turn has 20 s to itself; primary and fallback together are allowed 28 s). Asking anyway
    spends the rest of the turn on an answer nobody can hear, so an attempt with no room
    left is skipped, and one with little room is cut to fit.
    """
    if deadline is None:
        return budget
    remaining = deadline - monotonic()
    return None if remaining < MIN_ATTEMPT_SECONDS else min(budget, remaining)


def cut_by_turn(window: float, budget: float, deadline: float | None) -> bool:
    """Whether an attempt failed because the turn's clock cut it short, not the backend.

    Only an attempt given less than its own budget can be cut, and only once the turn's
    deadline has passed; a backend that failed earlier failed on its own.
    """
    return deadline is not None and window < budget and monotonic() >= deadline - .05


async def answer(
    client: httpx.AsyncClient,
    settings: Settings,
    messages: list[dict[str, str]],
    record: Callable[[str, float, str], None],
    *,
    timeout: float | None = None,
    max_tokens: int = 384,
    response_format: dict | None = None,
    thinking: bool | None = None,
    deadline: float | None = None,
    retry_empty: bool = False,
) -> str:
    # A caller that sets its own timeout has measured what it can wait: no retry beyond it.
    order = attempt_order(settings) if timeout is None else attempt_order(settings)[:-1]
    failure: ModelError | None = None
    for index, (role, backend, timed_as) in enumerate(order):
        if role == RETRY:
            await asyncio.sleep(RETRY_PAUSE_SECONDS)
        started = perf_counter()
        budget = timeout if timeout is not None else backend_timeout(settings, timed_as)
        window = attempt_window(budget, deadline)
        if window is None:
            if role == RETRY:
                break  # no room for one more: the last failure stands
            record(role, started, NO_TIME)
            continue
        try:
            result = await complete(client, backend, messages, window,
                                    max_tokens=max_tokens, response_format=response_format, thinking=thinking)
        except ModelError as error:
            if cut_by_turn(window, budget, deadline):
                # The turn's clock ended this attempt, not the backend: nothing is rested
                # for it, and no later attempt has room either.
                record(role, started, NO_TIME)
                raise ModelError(NO_TIME, retryable=False) from error
            record(role, started, error.reason)
            failed(backend, error)
            if index == len(order) - 1 or not (error.retryable or retry_empty and error.reason == "empty_response"):
                raise
            failure = error
        else:
            recovered(backend)
            record(role, started, "ok")
            return result
    raise failure or ModelError(NO_TIME, retryable=False)


async def stream_backend(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict[str, str]], timeout: float,
    liveness: Liveness | None = None,
) -> AsyncGenerator[str, None]:
    with metered(backend, "stream", messages) as meter:
        async with aclosing(_stream_backend(client, backend, messages, timeout, meter, liveness)) as parts:
            async for part in parts:
                meter.wrote(part)
                yield part


class StreamLines:
    """The ``data:`` chunks of one streamed answer, under the attempt's clock and, until the
    first chunk of any kind arrives, the first-chunk watchdog."""

    def __init__(self, response: httpx.Response, deadline: float, first_by: float | None,
                 meter: "Meter", liveness: Liveness | None) -> None:
        self.lines = response.aiter_lines()
        self.deadline = deadline
        self.first_by = first_by if first_by is not None and first_by < deadline else None
        self.meter = meter
        self.liveness = liveness
        self.alive = False
        self.done = False

    def clock(self) -> float:
        return self.deadline if self.alive or self.first_by is None else self.first_by

    async def next(self) -> StreamChunk | None:
        """The next chunk, or None at ``[DONE]`` (``done`` is then set) or the end of the body."""
        while True:
            try:
                async with asyncio.timeout_at(self.clock()):
                    line = await anext(self.lines, None)
            except TimeoutError:
                if not self.alive and self.first_by is not None:
                    raise ModelError(STALLED, retryable=True) from None
                raise
            if line is None:
                return None
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                self.done = True
                return None
            try:
                chunk = StreamChunk.model_validate_json(data)
            except ValidationError as error:
                raise ModelError("invalid_response") from error
            self.alive = True
            if self.liveness is not None:
                self.liveness.chunk()
            if chunk.usage is not None:
                self.meter.counted(chunk.usage)
            return chunk

    async def usage(self, asked: bool) -> None:
        if asked and self.meter.completion is None:
            await read_usage(self.lines, self.meter, self.deadline)


async def start_stream(
    client: httpx.AsyncClient, backend: Backend, meter: "Meter", deadline: float, build, *, wait: float | None = None,
) -> tuple[httpx.Response, float | None, bool]:
    """Send the request once its slot is free: the response, the watchdog's moment, and
    whether usage was asked for. The caller holds the slot until it closes the response."""
    asked = endpoint_url(backend) not in _no_stream_usage
    loop = asyncio.get_running_loop()
    first_by = loop.time() + wait if wait is not None else None
    try:
        async with asyncio.timeout_at(min(deadline, first_by) if first_by is not None else deadline):
            meter.start()
            response = await open_stream(client, backend, build(asked))
    except TimeoutError:
        if first_by is not None and first_by < deadline and loop.time() >= first_by - .01:
            raise ModelError(STALLED, retryable=True) from None
        raise
    return response, first_by, asked and endpoint_url(backend) not in _no_stream_usage


async def _stream_backend(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict[str, str]], timeout: float, meter: "Meter",
    liveness: Liveness | None = None,
) -> AsyncGenerator[str, None]:
    overdue = await yield_to_turns()
    deadline = asyncio.get_running_loop().time() + timeout
    response = None
    slots = endpoint_slots(backend)
    background = is_background()
    acquired = False
    emitted = False
    finished = False
    try:
        async with asyncio.timeout_at(deadline):
            await slots.acquire(background, overdue)
            acquired = True
            if not background:
                interactive_gate.begin_request()
        response, first_by, asked = await start_stream(
            client, backend, meter, deadline,
            lambda usage_: completion_request(client, backend, messages, stream=True, stream_usage=usage_,
                                              **(stream_options.get() or {})),
            wait=first_chunk_seconds() if liveness is None else liveness.wait)
        held = textual_calls.StreamFilter()
        if not response.is_success:
            raise status_error(response.status_code)

        stream = StreamLines(response, deadline, first_by, meter, liveness)
        while True:
            chunk = await stream.next()
            if chunk is None:
                finished = stream.done
                break
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            part = held.feed(choice.delta.content or "")
            if not emitted:
                part = part.lstrip()
            if part:
                emitted = True
                if liveness is not None:
                    liveness.text()
                yield part
            if choice.finish_reason is not None:
                rest, _ = held.finish()
                rest = rest if emitted else rest.lstrip()
                if rest:
                    emitted = True
                    if liveness is not None:
                        liveness.text()
                    yield rest
                if not emitted:
                    raise ModelError("empty_response", retryable=choice.finish_reason == "length")
                finished = True
                await stream.usage(asked)
                break
        if not finished:
            raise ModelError("incomplete_stream", retryable=True)
        rest, _ = held.finish()
        rest = rest if emitted else rest.lstrip()
        if rest:
            emitted = True
            yield rest
        if not emitted:
            raise ModelError("empty_response")
    except (TimeoutError, httpx.TransportError) as error:
        raise transport_failure(error, acquired) from error
    finally:
        try:
            if response is not None:
                await response.aclose()
        finally:
            if acquired:
                if not background:
                    interactive_gate.end_request()
                slots.release(background)


async def stream_answer(
    client: httpx.AsyncClient, settings: Settings, messages: list[dict[str, str]],
    record: Callable[[str, float, str], None], *, deadline: float | None = None,
) -> AsyncGenerator[str, None]:
    order = attempt_order(settings)
    failure: ModelError | None = None
    liveness = Liveness(record)
    first_started = perf_counter()
    for index, (role, backend, timed_as) in enumerate(order):
        if failure is not None and voice_gave_up(first_started):
            break
        if role == RETRY:
            await asyncio.sleep(RETRY_PAUSE_SECONDS)
        started = perf_counter()
        liveness.attempt(role, started)
        liveness.wait = first_chunk_wait(first_started, last=index == len(order) - 1)
        emitted = False
        budget = backend_timeout(settings, timed_as)
        window = attempt_window(budget, deadline)
        if window is None:
            if role == RETRY:
                break  # no room for one more: the last failure stands
            record(role, started, NO_TIME)
            continue
        try:
            async with aclosing(stream_backend(client, backend, messages, window, liveness)) as parts:
                async for part in parts:
                    emitted = True
                    yield part
        except ModelError as error:
            if cut_by_turn(window, budget, deadline):
                # The turn's clock ended this attempt, not the backend: nothing is rested
                # for it, and no later attempt has room either.
                record(role, started, NO_TIME)
                raise ModelError(NO_TIME, retryable=False) from error
            record(role, started, error.reason)
            failed(backend, error)
            if emitted or not worth_retrying(error) or index == len(order) - 1:
                raise
            failure = error
        else:
            recovered(backend)
            record(role, started, "ok")
            return
    raise failure or ModelError(NO_TIME, retryable=False)


def text_calls(written: list[tuple[str, str]]) -> list[ToolCall]:
    return [ToolCall(id=f"text_{uuid4().hex[:12]}", function=Function(name=name, arguments=arguments))
            for name, arguments in written]


def named_calls(choice: Choice) -> list[ToolCall]:
    return [call for call in (choice.message.tool_calls or []) if call.function.name]


async def complete_tool(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict], tools: list[dict], timeout: float,
    *, response_format: dict | None = None, thinking: bool | None = None, tool_choice: str = "auto",
) -> ToolCompletion:
    with metered(backend, "tools", messages) as meter:
        return await _complete_tool(client, backend, messages, tools, timeout, meter,
                                    response_format=response_format, thinking=thinking, tool_choice=tool_choice)


async def _complete_tool(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict], tools: list[dict], timeout: float,
    meter: "Meter", *, response_format: dict | None = None, thinking: bool | None = None,
    tool_choice: str = "auto",
) -> ToolCompletion:
    sent = False

    async def send(format: dict | None) -> httpx.Response:
        nonlocal sent
        async with asyncio.timeout(timeout):
            async with request_slot(backend, overdue):
                sent = True
                meter.start()
                return await client.send(completion_request(
                    client, backend, messages, stream=False, tools=tools,
                    response_format=format, thinking=thinking, tool_choice=tool_choice,
                    max_tokens=_tool_call_tokens.get() or 384,
                ))

    overdue = await yield_to_turns()
    try:
        response = await send(response_format)
        if response_format is not None and response.status_code in REFUSED_SCHEMA:
            # This backend will not hold a schema. Ask again in words and read what comes.
            response = await send(None)
    except (TimeoutError, httpx.TransportError) as error:
        raise transport_failure(error, sent) from error

    if not response.is_success:
        raise status_error(response.status_code)

    try:
        completion = Completion.model_validate_json(response.content)
        choice = completion.choices[0]
    except (ValidationError, IndexError) as error:
        raise ModelError("invalid_response") from error

    note_output_length(choice.finish_reason)
    refund_output(response, completion)
    meter.read(completion, choice.message.content, choice.message.tool_calls)
    calls = named_calls(choice)
    text = (choice.message.content or "").strip()
    if textual_calls.has_markup(text):
        # The server's parser missed a call the model wrote as text: run it, never say it.
        text, written = textual_calls.parse(text)
        if not calls:
            calls = text_calls(written)
    if not text and not calls:
        raise ModelError("empty_response", retryable=choice.finish_reason == "length")
    return ToolCompletion(text=text, tool_calls=calls, finish_reason=choice.finish_reason)


async def answer_with_tools(
    client: httpx.AsyncClient, settings: Settings, messages: list[dict], tools: list[dict],
    record: Callable[[str, float, str], None], *,
    response_format: dict | None = None, thinking: bool | None = None,
    deadline: float | None = None, tool_choice: str = "auto",
) -> ToolCompletion:
    order = attempt_order(settings)
    failure: ModelError | None = None
    for index, (role, backend, timed_as) in enumerate(order):
        if role == RETRY:
            await asyncio.sleep(RETRY_PAUSE_SECONDS)
        started = perf_counter()
        budget = backend_timeout(settings, timed_as)
        window = attempt_window(budget, deadline)
        if window is None:
            if role == RETRY:
                break  # no room for one more: the last failure stands
            record(role, started, NO_TIME)
            continue
        try:
            result = await complete_tool(client, backend, messages, tools, window,
                                         response_format=response_format, thinking=thinking,
                                         tool_choice=tool_choice)
        except ModelError as error:
            if cut_by_turn(window, budget, deadline):
                # The turn's clock ended this attempt, not the backend: nothing is rested
                # for it, and no later attempt has room either.
                record(role, started, NO_TIME)
                raise ModelError(NO_TIME, retryable=False) from error
            record(role, started, error.reason)
            failed(backend, error)
            if not worth_retrying(error) or index == len(order) - 1:
                raise
            failure = error
        else:
            recovered(backend)
            record(role, started, "ok")
            return result
    raise failure or ModelError(NO_TIME, retryable=False)


async def stream_backend_tools(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict], tools: list[dict], timeout: float,
    tool_choice: str = "auto", liveness: Liveness | None = None,
) -> AsyncGenerator[tuple[str, object], None]:
    with metered(backend, "stream_tools", messages) as meter:
        async with aclosing(_stream_backend_tools(
            client, backend, messages, tools, timeout, meter, tool_choice, liveness,
        )) as parts:
            async for kind, value in parts:
                meter.wrote(value)
                yield kind, value


async def _stream_backend_tools(
    client: httpx.AsyncClient, backend: Backend, messages: list[dict], tools: list[dict], timeout: float,
    meter: "Meter", tool_choice: str = "auto", liveness: Liveness | None = None,
) -> AsyncGenerator[tuple[str, object], None]:
    overdue = await yield_to_turns()
    deadline = asyncio.get_running_loop().time() + timeout
    response = None
    slots = endpoint_slots(backend)
    background = is_background()
    acquired = False
    emitted = False
    finished = False
    calls: dict[int, dict] = {}
    try:
        async with asyncio.timeout_at(deadline):
            await slots.acquire(background, overdue)
            acquired = True
            if not background:
                interactive_gate.begin_request()
        response, first_by, asked = await start_stream(
            client, backend, meter, deadline,
            lambda usage_: completion_request(client, backend, messages, stream=True, tools=tools,
                                              tool_choice=tool_choice, stream_usage=usage_),
            wait=first_chunk_seconds() if liveness is None else liveness.wait)
        held = textual_calls.StreamFilter()
        if not response.is_success:
            raise status_error(response.status_code)

        stream = StreamLines(response, deadline, first_by, meter, liveness)
        while True:
            chunk = await stream.next()
            if chunk is None:
                finished = stream.done
                break
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.delta.tool_calls and liveness is not None:
                liveness.tool_call()
            part = held.feed(choice.delta.content or "")
            if not emitted:
                part = part.lstrip()
            if part:
                emitted = True
                if liveness is not None:
                    liveness.text()
                yield "text", part
            for call in choice.delta.tool_calls or []:
                slot = calls.setdefault(call.index or 0, {"id": None, "name": "", "arguments": ""})
                slot["id"] = call.id or slot["id"]
                slot["name"] = call.function.name or slot["name"]
                slot["arguments"] += call.function.arguments or ""
            if choice.finish_reason is not None:
                finished = True
                await stream.usage(asked)
                break
        if not finished:
            raise ModelError("incomplete_stream", retryable=True)
        rest, markup = held.finish()
        if rest.strip():
            emitted = True
            if liveness is not None and not markup:
                liveness.text()
            yield "text", rest
        written = textual_calls.parse(markup)[1] if markup and not calls else []
        if written:
            if liveness is not None:
                liveness.tool_call()
            yield "tools", text_calls(written)
            return
        if not emitted and not calls:
            raise ModelError("empty_response")
        if calls:
            yield "tools", [
                ToolCall(id=slot["id"], function=Function(name=slot["name"], arguments=slot["arguments"]))
                for _, slot in sorted(calls.items())
            ]
    except (TimeoutError, httpx.TransportError) as error:
        raise transport_failure(error, acquired) from error
    finally:
        try:
            if response is not None:
                await response.aclose()
        finally:
            if acquired:
                if not background:
                    interactive_gate.end_request()
                slots.release(background)


async def stream_answer_tools(
    client: httpx.AsyncClient, settings: Settings, messages: list[dict], tools: list[dict],
    record: Callable[[str, float, str], None], *, deadline: float | None = None, tool_choice: str = "auto",
) -> AsyncGenerator[tuple[str, object], None]:
    order = attempt_order(settings)
    failure: ModelError | None = None
    liveness = Liveness(record)
    first_started = perf_counter()
    for index, (role, backend, timed_as) in enumerate(order):
        if failure is not None and voice_gave_up(first_started):
            break
        if role == RETRY:
            await asyncio.sleep(RETRY_PAUSE_SECONDS)
        started = perf_counter()
        liveness.attempt(role, started)
        liveness.wait = first_chunk_wait(first_started, last=index == len(order) - 1)
        emitted = False
        budget = backend_timeout(settings, timed_as)
        window = attempt_window(budget, deadline)
        if window is None:
            if role == RETRY:
                break  # no room for one more: the last failure stands
            record(role, started, NO_TIME)
            continue
        try:
            async with aclosing(stream_backend_tools(client, backend, messages, tools, window, tool_choice,
                                                     liveness)) as parts:
                async for kind, payload in parts:
                    if kind == "text":
                        emitted = True
                    yield kind, payload
        except ModelError as error:
            if cut_by_turn(window, budget, deadline):
                # The turn's clock ended this attempt, not the backend: nothing is rested
                # for it, and no later attempt has room either.
                record(role, started, NO_TIME)
                raise ModelError(NO_TIME, retryable=False) from error
            record(role, started, error.reason)
            failed(backend, error)
            if emitted or not worth_retrying(error) or index == len(order) - 1:
                raise
            failure = error
        else:
            recovered(backend)
            record(role, started, "ok")
            return
    raise failure or ModelError(NO_TIME, retryable=False)
