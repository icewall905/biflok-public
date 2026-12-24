"""Disposable PostgreSQL integration checks for SOL-17 transaction boundaries."""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.colony import budget, scheduler, worker
from biflok.colony.planner_schema import PlanSpec
from biflok.colony.schema import BudgetLimits, MissionCreate, MissionScope
from test_migrations_upgrade import colony_database, requires_database  # noqa: F401

GUARD = worker.Guard(
    True, True, {"public_search": {"scout"}, "summarize_evidence": {"worker"}},
    model_pools={"fixture-runtime": {"summarize_evidence"}},
)
TOOL = budget.BudgetAmounts(tool_calls=1)
MODEL = budget.BudgetAmounts(model_calls=1, output_tokens=16)


async def scalar(engine, sql, **params):
    async with engine.begin() as conn:
        return await conn.scalar(text(sql), params)


async def seed(engine, *, model=False):
    key, session = "test-runtime-" + uuid4().hex, uuid4().hex * 2
    async with engine.begin() as conn:
        for query in (
            "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture', 'adult')",
            "INSERT INTO local_users (username, password_hash, role) VALUES (:key, 'fixture', 'viewer')",
            """INSERT INTO person_identities (person_key, kind, value, trust)
               VALUES (:key, 'console_user', :key, 'verified')""",
            """INSERT INTO admin_sessions (token_hash, username, expires_at)
               VALUES (:session, :key, now() + interval '1 minute')""",
        ):
            await conn.execute(text(query), {"key": key, "session": session})
    now = datetime.now(timezone.utc)
    request = MissionCreate(
        initiator_trust="verified", scope=MissionScope(tool_ids=["web_search"]), persona_id="biflok",
        origin_channel="web", mode="read_only", deadline_at=now + timedelta(seconds=40),
        expires_at=now + timedelta(minutes=5),
    )
    mission_id = await worker.admit(
        engine, owner_key=key, session_token_hash=session, request_key=uuid4(), request_hash=b"x" * 32,
        mission=request, limits=BudgetLimits(max_model_calls=2, max_tool_calls=3, max_output_tokens=32),
        data_class="public", guard=GUARD,
    )
    assert mission_id is not None
    plan = PlanSpec.model_validate({"schema_version": 1, "assignments": [{
        "key": "root", "role": "worker" if model else "scout",
        "capability": "summarize_evidence" if model else "public_search",
        "objective": "Synthetic public input", "needs": [], "required": True,
        "budget": {"model_calls": 2 if model else 0, "tool_calls": 0 if model else 2,
                   "output_tokens": 32 if model else 0},
    }]})
    assert await worker.install_plan(
        engine, owner_key=key, mission_id=mission_id, session_token_hash=session, plan=plan, guard=GUARD,
    )
    return next(candidate for candidate in await worker.ready_candidates(engine) if candidate.mission_id == mission_id)


@requires_database
def test_tool_claims_are_atomic_and_stale_completion_cannot_spend(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            candidate = await seed(engine)
            claims = await asyncio.gather(*(
                worker.claim(engine, candidate, guard=GUARD, want=TOOL) for _ in range(5)
            ))
            won, = (claim for claim in claims if claim is not None)
            assert await worker.mark_started(engine, won, guard=GUARD, timeout=1.0) is not None
            assert await worker.mark_started(engine, won, guard=GUARD, timeout=1.0) is None
            await scalar(engine, """
                UPDATE colony_attempts SET started_at = now() - interval '20 seconds',
                    heartbeat_at = now() - interval '20 seconds', work_started_at = now() - interval '20 seconds',
                    lease_until = now() - interval '1 second' WHERE lease_token = :token RETURNING true
            """, token=won.token)
            assert await worker.recover(engine) == 1
            assert await worker.complete(engine, won, guard=GUARD, usage=TOOL) is False
            assert await scalar(engine, """
                SELECT reserved_tool_calls = 0 AND spent_tool_calls = 1
                FROM colony_budgets WHERE mission_id = :id
            """, id=won.mission_id)
            assert await scalar(engine, "SELECT status FROM colony_assignments WHERE id = :id",
                                id=won.assignment_id) == "retryable"
        finally:
            await engine.dispose()

    asyncio.run(case())


@requires_database
def test_model_send_marker_and_quarantine_share_a_database_pool(colony_database):
    async def case():
        engine = create_async_engine(colony_database)
        try:
            candidate = await seed(engine, model=True)
            assert await scheduler.configure_pool(engine, pool="fixture-runtime", capacity=1, revision=1)
            deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
            slot = await scheduler.enqueue(engine, pool="fixture-runtime", revision=1, lane="background",
                                           deadline=deadline, owner_key=candidate.owner_key,
                                           assignment=candidate.queue_assignment())
            assert slot is not None and await scheduler.try_grant(engine, slot)
            claimed = await worker.claim(engine, candidate, guard=GUARD, want=MODEL, slot=slot)
            assert claimed is not None
            assert await worker.claim(engine, candidate, guard=GUARD, want=MODEL, slot=slot) is None
            duration = await worker.mark_started(engine, claimed, guard=GUARD, timeout=10)
            assert duration is not None and 0 < duration <= 2
            assert await worker.mark_started(engine, claimed, guard=GUARD, timeout=10) is None
            foreground = await scheduler.enqueue(engine, pool="fixture-runtime", revision=1,
                                                 lane="foreground", deadline=deadline)
            assert foreground is not None and not await scheduler.try_grant(engine, foreground)
            assert await scheduler.finish(engine, slot, outcome="uncertain")
            assert not await scheduler.try_grant(engine, foreground)
            assert await scheduler.configure_pool(engine, pool="fixture-runtime", capacity=1, revision=2)
            fresh = await scheduler.enqueue(engine, pool="fixture-runtime", revision=2,
                                            lane="foreground", deadline=deadline)
            assert fresh is not None and not await scheduler.try_grant(engine, fresh)
            assert await scheduler.finish(engine, slot, outcome="terminal")
            assert await scheduler.try_grant(engine, fresh)
            assert await scheduler.finish(engine, fresh, outcome="unsent")
            assert await worker.complete(engine, claimed, guard=GUARD, usage=MODEL)

            following = await seed(engine, model=True)
            next_slot = await scheduler.enqueue(engine, pool="fixture-runtime", revision=2, lane="background",
                                                deadline=deadline, owner_key=following.owner_key,
                                                assignment=following.queue_assignment())
            assert next_slot is not None and await scheduler.try_grant(engine, next_slot)
            next_claim = await worker.claim(engine, following, guard=GUARD, want=MODEL, slot=next_slot)
            assert next_claim is not None
            sends = []

            async def adapter(allowance):
                sends.append(allowance)
                return worker.ReadOnlyResult(usage=MODEL, provider_terminal=True)

            assert await worker.run_attempt(engine, next_claim, guard_now=lambda: GUARD, timeout=1, adapter=adapter)
            assert not await worker.run_attempt(engine, next_claim, guard_now=lambda: GUARD, timeout=1, adapter=adapter)
            assert sends == [MODEL]
            assert await scalar(engine, "SELECT count(*) FROM colony_capacity_tickets WHERE token = :token",
                                token=next_slot.token) == 0
        finally:
            await engine.dispose()

    asyncio.run(case())
