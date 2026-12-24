"""Find the past a turn points back at and write it as one block of the prompt.

Recall is a second read of the transcript and of the memory store, made while the turn is
being prepared: the house's saved memories, the episodes that closed sessions became, and
the turns said before the session in front of this one. Three sources are searched at once,
by meaning, by the words of the turn and by the span of time it points at, and each of them
gets a short budget of its own: a slow or broken source contributes nothing rather than
holding up the turn.

Nothing here reaches across people. Saved memories come from ``MemoryStore.relevant_for``,
which is where the audience rules live, so a probable voice gets the house's memories and
none of anybody's private ones. Episodes and turns are read by the speaker's own person key
and by the thread keys that key owns, so a transcript row that belongs to somebody else is
never a candidate; an anonymous turn has no past of its own to search and keeps the house's
memories alone.

The satellite thread is the one place where somebody else's words are read, and only when
the turn names the satellite it was spoken at: everybody in that room heard what was said
there. A shared Matrix room is not searched, because a room is not a person.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import chain
import logging
import math
from typing import Literal
from uuid import UUID

from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from . import memory, memory_v2_settings
from .memory_v2_settings import MemoryV2Settings
from .recall_cues import ZONE, Cues

LOGGER = logging.getLogger(__name__)

Session = AsyncEngine | AsyncConnection | AsyncSession
Kind = Literal["memory", "conversation", "episode"]

# A source that has not answered by then contributes nothing: a turn waits for nobody.
TIMEOUT = 0.15
MEMORY_LIMIT = 4
EPISODE_LIMIT = 4
TURN_LIMIT = 6
# How far from the turn a saved memory or a transcript row may be and still be a hit at all.
MAX_DISTANCE = 0.55
# Words and time alone are a weaker match than meaning, and worth no more than this.
TEXT_SIMILARITY = 0.5
IMPORTANCE_WEIGHT = 0.15
RECENCY_DAYS = 30.0
# A reference to the past may look at weaker matches; a turn that says nothing about the
# past must be answered by strong ones, or "turn on the lights" would carry a memory.
REFERENCE_OFFSET = 0.1
QUIET_OFFSET = 0.15
PERSONAL = frozenset({"verified", "recognized", "probable"})
SIDE_CHARS = 200
DUPLICATE_CHARS = 80
DEFAULT_NAME = "You"
SAVED = "saved"
CHANNELS = {"matrix": "Matrix", "console": "Console", "voice": "Voice", "api": "Api"}
EM_DASH = "\u2014"
NOTE = (
    "Past conversations and saved memories. NOT part of the current conversation. Use only "
    "if relevant; never read them out verbatim; if unsure whether the user means one of "
    "these, ask."
)
EPISODE_QUERY = """
    SELECT e.id, e.summary, e.importance, e.open_loops,
        COALESCE(e.ended_at, e.started_at, e.created_at) AS happened_at,
        COALESCE(recent.channel, e.channels[1], 'api') AS channel,
        recent.area_id,
        e.embedding <=> CAST(CAST(:vector AS text) AS vector) AS distance,
        ts_rank(e.tsv, to_tsquery('simple', CAST(:fts AS text))) AS rank
    FROM episodes e
    LEFT JOIN LATERAL (
        SELECT t.channel, t.area_id FROM conversation_turns t
        WHERE t.episode_id = e.id AND t.area_id IS NOT NULL
        ORDER BY t.created_at DESC, t.id DESC
        LIMIT 1
    ) AS recent ON true
    WHERE e.person_key = :person AND COALESCE(e.recallable, true)
        AND e.summary IS NOT NULL AND e.summary <> ''
        AND (
            (CAST(:vector AS text) IS NOT NULL AND e.embedding IS NOT NULL
                AND e.embedding <=> CAST(CAST(:vector AS text) AS vector) <= :max_distance)
            OR (CAST(:fts AS text) IS NOT NULL AND e.tsv @@ to_tsquery('simple', CAST(:fts AS text)))
            OR (CAST(:start AS timestamptz) IS NOT NULL
                AND COALESCE(e.started_at, e.ended_at) < :until
                AND COALESCE(e.ended_at, e.started_at, e.created_at) >= :start)
        )
    ORDER BY distance NULLS LAST, rank DESC NULLS LAST, e.importance DESC, e.id DESC
    LIMIT :limit
