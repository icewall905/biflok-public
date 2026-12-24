"""Shared model capacity and queue fairness on a disposable PostgreSQL (SW-T25, SOL-16/17).

`colony.scheduler` owns one durable pool per physical inference budget and `colony.worker` binds
a model attempt to one provisional grant. This file holds both to SOL-16's scheduling rules and
SOL-17's release rule, from the scheduler's side: how many grants a pool hands out, who gets the
next one, and what a grant, a send marker and a release leave behind.

The cases cover the acceptance row as it is written:

* capacity one with a queue behind it and the two-second cap on an attempt;
* N slots, where foreground may take every seat and the last one is never handed to background;
* foreground priority, and the four-grant rule that gives background the single capacity-one seat;
* the four-grant owner rotation, including the oldest-mission tie-break for one owner;
* both queue caps, with a refusal that writes no row;
* one pool read by two independent engine instances;
* a revised limit that binds at once, a stale revision that is fenced, and a reduction that drains;
* `terminal`, `uncertain` and `unsent` releases, and `sweep_pool` reclaiming expired grants while
  quarantining expired or unreconciled sends;
* a dependency or budget probe that holds no model slot at all;
* raced grants and claims that neither deadlock nor double-book.

Every adapter here is an in-process fake: it is handed the reserved amounts and returns a
:class:`biflok.colony.worker.ReadOnlyResult`. None of them imports a provider, a transport or a
model, none reaches Home Assistant and no flag is turned on. The provider's own terminal word is
the only evidence that returns capacity, so a fake that does not claim it must leave the seat
quarantined — that is the assertion, not an accident.

The database is the disposable PostgreSQL `tools/fresh_install_db.py` offers through
`BIFLOK_FRESH_INSTALL_URL`; without it every case skips. This module creates one database beside
the offered one, migrates it to head, and empties its own tables between cases, so no case sees a
row another one wrote. It never connects to, restarts or removes a container it did not create.

Nothing here writes to the pool it does not read back: the counters are asserted directly from
`colony_capacity_tickets`, `colony_budgets` and `colony_attempts` rather than only through the
return values, because a lease that leaks is a row rather than a false return.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import os
import re
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok.colony import budget, scheduler, worker
from biflok.colony.planner_schema import PlanSpec
from biflok.colony.schema import BudgetLimits, MissionCreate, MissionScope
from test_migrations_upgrade import OFFERED, alembic_upgrade, requires_database, upgrade_url

# The database this module owns, named in its own namespace and checked before it is created.
DATABASE_PREFIX = "bf_t25_scheduler_"
DATABASE_NAME = re.compile(rf"{DATABASE_PREFIX}[0-9a-f]{{12}}")
# Every table a case writes. The pool and its tickets are emptied too, so two cases in one
# migrated database never share a seat, a streak or a ticket token.
CASE_TABLES = (
    "colony_capacity_tickets", "colony_capacity_pools", "colony_findings", "colony_events",
    "colony_proposals", "colony_dependencies", "colony_attempts", "colony_assignments",
    "colony_budgets", "colony_missions", "admin_sessions", "person_identities", "local_users",
    "people",
)
# Synthetic fixtures: an invented 32-byte request digest, a synthetic person and a plan that
# names no real input. No household, token or notification is read, written or produced here.
REQUEST_HASH = b"sw-t25-synthetic-request-hash-00"
LIMITS = BudgetLimits(max_model_calls=2, max_tool_calls=3, max_output_tokens=32)
TOOL = budget.BudgetAmounts(tool_calls=1)
MODEL = budget.BudgetAmounts(model_calls=1, output_tokens=16)
GUARD = worker.Guard(
    True, True, {"public_search": {"scout"}, "summarize_evidence": {"worker"}},
)


def server_call(server: URL, *statements: str) -> None:
    """Run statements on the offered server without a transaction; CREATE/DROP need autocommit."""
    async def call() -> None:
        engine = create_async_engine(server, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                for statement in statements:
                    await connection.execute(text(statement))
        finally:
            await engine.dispose()

    asyncio.run(call())


def server_scalar(server: URL, statement: str) -> Any:
    async def call() -> Any:
        engine = create_async_engine(server, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                return await connection.scalar(text(statement))
        finally:
            await engine.dispose()

    return asyncio.run(call())


@pytest.fixture(scope="module")
def scheduler_database():
    """One disposable database at head, owned by this module and dropped afterwards."""
    if os.getenv(OFFERED) is None:
        pytest.skip(f"set {OFFERED} to a disposable PostgreSQL server")
    server = upgrade_url(os.environ[OFFERED])
    name = DATABASE_PREFIX + uuid4().hex[:12]
    assert DATABASE_NAME.fullmatch(name), f"unexpected database name {name!r}"
    # template0 carries no user objects, so the new database starts empty rather than with
    # whatever a previous run left in template1.
    server_call(server, f'CREATE DATABASE "{name}" TEMPLATE template0')
    try:
        applied = alembic_upgrade(server, name)
        assert applied.returncode == 0, (
            f"alembic upgrade head failed on the scheduler database ({name}):\n"
            f"{applied.stdout}\n{applied.stderr}")
        yield server.set(database=name)
    finally:
        server_call(server, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        remaining = server_scalar(
            server, f"SELECT count(*) FROM pg_database WHERE datname = '{name}'")
        assert remaining == 0, f"the disposable database {name} was not removed"


@pytest.fixture()
def database(scheduler_database):
    """A migrated database with nothing left in it by an earlier case."""
    server_call(
        scheduler_database,
        "TRUNCATE " + ", ".join(CASE_TABLES) + " RESTART IDENTITY CASCADE",
    )
    return scheduler_database


# --- Fixtures and readers -------------------------------------------------------------------


def new_pool() -> str:
    """A pool key of this case's own, so two cases never share a seat."""
    return "sw-t25-" + uuid4().hex[:10]


