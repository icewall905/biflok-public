"""Turn a closed session of a personal thread into an episode, and keep the loops it opens.

A session is a run of turns in one thread with no gap longer than ``session_gap_min``, so it
is closed once its last turn is older than that gap. Only the person's own thread, ``p:``, is
summarized: a satellite thread and an anonymous thread stay raw, because neither is one
person's conversation to remember.

A session too short to be worth a summary still gets an episode row, with no title and no
summary, and its turns are linked to it. That row exists only to keep those turns from being
picked up again on every pass; recall reads episodes that have a summary, so the empty row is
never shown to anyone.

The summary comes from the curator model, the one that learns memories. It can leave open
loops behind: concrete future events the person mentioned, which a later turn can ask about.
"""

from contextlib import asynccontextmanager
from datetime import timedelta
import json
import logging
import os
from typing import Annotated
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from .env_aliases import resolve_setting
from . import memory, memory_embedding
from .config import Backend
from .llm import ModelError, complete, json_schema, unfenced
from .memory_v2_settings import MemoryV2Settings

logger = logging.getLogger(__name__)

Session = AsyncConnection | AsyncSession
PERSONAL = "p:%"
# A transcript longer than this is cut in the middle, so both ends of the session survive.
TRANSCRIPT_LIMIT = 12_000
OMITTED = "\n[turns omitted here]\n"
MAX_ATTEMPTS = 3
MAX_KEYWORDS = 10
MAX_OPEN_LOOPS = 2
# Up to 20 s of this can pass waiting behind live conversations and other background work.
TIMEOUT = 90.0
MAX_TOKENS = 700
INSTRUCTIONS = (
    "You summarize one finished conversation session between a person and their household "
    "assistant, so that the assistant can remember it later. The transcript is in the "
    "person's own timezone; 'You' is the assistant.\n"
    "Return only JSON, with no text around it and no other keys:\n"
    "- title: at most 80 characters, what the session was about.\n"
    "- summary: at most 600 characters, in the third person: name the person, and say "
    "'the assistant' for the assistant. Keep what was asked for, decided and promised, and "
    "anything worth bringing up again.\n"
    "- keywords: at most 10 lowercase nouns and names someone could search for later.\n"
    "- importance: a number from 0 to 1, how much this session matters in the person's life.\n"
    "- open_loops: at most 2 concrete future events the person mentioned, such as an "
    "appointment, a trip, an exam or something to buy, that a friend would naturally ask "
    "about later. Each has text (what to ask about), due_in_hours (hours after the end of "
    "this session until it is worth asking) and expires_in_days (days after the end of this "
    "session after which it is not). Only a future event the person actually mentioned, "
    "never one you invent, and an empty list when there is none."
)

Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class OpenLoop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    due_in_hours: Annotated[float, Field(ge=0, le=8760)] = 24.0
    expires_in_days: Annotated[float, Field(ge=0, le=365)] = 14.0


class Summary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
    keywords: list[Keyword] = Field(default_factory=list)
    importance: Annotated[float, Field(ge=0, le=1)]
    open_loops: list[OpenLoop] = Field(default_factory=list)


@asynccontextmanager
async def opened(source: Session | AsyncEngine):
    """Run on the caller's session, or on one of the engine's own, inside a transaction."""
    if isinstance(source, AsyncEngine):
        async with source.begin() as connection:
            yield connection
    elif source.in_transaction():
        yield source
    else:
        async with source.begin():
            yield source


def curator_backend() -> Backend | None:
    """The curator model, when one is configured for this process."""
    url = resolve_setting(os.environ, "CURATOR_URL")
    model = resolve_setting(os.environ, "CURATOR_MODEL")
    if not url or not model:
        return None
    return Backend(url=url, model=model, api_key=resolve_setting(os.environ, "CURATOR_API_KEY") or None,
                   disable_thinking=True)


def sessions_of(rows, gap: timedelta):
    """Split turns ordered by thread into sessions: a longer gap than ``gap`` starts a new one."""
    current: list = []
    for row in rows:
        if current and (row["thread_key"] != current[-1]["thread_key"]
                        or row["created_at"] - current[-1]["created_at"] > gap):
            yield current
            current = []
        current.append(row)
    if current:
        yield current


