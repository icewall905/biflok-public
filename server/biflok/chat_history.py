"""The person's own conversation as a chat thread, for the clients that show one.

The transcript already keeps one thread per person across every channel: a voice turn at a
satellite that recognised the speaker, a console or app message and a Matrix message all land
in ``p:<person>:<assistant>``. The console chat, the Android app and the Desktop bee each kept
only what was typed into them, so a recognised voice turn never showed up there. This reads
the thread back as messages, oldest first, each with the channel it arrived on.

Only the person's own thread is read, by its thread key and by the person's key, so neither a
pattern nor a stray row can hand one person another person's words. A voice turn the house did
not recognise is in the satellite's thread, not here, and is never shown.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_CONTENT = 8192


def _messages(row: dict) -> list[dict]:
    """One transcript row as the messages a chat shows: the question, then the answer."""
    at = row["created_at"].isoformat()
    base = {"turn": row["id"], "at": at, "channel": row["channel"]}
    found = []
    if row["kind"] != "outbound" and row["user_text"]:
        found.append({**base, "id": f"{row['id']}:user", "role": "user",
                      "content": row["user_text"][:MAX_CONTENT]})
    if row["reply_text"]:
        found.append({**base, "id": f"{row['id']}:assistant", "role": "assistant",
                      "content": row["reply_text"][:MAX_CONTENT]})
    return found


async def recent(engine: AsyncEngine, person: str, *, limit: int = DEFAULT_LIMIT,
                 before: int | None = None, since: datetime | None = None) -> dict:
    """The newest ``limit`` exchanges of the person's thread, oldest first.

    ``before`` is the ``turn`` of the oldest row already shown, for paging back; ``next_before``
    is the cursor for the next page, or ``None`` when the thread has nothing older.
    """
    limit = max(1, min(limit, MAX_LIMIT))
    async with engine.connect() as connection:
        rows = [dict(row) for row in (await connection.execute(text("""
            SELECT id, created_at, channel, kind, user_text, reply_text FROM conversation_turns
            WHERE person_key = :person AND thread_key LIKE :thread ESCAPE '\\'
                AND (CAST(:before AS bigint) IS NULL OR id < :before)
                AND (CAST(:since AS timestamptz) IS NULL OR created_at >= :since)
            ORDER BY created_at DESC, id DESC
            LIMIT :limit
        """), {"person": person, "thread": f"p:{_like(person)}:%", "before": before,
               "since": since, "limit": limit + 1})).mappings()]
    more = len(rows) > limit
    rows = rows[:limit]
    messages = [message for row in reversed(rows) for message in _messages(row)]
    return {"messages": messages, "next_before": rows[-1]["id"] if more and rows else None}


def _like(value: str) -> str:
    """A person key as a literal inside a LIKE pattern."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