def guard_for(pool: str) -> worker.Guard:
    """The trusted snapshot that approves one synthetic pool for the model capability."""
    return worker.Guard(
        True, True, {"public_search": {"scout"}, "summarize_evidence": {"worker"}},
        model_pools={pool: {"summarize_evidence"}},
    )


def now_plus(seconds: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def model_node(
    key: str = "summarize", *, needs: tuple[str, ...] = (), model_calls: int = 2,
    output_tokens: int = 32,
) -> dict:
    return {
        "key": key, "role": "worker", "capability": "summarize_evidence",
        "objective": "Synthetic public evidence summary", "needs": list(needs), "required": True,
        "budget": {"model_calls": model_calls, "tool_calls": 0, "output_tokens": output_tokens},
    }


def tool_node(key: str = "search", *, needs: tuple[str, ...] = ()) -> dict:
    return {
        "key": key, "role": "scout", "capability": "public_search",
        "objective": "Synthetic public search", "needs": list(needs), "required": True,
        "budget": {"model_calls": 0, "tool_calls": 2, "output_tokens": 0},
    }


async def seed(engine: AsyncEngine, *nodes: dict, limits: BudgetLimits = LIMITS) -> tuple[str, UUID]:
    """Admit one synthetic read-only mission from a fresh person and install its plan."""
    owner = "sw-t25-" + uuid4().hex[:12]
    session = uuid4().hex * 2
    async with engine.begin() as conn:
        for query in (
            "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture', 'adult')",
            "INSERT INTO local_users (username, password_hash, role) VALUES (:key, 'fixture', 'viewer')",
            "INSERT INTO person_identities (person_key, kind, value, trust) "
            "VALUES (:key, 'console_user', :key, 'verified')",
            "INSERT INTO admin_sessions (token_hash, username, expires_at) "
            "VALUES (:session, :key, now() + interval '1 minute')",
        ):
            await conn.execute(text(query), {"key": owner, "session": session})
    created = datetime.now(timezone.utc)
    request = MissionCreate(
        initiator_trust="verified", scope=MissionScope(tool_ids=["web_search"]),
        persona_id="biflok", origin_channel="web", mode="read_only",
        deadline_at=created + timedelta(seconds=60), expires_at=created + timedelta(minutes=5),
    )
    mission_id = await worker.admit(
        engine, owner_key=owner, session_token_hash=session, request_key=uuid4(),
        request_hash=REQUEST_HASH, mission=request, limits=limits, data_class="public", guard=GUARD,
    )
    assert mission_id is not None, "the synthetic mission was not admitted"
    plan = PlanSpec.model_validate({"schema_version": 1, "assignments": list(nodes)})
    assert await worker.install_plan(
        engine, owner_key=owner, mission_id=mission_id, session_token_hash=session, plan=plan,
        guard=GUARD,
    ), "the synthetic plan was not installed"
    return owner, mission_id


async def ready_candidate(engine: AsyncEngine, mission: UUID) -> worker.Candidate:
    candidates = [item for item in await worker.ready_candidates(engine) if item.mission_id == mission]
    assert len(candidates) == 1, f"expected one ready candidate for {mission}, got {len(candidates)}"
    return candidates[0]


async def rows(engine: AsyncEngine, statement: str, **params: Any) -> list[dict]:
    async with engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(statement), params)).mappings()]


async def scalar(engine: AsyncEngine, statement: str, **params: Any) -> Any:
    async with engine.connect() as conn:
        return await conn.scalar(text(statement), params)


async def execute(engine: AsyncEngine, statement: str, **params: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(statement), params)


async def ticket_states(engine: AsyncEngine, pool: str) -> dict[str, int]:
    return {
        row["state"]: row["total"] for row in await rows(
            engine,
            "SELECT state, count(*) AS total FROM colony_capacity_tickets "
            "WHERE pool_key = :pool GROUP BY state",
            pool=pool,
        )
    }


async def pool_row(engine: AsyncEngine, pool: str) -> dict:
    found = await rows(
        engine,
        "SELECT capacity, revision, last_owner, foreground_streak FROM colony_capacity_pools "
        "WHERE pool_key = :pool",
        pool=pool,
    )
    assert len(found) == 1, f"the pool {pool} has {len(found)} rows"
    return found[0]


async def budget_row(engine: AsyncEngine, mission: UUID) -> dict:
    found = await rows(
        engine,
        "SELECT max_model_calls, max_tool_calls, max_output_tokens, reserved_model_calls, "
        "reserved_tool_calls, reserved_output_tokens, spent_model_calls, spent_tool_calls, "
        "spent_output_tokens FROM colony_budgets WHERE mission_id = :mission",
        mission=mission,
    )
    assert len(found) == 1, f"the mission {mission} has {len(found)} budget rows"
    return found[0]


async def granted_one(engine: AsyncEngine, tickets: list[scheduler.Ticket]) -> scheduler.Ticket:
    """Poll every waiting ticket once; exactly one may be granted and the rest stay waiting."""
    granted = [ticket for ticket in tickets if await scheduler.try_grant(engine, ticket)]
    assert len(granted) == 1, f"exactly one ticket may be granted, got {len(granted)}"
    return granted[0]


async def ticket_owner(engine: AsyncEngine, ticket: scheduler.Ticket) -> str:
    return await scalar(
        engine, "SELECT owner_key FROM colony_capacity_tickets WHERE token = :token",
        token=ticket.token,
    )