def zone_of(zone: str | None) -> ZoneInfo:
    """The zone a transcript is read in, or UTC when the person has no known one."""
    try:
        return ZoneInfo(zone or "UTC")
    except (KeyError, ValueError):
        return ZoneInfo("UTC")


def capped(text: str, limit: int = TRANSCRIPT_LIMIT) -> str:
    """A transcript of at most ``limit`` characters, with its opening and its ending kept."""
    if len(text) <= limit:
        return text
    room = (limit - len(OMITTED)) // 2
    return text[:room] + OMITTED + text[-room:]


def render_transcript(rows, name: str, zone: str | None = None) -> str:
    """One line per message, oldest first: ``<time> <name>: <text>`` and ``<time> You: <text>``."""
    place = zone_of(zone)
    lines = []
    for row in rows:
        stamp = row["created_at"].astimezone(place).strftime("%Y-%m-%d %H:%M")
        if row["user_text"]:
            lines.append(f"{stamp} {name}: {row['user_text']}")
        if row["reply_text"]:
            lines.append(f"{stamp} You: {row['reply_text']}")
    return capped("\n".join(lines))


def keywords_of(summary: Summary) -> list[str]:
    """The search words of a summary, lowercase, without repeats and at most ten."""
    words: list[str] = []
    for keyword in summary.keywords:
        word = keyword.casefold()
        if word not in words:
            words.append(word)
    return words[:MAX_KEYWORDS]


async def close_due(session: Session | AsyncEngine, settings: MemoryV2Settings) -> int:
    """Close every personal session whose last turn is older than the gap.

    A session of at least ``episode_min_turns`` exchanges becomes a pending episode. A shorter
    one becomes a ready episode with no title and no summary, which links its turns and is
    never summarized, so it is not looked at again and never reaches recall. Returns how many
    episode rows were written, the empty ones counted in.
    """
    gap = timedelta(minutes=settings.session_gap_min)
    created = 0
    async with opened(session) as running:
        now = await running.scalar(text("SELECT now()"))
        rows = (await running.execute(text("""
            SELECT id, assistant_id, person_key, thread_key, kind, channel, created_at
            FROM conversation_turns
            WHERE thread_key LIKE :personal AND episode_id IS NULL
            ORDER BY thread_key, created_at, id
        """), {"personal": PERSONAL})).mappings().all()
        for group in sessions_of(rows, gap):
            if now - group[-1]["created_at"] <= gap:
                continue
            await close(running, group, settings)
            created += 1
    if created:
        logger.info("episodes.close_due created=%s", created)
    return created


async def close(running: Session, group, settings: MemoryV2Settings) -> None:
    """Write the episode of one closed session and give it its turns."""
    exchanges = sum(1 for row in group if row["kind"] == "exchange")
    first, last = group[0], group[-1]
    episode_id = await running.scalar(text("""
        INSERT INTO episodes (assistant_id, person_key, thread_key, started_at, ended_at,
                              turn_count, channels, status)
        VALUES (:assistant, :person, :thread, :started, :ended, :count,
                CAST(:channels AS text[]), :status)
        RETURNING id
    """), {
        "assistant": first["assistant_id"], "person": first["person_key"],
        "thread": first["thread_key"], "started": first["created_at"], "ended": last["created_at"],
        "count": len(group), "channels": sorted({row["channel"] for row in group}),
        "status": "pending" if exchanges >= settings.episode_min_turns else "ready",
    })
    await running.execute(text("""
        UPDATE conversation_turns SET episode_id = :episode WHERE id = ANY(:ids)
    """), {"episode": episode_id, "ids": [row["id"] for row in group]})


async def person_of(running: Session, person_key: str | None) -> tuple[str, str | None]:
    """What the person is called in a transcript, and the zone their times are read in."""
    row = (await running.execute(text("""
        SELECT display_name, timezone FROM people WHERE key = :person
    """), {"person": person_key})).mappings().first()
    if row is None:
        return person_key or "The person", None
    return row["display_name"] or person_key or "The person", row["timezone"]


