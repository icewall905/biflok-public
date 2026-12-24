"""Database access for configuration revisions and content-free telemetry."""

import json
import os

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import images, usage
from .env_aliases import resolve_setting
from .colony import retention


def database_url() -> URL:
    return URL.create(
        "postgresql+asyncpg",
        username=os.getenv("POSTGRES_USER", "biflok"),
        password=os.environ["POSTGRES_PASSWORD"],
        host=resolve_setting(os.environ, "DB_HOST", "postgres"),
        database=os.getenv("POSTGRES_DB", "biflok"),
    )


async def recent_config(engine: AsyncEngine) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, created_at, author, assistant_name, system_prompt
            FROM config_revisions ORDER BY id DESC LIMIT 20
        """))
        return [dict(row) for row in rows.mappings()]


async def active_config(engine: AsyncEngine) -> dict:
    async with engine.connect() as connection:
        row = await connection.execute(text("""
            SELECT id, assistant_name, system_prompt FROM config_revisions ORDER BY id DESC LIMIT 1
        """))
        return dict(row.mappings().one())


async def save_config(engine: AsyncEngine, author: str, base_revision: int, config: dict) -> int | None:
    async with engine.begin() as connection:
        await connection.execute(text("LOCK TABLE config_revisions IN SHARE ROW EXCLUSIVE MODE"))
        active = await connection.scalar(text("SELECT max(id) FROM config_revisions"))
        if active != base_revision:
            return None
        return await connection.scalar(text("""
            INSERT INTO config_revisions (author, assistant_name, system_prompt)
            VALUES (:author, :assistant_name, :system_prompt) RETURNING id
        """), {"author": author, **config})


async def routing_revision(engine: AsyncEngine, revision: int | None) -> dict | None:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, created_at, author, definition FROM routing_revisions
            WHERE CAST(:id AS bigint) IS NULL OR id = :id
            ORDER BY id DESC LIMIT 1
        """), {"id": revision})
        row = rows.mappings().first()
        return dict(row) if row else None


async def recent_routing_revisions(engine: AsyncEngine, before_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, created_at, author FROM routing_revisions
            WHERE id < :before ORDER BY id DESC LIMIT 20
        """), {"before": before_id})
        return [dict(row) for row in rows.mappings()]


async def save_routing_revision(engine: AsyncEngine, author: str, base_revision: int, definition: dict) -> int | None:
    async with engine.begin() as connection:
        await connection.execute(text("LOCK TABLE routing_revisions IN SHARE ROW EXCLUSIVE MODE"))
        active = await connection.scalar(text("SELECT COALESCE(max(id), 0) FROM routing_revisions"))
        if active != base_revision:
            return None
        return await connection.scalar(text("""
            INSERT INTO routing_revisions (author, definition)
            VALUES (:author, CAST(:definition AS jsonb)) RETURNING id
        """), {"author": author, "definition": json.dumps(definition)})


async def save_trace(engine: AsyncEngine, turn: dict, spans: list[dict]) -> int:
    # A picture is kept as its type and size: a trace is a log, not a photo album.
    messages = images.stored(turn.get("messages"))
    async with engine.begin() as connection:
        trace_id = await connection.scalar(text("""
            INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
            VALUES (:turn_id, :source, :outcome, :duration_ms, :revision, CAST(:spans AS jsonb), CAST(:messages AS json))
            RETURNING id
        """), {**turn, "spans": json.dumps(spans), "messages": json.dumps(messages) if messages is not None else None})
        if recalled_ids := turn.get("recalled_ids"):
            await connection.execute(text("""
                UPDATE memories SET last_used_at = clock_timestamp(), use_count = use_count + 1
                WHERE id = ANY(:ids)
            """), {"ids": recalled_ids})
        if learning := turn.get("learning"):
            await connection.execute(text("""
                INSERT INTO memory_learning_queue (turn_id, person_key, trust, utterance)
                SELECT :turn_id, :person, :trust, :utterance WHERE
                    CAST(:person AS text) IS NULL OR EXISTS (SELECT 1 FROM people WHERE key = :person AND enabled)
                ON CONFLICT DO NOTHING
            """), learning)
        return trace_id


# Longer than traces: the Hive shows a run's steps, and an audit is read late.
STEP_RETENTION_DAYS, AUDIT_RETENTION_DAYS = 90, 180


async def prune_traces(engine: AsyncEngine, retention_days: int) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            DELETE FROM turns WHERE created_at < now() - make_interval(days => :days)
        """), {"days": retention_days})
        # A speech call is telemetry of the same age as a trace: nothing reads it once the
        # window has passed, and it carries no transcript to keep either way.
        await connection.execute(text("""
            DELETE FROM speech_calls WHERE created_at < now() - make_interval(days => :days)
        """), {"days": retention_days})
        await connection.execute(text("""
            DELETE FROM matrix_research WHERE finished_at < now() - make_interval(days => :days)
        """), {"days": retention_days})
        # A mission expires on its own stored clock rather than on the trace window, so the
        # cycle offers its connection and the colony module decides what may go.
        await retention.prune_expired_missions(connection)
        await usage.prune(connection, retention_days)
        # What a run did step by step, the action ledger and the token audit had no end at all.
        await connection.execute(text("""
            DELETE FROM run_steps WHERE run_id IN (
                SELECT id FROM automation_runs WHERE finished_at < now() - make_interval(days => :days))
        """), {"days": max(retention_days, STEP_RETENTION_DAYS)})
        await connection.execute(text("""
            DELETE FROM tool_actions
            WHERE status <> 'running' AND finished_at < now() - make_interval(days => :days)
        """), {"days": max(retention_days, STEP_RETENTION_DAYS)})
        await connection.execute(text("""
            DELETE FROM api_token_audit WHERE at < now() - make_interval(days => :days)
        """), {"days": max(retention_days, AUDIT_RETENTION_DAYS)})