"""
TURN_QUERY = """
    SELECT t.id, t.created_at, t.channel, t.area_id, t.episode_id, t.user_text, t.reply_text,
        p.display_name,
        t.embedding <=> CAST(CAST(:vector AS text) AS vector) AS distance,
        ts_rank(t.tsv, to_tsquery('simple', CAST(:fts AS text))) AS rank
    FROM conversation_turns t
    LEFT JOIN people p ON p.key = t.person_key
    WHERE t.recallable AND t.kind = 'exchange'
        AND ((t.person_key = CAST(:person AS text)
                AND starts_with(t.thread_key, CAST(:personal AS text)))
            OR (CAST(:satellite AS text) IS NOT NULL
                AND t.thread_key = CAST(:satellite AS text)))
        AND (CAST(:cutoff AS timestamptz) IS NULL OR t.created_at < :cutoff)
        AND (
            (CAST(:vector AS text) IS NOT NULL AND t.embedding IS NOT NULL
                AND t.embedding <=> CAST(CAST(:vector AS text) AS vector) <= :max_distance)
            OR (CAST(:fts AS text) IS NOT NULL AND t.tsv @@ to_tsquery('simple', CAST(:fts AS text)))
            OR (CAST(:start AS timestamptz) IS NOT NULL
                AND t.created_at >= :start AND t.created_at < :until)
        )
    ORDER BY distance NULLS LAST, rank DESC NULLS LAST, t.created_at DESC, t.id DESC
    LIMIT :limit
"""


@dataclass(frozen=True)
class RecallItem:
    """One thing worth adding to the prompt: what it is, when it happened, and its text."""

    kind: Kind
    when: datetime
    channel: str
    area: str | None
    text: str
    score: float
    id: int


@dataclass(frozen=True)
class _Found:
    """What a source matched, before it is weighed against the current turn."""

    kind: Kind
    when: datetime
    channel: str
    id: int
    text: str
    sim: float
    area: str | None = None
    importance: float = 0.0
    episode: int | None = None


def _engine(source: Session) -> AsyncEngine | None:
    """The engine behind the caller's session, when there is one."""
    if isinstance(source, AsyncEngine):
        return source
    found = getattr(source, "bind", None) or getattr(source, "engine", None)
    return found if isinstance(found, AsyncEngine) else None


def _vector(embedding: Sequence[float] | None) -> str | None:
    """The turn's embedding as pgvector reads it, or nothing when there is none to use."""
    if embedding is None:
        return None
    try:
        return memory.format_embedding(embedding)
    except (TypeError, ValueError):
        return None


def _similarity(distance: float | None) -> float:
    """How close a row is to the turn: its cosine similarity, else what words and time say."""
    if distance is None or float(distance) > MAX_DISTANCE:
        return TEXT_SIMILARITY
    return round(1 - float(distance), 6)


def _fts(keywords: Iterable[str]) -> str | None:
    """The turn's words as one OR query, or nothing when none of them can be searched."""
    words: list[str] = []
    for keyword in keywords or ():
        word = "".join(character for character in str(keyword).casefold()
                       if character.isalnum() or character == "_")
        if len(word) > 1 and word not in words:
            words.append(word)
    return " | ".join(words) if words else None


def _window_parameters(window) -> tuple[datetime | None, datetime | None]:
    """The span the turn points at, as the two bounds a query compares against."""
    return (window.start, window.end) if window is not None else (None, None)


def _cut(value: str) -> str:
    """One side of an exchange on a single line, cut to what a prompt line can hold."""
    return " ".join(str(value).split())[:SIDE_CHARS]


def _exchange(name: str | None, said: str | None, reply: str | None) -> str:
    """The two sides of one past exchange, the person first and the assistant second."""
    speaker = " ".join((name or DEFAULT_NAME).split()) or DEFAULT_NAME
    sides: list[str] = []
    if said and said.strip():
        sides.append(f'{speaker}: "{_cut(said)}"')
    if reply and reply.strip():
        sides.append(f'You: "{_cut(reply)}"')
    return f" {EM_DASH} ".join(sides)