async def assert_no_leaks(engine: AsyncEngine, pool: str) -> None:
    """No lease, no hold and no aggregate counter survives the case.

    Asserted from the rows rather than from a return value: an unfinished send is a ticket and a
    hold is a counter, so a case that only checks its own return values can miss both.
    """
    states = await ticket_states(engine, pool)
    assert states.get("waiting", 0) == 0, f"a queued ticket survived the case: {states}"
    assert states.get("granted", 0) == 0, f"an unsent grant was left behind: {states}"
    running = await scalar(engine, "SELECT count(*) FROM colony_attempts WHERE status = 'running'")
    assert running == 0, f"{running} attempts are still running"
    orphans = await scalar(
        engine,
        "SELECT count(*) FROM colony_capacity_tickets AS t WHERE t.pool_key = :pool "
        "AND t.attempt_token IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM colony_attempts AS a WHERE a.lease_token = t.attempt_token)",
        pool=pool,
    )
    assert orphans == 0, "a capacity ticket names an attempt that does not exist"
    reconciled = await rows(
        engine,
        "SELECT b.mission_id, b.reserved_model_calls, b.reserved_tool_calls, "
        "b.reserved_output_tokens, b.spent_model_calls, b.spent_tool_calls, "
        "b.spent_output_tokens, "
        "coalesce(sum(a.reserved_model_calls) FILTER (WHERE a.status = 'running'), 0) "
        "AS held_model_calls, "
        "coalesce(sum(a.reserved_tool_calls) FILTER (WHERE a.status = 'running'), 0) "
        "AS held_tool_calls, "
        "coalesce(sum(a.reserved_output_tokens) FILTER (WHERE a.status = 'running'), 0) "
        "AS held_output_tokens, "
        "coalesce(sum(a.charged_model_calls), 0) AS charged_model_calls, "
        "coalesce(sum(a.charged_tool_calls), 0) AS charged_tool_calls, "
        "coalesce(sum(a.charged_output_tokens), 0) AS charged_output_tokens "
        "FROM colony_budgets AS b LEFT JOIN colony_attempts AS a ON a.mission_id = b.mission_id "
        "GROUP BY b.mission_id, b.reserved_model_calls, b.reserved_tool_calls, "
        "b.reserved_output_tokens, b.spent_model_calls, b.spent_tool_calls, b.spent_output_tokens",
    )
    for row in reconciled:
        for dimension in budget.DIMENSIONS:
            assert row[f"reserved_{dimension}"] == row[f"held_{dimension}"], (row, dimension)
            assert row[f"spent_{dimension}"] == row[f"charged_{dimension}"], (row, dimension)


# --- Capacity one, N slots and the reserved foreground seat ---------------------------------


@requires_database
def test_capacity_one_grants_one_slot_and_bounds_the_attempt(database):
    """One seat, a queue behind it, and the earlier of two seconds or the grant's expiry."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=1, revision=1)
            guard = guard_for(pool)
            owner_a, mission_a = await seed(engine, model_node())
            owner_b, mission_b = await seed(engine, model_node())
            first = await ready_candidate(engine, mission_a)
            second = await ready_candidate(engine, mission_b)
            deadline = now_plus(30)
            held = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner_a, assignment=first.queue_assignment(),
            )
            assert held is not None
            assert await scheduler.try_grant(engine, held)
            assert await scheduler.try_grant(engine, held), "a repeated grant is idempotent"
            assert await ticket_states(engine, pool) == {"granted": 1}
            queued = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner_b, assignment=second.queue_assignment(),
            )
            assert queued is not None and queued.token != held.token
            assert not await scheduler.try_grant(engine, queued), "capacity one waits behind a grant"
            assert await ticket_states(engine, pool) == {"granted": 1, "waiting": 1}
            assert await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner_b, assignment=second.queue_assignment(),
            ) is None, "one pending request carries one token"

            claim = await worker.claim(engine, first, guard=guard, want=MODEL, slot=held)
            assert claim is not None
            started = await worker.mark_started(engine, claim, guard=guard, timeout=30)
            assert started is not None and 0 < started <= 2, (
                f"capacity one caps an attempt at two seconds, got {started}")
            assert await worker.mark_started(engine, claim, guard=guard, timeout=30) is None, (
                "a repeated start supplies no second send permission")
            assert await worker.complete(engine, claim, guard=guard, usage=MODEL)
            assert await scheduler.finish(engine, held, outcome="terminal")
            assert await ticket_states(engine, pool) == {"waiting": 1}
            assert await budget_row(engine, mission_a) == {
                "max_model_calls": 2, "max_tool_calls": 3, "max_output_tokens": 32,
                "reserved_model_calls": 0, "reserved_tool_calls": 0, "reserved_output_tokens": 0,
                "spent_model_calls": 1, "spent_tool_calls": 0, "spent_output_tokens": 16,
            }
            assert await scalar(
                engine, "SELECT status FROM colony_attempts WHERE lease_token = :token",
                token=claim.token,
            ) == "succeeded"

            assert await scheduler.try_grant(engine, queued)
            following = await worker.claim(engine, second, guard=guard, want=MODEL, slot=queued)
            assert following is not None
            seen: list[budget.BudgetAmounts] = []

            async def adapter(allowance: budget.BudgetAmounts) -> worker.ReadOnlyResult:
                seen.append(allowance)
                return worker.ReadOnlyResult(usage=allowance, provider_terminal=True)

            assert await worker.run_attempt(
                engine, following, guard_now=lambda: guard, timeout=30, adapter=adapter)
            assert seen == [MODEL], "the adapter is handed exactly the reserved amounts"
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_every_slot_serves_foreground_and_the_last_one_stays_reserved(database):
    """With three seats, foreground may hold all three and background holds at most two."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=3, revision=1)
            deadline = now_plus(30)
            foreground: list[scheduler.Ticket] = []
            for _ in range(4):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
                assert ticket is not None
                foreground.append(ticket)
            assert [await scheduler.try_grant(engine, ticket) for ticket in foreground] == [
                True, True, True, False,
            ], "foreground fills every seat and then waits"
            assert await ticket_states(engine, pool) == {"granted": 3, "waiting": 1}
            assert [await scheduler.try_grant(engine, ticket) for ticket in foreground[:3]] == [
                True, True, True,
            ], "a repeated grant on a held seat consumes no further slot"
            assert await ticket_states(engine, pool) == {"granted": 3, "waiting": 1}
            assert await scheduler.finish(engine, foreground[0], outcome="unsent")
            assert await scheduler.try_grant(engine, foreground[3])
            for ticket in [*foreground[1:3], foreground[3]]:
                assert await scheduler.finish(engine, ticket, outcome="unsent")
            assert await ticket_states(engine, pool) == {}

            background: list[scheduler.Ticket] = []
            for index in range(3):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="background", deadline=deadline,
                    owner_key=f"sw-t25-owner-{index:02d}")
                assert ticket is not None
                background.append(ticket)
            assert await scheduler.try_grant(engine, background[0])
            assert await scheduler.try_grant(engine, background[1])
            assert not await scheduler.try_grant(engine, background[2]), (
                "the last seat of a pool of three is reserved for foreground")
            assert await ticket_states(engine, pool) == {"granted": 2, "waiting": 1}
            seat = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
            assert seat is not None and await scheduler.try_grant(engine, seat), (
                "the reserved seat is available to foreground")
            assert await ticket_states(engine, pool) == {"granted": 3, "waiting": 1}
            for ticket in (background[0], background[1], seat):
                assert await scheduler.finish(engine, ticket, outcome="unsent")
            assert await scheduler.finish(engine, background[2], outcome="unsent")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Foreground priority and the four-grant burst -------------------------------------------


