"""The redacted colony trace: one mission's root, current plan and recorded attempts (SOL-20).

The durable records already hold every boundary a trace needs, so this file holds the projection
to two things at once: what a span says, and what it must never say. The hierarchy is the mission
root, the assignments of the mission's *current* plan and their attempts, each with the interval
its own row persists — and the numeric turn link is trusted only while the retained turn still
confirms the mission's owner as a verified console adult.

Every case that needs rows runs against a disposable PostgreSQL and skips without one:
`BIFLOK_FRESH_INSTALL_URL` names the maintenance database of a disposable server on a loopback
address at port 5432, and `tools/fresh_install_db.py` offers one, hands the URL over and removes
the container again. The pure cases — the model inventory, the closed reason set, the duration
rule and the validated-join SQL — need no database and run everywhere.

Nothing here reads a household, a provider, Home Assistant or a device: the people, missions,
plans, turns and principals are invented, and the free text that must not leak is a sentinel
string this file writes and then searches the whole projection for.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok import auth, colony_api
from biflok.colony import traces
from biflok.colony.schema import ASSIGNMENT_TERMINAL, MISSION_TERMINAL
from test_migrations_upgrade import colony_database, requires_database  # noqa: F401

BASE = "/admin/api/colony"
# Fixed instants in the past, so a duration is the same number on every run.
MISSION_START = datetime(2026, 1, 1, 9, 0, 0, 123456, tzinfo=timezone.utc)
MISSION_END = datetime(2026, 1, 1, 9, 0, 2, 987654, tzinfo=timezone.utc)
# The one free text every row may hold and no span may repeat.
SENTINEL = "SENTINEL-FREE-TEXT-MUST-NOT-LEAK"
# The three models' fields, as SOL-20's table states them.
TRACE_FIELDS = {"mission_id", "collected_at", "origin", "spans"}
ORIGIN_FIELDS = {"turn_id", "trace_id"}
SPAN_FIELDS = {
    "id", "parent_id", "stage", "assignment_id", "attempt_no", "role", "status", "reason",
    "started_at", "work_started_at", "finished_at", "duration_ms",
}
# Everything the projection excludes, kept as the assertion's own inventory: a payload field, a
# goal, a finding, an argument, a lease or an endpoint that appears under any name fails there.
EXCLUDED_FIELDS = {
    "goal", "result_summary", "objective", "summary", "reference", "provenance", "persona_id",
    "persona", "owner_key", "owner", "endpoint_label", "endpoint", "model", "models", "scope",
    "request_hash", "request_key", "lease_token", "lease_until", "heartbeat_at", "arguments",
    "tool_id", "capability", "input", "output", "messages", "diagnostics", "principal",
    "person_key", "source", "trust", "token",
}
OMIT = object()


# --- the pure contract ---------------------------------------------------------------


def test_the_models_hold_exactly_the_documented_fields():
    assert set(traces.MissionTrace.model_fields) == TRACE_FIELDS
    assert set(traces.TraceOrigin.model_fields) == ORIGIN_FIELDS
    assert set(traces.TraceSpan.model_fields) == SPAN_FIELDS
    assert TRACE_FIELDS.isdisjoint(EXCLUDED_FIELDS)
    assert SPAN_FIELDS.isdisjoint(EXCLUDED_FIELDS)


def test_only_the_six_closed_reason_codes_survive():
    assert traces.REASONS == {
        "transient", "invalid_result", "policy_denied", "budget_exhausted", "lease_expired", "cancelled",
    }
    for code in traces.REASONS:
        assert traces._reason(code) == code
    for code in (None, "", "ok", "failed", "timed_out", "retry", "gateway_timeout",
                 "invalid result", "TRANSIENT", SENTINEL):
        assert traces._reason(code) is None


def test_a_duration_is_truncated_to_whole_milliseconds_and_clamped():
    assert traces._duration_ms(MISSION_START, None) is None
    assert traces._duration_ms(MISSION_START, MISSION_START) == 0
    assert traces._duration_ms(MISSION_START, MISSION_START + timedelta(microseconds=1999)) == 1
    assert traces._duration_ms(MISSION_START, MISSION_END) == 2864
    assert traces._duration_ms(MISSION_START, MISSION_START - timedelta(seconds=5)) == 0


def test_the_validated_join_names_every_principal_fact_and_no_loose_fallback():
    condition = traces.validated_origin()
    assert "v.id = m.trace_id" in condition
    assert "v.turn_id = m.origin_turn_id" in condition
    for fact in ("person_key", "source", "trust", "kind"):
        assert f"'{{context,principal,{fact}}}'" in condition
    # The two flags are compared as JSON booleans, so a string "false" is not false.
    for flag in ("shared", "sticky"):
        assert f"-> '{flag}' = 'false'::jsonb" in condition
    for value in ("'console_user'", "'verified'", "'adult'", "'false'::jsonb"):
        assert value in condition
    # No raw Home Assistant user id, no speaker fallback: the link is the console principal only.
    assert "context,user_id" not in condition
    assert "context,speaker" not in condition
    # The write names the offered id; the read names the stored link.
    assert "v.id = :trace_id" in traces.validated_origin(turn="v.id = :trace_id")
    assert "v.id = :trace_id" not in traces.validated_origin()


# --- the rows the database cases write -----------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def person(conn, *, enabled=True, kind="adult") -> str:
    key = "colony-trace-" + uuid4().hex
    await conn.execute(text("""
        INSERT INTO people (key, display_name, kind, enabled) VALUES (:key, 'Fixture person', :kind, :enabled)
    """), {"key": key, "kind": kind, "enabled": enabled})
    return key


async def mission(
    conn, owner, *, mode="read_only", status="running", plan_version=0, created_at=None,
    finished_at=None, goal=None, result_summary=None, origin_turn_id=None, trace_id=None,
) -> UUID:
    """One mission row, plus the budget row the console detail reads."""
    mission_id, created = uuid4(), created_at or _now() - timedelta(minutes=5)
    if finished_at is None and status in MISSION_TERMINAL:
        finished_at = created + timedelta(seconds=30)
    await conn.execute(text("""
        INSERT INTO colony_missions (id, owner_key, request_key, request_hash, initiator_trust, scope,
            persona_id, origin_channel, mode, status, goal, result_summary, plan_version, created_at,
            updated_at, deadline_at, expires_at, finished_at, origin_turn_id, trace_id)
        VALUES (:id, :owner_key, :request_key, :request_hash, 'verified', '{}'::jsonb, :persona_id,
            'web', :mode, :status, :goal, :result_summary, :plan_version, :created_at, :created_at,
            :deadline_at, :expires_at, :finished_at, :origin_turn_id, :trace_id)
    """), {
        "id": mission_id, "owner_key": owner, "request_key": uuid4(), "request_hash": b"x" * 32,
        "persona_id": SENTINEL, "mode": mode, "status": status, "goal": goal,
        "result_summary": result_summary, "plan_version": plan_version, "created_at": created,
        "deadline_at": created + timedelta(minutes=10), "expires_at": created + timedelta(days=2),
        "finished_at": finished_at, "origin_turn_id": origin_turn_id, "trace_id": trace_id,
    })
    await conn.execute(text("""
        INSERT INTO colony_budgets (mission_id, max_model_calls, max_tool_calls, max_output_tokens)
        VALUES (:id, 4, 4, 64)
    """), {"id": mission_id})
    return mission_id


async def assignment(
    conn, mission_id, *, plan_version=1, role="scout", status="running", created_at=None,
    finished_at=None, failure_code=None,
) -> UUID:
    assignment_id, created = uuid4(), created_at or MISSION_START + timedelta(seconds=1)
    if finished_at is None and status in ASSIGNMENT_TERMINAL:
        finished_at = created + timedelta(seconds=2)
    await conn.execute(text("""
        INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role, capability,
            objective, required, priority, status, ready_at, finished_at, failure_code, created_at, updated_at)
        VALUES (:mission_id, :id, :plan_version, :node_key, :role, 'public_search', :objective, true, 1,
            :status, :created_at, :finished_at, :failure_code, :created_at, :created_at)
    """), {
        "mission_id": mission_id, "id": assignment_id, "plan_version": plan_version,
        "node_key": uuid4().hex[:16], "role": role, "objective": SENTINEL, "status": status,
        "created_at": created, "finished_at": finished_at, "failure_code": failure_code,
    })
    return assignment_id


async def attempt(
    conn, mission_id, assignment_id, *, attempt_no=1, status="running", started_at=None,
    work_started_at=OMIT, finished_at=None, failure_code=None, lease_until=None,
) -> None:
    started = started_at or MISSION_START + timedelta(seconds=1, milliseconds=250)
    if finished_at is None and status != "running":
        finished_at = started + timedelta(milliseconds=750)
    if work_started_at is OMIT:
        work_started_at = started + timedelta(milliseconds=250)
    await conn.execute(text("""
        INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token, lease_until,
            heartbeat_at, started_at, finished_at, endpoint_label, status, failure_code, work_started_at)
        VALUES (:mission_id, :assignment_id, :attempt_no, :lease_token, :lease_until, :started_at,
            :started_at, :finished_at, :endpoint_label, :status, :failure_code, :work_started_at)
    """), {
        "mission_id": mission_id, "assignment_id": assignment_id, "attempt_no": attempt_no,
        "lease_token": uuid4(), "lease_until": lease_until or started + timedelta(seconds=60),
        "started_at": started, "finished_at": finished_at, "endpoint_label": SENTINEL,
        "status": status, "failure_code": failure_code, "work_started_at": work_started_at,
    })


def principal(owner: str, **overrides) -> dict:
    values = {
        "person_key": owner, "trust": "verified", "source": "console_user", "reasons": [],
        "kind": "adult", "shared": False, "permissions": None, "sticky": False,
    }
    for key, value in overrides.items():
        if value is OMIT:
            values.pop(key)
        else:
            values[key] = value
    return values


async def turn(conn, owner: str | None, *, turn_id: UUID | None = None, **overrides) -> tuple[int, UUID]:
    """One retained turn; ``owner=None`` writes no principal, as an anonymous turn would."""
    identity = turn_id or uuid4()
    messages: dict = {"input": SENTINEL, "output": SENTINEL, "context": {"user_id": "fixture-ha-user"}}
    if owner is not None:
        messages["context"]["principal"] = principal(owner, **overrides)
    retained = await conn.scalar(text("""
        INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
        VALUES (:turn_id, 'api', 'ok', 1.0, 1, '[]'::jsonb, CAST(:messages AS json)) RETURNING id
    """), {"turn_id": identity, "messages": json.dumps(messages)})
    return retained, identity


async def read(engine: AsyncEngine, mission_id: UUID, owner_key: str | None) -> traces.MissionTrace | None:
    """The console's snapshot: one read-only repeatable-read transaction around the projection."""
    async with engine.begin() as conn:
        await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        return await traces.read_mission_trace(conn, mission_id=mission_id, owner_key=owner_key)