def _summary_text(summary: str, loops) -> str:
    """An episode's summary, followed by the first loop it left open when it left one."""
    if not isinstance(loops, list) or not loops:
        return summary
    first = loops[0]
    text = first.get("text") if isinstance(first, dict) else first
    if not isinstance(text, str) or not text.strip():
        return summary
    return f"{summary} Open: {text.strip().rstrip('.')}."


def _identifiers(values) -> tuple[list[int], list[UUID]]:
    """The transcript rows a caller already shows the turn, as row ids and as turn ids."""
    rows: list[int] = []
    turns: list[UUID] = []

    def keep(value) -> None:
        if value is None or isinstance(value, bool):
            return
        if isinstance(value, int):
            rows.append(value)
            return
        try:
            turns.append(UUID(str(value)))
        except (AttributeError, TypeError, ValueError):
            return

    if values is None:
        return rows, turns
    listed = [values] if isinstance(values, (str, int, UUID)) else list(values)
    for value in listed:
        if isinstance(value, (tuple, list, set, frozenset)):
            for part in value:
                keep(part)
        else:
            keep(value)
    return rows, turns


async def _cutoff(connection: AsyncConnection,
                  exclude: tuple[list[int], list[UUID]]) -> datetime | None:
    """When the oldest of the turns already in front of this one was said."""
    rows, turns = exclude
    if not rows and not turns:
        return None
    return await connection.scalar(sql_text("""
        SELECT min(created_at) FROM conversation_turns
        WHERE id = ANY(CAST(:rows AS bigint[])) OR turn_id = ANY(CAST(:turns AS uuid[]))
    """), {"rows": rows or None, "turns": [str(turn) for turn in turns] or None})


async def _distances(source: Session, ids: list[int],
                     embedding: Sequence[float] | None) -> dict[int, float]:
    """How close each saved memory is to the turn; one with no embedding is not measured."""
    vector = _vector(embedding)
    if not ids or vector is None:
        return {}
    async with memory_v2_settings.connection(source) as connection:
        rows = await connection.execute(sql_text("""
            SELECT id, embedding <=> CAST(CAST(:vector AS text) AS vector) AS distance
            FROM memories WHERE id = ANY(CAST(:ids AS bigint[])) AND embedding IS NOT NULL
        """), {"vector": vector, "ids": ids})
        return {row["id"]: row["distance"] for row in rows.mappings()}


async def _memories(source: Session, principal, query: str,
                    embedding: Sequence[float] | None) -> list[_Found]:
    """The saved memories this turn may be told about, asked for by the store's own rules."""
    engine = _engine(source)
    if engine is None:
        return []
    found = await memory.MemoryStore(engine).relevant_for(principal, query, MEMORY_LIMIT, embedding)
    if not found:
        return []
    distances = await _distances(source, [item.id for item in found], embedding)
    return [
        _Found(kind="memory", when=item.created_at, channel=SAVED, id=item.id, text=item.content,
               sim=_similarity(distances.get(item.id)), importance=float(item.importance))
        for item in found
    ]


async def _episodes(source: Session, person: str | None, vector: str | None,
                    cues: Cues) -> list[_Found]:
    """The closed sessions of one person's own thread that this turn points back at."""
    if not person:
        return []
    start, until = _window_parameters(cues.temporal)
    async with memory_v2_settings.connection(source) as connection:
        rows = await connection.execute(sql_text(EPISODE_QUERY), {
            "person": person, "vector": vector, "fts": _fts(cues.keywords),
            "max_distance": MAX_DISTANCE, "start": start, "until": until, "limit": EPISODE_LIMIT,
        })
        found: list[_Found] = []
        for row in rows.mappings():
            if (episode := _episode(row)) is not None:
                found.append(episode)
        return found


def _episode(row) -> _Found | None:
    """One episode as a candidate, with the loop it left open on the line it becomes."""
    summary = " ".join(str(row["summary"] or "").split())
    if not summary:
        return None
    return _Found(
        kind="episode", when=row["happened_at"], channel=row["channel"], area=row["area_id"],
        id=row["id"], text=_summary_text(summary, row["open_loops"]),
        sim=_similarity(row["distance"]), importance=float(row["importance"] or 0),
    )


