"""Keep person-scoped household memories and curate them by fixed rules."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

EMBEDDING_DIMENSIONS = 384
STALE_DAYS = 180
MINIMUM_IMPORTANCE = 0.25
MEMORY_FIELDS = (
    "id, assistant, person, category, content, importance, source_turn, created_at, updated_at, "
    "scope, sensitivity, source, expires_at, last_used_at"
)
# The numeric id of the turn a memory was learned from, for a link to that turn's page.
# Older rows carry the turn in ``source_turn``, newer ones in ``source_turn_id``.
SOURCE_TURN = (
    "(SELECT t.id FROM turns t WHERE t.turn_id = COALESCE(memories.source_turn_id, memories.source_turn)"
    " ORDER BY t.id DESC LIMIT 1) AS turn"
)
MemoryCategory = Literal["fact", "preference", "event", "routine"]
EventKind = Literal["remember", "recall", "forget", "curate"]
Embedder = Callable[[str], list[float] | None]


class NewMemory(BaseModel):
    category: MemoryCategory
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    importance: Annotated[float, Field(ge=0, le=1)] = 0.5


class Memory(NewMemory):
    id: int
    assistant: str
    person: str
    source_turn: UUID | None = None
    scope: Literal["person", "household"] = "person"
    sensitivity: Literal["normal", "private"] = "normal"
    source: Literal["explicit", "learned", "imported", "curated"] = "explicit"
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MemoryEvent(BaseModel):
    id: int
    memory_id: int | None
    person: str
    kind: EventKind
    detail: dict
    created_at: datetime


class Recall(BaseModel):
    memory: Memory
    score: float


@dataclass(frozen=True)
class Decision:
    kind: Literal["duplicate", "stale", "expired"]
    memory_id: int
    reason: str
    expected_update: datetime | None = field(default=None, compare=False)
    keeper_id: int | None = field(default=None, compare=False)
    keeper_update: datetime | None = field(default=None, compare=False)


def normalise_content(content: str) -> str:
    """Collapse whitespace and casefold so equal content compares equal."""
    return " ".join(content.split()).casefold()


def format_embedding(values: Sequence[float]) -> str:
    if len(values) != EMBEDDING_DIMENSIONS:
        raise ValueError(f"An embedding needs {EMBEDDING_DIMENSIONS} values, got {len(values)}")
    return "[" + ",".join(f"{float(value):.6f}" for value in values) + "]"


def similarity(distance: float) -> float:
    """Turn pgvector's cosine distance into a rounded similarity score."""
    return round(1 - distance, 6)


def combine(nearest: Sequence[Recall], filler: Sequence[Recall], *, limit: int) -> list[Recall]:
    """Keep nearest neighbours first, then importance order, without repeats."""
    ranked: list[Recall] = []
    seen: set[int] = set()
    for recall in (*nearest, *filler):
        if len(ranked) >= limit:
            break
        if recall.memory.id in seen:
            continue
        seen.add(recall.memory.id)
        ranked.append(recall)
    return ranked


def recall_detail(recalls: Sequence[Recall]) -> dict:
    """Describe a recall by identifiers and scores, never by stored content."""
    return {
        "memory_ids": [recall.memory.id for recall in recalls],
        "scores": [round(recall.score, 6) for recall in recalls],
    }


def keepers(memories: Sequence[Memory]) -> list[Memory]:
    """Choose the most important memory for each normalised person and content."""
    groups: dict[tuple[str, str, str, str], Memory] = {}
    for memory in memories:
        key = (memory.person, memory.scope, memory.sensitivity, normalise_content(memory.content))
        current = groups.get(key)
        if current is None or (
            memory.source == "explicit", memory.importance, -memory.id
        ) > (current.source == "explicit", current.importance, -current.id):
            groups[key] = memory
    return list(groups.values())


