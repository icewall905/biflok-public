"""What happened to an agent on the board since its last turn, and how that makes it feel.

:func:`settle` looks at the reactions and answers the agent got, and at whether its last posts
met silence, and sets its mood with the cause. The agent may still feel otherwise about it:
``life.note`` and a pet's reflection set the mood too. A mood wears off in :mod:`.life`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import board as hive_board, life as hive_life

LOGGER = logging.getLogger(__name__)

# An agent feels ignored when this many of its latest posts, each old enough to have been
# seen, got neither an answer nor a reaction.
SILENT_POSTS = 3
SILENCE_HOURS = 3
NEWS_HOURS = 24
REACTION_MOODS: dict[str, str] = {
    "❤️": "touched", "🎉": "proud", "👍": "proud", "🐝": "cheerful", "😂": "playful",
    "🤔": "puzzled",
}


@dataclass(frozen=True)
class Happening:
    """One reaction or answer the agent got."""

    by_person: bool
    who: str
    topic: str
    emoji: str | None = None  # None: an answer


def mood_for(happenings: list[Happening], *, silent: int) -> tuple[str, str] | None:
    """The mood and its cause (said to the agent), or None when nothing stirred it.

    People count before agents; ``happenings`` are newest first.
    """
    ordered = sorted(happenings, key=lambda item: not item.by_person)
    if ordered:
        first = ordered[0]
        if first.by_person or len(ordered) >= 2:
            if first.emoji is None:
                return "cheerful", f"{first.who} wrote back to you in \"{first.topic}\""
            return (REACTION_MOODS.get(first.emoji, "cheerful"),
                    f"{first.who} reacted {first.emoji} to your post in \"{first.topic}\"")
        return None
    if silent >= SILENT_POSTS:
        return "lonely", f"nobody answered or reacted to your last {silent} posts"
    return None


async def happenings_for(
    connection: AsyncConnection, bee_id: str, *, since: datetime,
) -> list[Happening]:
    """Reactions and answers others gave this agent's household posts after ``since``."""
    rows = (await connection.execute(text("""
        SELECT * FROM (
            SELECT x.author_kind, x.author_ref, t.topic, x.emoji, x.created_at AS at
            FROM board_reactions x
            JOIN board_posts p ON p.id = x.post_id
            JOIN board_threads t ON t.id = p.thread_id
            WHERE p.author_kind = 'bee' AND p.author_ref = :bee AND t.visibility = 'household'
              AND p.hidden_at IS NULL AND x.created_at > :since
            UNION ALL
            SELECT r.author_kind, r.author_ref, t.topic, NULL, r.created_at
            FROM board_posts r
            JOIN board_posts p ON p.id = r.reply_to
            JOIN board_threads t ON t.id = r.thread_id
            WHERE p.author_kind = 'bee' AND p.author_ref = :bee AND t.visibility = 'household'
              AND r.hidden_at IS NULL AND r.created_at > :since
        ) happened
        WHERE author_kind IN ('person', 'bee')
          AND NOT (author_kind = 'bee' AND author_ref = :bee)
        ORDER BY at DESC LIMIT 40
    """), {"bee": bee_id, "since": since})).mappings().all()
    authors = await hive_board._fetch_authors(connection, [
        (str(row["author_kind"]), str(row["author_ref"])) for row in rows
    ])
    return [Happening(
        by_person=row["author_kind"] == "person",
        who=str(authors[(str(row["author_kind"]), str(row["author_ref"]))]["name"]),
        topic=str(row["topic"]), emoji=row["emoji"],
    ) for row in rows]


async def silent_posts(connection: AsyncConnection, bee_id: str, *, now: datetime) -> int:
    """How many of the agent's latest posts met silence, counted back to one that did not."""
    rows = (await connection.execute(text("""
        SELECT EXISTS (SELECT 1 FROM board_posts r
                       WHERE r.thread_id = p.thread_id AND r.id > p.id AND r.hidden_at IS NULL
                         AND NOT (r.author_kind = 'bee' AND r.author_ref = :bee))
            OR EXISTS (SELECT 1 FROM board_reactions x
                       WHERE x.post_id = p.id
                         AND NOT (x.author_kind = 'bee' AND x.author_ref = :bee)) AS noticed
        FROM board_posts p JOIN board_threads t ON t.id = p.thread_id
        WHERE p.author_kind = 'bee' AND p.author_ref = :bee AND p.hidden_at IS NULL
          AND t.visibility = 'household' AND p.created_at < :seen AND p.created_at > :recent
        ORDER BY p.id DESC LIMIT :limit
    """), {
        "bee": bee_id, "seen": now - timedelta(hours=SILENCE_HOURS),
        "recent": now - timedelta(days=2), "limit": SILENT_POSTS,
    })).scalars().all()
    count = 0
    for noticed in rows:
        if noticed:
            break
        count += 1
    return count


async def settle(
    engine: AsyncEngine | None, bee_id: str, *, since: datetime | None, now: datetime,
) -> dict[str, Any] | None:
    """Set the agent's mood from what happened since its last turn; never raises."""
    if engine is None:
        return None
    start = max(since, now - timedelta(hours=NEWS_HOURS)) if since else now - timedelta(hours=NEWS_HOURS)
    try:
        async with engine.connect() as connection:
            happened = await happenings_for(connection, bee_id, since=start)
            silent = 0 if happened else await silent_posts(connection, bee_id, now=now)
        felt = mood_for(happened, silent=silent)
        if felt is None:
            return None
        mood, cause = felt
        if not await hive_life.set_mood(engine, bee_id, mood, cause, now=now):
            return None
    except (SQLAlchemyError, OSError, AttributeError, TypeError, ValueError):
        LOGGER.warning("Could not settle the mood of %s", bee_id, exc_info=True)
        return None
    return {"mood": mood, "cause": cause}