@requires_database
def test_foreground_is_granted_before_a_waiting_background(database):
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=2, revision=1)
            deadline = now_plus(30)
            background = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key="sw-t25-owner-first")
            assert background is not None and await scheduler.try_grant(engine, background)
            foreground = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
            waiting = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key="sw-t25-owner-second")
            assert foreground is not None and waiting is not None
            assert not await scheduler.try_grant(engine, waiting), (
                "an eligible background ticket waits while foreground is waiting")
            assert await ticket_states(engine, pool) == {"granted": 1, "waiting": 2}
            assert await scheduler.try_grant(engine, foreground)
            assert await ticket_states(engine, pool) == {"granted": 2, "waiting": 1}
            assert await scheduler.finish(engine, background, outcome="unsent")
            assert await scheduler.try_grant(engine, waiting)
            assert await ticket_states(engine, pool) == {"granted": 2}
            assert await scheduler.finish(engine, foreground, outcome="unsent")
            assert await scheduler.finish(engine, waiting, outcome="unsent")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_four_foreground_grants_then_a_background_seat_at_capacity_one(database):
    """The four-grant rule applies to the single shared seat, and resets on a background grant."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=1, revision=1)
            deadline = now_plus(30)
            owner = "sw-t25-owner-background"
            background = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner)
            assert background is not None
            foreground: list[scheduler.Ticket] = []
            for _ in range(scheduler.FOREGROUND_BURST):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
                assert ticket is not None
                foreground.append(ticket)
            for served, ticket in enumerate(foreground, start=1):
                assert not await scheduler.try_grant(engine, background), (
                    f"background took the seat before {scheduler.FOREGROUND_BURST} foreground grants")
                assert await scheduler.try_grant(engine, ticket)
                assert (await pool_row(engine, pool))["foreground_streak"] == served
                assert await scheduler.finish(engine, ticket, outcome="unsent")
            assert await scheduler.try_grant(engine, background), (
                "after four consecutive foreground grants the shared seat goes to background")
            kept = await pool_row(engine, pool)
            assert kept["foreground_streak"] == 0 and kept["last_owner"] == owner
            assert await scheduler.finish(engine, background, outcome="unsent")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Four-grant fairness --------------------------------------------------------------------


@requires_database
def test_four_grant_fairness_rotates_background_owners(database):
    """Ascending owners starting after the last grant, wrapping, oldest mission first."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=1, revision=1)
            deadline = now_plus(30)
            owner_a, mission_a = await seed(
                engine, model_node("one", model_calls=1, output_tokens=16),
                model_node("two", model_calls=1, output_tokens=16),
            )
            changed = [item for item in await worker.ready_candidates(engine)
                       if item.mission_id == mission_a]
            assert len(changed) == 2, "the plan carries two independent root assignments"
            tickets: list[scheduler.Ticket] = []
            for candidate in changed:
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="background", deadline=deadline,
                    owner_key=owner_a, assignment=candidate.queue_assignment(),
                )
                assert ticket is not None
                tickets.append(ticket)
            owners = [owner_a, "sw-t25-owner-b", "sw-t25-owner-c", "sw-t25-owner-d"]
            for owner in owners[1:]:
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="background", deadline=deadline,
                    owner_key=owner)
                assert ticket is not None
                tickets.append(ticket)
            assert await ticket_states(engine, pool) == {"waiting": 5}

            served: list[str] = []
            for _ in range(5):
                granted = await granted_one(engine, tickets)
                served.append(await ticket_owner(engine, granted))
                assert await scheduler.finish(engine, granted, outcome="unsent")
                tickets.remove(granted)
            assert served == [owner_a, "sw-t25-owner-b", "sw-t25-owner-c",
                              "sw-t25-owner-d", owner_a], served
            assert served[0] == served[-1] == owner_a, "the rotation wraps at the last owner"
            assert await ticket_states(engine, pool) == {}

            # One owner with two runnable missions: the older mission goes first.
            owner_e, earlier = await seed(engine, model_node("earlier", model_calls=1, output_tokens=16))
            await asyncio.sleep(0.02)
            _, later = await seed(engine, model_node("later", model_calls=1, output_tokens=16))
            older = await ready_candidate(engine, earlier)
            newer = await ready_candidate(engine, later)
            pair: list[scheduler.Ticket] = []
            for candidate in (newer, older):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="background", deadline=deadline,
                    owner_key=owner_e, assignment=candidate.queue_assignment(),
                )
                assert ticket is not None
                pair.append(ticket)
            granted = await granted_one(engine, pair)
            assert await scalar(
                engine, "SELECT mission_id FROM colony_capacity_tickets WHERE token = :token",
                token=granted.token,
            ) == earlier, "the oldest runnable mission of an owner is served first"
            for ticket in pair:
                assert await scheduler.finish(engine, ticket, outcome="unsent")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Queue caps -----------------------------------------------------------------------------