def plan_decisions(
    memories: Sequence[Memory],
    *,
    stale_before: datetime,
    minimum_importance: float = MINIMUM_IMPORTANCE,
    now: datetime | None = None,
) -> list[Decision]:
    """Mark duplicates and neglected low-importance memories, once each."""
    now = now or datetime.now(timezone.utc)
    expired = [memory for memory in memories if memory.expires_at is not None and memory.expires_at <= now]
    expired_ids = {memory.id for memory in expired}
    live = [memory for memory in memories if memory.id not in expired_ids]
    kept = {(memory.person, memory.scope, memory.sensitivity, normalise_content(memory.content)): memory
            for memory in keepers(live)}
    decisions = [Decision("expired", memory.id, "expiry_reached", memory.updated_at) for memory in expired]
    for memory in live:
        keeper = kept[(memory.person, memory.scope, memory.sensitivity, normalise_content(memory.content))]
        if memory.id != keeper.id and memory.source != "imported":
            decisions.append(Decision(
                "duplicate", memory.id, "duplicate_content", memory.updated_at, keeper.id, keeper.updated_at,
            ))
        elif (
            memory.source in {"learned", "curated"} and memory.importance < minimum_importance
            and max(memory.updated_at, memory.last_used_at or memory.updated_at) < stale_before
        ):
            decisions.append(Decision("stale", memory.id, "low_importance_stale", memory.updated_at))
    return sorted(decisions, key=lambda decision: (decision.memory_id, decision.kind))


async def record_event(
    connection: AsyncConnection,
    *,
    person: str,
    kind: EventKind,
    memory_id: int | None = None,
    detail: dict | None = None,
) -> None:
    await connection.execute(text("""
        INSERT INTO memory_events (memory_id, person, kind, detail)
        VALUES (:memory_id, :person, :kind, CAST(:detail AS jsonb))
    """), {
        "memory_id": memory_id,
        "person": person,
        "kind": kind,
        "detail": json.dumps(detail or {}, separators=(",", ":"), ensure_ascii=False),
    })


async def nearest_memories(
    connection: AsyncConnection,
    *,
    person: str,
    embedding: str,
    limit: int,
    categories: list[str] | None,
) -> list[Recall]:
    rows = await connection.execute(text(f"""
        SELECT {MEMORY_FIELDS}, embedding <=> CAST(CAST(:embedding AS text) AS vector) AS distance
        FROM memories
        WHERE person = :person AND deleted_at IS NULL AND status = 'active' AND embedding IS NOT NULL
            AND (CAST(:categories AS text[]) IS NULL OR category = ANY(CAST(:categories AS text[])))
        ORDER BY embedding <=> CAST(CAST(:embedding AS text) AS vector), importance DESC, updated_at DESC, id DESC
        LIMIT :limit
    """), {"person": person, "embedding": embedding, "limit": limit, "categories": categories})
    return [Recall(memory=Memory.model_validate(row), score=similarity(row["distance"])) for row in rows.mappings()]


async def important_memories(
    connection: AsyncConnection,
    *,
    person: str,
    limit: int,
    categories: list[str] | None,
    exclude: list[int],
) -> list[Recall]:
    rows = await connection.execute(text(f"""
        SELECT {MEMORY_FIELDS} FROM memories
        WHERE person = :person AND deleted_at IS NULL AND status = 'active'
            AND (CAST(:categories AS text[]) IS NULL OR category = ANY(CAST(:categories AS text[])))
            AND NOT (id = ANY(CAST(:exclude AS bigint[])))
        ORDER BY importance DESC, updated_at DESC, id DESC
        LIMIT :limit
    """), {"person": person, "limit": limit, "categories": categories, "exclude": exclude})
    return [Recall(memory=Memory.model_validate(row), score=row["importance"]) for row in rows.mappings()]