async def attach(engine: AsyncEngine, *, owner_key: str, mission_id: UUID, trace_id: int) -> bool:
    async with engine.begin() as conn:
        return await traces.attach_origin_trace(
            conn, owner_key=owner_key, mission_id=mission_id, trace_id=trace_id,
        )


async def stored_link(engine: AsyncEngine, mission_id: UUID) -> int | None:
    async with engine.connect() as conn:
        return await conn.scalar(text("SELECT trace_id FROM colony_missions WHERE id = :id"), {"id": mission_id})


def keys_of(value) -> set[str]:
    """Every key anywhere in a serialized projection."""
    if isinstance(value, dict):
        found = set(value)
        for item in value.values():
            found |= keys_of(item)
        return found
    if isinstance(value, list):
        return set().union(*(keys_of(item) for item in value)) if value else set()
    return set()


def spans_of(trace: traces.MissionTrace, stage: str) -> list[traces.TraceSpan]:
    """The spans of one stage, in the order the projection returned them."""
    return [span for span in trace.spans if span.stage == stage]


# --- the hierarchy -------------------------------------------------------------------


@requires_database
def test_the_trace_is_the_root_its_current_plan_and_each_attempt(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                mission_id = await mission(
                    conn, owner, status="partial", plan_version=1,
                    created_at=MISSION_START, finished_at=MISSION_END,
                )
                first = await assignment(
                    conn, mission_id, role="scout", status="succeeded",
                    created_at=MISSION_START + timedelta(seconds=1),
                    finished_at=MISSION_START + timedelta(seconds=4, microseconds=999999),
                    failure_code="transient",
                )
                second = await assignment(
                    conn, mission_id, role="archivist", status="running",
                    created_at=MISSION_START + timedelta(seconds=2),
                )
                await attempt(
                    conn, mission_id, first, attempt_no=1, status="succeeded",
                    started_at=MISSION_START + timedelta(seconds=3),
                    work_started_at=MISSION_START + timedelta(seconds=3, milliseconds=500),
                    finished_at=MISSION_START + timedelta(seconds=5, microseconds=1),
                )
            trace = await read(engine, mission_id, owner)
            assert trace is not None and trace.mission_id == mission_id
            assert trace.collected_at.tzinfo is not None
            assert abs(_now() - trace.collected_at) < timedelta(minutes=5)
            assert trace.origin is None
            assert [span.id for span in trace.spans] == [
                f"mission:{mission_id}", f"assignment:{first}", f"attempt:{first}:1", f"assignment:{second}",
            ]
            for span in trace.spans:
                assert set(span.model_dump(mode="json")) == SPAN_FIELDS
            root, finished, worked, unfinished = trace.spans
            assert (root.parent_id, root.stage, root.assignment_id, root.attempt_no, root.role) == (
                None, "mission", None, None, None,
            )
            assert (root.status, root.reason, root.started_at, root.finished_at) == (
                "partial", None, MISSION_START, MISSION_END,
            )
            assert (root.work_started_at, root.duration_ms) == (None, 2864)
            assert (finished.parent_id, finished.stage) == (root.id, "assignment")
            assert (finished.assignment_id, finished.attempt_no, finished.role) == (first, None, "scout")
            assert (finished.status, finished.reason) == ("succeeded", "transient")
            assert (finished.work_started_at, finished.duration_ms) == (None, 3999)
            assert (worked.parent_id, worked.stage) == (f"assignment:{first}", "attempt")
            assert (worked.assignment_id, worked.attempt_no, worked.role) == (first, 1, "scout")
            assert worked.work_started_at == MISSION_START + timedelta(seconds=3, milliseconds=500)
            assert (worked.started_at, worked.duration_ms) == (MISSION_START + timedelta(seconds=3), 2000)
            # An unfinished assignment has a state and a start, never an invented duration.
            assert (unfinished.finished_at, unfinished.duration_ms) == (None, None)
            assert (unfinished.status, unfinished.role) == ("running", "archivist")
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_a_second_plan_version_replaces_the_first_without_stitching(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                mission_id = await mission(conn, owner, plan_version=2)
                retired = await assignment(conn, mission_id, plan_version=1, status="cancelled")
                await attempt(conn, mission_id, retired, status="cancelled", failure_code="cancelled")
                current = await assignment(conn, mission_id, plan_version=2, role="verifier")
                await attempt(conn, mission_id, current, attempt_no=1)
            trace = await read(engine, mission_id, owner)
            assert trace is not None
            assert [span.id for span in trace.spans] == [
                f"mission:{mission_id}", f"assignment:{current}", f"attempt:{current}:1",
            ]
            assert str(retired) not in json.dumps(trace.model_dump(mode="json"))
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_retries_stay_distinct_children_in_attempt_order(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                mission_id = await mission(conn, owner, plan_version=1)
                node = await assignment(conn, mission_id, status="succeeded")
                for number, status, code in ((1, "failed", "transient"), (2, "failed", "invalid_result"),
                                             (3, "succeeded", None)):
                    await attempt(conn, mission_id, node, attempt_no=number, status=status, failure_code=code)
            trace = await read(engine, mission_id, owner)
            assert trace is not None
            attempts = spans_of(trace, "attempt")
            assert [span.id for span in attempts] == [f"attempt:{node}:{number}" for number in (1, 2, 3)]
            assert [span.attempt_no for span in attempts] == [1, 2, 3]
            assert {span.parent_id for span in attempts} == {f"assignment:{node}"}
            assert [span.reason for span in attempts] == ["transient", "invalid_result", None]
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_an_expired_attempt_and_a_running_one_keep_their_persisted_state(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                mission_id = await mission(conn, owner, plan_version=1)
                node = await assignment(conn, mission_id, status="retryable", failure_code="lease_expired")
                await attempt(conn, mission_id, node, attempt_no=1, status="expired",
                              failure_code="lease_expired")
                await attempt(conn, mission_id, node, attempt_no=2, status="running", work_started_at=None)
            trace = await read(engine, mission_id, owner)
            assert trace is not None
            expired, running = spans_of(trace, "attempt")
            assert (expired.status, expired.reason, expired.duration_ms) == ("expired", "lease_expired", 750)
            assert (running.status, running.finished_at, running.duration_ms) == ("running", None, None)
            assert (running.work_started_at, running.started_at) == (
                None, MISSION_START + timedelta(seconds=1, milliseconds=250),
            )
            node_span, = spans_of(trace, "assignment")
            assert (node_span.status, node_span.reason, node_span.duration_ms) == ("retryable", "lease_expired", None)
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_only_the_closed_reason_codes_reach_a_span(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                mission_id = await mission(conn, owner, plan_version=1)
                kept = await assignment(conn, mission_id, status="failed", failure_code="budget_exhausted")
                await attempt(conn, mission_id, kept, attempt_no=1, status="failed",
                              failure_code="policy_denied")
                dropped = await assignment(conn, mission_id, status="failed", failure_code=SENTINEL)
                await attempt(conn, mission_id, dropped, attempt_no=1, status="failed", failure_code="retry")
                for number, code in enumerate(sorted(traces.REASONS), start=2):
                    await attempt(conn, mission_id, dropped, attempt_no=number, status="failed",
                                  failure_code=code)
            trace = await read(engine, mission_id, owner)
            assert trace is not None
            reasons = {span.id: span.reason for span in trace.spans}
            assert reasons[f"assignment:{kept}"] == "budget_exhausted"
            assert reasons[f"attempt:{kept}:1"] == "policy_denied"
            assert reasons[f"assignment:{dropped}"] is None
            assert reasons[f"attempt:{dropped}:1"] is None
            assert {reasons[f"attempt:{dropped}:{number}"] for number in range(2, 8)} == traces.REASONS
            assert SENTINEL not in json.dumps(trace.model_dump(mode="json"))
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- owners and modes ----------------------------------------------------------------


@requires_database
def test_two_owners_read_only_their_own_mission(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                first, second = await person(conn), await person(conn)
                mine = await mission(conn, first, plan_version=1)
                await attempt(conn, mine, await assignment(conn, mine))
                theirs = await mission(conn, second, plan_version=1)
                await attempt(conn, theirs, await assignment(conn, theirs))
                stranger = "colony-trace-" + uuid4().hex
            assert await read(engine, mine, first) is not None
            assert await read(engine, mine, second) is None
            assert await read(engine, mine, stranger) is None
            assert await read(engine, uuid4(), first) is None
            # A full agent token names no person and reads redacted metadata across owners.
            assert await read(engine, theirs, None) is not None
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE people SET enabled = false WHERE key = :key"), {"key": first})
            assert await read(engine, mine, first) is None
            assert await read(engine, mine, None) is not None
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_a_shadow_mission_returns_its_root_only(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                observation = await mission(conn, owner, mode="shadow", status="succeeded")
                # A shadow row never installs a plan; a plan attached to one still stays out.
                improvised = await mission(conn, owner, mode="shadow", status="succeeded", plan_version=1)
                node = await assignment(conn, improvised, status="succeeded")
                await attempt(conn, improvised, node, status="succeeded")
            for mission_id in (observation, improvised):
                trace = await read(engine, mission_id, owner)
                assert trace is not None and len(trace.spans) == 1
                root, = trace.spans
                assert (root.id, root.stage, root.parent_id, root.status) == (
                    f"mission:{mission_id}", "mission", None, "succeeded",
                )
                assert root.duration_ms == 30000
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- the validated origin ------------------------------------------------------------


@requires_database
def test_a_verified_console_turn_links_and_then_reads_back_as_the_origin(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                retained, identity = await turn(conn, owner)
                mission_id = await mission(conn, owner, origin_turn_id=identity)
                other, other_identity = await turn(conn, owner)
            assert await stored_link(engine, mission_id) is None
            assert (await read(engine, mission_id, owner)).origin is None
            assert await attach(engine, owner_key=owner, mission_id=mission_id, trace_id=retained)
            assert await stored_link(engine, mission_id) == retained
            trace = await read(engine, mission_id, owner)
            assert trace is not None and trace.origin is not None
            assert trace.origin.model_dump() == {"turn_id": identity, "trace_id": retained}
            # An exact replay writes nothing and still succeeds.
            assert await attach(engine, owner_key=owner, mission_id=mission_id, trace_id=retained)
            assert await stored_link(engine, mission_id) == retained
            # A different turn is not this mission's origin, and the stored link is untouched.
            assert other_identity != identity
            assert not await attach(engine, owner_key=owner, mission_id=mission_id, trace_id=other)
            assert await stored_link(engine, mission_id) == retained
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_the_link_is_refused_when_mission_turn_or_principal_does_not_confirm_it(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner, other = await person(conn), await person(conn)
                good, identity = await turn(conn, owner)
                # Each entry is one retained turn whose principal fails one fact of the gate.
                refused = {
                    "no principal, only a home assistant user id": (None, {}),
                    "no person key": (owner, {"person_key": OMIT}),
                    "a different person key": (owner, {"person_key": other}),
                    "a home assistant source": (owner, {"source": "ha_user"}),
                    "a recognized trust": (owner, {"trust": "recognized"}),
                    "no trust": (owner, {"trust": OMIT}),
                    "a child": (owner, {"kind": "child"}),
                    "a shared room": (owner, {"shared": True}),
                    "a guessed voice": (owner, {"sticky": True}),
                    "a string false instead of the boolean": (owner, {"shared": "false"}),
                }
                retained = {}
                for label, (who, overrides) in refused.items():
                    retained[label] = await turn(conn, who, **overrides)
                rival, _ = await turn(conn, owner)
                mission_id = await mission(conn, owner, origin_turn_id=identity)
                shadow = await mission(conn, owner, mode="shadow", status="succeeded", origin_turn_id=identity)
                foreign = await mission(conn, other, origin_turn_id=identity)
                unmatchable = await mission(conn, owner, origin_turn_id=uuid4())
                # Already linked to a turn that is not this mission's own origin.
                elsewhere = await mission(conn, owner, origin_turn_id=identity, trace_id=rival)
            for label, (kept, _) in retained.items():
                assert not await attach(engine, owner_key=owner, mission_id=mission_id, trace_id=kept), label
                assert await stored_link(engine, mission_id) is None, label
                unlinked = await read(engine, mission_id, owner)
                assert unlinked is not None and unlinked.origin is None, label
            # The owner's own turn, offered against a mission that is not the caller's, a shadow
            # record, or one whose origin is a different turn.
            assert not await attach(engine, owner_key=owner, mission_id=foreign, trace_id=good)
            assert not await attach(engine, owner_key=other, mission_id=foreign, trace_id=good)
            assert not await attach(engine, owner_key=owner, mission_id=shadow, trace_id=good)
            assert not await attach(engine, owner_key=owner, mission_id=unmatchable, trace_id=good)
            assert not await attach(engine, owner_key=owner, mission_id=uuid4(), trace_id=good)
            assert await stored_link(engine, shadow) is None
            # A mission already linked to a different trace keeps the link it has.
            assert not await attach(engine, owner_key=owner, mission_id=elsewhere, trace_id=good)
            assert await stored_link(engine, elsewhere) == rival
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_an_origin_whose_turn_differs_or_was_pruned_resolves_to_null(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                retained, identity = await turn(conn, owner)
                pruned = await mission(conn, owner, origin_turn_id=identity, trace_id=retained)
                # A link to a turn that is not the mission's own origin_turn_id: same owner, other uuid.
                elsewhere, elsewhere_identity = await turn(conn, owner)
                moved = await mission(conn, owner, origin_turn_id=identity, trace_id=elsewhere)
            assert elsewhere_identity != identity
            trace = await read(engine, pruned, owner)
            assert trace is not None
            assert trace.origin == traces.TraceOrigin(turn_id=identity, trace_id=retained)
            moved_trace = await read(engine, moved, owner)
            assert moved_trace is not None and moved_trace.origin is None
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM turns WHERE id = :id"), {"id": retained})
                assert await conn.scalar(
                    text("SELECT trace_id FROM colony_missions WHERE id = :id"), {"id": pruned}
                ) is None
            pruned_trace = await read(engine, pruned, owner)
            assert pruned_trace is not None and pruned_trace.origin is None
            assert [span.id for span in pruned_trace.spans] == [f"mission:{pruned}"]
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- the allowlist by key inventory --------------------------------------------------


@requires_database
def test_no_excluded_field_can_appear_in_the_projection(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            async with engine.begin() as conn:
                owner = await person(conn)
                retained, identity = await turn(conn, owner)
                mission_id = await mission(
                    conn, owner, plan_version=1, origin_turn_id=identity, trace_id=retained,
                    goal=SENTINEL, result_summary=SENTINEL,
                )
                node = await assignment(conn, mission_id, status="succeeded", failure_code="transient")
                await attempt(conn, mission_id, node, status="succeeded")
                await conn.execute(text("""
                    INSERT INTO colony_findings (mission_id, id, assignment_id, attempt_no, ordinal, summary,
                        provenance) VALUES (:mission_id, :id, :assignment_id, 1, 1, :summary,
                        CAST(:provenance AS jsonb))
                """), {"mission_id": mission_id, "id": uuid4(), "assignment_id": node, "summary": SENTINEL,
                       "provenance": json.dumps({"kind": "public_search", "reference": SENTINEL})})
                await conn.execute(text("""
                    INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key, tool_id,
                        arguments, status) VALUES (:mission_id, :id, :assignment_id, :key, :tool,
                        CAST(:arguments AS jsonb), 'proposed')
                """), {"mission_id": mission_id, "id": uuid4(), "assignment_id": node, "key": uuid4(),
                       "tool": SENTINEL, "arguments": json.dumps({"target": SENTINEL})})
            trace = await read(engine, mission_id, owner)
            assert trace is not None and trace.origin is not None
            payload = trace.model_dump(mode="json")
            assert keys_of(payload) == TRACE_FIELDS | SPAN_FIELDS | ORIGIN_FIELDS
            assert keys_of(payload).isdisjoint(EXCLUDED_FIELDS)
            serialized = json.dumps(payload)
            for leaked in (SENTINEL, "fixture-ha-user", "public_search", "biflok", "web"):
                assert leaked not in serialized
            # The ids of the rows the read did join are the only thing it takes from them.
            assert str(node) in serialized and str(identity) in serialized
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- the console route ---------------------------------------------------------------


async def user(conn, *, role="viewer", linked=True) -> tuple[str, dict]:
    key, token = "colony-trace-" + uuid4().hex, token_urlsafe(32)
    values = {"key": key, "role": role, "token": auth.digest(token)}
    await conn.execute(text("""
        INSERT INTO local_users (username, password_hash, role) VALUES (:key, 'fixture', :role)
    """), values)
    await conn.execute(text("""
        INSERT INTO admin_sessions (token_hash, username, expires_at)
        VALUES (:token, :key, now() + interval '20 days')
    """), values)
    if linked:
        await conn.execute(text("""
            INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture person', 'adult')
        """), values)
        await conn.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:key, 'console_user', :key, 'verified')
        """), values)
    return key, {"cookie": f"{auth.COOKIE}={token}"}


async def running(conn, owner: str):
    """An owned read-only mission with one live attempt and a validated originating turn."""
    retained, identity = await turn(conn, owner)
    mission_id = await mission(conn, owner, plan_version=1, origin_turn_id=identity, trace_id=retained)
    node = await assignment(conn, mission_id, status="running")
    await attempt(conn, mission_id, node, status="running", lease_until=_now() + timedelta(minutes=5),
                  work_started_at=_now())
    return mission_id, node, retained, identity


@requires_database
def test_the_console_serves_the_redacted_trace_and_links_only_an_admins_own_origin(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        app = FastAPI()
        app.include_router(colony_api.router)
        app.state.db = engine
        app.state.settings = SimpleNamespace(colony_ui=True, secure_cookie=False)
        try:
            async with engine.begin() as conn:
                basic_key, basic = await user(conn)
                admin_key, admin = await user(conn, role="admin")
                _, operator = await user(conn, role="admin", linked=False)
                own, own_slot, own_trace, own_origin = await running(conn, basic_key)
                admitted, _, admitted_trace, _ = await running(conn, admin_key)
                foreign, _, foreign_trace, _ = await running(conn, admin_key)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                        base_url="http://fixture.test") as client:
                assert (await client.get(f"{BASE}/missions/{own}/trace")).status_code == 401
                denied = await client.get(f"{BASE}/missions/{foreign}/trace", headers=basic)
                missing = await client.get(f"{BASE}/missions/{uuid4()}/trace", headers=basic)
                assert (denied.status_code, denied.json()) == (missing.status_code, missing.json()) == (
                    404, {"detail": "Colony resource not found"},
                )
                assert (await client.get(f"{BASE}/missions/{own}/trace", headers=operator)).status_code == 404
                served = await client.get(f"{BASE}/missions/{own}/trace", headers=basic)
                assert served.status_code == 200 and served.headers["cache-control"] == "no-store"
                body = served.json()
                assert set(body) == TRACE_FIELDS and set(body["origin"]) == ORIGIN_FIELDS
                assert body["mission_id"] == str(own)
                assert body["origin"] == {"turn_id": str(own_origin), "trace_id": own_trace}
                assert [span["id"] for span in body["spans"]] == [
                    f"mission:{own}", f"assignment:{own_slot}", f"attempt:{own_slot}:1",
                ]
                assert set(body["spans"][0]) == SPAN_FIELDS
                assert (await client.get(f"{BASE}/missions/{admitted}/trace", headers=basic)).status_code == 404
                assert (await client.get(f"{BASE}/missions/{own}/trace", headers=admin)).status_code == 404
                # The numeric turn link belongs to an administrator's own mission: a Basic
                # account reads the redacted trace and never the old admin-only turn link.
                assert (await client.get(f"{BASE}/missions/{own}", headers=basic)).json()["trace_id"] is None
                admitted_detail = await client.get(f"{BASE}/missions/{admitted}", headers=admin)
                assert admitted_detail.json()["trace_id"] == admitted_trace
                own_slots = (await client.get(BASE + "/slots", headers=basic)).json()["assignments"]
                admin_slots = (await client.get(BASE + "/slots", headers=admin)).json()["assignments"]
                assert {UUID(slot["mission_id"]): slot["trace_id"] for slot in own_slots} == {own: None}
                assert {UUID(slot["mission_id"]): slot["trace_id"] for slot in admin_slots} == {
                    admitted: admitted_trace, foreign: foreign_trace,
                }
                app.state.settings.colony_ui = False
                assert (await client.get(f"{BASE}/missions/{own}/trace", headers=admin)).status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(case())