@requires_database
def test_queue_caps_refuse_a_token_without_writing_a_row(database):
    """Thirty-two background waiters, sixty-four in total, and the refusal writes nothing."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            assert (scheduler.MAX_WAITERS, scheduler.MAX_BACKGROUND_WAITERS) == (64, 32)
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=2, revision=1)
            deadline = now_plus(60)
            background: list[scheduler.Ticket] = []
            for index in range(scheduler.MAX_BACKGROUND_WAITERS):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="background", deadline=deadline,
                    owner_key=f"sw-t25-owner-{index:02d}")
                assert ticket is not None
                background.append(ticket)
            assert await ticket_states(engine, pool) == {"waiting": 32}
            assert await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key="sw-t25-owner-overflow",
            ) is None, "the background queue cap refuses the thirty-third waiter"
            assert await ticket_states(engine, pool) == {"waiting": 32}
            assert await scalar(engine, "SELECT count(*) FROM colony_attempts") == 0

            foreground: list[scheduler.Ticket] = []
            for _ in range(scheduler.MAX_WAITERS - scheduler.MAX_BACKGROUND_WAITERS):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
                assert ticket is not None
                foreground.append(ticket)
            assert await ticket_states(engine, pool) == {"waiting": 64}
            assert await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline,
            ) is None, "the pool-wide queue cap refuses the sixty-fifth waiter"
            assert await ticket_states(engine, pool) == {"waiting": 64}

            for ticket in [*background, *foreground]:
                assert await scheduler.finish(engine, ticket, outcome="unsent")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Shared pool, revisions and limits ------------------------------------------------------


@requires_database
def test_one_pool_is_shared_by_two_independent_engines(database):
    """The seat lives in the database, so two engines enforce one limit and no module global."""
    async def case() -> None:
        first_engine = create_async_engine(database)
        second_engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(first_engine, pool=pool, capacity=1, revision=1)
            assert await pool_row(second_engine, pool) == {
                "capacity": 1, "revision": 1, "last_owner": None, "foreground_streak": 0,
            }, "the second engine reads the revision the first one published"
            held = await scheduler.enqueue(
                second_engine, pool=pool, revision=1, lane="foreground", deadline=now_plus(30))
            assert held is not None and await scheduler.try_grant(second_engine, held)
            waiting = await scheduler.enqueue(
                first_engine, pool=pool, revision=1, lane="foreground", deadline=now_plus(30))
            assert waiting is not None and not await scheduler.try_grant(first_engine, waiting), (
                "the first engine sees the grant the second one holds")
            assert await ticket_states(first_engine, pool) == {"granted": 1, "waiting": 1}
            assert await scheduler.finish(second_engine, held, outcome="unsent")
            assert await scheduler.try_grant(first_engine, waiting)
            assert await scheduler.finish(first_engine, waiting, outcome="unsent")
            assert await ticket_states(second_engine, pool) == {}
            mutable = {
                name: type(value).__name__ for name, value in vars(scheduler).items()
                if not name.startswith("__") and isinstance(value, (dict, list, set, bytearray))
            }
            assert mutable == {}, f"shared state outside the database: {mutable}"
            await assert_no_leaks(first_engine, pool)
        finally:
            await first_engine.dispose()
            await second_engine.dispose()

    asyncio.run(case())


@requires_database
def test_a_revised_limit_applies_at_once_and_a_stale_revision_is_refused(database):
    """A newer revision binds the next grant; a reduction drains; an older revision is refused."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=3, revision=2)
            assert not await scheduler.configure_pool(
                engine, pool=pool, capacity=4, revision=2), "an equal revision changes nothing"
            assert not await scheduler.configure_pool(
                engine, pool=pool, capacity=4, revision=1), "an older revision is refused"
            assert await pool_row(engine, pool) == {
                "capacity": 3, "revision": 2, "last_owner": None, "foreground_streak": 0,
            }
            for capacity, revision in ((17, 3), (2, -1)):
                with pytest.raises(ValueError):
                    await scheduler.configure_pool(
                        engine, pool=pool, capacity=capacity, revision=revision)
            with pytest.raises(ValueError):
                await scheduler.configure_pool(
                    engine, pool="sw t25 invalid", capacity=1, revision=3)

            deadline = now_plus(30)
            guard = guard_for(pool)
            held: list[scheduler.Ticket] = []
            claims: list[worker.Claim] = []
            for _ in range(2):
                owner, mission = await seed(engine, model_node())
                candidate = await ready_candidate(engine, mission)
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=2, lane="background", deadline=deadline,
                    owner_key=owner, assignment=candidate.queue_assignment())
                assert ticket is not None and await scheduler.try_grant(engine, ticket)
                claim = await worker.claim(engine, candidate, guard=guard, want=MODEL, slot=ticket)
                assert claim is not None
                assert await worker.mark_started(engine, claim, guard=guard, timeout=10) is not None
                held.append(ticket)
                claims.append(claim)
            assert await ticket_states(engine, pool) == {"sent": 2}
            waiting = await scheduler.enqueue(
                engine, pool=pool, revision=2, lane="background", deadline=deadline,
                owner_key="sw-t25-owner-waiting")
            burst = await scheduler.enqueue(
                engine, pool=pool, revision=2, lane="foreground", deadline=deadline)
            assert waiting is not None and burst is not None
            assert await scheduler.try_grant(engine, burst)
            assert (await pool_row(engine, pool))["foreground_streak"] == 1
            stale = await scheduler.enqueue(
                engine, pool=pool, revision=2, lane="foreground", deadline=deadline)
            assert stale is not None
            assert await ticket_states(engine, pool) == {"sent": 2, "granted": 1, "waiting": 2}

            assert await scheduler.configure_pool(engine, pool=pool, capacity=1, revision=3)
            assert (await pool_row(engine, pool))["foreground_streak"] == 0, (
                "a new revision starts the burst count again")
            assert await scheduler.enqueue(
                engine, pool=pool, revision=2, lane="foreground", deadline=deadline) is None, (
                "a ticket is not enqueued against a superseded revision")
            assert not await scheduler.try_grant(engine, stale), (
                "a ticket from a superseded revision is fenced")
            assert await ticket_states(engine, pool) == {"sent": 2}, (
                "the revision drops stale waiters and unsent grants in the same transaction")

            fresh = await scheduler.enqueue(
                engine, pool=pool, revision=3, lane="foreground", deadline=deadline)
            assert fresh is not None
            assert not await scheduler.try_grant(engine, fresh), (
                "a reduction stops grants while usage is above the new limit")
            assert await scheduler.finish(engine, held[0], outcome="terminal")
            assert not await scheduler.try_grant(engine, fresh), (
                "usage is not yet below the reduced limit")
            assert await scheduler.finish(engine, held[1], outcome="terminal")
            assert await scheduler.try_grant(engine, fresh), "the pool grants once it has drained"
            for claim in claims:
                assert await worker.complete(engine, claim, guard=guard, usage=MODEL)
            assert await scheduler.finish(engine, fresh, outcome="unsent")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Release outcomes and the sweep ---------------------------------------------------------


