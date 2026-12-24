"""Keep the conversation transcript: one row per exchange, or per message we sent.

A row is written whether or not the trace of its turn is retained, because the trace is
pruned after 30 days while the conversation stays. Every row carries the channel it
arrived on and a thread key. The thread key is what every later read filters on, so it is
built once, here: one person is one thread across voice, Matrix and the console, while a
shared satellite, a group room and an anonymous caller each keep a thread of their own.

Two kinds of turn are not the person's own conversation and are not written at all: a
turn an administrator staged in the console lab, and a turn a standing agent speaks for
someone. A message the assistant sends on its own has no user text, and is written by
``record_outbound`` with the kind ``outbound``.
"""

import json
from time import perf_counter

from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

Session = AsyncConnection | AsyncSession

TRUSTED = frozenset({"verified", "recognized"})
# The principal sources that speak for the administrator rather than for the person.
UNRECORDED_SOURCES = frozenset({"console_lab", "agent"})
# The sources that are a channel in their own name; everything else is the API.
CARRIED_CHANNELS = frozenset({"matrix", "console"})
MATRIX_PREFIX = "matrix:"
# An outbound row has no inbound source; the assistant is where it came from.
OUTBOUND_SOURCE = "outbound"


def channel_of(source: str, turn) -> str:
    """The channel a turn arrived on: a satellite is voice, whoever carried the audio."""
    if turn.satellite_id:
        return "voice"
    return source if source in CARRIED_CHANNELS else "api"


def room_of(turn) -> str | None:
    """The Matrix room a turn was said in, taken from its conversation id."""
    conversation = turn.conversation_id or ""
    return conversation.removeprefix(MATRIX_PREFIX) if conversation.startswith(MATRIX_PREFIX) else None


def thread_key(principal, turn, assistant_id: str) -> str:
    """The thread a turn belongs to: the person's own, else the place it happened.

    A person with a recognized or verified identity keeps one thread everywhere, and so
    does a probable match that inherited a thread from a speaker heard on the same
    satellite a moment earlier. Everybody else falls back to the satellite they stood at,
    the shared room they typed in, or the conversation they came with.
    """
    person = principal.person_key
    if person and (principal.trust in TRUSTED or getattr(principal, "sticky", False)):
        return f"p:{person}:{assistant_id}"
    if turn.satellite_id:
        return f"s:{turn.satellite_id}"
    if principal.shared and (room := room_of(turn)) is not None:
        return f"m:{room}"
    return f"c:{turn.conversation_id or turn.turn_id}"


def recalled_refs(trace) -> list[dict]:
    """What the turn's prompt recalled: saved memories and episodes, by kind and id."""
    refs = [{"kind": "memory", "id": int(value)} for value in (getattr(trace, "recalled_ids", None) or [])]
    for item in getattr(trace, "recall_items", None) or []:
        if item.kind in {"memory", "episode"}:
            ref = {"kind": item.kind, "id": int(item.id)}
            if ref not in refs:
                refs.append(ref)
    return refs


async def record(session: Session, *, trace, principal, turn, reply_text: str,
                 assistant_id: str, source: str) -> int | None:
    """Store one exchange, or nothing when the turn was not the person's own talk."""
    if principal.source in UNRECORDED_SOURCES:
        return None
    started = perf_counter()
    key = thread_key(principal, turn, assistant_id)
    transcript_id = await session.scalar(sql_text("""
        INSERT INTO conversation_turns (
            turn_id, assistant_id, person_key, trust, sticky, thread_key, channel, source,
            satellite_id, device_id, area_id, room_id, conversation_id, user_text, reply_text, kind,
            recalled
        ) VALUES (
            :turn_id, :assistant_id, :person, :trust, :sticky, :thread, :channel, :source,
            :satellite, :device, :area, :room, :conversation, :user_text, :reply_text, 'exchange',
            CAST(:recalled AS jsonb)
        )
        RETURNING id
    """), {
        "turn_id": turn.turn_id, "assistant_id": assistant_id, "person": principal.person_key,
        "trust": principal.trust, "sticky": getattr(principal, "sticky", False), "thread": key,
        "channel": channel_of(source, turn), "source": source, "satellite": turn.satellite_id,
        "device": turn.device_id, "area": turn.area_id, "room": room_of(turn),
        "conversation": turn.conversation_id, "user_text": turn.text, "reply_text": reply_text,
        "recalled": json.dumps(recalled_refs(trace)),
    })
    if trace is not None:
        trace.record("transcript.record", started)
        trace.diagnostic("transcript.record", id=transcript_id, thread_key=key)
    return transcript_id


async def record_outbound(session: Session, *, person_key: str | None, assistant_id: str,
                          channel: str, text: str, outbound_kind: str, room_id: str | None = None,
                          satellite_id: str | None = None) -> int:
    """Store a message the assistant sent on its own and return its row id.

    The message is in the person's own thread when we know who it was for, and otherwise
    in the thread of the satellite or the room it was sent to.
    """
    if person_key:
        key, trust = f"p:{person_key}:{assistant_id}", "verified"
    elif satellite_id:
        key, trust = f"s:{satellite_id}", "household"
    elif room_id:
        key, trust = f"m:{room_id}", "household"
    else:
        raise ValueError("An outbound turn needs a person, a satellite or a room")
    return await session.scalar(sql_text("""
        INSERT INTO conversation_turns (
            assistant_id, person_key, trust, thread_key, channel, source, satellite_id, room_id,
            user_text, reply_text, kind, outbound_kind, recallable
        ) VALUES (
            :assistant_id, :person, :trust, :thread, :channel, :source, :satellite, :room,
            NULL, :reply_text, 'outbound', :outbound_kind, :recallable
        )
        RETURNING id
    """), {
        "assistant_id": assistant_id, "person": person_key or None, "trust": trust, "thread": key,
        "channel": channel, "source": OUTBOUND_SOURCE, "satellite": satellite_id, "room": room_id,
        "reply_text": text, "outbound_kind": outbound_kind,
        # An apology for a turn that could not finish says nothing about its subject.
        "recallable": outbound_kind != "background_failure",
    })