async def summarize_once(session: Session | AsyncEngine, client: httpx.AsyncClient,
                         backend: Backend | None = None, encoder=None) -> bool:
    """Summarize one pending episode with the curator model, and return whether one was claimed.

    A model error or a payload that does not validate costs an attempt; the episode stays
    pending until its third failed attempt, which marks it failed. With no curator model
    configured there is nothing to summarize.
    """
    backend = backend or curator_backend()
    if backend is None:
        logger.info("episodes.summarize outcome=no_curator")
        return False
    async with opened(session) as running:
        episode = (await running.execute(text("""
            SELECT id, assistant_id, person_key, attempts FROM episodes
            WHERE status = 'pending'
            ORDER BY ended_at, created_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        """))).mappings().first()
        if episode is None:
            return False
        rows = (await running.execute(text("""
            SELECT user_text, reply_text, created_at FROM conversation_turns
            WHERE episode_id = :episode ORDER BY created_at, id
        """), {"episode": episode["id"]})).mappings().all()
        name, zone = await person_of(running, episode["person_key"])
        failure, summary = None, None
        try:
            raw = await complete(client, backend, [
                {"role": "system", "content": INSTRUCTIONS},
                {"role": "user", "content": render_transcript(rows, name, zone)},
            ], TIMEOUT, max_tokens=MAX_TOKENS, response_format=json_schema("summary", Summary), thinking=False)
            summary = Summary.model_validate_json(unfenced(raw))
        except (ModelError, ValidationError) as error:
            failure = type(error).__name__
        if summary is None:
            failed = (await running.execute(text("""
                UPDATE episodes
                SET attempts = attempts + 1,
                    status = CASE WHEN attempts + 1 >= :limit THEN 'failed' ELSE 'pending' END
                WHERE id = :id
                RETURNING attempts, status
            """), {"id": episode["id"], "limit": MAX_ATTEMPTS})).mappings().one()
            logger.info("episodes.summarize episode_id=%s person_key=%s outcome=%s attempts=%s status=%s",
                        episode["id"], episode["person_key"], failure, failed["attempts"], failed["status"])
            return True
        await keep(running, episode, summary, encoder)
        logger.info("episodes.summarize episode_id=%s person_key=%s outcome=ok open_loops=%s",
                    episode["id"], episode["person_key"],
                    min(len(summary.open_loops), MAX_OPEN_LOOPS))
        return True


async def keep(running: Session, episode, summary: Summary, encoder=None) -> None:
    """Store the summary on its episode, the loops it leaves open and its embedding."""
    keywords = keywords_of(summary)
    loops = [loop.model_dump() for loop in summary.open_loops[:MAX_OPEN_LOOPS]] if episode["person_key"] else []
    embedding = None
    if encoder is not None:
        vector = await memory_embedding.query(encoder, f"{summary.title}\n{summary.summary}")
        embedding = memory.format_embedding(vector)
    await running.execute(text("""
        UPDATE episodes
        SET title = :title, summary = :summary, keywords = CAST(:keywords AS text[]),
            importance = :importance, open_loops = CAST(:open_loops AS jsonb), status = 'ready',
            embedding = CAST(CAST(:embedding AS text) AS vector)
        WHERE id = :id
    """), {
        "id": episode["id"], "title": summary.title, "summary": summary.summary, "keywords": keywords,
        "importance": summary.importance, "embedding": embedding,
        "open_loops": json.dumps(loops, ensure_ascii=False),
    })
    if loops:
        await running.execute(text("""
            INSERT INTO open_loops (person_key, assistant_id, episode_id, text, due_after, expires_at, status)
            SELECT :person, :assistant, e.id, :text,
                   e.ended_at + make_interval(secs => CAST(:due AS double precision)),
                   e.ended_at + make_interval(secs => CAST(:expires AS double precision)),
                   'open'
            FROM episodes e WHERE e.id = :episode
        """), [{
            "person": episode["person_key"], "assistant": episode["assistant_id"],
            "episode": episode["id"], "text": loop["text"],
            "due": loop["due_in_hours"] * 3600, "expires": loop["expires_in_days"] * 86_400,
        } for loop in loops])