class MemoryStore:
    def __init__(self, engine: AsyncEngine, embedder: Embedder | None = None) -> None:
        self.engine = engine
        self.embedder = embedder

    def embed(self, content: str) -> str | None:
        if self.embedder is None:
            return None
        values = self.embedder(content)
        return None if values is None else format_embedding(values)

    async def remember(
        self,
        new: NewMemory,
        *,
        person: str,
        assistant: str = "biflok",
        source_turn: UUID | None = None,
    ) -> Memory:
        embedding = self.embed(new.content)
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                INSERT INTO memories (assistant, person, category, content, importance, embedding, source_turn,
                    source_turn_id)
                VALUES (:assistant, :person, :category, :content, :importance,
                    CAST(CAST(:embedding AS text) AS vector), :source_turn, :source_turn)
                RETURNING {MEMORY_FIELDS}
            """), {
                "assistant": assistant,
                "person": person,
                "category": new.category,
                "content": new.content,
                "importance": new.importance,
                "embedding": embedding,
                "source_turn": source_turn,
            })).mappings().one()
            memory = Memory.model_validate(row)
            await record_event(connection, person=person, kind="remember", memory_id=memory.id, detail={
                "category": memory.category, "embedded": embedding is not None,
            })
            return memory

    async def recall(
        self,
        person: str,
        *,
        limit: int = 5,
        categories: Iterable[str] | None = None,
        query_embedding: Sequence[float] | None = None,
    ) -> list[Recall]:
        if limit < 1:
            raise ValueError("A recall needs a positive limit")
        embedding = None if query_embedding is None else format_embedding(query_embedding)
        scoped = None if categories is None else list(categories)
        async with self.engine.begin() as connection:
            nearest = [] if embedding is None else await nearest_memories(
                connection, person=person, embedding=embedding, limit=limit, categories=scoped,
            )
            remaining = limit - len(nearest)
            filler = [] if remaining < 1 else await important_memories(
                connection,
                person=person,
                limit=remaining,
                categories=scoped,
                exclude=[recall.memory.id for recall in nearest],
            )
            recalls = combine(nearest, filler, limit=limit)
            await record_event(connection, person=person, kind="recall", detail=recall_detail(recalls))
            return recalls

    async def relevant_for(
        self, principal, query: str, limit: int, query_embedding: Sequence[float] | None = None,
    ) -> list[Memory]:
        """Apply audience and ownership rules before ranking and returning content."""
        personal = principal.allows("memory")
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                WITH search AS (
                    SELECT to_tsquery('simple', string_agg(quote_literal(term), ' | ')) AS query
                    FROM unnest(tsvector_to_array(to_tsvector('english', :query))) AS terms(term)
                    WHERE length(term) >= 3
                ), input AS (SELECT CAST(CAST(:embedding AS text) AS vector) AS vector)
                SELECT {MEMORY_FIELDS} FROM memories, search, input
                WHERE deleted_at IS NULL AND status = 'active'
                    AND (expires_at IS NULL OR expires_at > now())
                    AND ((scope = 'household' AND sensitivity = 'normal')
                        OR (scope = 'person' AND person = :person
                            AND (sensitivity = 'normal' OR :allow_private)))
                    AND ((input.vector IS NOT NULL AND embedding <=> input.vector <= 0.55)
                        OR to_tsvector('english', content) @@ search.query)
                ORDER BY CASE WHEN embedding <=> input.vector <= 0.55 THEN embedding <=> input.vector END NULLS LAST,
                    ts_rank(to_tsvector('english', content), search.query) DESC,
                    importance DESC, id DESC
                LIMIT :limit
            """), {
                "person": principal.person_key if personal else None,
                "allow_private": personal and not principal.shared,
                "query": query, "limit": limit,
                "embedding": format_embedding(query_embedding) if query_embedding is not None else None,
            })
            return [Memory.model_validate(row) for row in rows.mappings()]

    async def relevant(self, person: str, query: str, limit: int) -> list[Memory]:
        """Retrieve matching facts for one person without padding with unrelated facts."""
        async with self.engine.begin() as connection:
            rows = await connection.execute(text(f"""
                WITH search AS (
                    SELECT to_tsquery('simple', string_agg(quote_literal(term), ' | ')) AS query
                    FROM unnest(tsvector_to_array(to_tsvector('english', :query))) AS terms(term)
                    WHERE length(term) >= 3 AND term NOT IN ('tell', 'know', 'rememb', 'would', 'could')
                )
                SELECT {MEMORY_FIELDS} FROM memories, search
                WHERE person = :person AND deleted_at IS NULL AND status = 'active'
                    AND to_tsvector('english', content) @@ search.query
                ORDER BY ts_rank(to_tsvector('english', content), search.query) DESC,
                    importance DESC, updated_at DESC, id DESC
                LIMIT :limit
            """), {"person": person, "query": query, "limit": limit})
            matches = [Memory.model_validate(row) for row in rows.mappings()]
            if matches:
                await record_event(connection, person=person, kind="recall",
                                   detail={"memory_ids": [memory.id for memory in matches]})
            return matches

    async def forget(self, person: str, memory_id: int) -> bool:
        async with self.engine.begin() as connection:
            forgotten = await connection.scalar(text("""
                UPDATE memories SET status = 'forgotten', deleted_at = now(), updated_at = now()
                WHERE id = :id AND person = :person AND deleted_at IS NULL
                RETURNING id
            """), {"id": memory_id, "person": person})
            if forgotten is None:
                return False
            await record_event(connection, person=person, kind="forget", memory_id=memory_id)
            return True

    async def events(self, person: str, limit: int = 20) -> list[MemoryEvent]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, memory_id, person, kind, detail, created_at FROM memory_events
                WHERE person = :person ORDER BY created_at DESC, id DESC LIMIT :limit
            """), {"person": person, "limit": limit})
            return [MemoryEvent.model_validate(row) for row in rows.mappings()]

    async def live(self, person: str | None = None, *, limit: int | None = None) -> list[Memory]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {MEMORY_FIELDS} FROM memories
                WHERE deleted_at IS NULL AND status = 'active' AND (CAST(:person AS text) IS NULL OR person = :person)
                ORDER BY person, id LIMIT :limit
            """), {"person": person, "limit": limit})
            return [Memory.model_validate(row) for row in rows.mappings()]


