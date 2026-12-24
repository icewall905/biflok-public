"""Note-taker for Hale's chat memory (HB-17, 04 §4.7).

After a chat exchange is saved, one ``llm.complete`` call on role ``primary`` with the
``health.note_taker`` prompt (port of n8n's ``chat_preparenote.js``) rewrites the running
note Hale reads on the next turn. The note is at most 120 words of whole ``"- "`` lines
and is stored through ``PUT /chat/note`` with the saved turn's ``through_turn_id``; an
older note answers ``{"stale": true}`` and is not counted as saved. A parsing, model or
save failure is logged by role or exception class only (never content) and returns a
failed :class:`NoteResult` instead of raising. Tests use a fake model and client (or
``httpx.MockTransport``); no network, model endpoint or database is involved.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
import logging
import re
from typing import Any
from zoneinfo import ZoneInfo

from .. import llm, model_settings
from ..hive.schema import contains_secret
from .prompt import HEALTH_NOTE_TAKER

logger = logging.getLogger(__name__)

PROMPT_KEY = "health.note_taker"
DEFAULT_PROMPT = HEALTH_NOTE_TAKER
DEFAULT_TIMEZONE = "Europe/Copenhagen"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_TOKENS = 512
MAX_WORDS = 120
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

_THINK = re.compile(r"<think\b[^>]*>.*?</think>", re.DOTALL | re.IGNORECASE)
_CONTROL = re.compile(r"<\|.*?\|>", re.DOTALL)
_FENCE = re.compile(r"\s*```[A-Za-z0-9_-]*\s*")

ModelCall = Callable[[str, list[dict[str, Any]]], Awaitable[str]]


@dataclass(frozen=True)
class NoteResult:
    """Outcome of one note-taker attempt."""

    note: str | None
    saved: bool
    stale: bool = False
    turn_id: int | None = None
    error: str | None = None


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _zone(name: str) -> ZoneInfo | dt_timezone:
    try:
        return ZoneInfo(name)
    except Exception:
        return dt_timezone.utc


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            return datetime.fromisoformat(candidate)
        except ValueError:
            return None
    return None


def _format_at(value: Any, tz: ZoneInfo | dt_timezone) -> str:
    dt = _parse_datetime(value)
    if dt is None:
        raw = _text(value).strip()
        return raw or "unknown"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.astimezone(tz)
    return f"{WEEKDAYS[dt.weekday()]} {dt.strftime('%d/%m %H:%M')}"


def _at_of(exchange: Any) -> Any:
    raw = _field(exchange, "sent_at")
    if raw is None or _text(raw).strip() == "":
        raw = _field(exchange, "at")
    return raw


def _writes_text(writes: Any) -> str:
    if not writes:
        return "NOTHING"
    if isinstance(writes, str):
        parts = [part.strip() for part in writes.splitlines() if part.strip()]
    elif isinstance(writes, Mapping):
        parts = [str(part).strip() for part in writes.values() if str(part).strip()]
    else:
        try:
            parts = [str(part).strip() for part in writes if str(part).strip()]
        except TypeError:
            parts = [_text(writes).strip()]
    return " | ".join(parts) or "NOTHING"


def _previous_text(previous_note: Any) -> str:
    if previous_note is None:
        return "none yet"
    if isinstance(previous_note, Mapping):
        summary = _text(previous_note.get("summary")).strip()
        if not summary:
            return "none yet"
        as_of = _text(previous_note.get("as_of")).strip()
        return f"{summary}\n(as of {as_of})" if as_of else summary
    return _text(previous_note).strip() or "none yet"


def _format_exchange(exchange: Any, name: str, tz: ZoneInfo | dt_timezone) -> str:
    at = _format_at(_at_of(exchange), tz)
    user = _text(_field(exchange, "user_text"))
    photo = _text(_field(exchange, "photo_note"))
    reply = _text(_field(exchange, "reply_text"))
    said = f"[{at}] {name} said: {user}" + (f" [{photo}]" if photo else "")
    writes = _writes_text(_field(exchange, "writes"))
    return f"{said}\n  Hale replied: {reply}\n  Written to the database: {writes}"


def prepare_messages(
    exchange: Any, *, prior_turns: Iterable[Any] = (), previous_note: Any = None,
    person_name: str | None = None, now: Any = None,
    timezone: str = DEFAULT_TIMEZONE, prompt: str | None = None,
) -> list[dict[str, str]]:
    """Build the note-taker chat messages: system prompt plus the time, previous note
    and oldest-first exchanges ending with the current one."""
    tz = _zone(timezone)
    name = person_name or "the person"
    if now is None:
        now_dt = datetime.now(tz)
    else:
        parsed = _parse_datetime(now)
        if parsed is None:
            now_dt = now
        elif parsed.tzinfo is None:
            now_dt = parsed.replace(tzinfo=tz)
        else:
            now_dt = parsed.astimezone(tz)
    prior = list(prior_turns) if prior_turns is not None else []
    formatted = [_format_exchange(turn, name, tz) for turn in [*prior, exchange]]
    exchanges = "\n\n".join(formatted)
    user = (
        f"Current time: {_format_at(now_dt, tz)} ({timezone})\n\n"
        f"PREVIOUS NOTE:\n{_previous_text(previous_note)}\n\n"
        "EXCHANGES, oldest first (the last one just happened):\n\n"
        f"{exchanges}\n\n"
        "Write the updated note."
    )
    system = DEFAULT_PROMPT if prompt is None else prompt
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_note(raw: Any) -> str | None:
    """Clean the model answer and keep whole lines up to 120 whitespace words.

    An over-long first line alone falls back to its first 120 words; otherwise whole
    lines are kept in order until adding the next would exceed the limit. Empty or
    shorter-than-5-character results are ``None``.
    """
    if not isinstance(raw, str):
        return None
    text = _CONTROL.sub("", _THINK.sub("", raw)).strip()
    lines = [line for line in text.splitlines() if not _FENCE.fullmatch(line)]
    cleaned = [line.strip() for line in lines if line.strip()]
    if not cleaned:
        return None
    first_words = cleaned[0].split()
    if len(first_words) > MAX_WORDS:
        return " ".join(first_words[:MAX_WORDS])
    kept: list[str] = []
    total = 0
    for line in cleaned:
        count = len(line.split())
        if total + count > MAX_WORDS:
            break
        kept.append(line)
        total += count
    note = "\n".join(kept)
    return note if len(note) >= 5 else None


def model_call(
    client: Any, settings: Any, saved: Any | None = None, *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS, max_tokens: int = DEFAULT_MAX_TOKENS,
) -> ModelCall:
    """A :data:`ModelCall` over ``llm.complete`` resolving roles through ``model_settings``."""
    async def call(role: str, messages: list[dict[str, Any]]) -> str:
        chosen = model_settings.endpoint_for_role(role, settings, saved)
        if chosen is None:
            raise llm.ModelError("no_endpoint")
        backend, _endpoint = chosen
        return await llm.complete(
            client, backend, messages, timeout, max_tokens=max_tokens, thinking=False,
        )

    return call


async def take_note(
    exchange: Any, *, turn_id: Any, client: Any, call_model: ModelCall,
    prior_turns: Iterable[Any] = (), previous_note: Any = None,
    person: str | None = None, person_name: str | None = None, now: Any = None,
    timezone: str = DEFAULT_TIMEZONE, prompt: str | None = None,
    idempotency_key: str | None = None,
) -> NoteResult:
    """Rewrite and save the running note; never raises on model, parse or save failure."""
    if isinstance(turn_id, bool) or not isinstance(turn_id, int):
        return NoteResult(note=None, saved=False, error="invalid_turn_id")
    messages = prepare_messages(
        exchange, prior_turns=prior_turns, previous_note=previous_note,
        person_name=person_name, now=now, timezone=timezone, prompt=prompt,
    )
    try:
        raw = await call_model(model_settings.PRIMARY_ROLE, messages)
    except Exception as error:
        logger.warning("Note-taker model call failed on role %s: %s",
                       model_settings.PRIMARY_ROLE, type(error).__name__)
        return NoteResult(note=None, saved=False, turn_id=turn_id, error=type(error).__name__)
    note = parse_note(raw)
    if note is None:
        return NoteResult(note=None, saved=False, turn_id=turn_id, error="invalid_output")
    if contains_secret(note):
        return NoteResult(note=None, saved=False, turn_id=turn_id, error="secret_rejected")
    try:
        response = await client.put_chat_note(
            summary=note, through_turn_id=turn_id, person=person,
            idempotency_key=idempotency_key,
        )
    except Exception as error:
        logger.warning("Note-taker save failed: %s", type(error).__name__)
        return NoteResult(note=note, saved=False, turn_id=turn_id, error=type(error).__name__)
    stale = bool(response.get("stale")) if isinstance(response, Mapping) else False
    return NoteResult(note=note, saved=not stale, stale=stale, turn_id=turn_id)


__all__ = [
    "NoteResult",
    "PROMPT_KEY",
    "DEFAULT_PROMPT",
    "take_note",
    "prepare_messages",
    "parse_note",
    "model_call",
]