async def _turns(source: Session, person: str | None, vector: str | None, cues: Cues,
                 exclude: tuple[list[int], list[UUID]], satellite: str | None,
                 before: datetime | None = None) -> list[_Found]:
    """Past exchanges of the person's own thread, and of the satellite they are standing at."""
    if not person:
        return []
    start, until = _window_parameters(cues.temporal)
    async with memory_v2_settings.connection(source) as connection:
        cutoff = await _cutoff(connection, exclude)
        if before is not None:
            cutoff = before if cutoff is None else min(cutoff, before)
        rows = await connection.execute(sql_text(TURN_QUERY), {
            "person": person, "personal": f"p:{person}:",
            "satellite": f"s:{satellite}" if satellite else None,
            "cutoff": cutoff, "vector": vector, "fts": _fts(cues.keywords),
            "max_distance": MAX_DISTANCE, "start": start, "until": until, "limit": TURN_LIMIT,
        })
        found: list[_Found] = []
        for row in rows.mappings():
            if (turn := _turn(row)) is not None:
                found.append(turn)
        return found


def _turn(row) -> _Found | None:
    """One past exchange, named the way the prompt names the two sides of a turn."""
    text = _exchange(row["display_name"], row["user_text"], row["reply_text"])
    if not text:
        return None
    return _Found(
        kind="conversation", when=row["created_at"], channel=row["channel"], area=row["area_id"],
        id=row["id"], text=text, sim=_similarity(row["distance"]), episode=row["episode_id"],
    )


async def _bounded(work) -> list[_Found]:
    """One source's answer, or nothing when it was slow, or failed, or has none."""
    try:
        async with asyncio.timeout(TIMEOUT):
            return await work
    except Exception as error:
        LOGGER.info("recall.source outcome=%s", type(error).__name__)
        return []


def _searchable(principal) -> str | None:
    """The person whose own past may be searched, or nobody at all.

    A probable voice inherited a thread from the speaker heard at that satellite a moment
    before, so it may read what was said in it. Everybody else who is not that person keeps
    the house's memories and no transcript of anybody's.
    """
    person = getattr(principal, "person_key", None)
    if not person:
        return None
    named = principal.trust in PERSONAL or getattr(principal, "sticky", False)
    return person if named else None


def _score(found: _Found, now: datetime) -> float:
    """How much a candidate is worth: how well it matches, how recent, and how important."""
    age = max((now - found.when).total_seconds(), 0.0) / 86_400
    recency = 0.5 + 0.5 * math.exp(-age / RECENCY_DAYS)
    return round(found.sim * recency + IMPORTANCE_WEIGHT * found.importance, 6)


def _floor(cues: Cues, settings: MemoryV2Settings) -> float:
    """How strong a match has to be before it is worth a line of the prompt."""
    if cues.referential:
        return settings.recall_min_score - REFERENCE_OFFSET
    if cues.temporal is None:
        return settings.recall_min_score + QUIET_OFFSET
    return settings.recall_min_score


def _quiet(cues: Cues) -> bool:
    """A turn that does not point at the past at all: "turn on the kitchen lights"."""
    return not cues.referential and cues.temporal is None


def _item(found: _Found, score: float) -> RecallItem:
    return RecallItem(found.kind, found.when, found.channel, found.area, found.text, score, found.id)


def _rank(sources: Sequence[Sequence[_Found]], cues: Cues, settings: MemoryV2Settings,
          now: datetime) -> list[RecallItem]:
    """Score every candidate, keep the ones worth showing, and drop the repeats."""
    floor = _floor(cues, settings)
    scored: list[tuple[float, _Found]] = []
    quiet = _quiet(cues)
    for found in chain.from_iterable(sources):
        # A quiet turn shares words with half the transcript; only meaning may bring the
        # past into it. Saved memories keep their own store's matching.
        if quiet and found.kind != "memory" and found.sim <= TEXT_SIMILARITY:
            continue
        score = _score(found, now)
        if score >= floor:
            scored.append((score, found))
    scored.sort(key=lambda pair: (-pair[0], pair[1].kind, pair[1].id))
    episodes = {found.id for _, found in scored if found.kind == "episode"}
    kept: list[RecallItem] = []
    seen: set[str] = set()
    for score, found in scored:
        # An episode already says what its own turns said, and better.
        if found.kind == "conversation" and found.episode in episodes:
            continue
        opening = " ".join(found.text.split())[:DUPLICATE_CHARS].casefold()
        if opening in seen:
            continue
        seen.add(opening)
        kept.append(_item(found, score))
    return kept