TRACE_SEARCH = {
    "input": "COALESCE(messages->>'input', '')",
    "output": "COALESCE(messages->>'output', '')",
    "tags": """concat_ws(' ',
        source, CASE source WHEN 'stream' THEN 'streaming turn'
            WHEN 'console' THEN 'console test' WHEN 'api' THEN 'api turn' END,
        replace(outcome, '_', ' '), CASE WHEN outcome = 'ok' THEN 'complete' END,
        jsonb_path_query_array((messages->'context')::jsonb,
            'strict $.** ? (@.type() == "string")')::text)""",
}


# A turn that opened someone's mail: a mail tool ran, or a mail alert was put in its context.
# Mail is private to its owner, so whoever reads traces across people must hide such a turn.
def mail_turn(spans: str = "turns.spans") -> str:
    return f"""EXISTS (SELECT 1 FROM jsonb_array_elements({spans}) mail_span
        WHERE starts_with(mail_span ->> 'stage', 'tool.mail.') OR mail_span ->> 'stage' = 'context.mail')"""


# The same for an automation run, through the turn it left behind.
def mail_run(run: str = "r") -> str:
    return f"""EXISTS (SELECT 1 FROM turns mail_trace
        WHERE mail_trace.id = {run}.trace_turn_id AND {mail_turn("mail_trace.spans")})"""


MAIL_HIDDEN = "[hidden: this used someone's mail, which only its owner may read]"


# Why a retained turn was routed the way it was: the router's own verdict, else the early
# gate's, else strict mode. A turn whose messages were not retained has no reason.
ROUTE_REASON = """(SELECT COALESCE(d ->> 'reason', CASE WHEN d ->> 'stage' = 'route.mute' THEN 'muted' END)
    FROM jsonb_array_elements(COALESCE(messages::jsonb -> 'diagnostics', '[]'::jsonb)) AS d
    WHERE d ->> 'stage' IN ('route.conversation', 'route.gate', 'route.mute') LIMIT 1)"""

# What the household said, so the turns list reads as a list of messages rather than of
# numbers. A turn whose messages were not retained has none.
TURN_INPUT = "messages->>'input'"