@requires_database
def test_terminal_releases_uncertain_quarantines_and_unsent_releases_a_provisional_grant(database):
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=1, revision=1)
            deadline = now_plus(30)

            provisional = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
            assert provisional is not None and await scheduler.try_grant(engine, provisional)
            with pytest.raises(ValueError):
                await scheduler.finish(
                    engine, provisional, outcome=cast(scheduler.SlotOutcome, "released"))
            assert await scheduler.finish(engine, provisional, outcome="unsent"), (
                "an abandoned provisional grant is released before any send")
            assert await ticket_states(engine, pool) == {}

            granted = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
            assert granted is not None and await scheduler.try_grant(engine, granted)
            assert not await scheduler.finish(engine, granted, outcome="uncertain"), (
                "a grant that never sent has no ambiguous provider call to quarantine")
            assert await ticket_states(engine, pool) == {"granted": 1}
            assert await scheduler.finish(engine, granted, outcome="unsent")

            sent = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
            assert sent is not None and await scheduler.try_grant(engine, sent)
            assert await scheduler.mark_sent(engine, sent)
            assert not await scheduler.mark_sent(engine, sent), "one grant fences one send"
            assert await ticket_states(engine, pool) == {"sent": 1}
            blocked = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
            assert blocked is not None and not await scheduler.try_grant(engine, blocked)
            assert await scheduler.finish(engine, sent, outcome="uncertain")
            assert await ticket_states(engine, pool) == {"quarantined": 1, "waiting": 1}
            assert not await scheduler.try_grant(engine, blocked), (
                "an ambiguous request keeps its seat out of service")
            assert await scheduler.finish(engine, sent, outcome="terminal"), (
                "a proven terminal response returns the quarantined seat")
            assert await scheduler.try_grant(engine, blocked)
            assert await scheduler.finish(engine, blocked, outcome="unsent")
            assert await ticket_states(engine, pool) == {}

            # A colony ticket is fenced by the worker's start commit, never by mark_sent alone.
            guard = guard_for(pool)
            owner, mission = await seed(engine, model_node())
            candidate = await ready_candidate(engine, mission)
            colony = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner, assignment=candidate.queue_assignment())
            assert colony is not None and await scheduler.try_grant(engine, colony)
            assert not await scheduler.mark_sent(engine, colony), (
                "a model assignment commits its slot's send marker with the work start")
            claim = await worker.claim(engine, candidate, guard=guard, want=MODEL, slot=colony)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=guard, timeout=10) is not None
            assert await ticket_states(engine, pool) == {"sent": 1}
            assert await worker.complete(engine, claim, guard=guard, usage=MODEL)
            assert await scheduler.finish(engine, colony, outcome="terminal")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_an_unproven_provider_response_quarantines_the_slot(database):
    """The default `provider_terminal` is false, and only a proven one returns capacity."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=1, revision=1)
            guard = guard_for(pool)
            deadline = now_plus(30)
            owner, mission = await seed(engine, model_node())
            candidate = await ready_candidate(engine, mission)
            ticket = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner, assignment=candidate.queue_assignment())
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            claim = await worker.claim(engine, candidate, guard=guard, want=MODEL, slot=ticket)
            assert claim is not None
            seen: list[budget.BudgetAmounts] = []

            async def ambiguous(allowance: budget.BudgetAmounts) -> worker.ReadOnlyResult:
                seen.append(allowance)
                return worker.ReadOnlyResult(usage=allowance)

            assert await worker.run_attempt(
                engine, claim, guard_now=lambda: guard, timeout=10, adapter=ambiguous)
            assert seen == [MODEL]
            assert await ticket_states(engine, pool) == {"quarantined": 1}
            assert await rows(
                engine,
                "SELECT status, failure_code FROM colony_attempts WHERE lease_token = :token",
                token=claim.token,
            ) == [{"status": "failed", "failure_code": "invalid_result"}]

            other_owner, other_mission = await seed(engine, model_node())
            other = await ready_candidate(engine, other_mission)
            follow = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=other_owner, assignment=other.queue_assignment())
            assert follow is not None
            assert not await scheduler.try_grant(engine, follow), (
                "an unproven response leaves the seat quarantined")
            assert await scheduler.finish(engine, ticket, outcome="terminal")
            assert await scheduler.try_grant(engine, follow)
            following = await worker.claim(engine, other, guard=guard, want=MODEL, slot=follow)
            assert following is not None

            async def proven(allowance: budget.BudgetAmounts) -> worker.ReadOnlyResult:
                return worker.ReadOnlyResult(usage=allowance, provider_terminal=True)

            assert await worker.run_attempt(
                engine, following, guard_now=lambda: guard, timeout=10, adapter=proven)
            assert await ticket_states(engine, pool) == {}
            for served in (mission, other_mission):
                assert await budget_row(engine, served) == {
                    "max_model_calls": 2, "max_tool_calls": 3, "max_output_tokens": 32,
                    "reserved_model_calls": 0, "reserved_tool_calls": 0,
                    "reserved_output_tokens": 0, "spent_model_calls": 1,
                    "spent_tool_calls": 0, "spent_output_tokens": 16,
                }
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_sweep_pool_reclaims_expired_grants_and_quarantines_started_ones(database):
    """Expired provisional grants are removed; expired or unreconciled sends are quarantined."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=4, revision=1)
            guard = guard_for(pool)
            deadline = now_plus(30)
            standalone: list[scheduler.Ticket] = []
            for _ in range(3):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
                assert ticket is not None
                standalone.append(ticket)
            owner, mission = await seed(engine, model_node())
            candidate = await ready_candidate(engine, mission)
            colony = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner, assignment=candidate.queue_assignment())
            assert colony is not None
            for ticket in (*standalone, colony):
                assert await scheduler.try_grant(engine, ticket)
            assert await scheduler.mark_sent(engine, standalone[1])
            assert await scheduler.mark_sent(engine, standalone[2])
            assert await ticket_states(engine, pool) == {"granted": 2, "sent": 2}

            expired = """
                UPDATE colony_capacity_tickets SET created_at = now() - interval '20 seconds',
                    expires_at = now() - interval '10 seconds' WHERE token = :token
            """
            await execute(engine, expired, token=standalone[0].token)
            await execute(engine, expired, token=standalone[1].token)

            claim = await worker.claim(engine, candidate, guard=guard, want=MODEL, slot=colony)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=guard, timeout=10) is not None
            assert await ticket_states(engine, pool) == {"granted": 1, "sent": 3}

            await scheduler.sweep_pool(engine, pool=pool)
            assert await ticket_states(engine, pool) == {"sent": 2, "quarantined": 1}, (
                "the expired grant is removed, the expired send is quarantined and the live "
                "ones are left alone")
            assert await scalar(
                engine, "SELECT state FROM colony_capacity_tickets WHERE token = :token",
                token=colony.token,
            ) == "sent", "a send whose attempt is still running is not swept away"

            await execute(
                engine,
                "UPDATE colony_attempts SET started_at = now() - interval '20 seconds', "
                "heartbeat_at = now() - interval '20 seconds', "
                "work_started_at = now() - interval '20 seconds', "
                "lease_until = now() - interval '1 second' WHERE lease_token = :token",
                token=claim.token,
            )
            assert await worker.recover(engine) == 1, "recovery settles the lost worker's attempt"
            assert await scalar(
                engine, "SELECT status FROM colony_attempts WHERE lease_token = :token",
                token=claim.token,
            ) == "expired"
            await scheduler.sweep_pool(engine, pool=pool)
            assert await ticket_states(engine, pool) == {"sent": 1, "quarantined": 2}, (
                "a send whose attempt is no longer running is quarantined, not reclaimed")
            assert await budget_row(engine, mission) == {
                "max_model_calls": 2, "max_tool_calls": 3, "max_output_tokens": 32,
                "reserved_model_calls": 0, "reserved_tool_calls": 0, "reserved_output_tokens": 0,
                "spent_model_calls": 1, "spent_tool_calls": 0, "spent_output_tokens": 16,
            }, "an unknown use after a committed start is charged once"

            for ticket in (*standalone[2:], colony, standalone[1]):
                assert await scheduler.finish(engine, ticket, outcome="terminal")
            assert await scalar(
                engine, "SELECT count(*) FROM colony_capacity_tickets WHERE token = :token",
                token=standalone[0].token,
            ) == 0, "the swept provisional grant left no row to release"
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Probes that must hold no model slot ----------------------------------------------------