class Curator:
    """Apply the fixed duplicate and staleness rules to live memories."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        stale_days: int = STALE_DAYS,
        minimum_importance: float = MINIMUM_IMPORTANCE,
    ) -> None:
        self.store = store
        self.stale_days = stale_days
        self.minimum_importance = minimum_importance

    async def plan(self, person: str | None = None) -> list[Decision]:
        stale_before = datetime.now(timezone.utc) - timedelta(days=self.stale_days)
        return plan_decisions(
            await self.store.live(person), stale_before=stale_before, minimum_importance=self.minimum_importance,
        )

    async def apply(self, person: str | None = None) -> int:
        return await self.apply_decisions(await self.plan(person))

    async def apply_decisions(self, decisions: Sequence[Decision]) -> int:
        removed = 0
        async with self.store.engine.begin() as connection:
            for decision in decisions:
                # Lock any duplicate keeper so an edit cannot invalidate the plan
                # between the comparison and the removal.
                if decision.keeper_id is not None:
                    keeper = await connection.scalar(text("""
                        SELECT id FROM memories
                        WHERE id = :keeper AND updated_at = :expected AND deleted_at IS NULL
                        FOR SHARE
                    """), {"keeper": decision.keeper_id, "expected": decision.keeper_update})
                    if keeper is None:
                        continue
                owner = await connection.scalar(text("""
                    UPDATE memories SET status = 'forgotten', deleted_at = now(), updated_at = now()
                    WHERE id = :id AND deleted_at IS NULL
                        AND (CAST(:expected AS timestamptz) IS NULL OR updated_at = :expected)
                        AND (NOT :stale OR last_used_at IS NULL
                             OR last_used_at < now() - make_interval(days => :stale_days))
                    RETURNING person
                """), {"id": decision.memory_id, "expected": decision.expected_update,
                        "stale": decision.kind == "stale", "stale_days": self.stale_days})
                if owner is None:
                    continue
                removed += 1
                await record_event(connection, person=owner, kind="curate", memory_id=decision.memory_id, detail={
                    "kind": decision.kind, "reason": decision.reason,
                })
        return removed