# Where a turn came from and who wrote it: the room or satellite, the person the turn was
# answered for, and what the voice match made of the speaker. Nulls are dropped, so a turn
# that kept no messages, or a console turn with no origin, carries only what it has.
TURN_ORIGIN = """jsonb_strip_nulls(jsonb_build_object(
    'conversation', messages::jsonb #>> '{context,conversation_id}',
    'satellite', messages::jsonb #>> '{context,satellite_id}',
    'device', messages::jsonb #>> '{context,device_id}',
    'area', messages::jsonb #>> '{context,area_id}',
    'language', messages::jsonb #>> '{context,language}',
    'bridge', messages::jsonb #>> '{context,bridge_id}',
    'agent', messages::jsonb #>> '{context,agent_id}',
    'person', messages::jsonb #>> '{context,principal,person_key}',
    'trust', messages::jsonb #>> '{context,principal,trust}',
    'identity', messages::jsonb #>> '{context,principal,source}',
    'shared', messages::jsonb #>> '{context,principal,shared}',
    'voice', messages::jsonb #>> '{context,speaker,status}',
    'voice_name', messages::jsonb #>> '{context,speaker,name}'
))"""

# A turn that stays silent, as the reply carried it. A turn whose messages were not retained
# has no answer either way, so it matches neither `silent=true` nor `silent=false`.
SILENT_TURN = """CASE WHEN messages::jsonb ->> 'silent' IN ('true', 'false')
    THEN (messages::jsonb ->> 'silent')::boolean END"""

# What the household said the turn was (a label saved by the console or by voice). A turn
# nobody labelled carries no label fields at all.
LABEL_FIELDS = """
    (SELECT l.label FROM turn_labels l WHERE l.turn_id = turns.id) AS label,
    (SELECT l.labelled_by FROM turn_labels l WHERE l.turn_id = turns.id) AS labelled_by,
    (SELECT l.labelled_at FROM turn_labels l WHERE l.turn_id = turns.id) AS labelled_at
"""

# Whether a turn came from a satellite or a phone, so the console offers a label only there.
VOICE_TURN = """(COALESCE(messages::jsonb #>> '{context,satellite_id}', messages::jsonb #>> '{context,device_id}')
    IS NOT NULL)"""

TRACE_FIELDS = f"""id, turn_id, created_at, source, outcome, duration_ms, revision, spans,
    {SILENT_TURN} AS silent, {ROUTE_REASON} AS route_reason, {VOICE_TURN} AS voice, {LABEL_FIELDS}"""


async def traces(engine: AsyncEngine, limit: int, before_id: int,
                 search: str | None = None, scope: str = "input", *, silent: bool | None = None,
                 route_reason: str | None = None, labelled: bool | None = None,
                 source: str | None = None, exclude_source: str | None = None) -> list[dict]:
    conditions, values = [], {"before_id": before_id, "limit": limit}
    if source is not None:
        conditions.append("source = :source")
        values["source"] = source
    if exclude_source is not None:
        conditions.append("source <> :exclude_source")
        values["exclude_source"] = exclude_source
    if search is not None:
        conditions.append(f"strpos(lower({TRACE_SEARCH[scope]}), lower(:search)) > 0")
        values["search"] = search
    if silent is not None:
        conditions.append(f"{SILENT_TURN} = :silent")
        values["silent"] = silent
    if route_reason is not None:
        conditions.append(f"{ROUTE_REASON} = :route_reason")
        values["route_reason"] = route_reason
    if labelled is not None:
        conditions.append(("" if labelled else "NOT ")
                          + "EXISTS (SELECT 1 FROM turn_labels l WHERE l.turn_id = turns.id)")
    condition = "".join(f" AND {item}" for item in conditions)
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {TRACE_FIELDS}, {TURN_INPUT} AS input, messages->>'output' AS output,
                {TURN_ORIGIN} AS origin
            FROM turns WHERE id < :before_id {condition} ORDER BY id DESC LIMIT :limit
        """), values)
        return [dict(row) for row in rows.mappings()]


async def trace_detail(engine: AsyncEngine, trace_id: int, *, include_messages: bool) -> dict | None:
    async with engine.connect() as connection:
        result = await connection.execute(text(f"""
            SELECT {TRACE_FIELDS},
                CASE WHEN :include_messages THEN messages END AS messages
            FROM turns WHERE id = :id
        """), {"id": trace_id, "include_messages": include_messages})
        row = result.mappings().first()
        return dict(row) if row is not None else None