@requires_database
def test_dependency_and_budget_probes_hold_no_model_slot(database):
    """A blocked dependency, a tool-only step and a refused admission take no capacity."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=2, revision=1)
            guard = guard_for(pool)
            deadline = now_plus(30)
            owner, mission = await seed(
                engine, tool_node(), model_node(needs=("search",), model_calls=1, output_tokens=16),
            )
            blocked = await rows(
                engine,
                "SELECT status, ready_at FROM colony_assignments "
                "WHERE mission_id = :mission AND capability = 'summarize_evidence'",
                mission=mission,
            )
            assert blocked == [{"status": "queued", "ready_at": None}], blocked
            offered = [item for item in await worker.ready_candidates(engine)
                       if item.mission_id == mission]
            assert len(offered) == 1, "only the dependency-free root is a candidate"
            assert await scalar(
                engine, "SELECT capability FROM colony_assignments WHERE id = :id",
                id=offered[0].assignment_id,
            ) == "public_search"
            assert await ticket_states(engine, pool) == {}, (
                "a dependency-blocked assignment holds no model slot")
            assert await worker.claim(
                engine, offered[0], guard=guard, want=MODEL, slot=None) is None, (
                "a model claim cannot proceed without a granted slot")
            assert await scalar(
                engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :mission",
                mission=mission,
            ) == 0, "a refused probe consumes no attempt"

            tool_claim = await worker.claim(engine, offered[0], guard=guard, want=TOOL)
            assert tool_claim is not None and tool_claim.slot is None
            assert await ticket_states(engine, pool) == {}
            assert await scalar(
                engine, "SELECT endpoint_label FROM colony_attempts WHERE lease_token = :token",
                token=tool_claim.token,
            ) is None, "a call that uses only tools takes no model slot"
            assert await worker.mark_started(engine, tool_claim, guard=guard, timeout=5) is not None
            assert await worker.complete(engine, tool_claim, guard=guard, usage=TOOL)

            ready = await ready_candidate(engine, mission)
            assert await worker.claim(engine, ready, guard=guard, want=MODEL, slot=None) is None
            assert await scalar(
                engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :mission",
                mission=mission,
            ) == 1, "a model step is not attempted without capacity"
            ticket = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner, assignment=ready.queue_assignment())
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            model_claim = await worker.claim(engine, ready, guard=guard, want=MODEL, slot=ticket)
            assert model_claim is not None
            assert await worker.mark_started(engine, model_claim, guard=guard, timeout=10) is not None
            assert await worker.complete(engine, model_claim, guard=guard, usage=MODEL)
            assert await scheduler.finish(engine, ticket, outcome="terminal")
            assert await ticket_states(engine, pool) == {}

            oversize_owner, oversize = await seed(engine, model_node(model_calls=2, output_tokens=32))
            candidate = await ready_candidate(engine, oversize)
            probe = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=oversize_owner, assignment=candidate.queue_assignment())
            assert probe is not None and await scheduler.try_grant(engine, probe)
            assert await worker.claim(
                engine, candidate, guard=guard,
                want=budget.BudgetAmounts(model_calls=1, output_tokens=33), slot=probe,
            ) is None, "a request above the assignment ceiling is refused"
            assert await scalar(
                engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :mission",
                mission=oversize,
            ) == 0, "a failed admission consumes no attempt"
            assert await ticket_states(engine, pool) == {}, (
                "a failed claim releases its provisional grant")
            assert (await budget_row(engine, oversize))["reserved_output_tokens"] == 0
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())


# --- Races ----------------------------------------------------------------------------------


@requires_database
def test_raced_grants_and_claims_never_deadlock_or_double_book(database):
    """Concurrent grants stop at the limit, and a race for one grant yields one claim."""
    async def case() -> None:
        engine = create_async_engine(database)
        try:
            pool = new_pool()
            assert await scheduler.configure_pool(engine, pool=pool, capacity=2, revision=1)
            deadline = now_plus(30)
            waiting: list[scheduler.Ticket] = []
            for _ in range(4):
                ticket = await scheduler.enqueue(
                    engine, pool=pool, revision=1, lane="foreground", deadline=deadline)
                assert ticket is not None
                waiting.append(ticket)
            async def poll(ticket: scheduler.Ticket) -> bool:
                # A non-head waiter may get the row lock before the oldest waiter.
                # Retry once so the race tests grants, not engine scheduling order.
                return await scheduler.try_grant(engine, ticket) or await scheduler.try_grant(engine, ticket)

            grants = await asyncio.wait_for(
                asyncio.gather(*(poll(ticket) for ticket in waiting)), timeout=15,
            )
            assert grants[0]
            assert await scheduler.try_grant(engine, waiting[1]), "second seat reaches the next oldest"
            assert grants[2:] == [False, False], "newer tickets never jump the queue"
            assert await ticket_states(engine, pool) == {"granted": 2, "waiting": 2}
            for ticket in waiting:
                assert await scheduler.finish(engine, ticket, outcome="unsent")
            assert await ticket_states(engine, pool) == {}

            guard = guard_for(pool)
            owner, mission = await seed(engine, model_node())
            candidate = await ready_candidate(engine, mission)
            ticket = await scheduler.enqueue(
                engine, pool=pool, revision=1, lane="background", deadline=deadline,
                owner_key=owner, assignment=candidate.queue_assignment())
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            raced = await asyncio.wait_for(
                asyncio.gather(*(worker.claim(engine, candidate, guard=guard, want=MODEL, slot=ticket)
                                 for _ in range(4))),
                timeout=15,
            )
            won = [claim for claim in raced if claim is not None]
            assert len(won) == 1, f"exactly one claim may win the grant, got {len(won)}"
            assert await ticket_states(engine, pool) == {"granted": 1}, (
                "a losing claim must not release the winner's grant")
            assert await scalar(
                engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :mission",
                mission=mission,
            ) == 1, "one grant holds one attempt"
            claim = won[0]
            assert await worker.mark_started(engine, claim, guard=guard, timeout=10) is not None
            assert await worker.complete(engine, claim, guard=guard, usage=MODEL)
            assert await scheduler.finish(engine, ticket, outcome="terminal")
            assert await ticket_states(engine, pool) == {}
            await assert_no_leaks(engine, pool)
        finally:
            await engine.dispose()

    asyncio.run(case())
