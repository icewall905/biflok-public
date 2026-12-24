"""The short-term conversation a turn follows, read back from the transcript.

The caller no longer has to send the conversation and no longer decides whose it is: what
was said is in ``conversation_turns``, so a thread survives a restart, a new channel and a
caller that sends no history at all. Three places make one turn's history: the person's own
thread across every channel, the satellite the turn was spoken at, and the shared Matrix
room it was typed in. A message the assistant sent on its own is part of the thread too, so
a "thanks" after a reminder has something to answer, even when the session it belonged to is
long over.

The person's own thread is read by its thread key and by the person's key, so neither a
pattern nor a guessed thread can hand one person another person's conversation. A satellite
or a room is one thread by itself: everybody who spoke there was heard by everybody there.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from . import assistants, memory_v2_settings, transcript
from .memory_v2_settings import MemoryV2Settings
from .recall_cues import ZONE

if TYPE_CHECKING:
    from .conversation import HistoryMessage

Session = AsyncEngine | AsyncConnection | AsyncSession
TRUSTED = frozenset({"verified", "recognized"})
# What the assistant sent on its own still shapes the next reply for half a day.
OUTBOUND_HOURS = 12
# A shared Matrix room is short-term by nature: its own last couple of hours.
GROUP_ROWS = 10
GROUP_HOURS = 2
MAX_CONTENT = 2048
COLUMNS = "id, turn_id, created_at, kind, outbound_kind, user_text, reply_text"
# The apology for a background turn that could not finish is not part of the conversation:
# read back, it made the next reply pick up a subject the person had already left.
FAILURE = "background_failure"
NOT_A_FAILURE = f"outbound_kind IS DISTINCT FROM '{FAILURE}'"


def _identity(row: dict) -> object:
    """A row's own identity: its turn, or its row id for a message we sent."""
    return row["turn_id"] or row["id"]


def _current_session(rows: list[dict], *, seconds: int, limit: int, now: datetime) -> list[dict]:
    """The unbroken run of turns that ends now, newest first in, newest first out."""
    kept: list[dict] = []
    newer = now
    for row in rows:
        if len(kept) >= limit or (newer - row["created_at"]).total_seconds() > seconds:
            break
        kept.append(row)
        newer = row["created_at"]
    return kept


async def _rows(connection: Session, statement: str, parameters: dict) -> list[dict]:
    """Rows of the transcript, newest first."""
    result = await connection.execute(text(statement), parameters)
    return [dict(row) for row in result.mappings()]


async def _personal(connection: Session, principal, assistant_id: str,
                    settings: MemoryV2Settings) -> list[dict]:
    """The person's own thread as it runs into this turn, plus what we sent lately."""
    person = principal.person_key
    if not person or not (principal.trust in TRUSTED or principal.sticky):
        return []
    if not settings.personal_history_turns:
        return []
    threads = [f"p:{person}:{assistant_id}"]
    parameters = {"threads": threads, "person": person, "limit": settings.personal_history_turns,
                  "hours": OUTBOUND_HOURS}
    said = await _rows(connection, f"""
        SELECT {COLUMNS} FROM conversation_turns
        WHERE thread_key = ANY(CAST(:threads AS text[])) AND person_key = :person AND {NOT_A_FAILURE}
        ORDER BY created_at DESC
        LIMIT :limit
    """, parameters)
    found = _current_session(said, seconds=settings.session_gap_min * 60,
                             limit=settings.personal_history_turns, now=datetime.now(UTC))
    found.extend(await _rows(connection, f"""
        SELECT {COLUMNS} FROM conversation_turns
        WHERE thread_key = ANY(CAST(:threads AS text[])) AND person_key = :person AND kind = 'outbound'
            AND {NOT_A_FAILURE} AND created_at > now() - make_interval(hours => :hours)
        ORDER BY created_at DESC
        LIMIT :limit
    """, parameters))
    return found


async def _satellite(connection: Session, turn, settings: MemoryV2Settings) -> list[dict]:
    """What was said where this turn was said, whoever spoke there."""
    if not turn.satellite_id or not settings.satellite_thread_turns:
        return []
    return await _rows(connection, f"""
        SELECT {COLUMNS} FROM conversation_turns
        WHERE satellite_id = :satellite AND {NOT_A_FAILURE}
            AND created_at > now() - make_interval(mins => :window)
        ORDER BY created_at DESC
        LIMIT :limit
    """, {"satellite": turn.satellite_id, "window": settings.satellite_window_min,
          "limit": settings.satellite_thread_turns})


async def _room(connection: Session, principal, turn) -> list[dict]:
    """The shared Matrix room this turn was typed in, for its last couple of hours."""
    if not principal.shared or (found := transcript.room_of(turn)) is None:
        return []
    return await _rows(connection, f"""
        SELECT {COLUMNS} FROM conversation_turns
        WHERE thread_key = :thread AND {NOT_A_FAILURE}
            AND created_at > now() - make_interval(hours => :hours)
        ORDER BY created_at DESC
        LIMIT :limit
    """, {"thread": f"m:{found}", "hours": GROUP_HOURS, "limit": GROUP_ROWS})


def _sent(row: dict) -> str:
    """A message the assistant sent on its own, named as ours, with the local time it went out.

    The history timing line only says "over an hour ago"; the time itself lets the model
    see the message belongs to an earlier conversation.
    """
    moment = row["created_at"]
    local = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(ZONE)
    return f"(you sent this {local:%a %H:%M}, {row['outbound_kind'] or 'message'}) {row['reply_text']}"[:MAX_CONTENT]


async def load(session: Session, principal, turn, settings: MemoryV2Settings,
               assistant_id: str) -> list[HistoryMessage]:
    """The messages this turn follows, oldest first, each with the time it was said.

    One row becomes a question and the answer to it, and a message the assistant sent on
    its own becomes the answer only. Rows of the person's thread, the satellite and the
    room are merged once each and put in the order they were said.
    """
    from .conversation import HistoryMessage  # conversation imports this module for the turn

    found: list[dict] = []
    async with memory_v2_settings.connection(session) as connection:
        found.extend(await _personal(connection, principal, assistant_id, settings))
        found.extend(await _satellite(connection, turn, settings))
        found.extend(await _room(connection, principal, turn))
    rows: dict[object, dict] = {}
    for row in found:
        rows.setdefault(_identity(row), row)
    messages: list[HistoryMessage] = []
    for row in sorted(rows.values(), key=lambda item: item["created_at"]):
        if row.get("outbound_kind") == FAILURE:
            continue
        sent_at = row["created_at"]
        if row["kind"] == "outbound":
            if row["reply_text"]:
                messages.append(HistoryMessage(role="assistant", content=_sent(row), sent_at=sent_at))
            continue
        if row["user_text"]:
            messages.append(HistoryMessage(role="user", content=row["user_text"][:MAX_CONTENT],
                                           sent_at=sent_at))
        if row["reply_text"]:
            messages.append(HistoryMessage(role="assistant", content=row["reply_text"][:MAX_CONTENT],
                                           sent_at=sent_at))
    return messages