def _budget(items: Sequence[RecallItem], settings: MemoryV2Settings,
            now: datetime) -> list[RecallItem]:
    """As many of the best items as the item count and the character budget allow."""
    chosen: list[RecallItem] = []
    used = 0
    for item in items:
        if len(chosen) >= settings.recall_max_items:
            break
        size = len(_line(item, now))
        if used + size > settings.recall_budget_chars:
            continue
        chosen.append(item)
        used += size
    return chosen


async def gather(session: Session, principal, text: str, embedding: Sequence[float] | None,
                 cues: Cues, settings: MemoryV2Settings, exclude_turn_ids=(),
                 *, satellite_id: str | None = None,
                 before: datetime | None = None) -> list[RecallItem]:
    """The past this turn points back at, best first, inside the settings' budget.

    ``text`` and ``embedding`` are the turn's own, the embedding reused from the memory
    recall so a turn never asks the encoder twice. ``exclude_turn_ids`` are the transcript
    rows the short-term history already shows, as row ids, as turn ids or as the
    ``(turn_id, id)`` pairs of a loaded row: nothing at or after the oldest of them is
    recalled, because the turn already follows it. ``satellite_id`` is where the turn was
    spoken, when it was spoken at a satellite. ``before`` is the moment the short-term
    history starts, for a caller that holds its messages rather than their row ids.

    A source that is slow or fails contributes nothing. Nothing here raises. ``session`` may
    be an engine, a session or a connection: its engine is where each source takes the
    connection it reads on, so three searches never take turns on one connection.
    """
    now = datetime.now(UTC)
    person = _searchable(principal)
    vector = _vector(embedding)
    exclude = _identifiers(exclude_turn_ids)
    engine = _engine(session)
    found: list[list[_Found]] = []
    if engine is None:
        # A caller's own connection cannot run three reads at once.
        found.append(await _bounded(_memories(session, principal, text, embedding)))
        found.append(await _bounded(_episodes(session, person, vector, cues)))
        found.append(await _bounded(_turns(session, person, vector, cues, exclude, satellite_id, before)))
    else:
        # A connection of its own per source, so the three are read together.
        found = list(await asyncio.gather(
            _bounded(_memories(engine, principal, text, embedding)),
            _bounded(_episodes(engine, person, vector, cues)),
            _bounded(_turns(engine, person, vector, cues, exclude, satellite_id, before)),
        ))
    return _budget(_rank(found, cues, settings, now), settings, now)


def _local(moment: datetime) -> datetime:
    """A moment as the household reads a clock."""
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(ZONE)


def _age(when: datetime, now: datetime) -> str:
    """How long ago something happened, the way a person would say it."""
    days = (_local(now).date() - _local(when).date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    weeks = days // 7
    return f"{weeks} week{'s' if weeks > 1 else ''} ago"


def _label(channel: str | None, area: str | None) -> str:
    """Where something happened: the channel, and the room when a satellite heard it."""
    name = (channel or "").lower()
    label = CHANNELS.get(name, (channel or "api").capitalize())
    return f"{label}, {area}" if name == "voice" and area else label


def _line(item: RecallItem, now: datetime) -> str:
    """One recalled item as one line of the prompt."""
    when = _local(item.when)
    if item.kind == "memory":
        return f"[memory \u00b7 {SAVED} {when:%Y-%m-%d}] {item.text}"
    age, label = _age(item.when, now), _label(item.channel, item.area)
    if item.kind == "conversation":
        return f"[conversation \u00b7 {when:%a %Y-%m-%d %H:%M} \u00b7 {age} \u00b7 {label}] {item.text}"
    return f"[episode \u00b7 {when:%a %Y-%m-%d} \u00b7 {age} \u00b7 {label}] {item.text}"


def render(items: Sequence[RecallItem], now: datetime) -> str:
    """The recalled block, one line per item, or nothing at all when there is nothing."""
    if not items:
        return ""
    lines = "\n".join(_line(item, now) for item in items)
    return f'<recalled note="{NOTE}">\n{lines}\n</recalled>'
