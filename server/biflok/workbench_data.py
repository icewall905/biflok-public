"""Bounded queries for the admin workbench."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .jobs import JobKind, NotifyStatus
from .telemetry import NOT_TEST
from .memory import MEMORY_FIELDS, SOURCE_TURN, MemoryCategory, NewMemory, record_event

MAX_ID = 2**63 - 1
PageSize = Annotated[int, Field(ge=1, le=100)]
RecordID = Annotated[int, Field(ge=1, le=MAX_ID)]
Term = Annotated[str, Field(min_length=1, max_length=160)]
TRACE_FIELDS = "id, turn_id, created_at, source, outcome, duration_ms, revision, spans"
PENDING = "status IN ('queued', 'leased')"
JOB_FIELDS = "id, owner, kind, message, due_at, status, attempts, delivered_at, notify_status"
METRICS = """
    count(*) AS turns, count(*) FILTER (WHERE outcome <> 'ok') AS failures,
    round(avg(duration_ms)::numeric, 2) AS mean_ms,
    round(max(duration_ms)::numeric, 2) AS max_ms,
    round((percentile_cont(.99) WITHIN GROUP (ORDER BY duration_ms))::numeric, 2) AS p99_ms
"""


class TraceFilters(BaseModel):
    source: Literal["api", "stream", "console", "matrix", "background", "agent"] | None = None
    outcome: Literal["ok", "failed"] | None = None
    min_ms: Annotated[float, Field(ge=0, le=600000)] | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    turn_id: UUID | None = None
    before: RecordID = MAX_ID
    limit: PageSize = 25


class MemoryFilters(BaseModel):
    category: MemoryCategory | None = None
    search: Term | None = None
    importance: Annotated[float, Field(ge=0, le=1)] | None = None
    forgotten: bool = False
    before: RecordID = MAX_ID
    limit: PageSize = 25


class JobFilters(BaseModel):
    kind: JobKind | None = None
    notify: NotifyStatus | None = None
    due_from: AwareDatetime | None = None
    due_until: AwareDatetime | None = None
    scope: Literal["all", "overdue", "upcoming"] = "all"
    before: RecordID = MAX_ID
    limit: PageSize = 25


class BulkJobs(BaseModel):
    ids: Annotated[list[RecordID], Field(min_length=1, max_length=50)]


async def rows(engine: AsyncEngine, sql: str, values: dict | None = None) -> list[dict]:
    async with engine.connect() as conn:
        result = await conn.execute(text(sql), values or {})
        return [dict(row) for row in result.mappings()]


async def trace_page(engine: AsyncEngine, filters: TraceFilters, trace_id: int | None = None) -> list[dict]:
    return await rows(engine, f"""
        SELECT {TRACE_FIELDS} FROM turns WHERE id < :before
            AND (CAST(:id AS bigint) IS NULL OR id = :id)
            AND (CAST(:source AS text) IS NULL OR source = :source)
            AND (CAST(:outcome AS text) IS NULL OR (outcome = 'ok') = (:outcome = 'ok'))
            AND (CAST(:min_ms AS float8) IS NULL OR duration_ms >= :min_ms)
            AND (CAST(:since AS timestamptz) IS NULL OR created_at >= :since)
            AND (CAST(:until AS timestamptz) IS NULL OR created_at < :until)
            AND (CAST(:turn_id AS uuid) IS NULL OR turn_id = :turn_id)
        ORDER BY id DESC LIMIT :limit
    """, {**filters.model_dump(), "id": trace_id})


async def memory_page(engine: AsyncEngine, person: str, filters: MemoryFilters) -> list[dict]:
    return await rows(engine, f"""
        SELECT {MEMORY_FIELDS}, deleted_at, {SOURCE_TURN} FROM memories
        WHERE person = :person AND id < :before AND (deleted_at IS NOT NULL) = :forgotten
            AND (CAST(:category AS text) IS NULL OR category = :category)
            AND (CAST(:search AS text) IS NULL OR strpos(lower(content), lower(:search)) > 0)
            AND (CAST(:importance AS float8) IS NULL OR importance >= :importance)
        ORDER BY id DESC LIMIT :limit
    """, {**filters.model_dump(), "person": person})


async def change_memory(
    engine: AsyncEngine, person: str, memory_id: int, expected: datetime, data: NewMemory | None,
) -> dict | None:
    params = {"person": person, "id": memory_id, "expected": expected}
    if data is None:
        changes, condition = "deleted_at = NULL, status = 'active'", "deleted_at IS NOT NULL"
        action = "restore"
    else:
        changes, condition = (
            "category = :category, importance = :importance, content = :content, "
            "embedding = CASE WHEN content = :content THEN embedding ELSE NULL END",
            "deleted_at IS NULL",
        )
        params.update(data.model_dump())
        action = "edit"
    async with engine.begin() as conn:
        result = await conn.execute(text(f"""
            UPDATE memories SET {changes}, updated_at = clock_timestamp()
            WHERE person = :person AND id = :id AND updated_at = :expected AND {condition}
            RETURNING {MEMORY_FIELDS}, deleted_at
        """), params)
        row = result.mappings().first()
        if row is None:
            return None
        await record_event(conn, person=person, kind="remember", memory_id=memory_id, detail={"action": action})
        return dict(row)


async def job_page(engine: AsyncEngine, owner: str, filters: JobFilters) -> list[dict]:
    return await rows(engine, f"""
        SELECT {JOB_FIELDS} FROM jobs WHERE owner = :owner AND id < :before
            AND (CAST(:kind AS text) IS NULL OR kind = :kind)
            AND (CAST(:notify AS text) IS NULL OR notify_status = :notify)
            AND (CAST(:due_from AS timestamptz) IS NULL OR due_at >= :due_from)
            AND (CAST(:due_until AS timestamptz) IS NULL OR due_at < :due_until)
            AND (:scope = 'all' OR ({PENDING} AND
                CASE WHEN :scope = 'overdue' THEN due_at < now() ELSE due_at >= now() END))
        ORDER BY id DESC LIMIT :limit
    """, {**filters.model_dump(), "owner": owner})


async def cancel_jobs(engine: AsyncEngine, owner: str, ids: list[int], *, preview: bool) -> dict:
    parameters = {"owner": owner, "ids": sorted(set(ids))}
    if preview:
        found = await rows(engine, f"""
            SELECT id FROM jobs WHERE owner = :owner AND id = ANY(:ids) AND {PENDING}
        """, parameters)
    else:
        # Acquire locks in a stable order across overlapping batches.
        async with engine.begin() as conn:
            result = await conn.execute(text(f"""
                WITH selected AS (
                    SELECT id FROM jobs WHERE owner = :owner AND id = ANY(:ids) AND {PENDING}
                    ORDER BY id FOR UPDATE
                )
                UPDATE jobs SET status = 'cancelled', lease_token = NULL, lease_until = NULL
                FROM selected WHERE jobs.id = selected.id RETURNING jobs.id
            """), parameters)
            found = [dict(row) for row in result.mappings()]
    selected = sorted(row["id"] for row in found)
    return {"selected": selected, "unavailable": sorted(set(ids) - set(selected)), "preview": preview}


async def analytics(engine: AsyncEngine, days: int) -> dict:
    return (await rows(engine, f"""
        WITH sample AS (
            SELECT t.* FROM turns t WHERE t.created_at >= now() - make_interval(days => :days) AND {NOT_TEST}
        ), summary AS (
            SELECT {METRICS},
                count(*) FILTER (WHERE spans @> '[{{"stage":"first_token"}}]'::jsonb) AS first_token_samples,
                round((percentile_cont(.95) WITHIN GROUP (ORDER BY (
                    SELECT min((item->>'duration_ms')::float8)
                    FROM jsonb_array_elements(spans) item WHERE item->>'stage' = 'first_token'
                )))::numeric, 2) AS first_token_p95_ms,
                count(*) FILTER (WHERE EXISTS (
                    SELECT 1 FROM jsonb_array_elements(spans) item
                    WHERE item->>'stage' ~ '^model[.]fallback([.]|$)'
                )) AS fallback_turns
            FROM sample
        ), by_source AS (
            SELECT source, {METRICS} FROM sample GROUP BY source ORDER BY source
        ), by_day AS (
            SELECT (created_at AT TIME ZONE 'UTC')::date AS day, {METRICS}
            FROM sample GROUP BY day ORDER BY day
        ), by_failure AS (
            SELECT outcome, count(*) AS turns FROM sample WHERE outcome <> 'ok' GROUP BY outcome ORDER BY outcome
        )
        SELECT row_to_json(summary) AS summary,
            COALESCE((SELECT json_agg(by_source) FROM by_source), '[]'::json) AS sources,
            COALESCE((SELECT json_agg(by_day) FROM by_day), '[]'::json) AS days,
            COALESCE((SELECT json_agg(by_failure) FROM by_failure), '[]'::json) AS failures
        FROM summary
    """, {"days": days}))[0]
