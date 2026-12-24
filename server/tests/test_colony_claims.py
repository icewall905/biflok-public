"""Independent claimers, stale leases and crash recovery against SOL-17's claim runtime.

SW-T20 holds the nine `biflok.colony.worker` entry points SOL-17 names to their contract over a
disposable PostgreSQL nobody else uses: `admit`, `install_plan`, `ready_candidates`, `claim`,
`mark_started`, `renew`, `complete`, `recover` and `cancel`. Competing claimers get one
`create_async_engine` each on the same database, so a race is two connections contending for a row
rather than two coroutines taking turns on one. Stale leases are SQL fixture timestamps, never
`sleep`. Every case reads its mission, plan, attempts, budget row and events back through one read
transaction, so a change to one of them that the others disagree with fails the case.

The household is invented: `fixture-claim-*` people, synthetic console sessions, synthetic public
missions, a synthetic capacity pool, and findings whose references name nothing. No provider,
adapter, Home Assistant instance or device is called — no adapter is ever invoked and
`worker.complete` is handed its result directly — and production flags, the write allowlist and
deployment configuration are untouched.

A database has to be offered. `BIFLOK_FRESH_INSTALL_URL` names the `postgres` maintenance database
of a disposable server on a loopback address at port 5432; `tools/fresh_install_db.py` starts such
a container, hands the URL over and removes it again. Without it every case here skips.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from biflok.colony import budget, scheduler, worker
from biflok.colony.dag import PlanRejected
from biflok.colony.planner_schema import PlanSpec
from biflok.colony.repository import MissionRequestConflict, get_mission
from biflok.colony.schema import BudgetLimits, MissionCreate, MissionScope, Provenance
from test_migrations_upgrade import colony_database, requires_database  # noqa: F401

# Every row this file writes is named with this prefix, and nothing else is ever read or removed.
PREFIX = "fixture-claim-"
POOL = "fixture-claim-pool"
CAPABILITIES = {"public_search": {"scout"}, "public_fetch": {"scout"}, "summarize_evidence": {"worker"}}
GUARD = worker.Guard(
    planning=True, execution=True, allowed=CAPABILITIES, model_pools={POOL: {"summarize_evidence"}},
)
NO_POOL = worker.Guard(planning=True, execution=True, allowed=CAPABILITIES, model_pools={})
NO_EXECUTION = worker.Guard(
    planning=True, execution=False, allowed=CAPABILITIES, model_pools={POOL: {"summarize_evidence"}},
)
TOOL = budget.BudgetAmounts(tool_calls=1)
MODEL = budget.BudgetAmounts(model_calls=1, output_tokens=16)
LIMITS = BudgetLimits(max_model_calls=2, max_tool_calls=3, max_output_tokens=32)
ACTIVE = ("SELECT count(*) FROM colony_missions WHERE mode = 'read_only' "
          "AND status IN ('queued', 'running', 'awaiting_approval')")


@dataclass(frozen=True)
class Principal:
    """One synthetic adult with one live console session."""

    key: str
    session: str


@asynccontextmanager
async def database(url, count: int = 1):
    """`count` independent engines on the one disposable database, with this file's rows cleared."""

    engines = [create_async_engine(url) for _ in range(count)]
    try:
        await reset(engines[0])
        yield engines
    finally:
        for engine in engines:
            await engine.dispose()


async def reset(engine: AsyncEngine) -> None:
    """Remove only this file's synthetic rows, so each case starts from an empty queue."""

    async with engine.begin() as conn:
        for statement in (
            "DELETE FROM colony_capacity_tickets",
            "DELETE FROM colony_capacity_pools",
            "DELETE FROM colony_missions WHERE owner_key LIKE :prefix",
            "DELETE FROM person_identities WHERE person_key LIKE :prefix",
            "DELETE FROM admin_sessions WHERE username LIKE :prefix",
            "DELETE FROM local_users WHERE username LIKE :prefix",
            "DELETE FROM people WHERE key LIKE :prefix",
        ):
            await conn.execute(text(statement), {"prefix": PREFIX + "%"})


async def execute(engine: AsyncEngine, statement: str, **params: object) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(statement), params)


async def scalar(engine: AsyncEngine, statement: str, **params: object):
    async with engine.begin() as conn:
        return await conn.scalar(text(statement), params)


async def principals(
    engine: AsyncEngine, count: int = 1, *, kind: str = "adult", enabled: bool = True,
) -> list[Principal]:
    """`count` synthetic people, each with a verified console identity and one live session."""

    created: list[Principal] = []
    async with engine.begin() as conn:
        for _ in range(count):
            key, session = PREFIX + uuid4().hex, uuid4().hex * 2
            await conn.execute(text(
                "INSERT INTO people (key, display_name, kind, enabled) "
                "VALUES (:key, 'Fixture claimant', :kind, :enabled)",
            ), {"key": key, "kind": kind, "enabled": enabled})
            await conn.execute(text(
                "INSERT INTO local_users (username, password_hash, role) "
                "VALUES (:key, 'fixture', 'viewer')",
            ), {"key": key})
            await conn.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :key, 'verified')",
            ), {"key": key})
            await conn.execute(text(
                "INSERT INTO admin_sessions (token_hash, username, expires_at) "
                "VALUES (:session, :key, now() + interval '10 minutes')",
            ), {"key": key, "session": session})
            created.append(Principal(key, session))
    return created


async def add_session(engine: AsyncEngine, principal: Principal) -> str:
    session = uuid4().hex * 2
    await execute(engine, "INSERT INTO admin_sessions (token_hash, username, expires_at) "
                          "VALUES (:session, :key, now() + interval '10 minutes')",
                  session=session, key=principal.key)
    return session


async def revoke(engine: AsyncEngine, principal: Principal) -> None:
    await execute(engine, "UPDATE admin_sessions SET expires_at = now() - interval '1 second' "
                          "WHERE token_hash = :session", session=principal.session)


async def revive(engine: AsyncEngine, principal: Principal) -> None:
    await execute(engine, "UPDATE admin_sessions SET expires_at = now() + interval '10 minutes' "
                          "WHERE token_hash = :session", session=principal.session)


def digest(label: str) -> bytes:
    """A synthetic request fingerprint, 32 bytes as SOL-10's canonical-JSON hash is."""

    return sha256(f"SW-T20 synthetic request {label}".encode()).digest()


def mission_create(*, deadline_in: float = 40.0, mode: str = "read_only") -> MissionCreate:
    now = datetime.now(timezone.utc)
    return MissionCreate(
        initiator_trust="verified",
        scope=MissionScope(tool_ids=["web_search"]),
        persona_id="biflok",
        origin_channel="web",
        mode=mode,
        deadline_at=now + timedelta(seconds=deadline_in),
        expires_at=now + timedelta(minutes=5),
    )


async def admitted(
    engine: AsyncEngine, principal: Principal, *, request_key: UUID | None = None,
    request_digest: bytes | None = None, mission: MissionCreate | None = None,
    limits: BudgetLimits = LIMITS, data_class: str = "public", guard: worker.Guard = GUARD,
) -> UUID | None:
    return await worker.admit(
        engine, owner_key=principal.key, session_token_hash=principal.session,
        request_key=request_key or uuid4(),
        request_hash=request_digest or digest(uuid4().hex),
        mission=mission or mission_create(), limits=limits, data_class=data_class, guard=guard,
    )


async def installed(
    engine: AsyncEngine, principal: Principal, mission_id: UUID, plan: PlanSpec,
    *, guard: worker.Guard = GUARD,
) -> bool:
    return await worker.install_plan(
        engine, owner_key=principal.key, mission_id=mission_id,
        session_token_hash=principal.session, plan=plan, guard=guard,
    )


def plan(*nodes: dict) -> PlanSpec:
    return PlanSpec.model_validate({"schema_version": 1, "assignments": list(nodes)})


def tool_node(key: str, *, needs: tuple[str, ...] = (), calls: int = 1, required: bool = True) -> dict:
    return {
        "key": key, "role": "scout", "capability": "public_search",
        "objective": f"Synthetic {key} observation", "needs": list(needs), "required": required,
        "budget": {"model_calls": 0, "tool_calls": calls, "output_tokens": 0},
    }


def model_node(key: str, *, needs: tuple[str, ...] = (), calls: int = 1, tokens: int = 16) -> dict:
    return {
        "key": key, "role": "worker", "capability": "summarize_evidence",
        "objective": f"Synthetic {key} summary", "needs": list(needs), "required": True,
        "budget": {"model_calls": calls, "tool_calls": 0, "output_tokens": tokens},
    }


async def candidates(engine: AsyncEngine, mission_id: UUID) -> tuple[worker.Candidate, ...]:
    return tuple(item for item in await worker.ready_candidates(engine) if item.mission_id == mission_id)


async def candidate(engine: AsyncEngine, mission_id: UUID, node_key: str = "root") -> worker.Candidate:
    """The one advisory candidate for a node of the current plan, as the scan reports it."""

    assignment_id = await scalar(engine, """
        SELECT a.id FROM colony_assignments a JOIN colony_missions m
          ON m.id = a.mission_id AND m.plan_version = a.plan_version
        WHERE m.id = :id AND a.node_key = :node
    """, id=mission_id, node=node_key)
    found = [item for item in await candidates(engine, mission_id) if item.assignment_id == assignment_id]
    assert len(found) == 1, f"the scan reported {len(found)} candidates for {node_key} of {mission_id}"
    return found[0]


async def fabricated(
    engine: AsyncEngine, mission_id: UUID, node_key: str, *, owner_key: str | None = None,
) -> worker.Candidate:
    """A candidate built by hand, to prove an advisory candidate grants nothing by itself."""

    async with engine.begin() as conn:
        row = (await conn.execute(text("""
            SELECT m.owner_key, m.id AS mission_id, m.created_at, a.id AS assignment_id, a.priority
            FROM colony_missions m JOIN colony_assignments a
              ON a.mission_id = m.id AND a.plan_version = m.plan_version
            WHERE m.id = :id AND a.node_key = :node
        """), {"id": mission_id, "node": node_key})).mappings().one()
    return worker.Candidate(
        owner_key=owner_key or row["owner_key"], mission_id=row["mission_id"],
        assignment_id=row["assignment_id"], mission_created_at=row["created_at"],
        priority=row["priority"], ready_at=datetime.now(timezone.utc),
    )


async def state(engine: AsyncEngine, mission_id: UUID) -> SimpleNamespace:
    """Mission, plan, attempts, budget, events and findings, read back in one transaction."""

    async with engine.connect() as conn:
        mission = (await conn.execute(text("""
            SELECT status, plan_version, owner_key, deadline_at,
                   cancel_requested_at IS NOT NULL AS cancelled, finished_at IS NOT NULL AS finished
            FROM colony_missions WHERE id = :id
        """), {"id": mission_id})).mappings().one()
        plan_rows = (await conn.execute(text("""
            SELECT plan_version, node_key, status, ready_at, finished_at, failure_code,
                   max_model_calls, max_tool_calls, max_output_tokens
            FROM colony_assignments WHERE mission_id = :id
        """), {"id": mission_id})).mappings()
        assignments = {(row["plan_version"], row["node_key"]): dict(row) for row in plan_rows}
        attempts = [dict(row) for row in (await conn.execute(text("""
            SELECT attempt_no, status, work_started_at, finished_at, failure_code, endpoint_label,
                   charged_model_calls, charged_tool_calls, charged_output_tokens, lease_until
            FROM colony_attempts WHERE mission_id = :id ORDER BY attempt_no
        """), {"id": mission_id})).mappings()]
        budget_row = dict((await conn.execute(text("""
            SELECT max_model_calls, max_tool_calls, max_output_tokens,
                   reserved_model_calls, reserved_tool_calls, reserved_output_tokens,
                   spent_model_calls, spent_tool_calls, spent_output_tokens
            FROM colony_budgets WHERE mission_id = :id
        """), {"id": mission_id})).mappings().one())
        events = [row["kind"] for row in (await conn.execute(text(
            "SELECT kind FROM colony_events WHERE mission_id = :id ORDER BY seq",
        ), {"id": mission_id})).mappings()]
        edge_rows = (await conn.execute(text("""
            SELECT a.plan_version, a.node_key, n.node_key AS needs_key
            FROM colony_dependencies d
            JOIN colony_assignments a ON a.mission_id = d.mission_id AND a.id = d.assignment_id
            JOIN colony_assignments n ON n.mission_id = d.mission_id AND n.id = d.needs_id
            WHERE d.mission_id = :id
        """), {"id": mission_id})).mappings()
        edges = {(row["plan_version"], row["node_key"], row["needs_key"]) for row in edge_rows}
        findings = await conn.scalar(text(
            "SELECT count(*) FROM colony_findings WHERE mission_id = :id",
        ), {"id": mission_id})
    return SimpleNamespace(
        mission=mission, assignments=assignments, attempts=attempts,
        budget=budget_row, events=events, edges=edges, findings=findings,
    )


def assignment(snapshot: SimpleNamespace, version: int, node_key: str) -> dict:
    return snapshot.assignments[(version, node_key)]


async def attempts_with_status(engine: AsyncEngine, status: str) -> int:
    """How many of this file's synthetic attempts carry one status."""

    return await scalar(engine, """
        SELECT count(*) FROM colony_attempts a JOIN colony_missions m ON m.id = a.mission_id
        WHERE a.status = :status AND m.owner_key LIKE :prefix
    """, status=status, prefix=PREFIX + "%")


async def expire_mission(engine: AsyncEngine, mission_id: UUID) -> None:
    """Push a mission's deadline behind a live hold, ageing the attempt so the hold still predates it."""

    await execute(engine, """
        UPDATE colony_missions SET created_at = now() - interval '1 hour',
            deadline_at = now() - interval '1 second' WHERE id = :id
    """, id=mission_id)
    await execute(engine, """
        UPDATE colony_attempts SET started_at = now() - interval '30 seconds',
            heartbeat_at = now() - interval '20 seconds', lease_until = now() - interval '2 seconds'
        WHERE mission_id = :id AND status = 'running'
    """, id=mission_id)


async def age_lease(engine: AsyncEngine, mission_id: UUID) -> None:
    """Move a running lease into the past with SQL fixture timestamps instead of a sleep."""

    await execute(engine, """
        UPDATE colony_attempts SET
            started_at = now() - interval '30 seconds',
            heartbeat_at = now() - interval '20 seconds',
            lease_until = now() - interval '1 second',
            work_started_at = CASE WHEN work_started_at IS NULL THEN NULL
                                   ELSE now() - interval '25 seconds' END
        WHERE mission_id = :id AND status = 'running'
    """, id=mission_id)


# --- admit -----------------------------------------------------------------------------------


@requires_database
def test_admit_is_idempotent_for_the_same_session_request_and_hash(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            request_key, request_digest = uuid4(), digest("admit-idempotent")

            # case: the first admission owns one mission with one budget row at its limits
            mission_id = await admitted(engine, owner, request_key=request_key,
                                        request_digest=request_digest)
            assert mission_id is not None
            first = await state(engine, mission_id)
            assert first.mission["status"] == "queued" and first.mission["plan_version"] == 0
            assert first.mission["owner_key"] == owner.key and not first.mission["finished"]
            assert first.budget == {
                "max_model_calls": 2, "max_tool_calls": 3, "max_output_tokens": 32,
                "reserved_model_calls": 0, "reserved_tool_calls": 0, "reserved_output_tokens": 0,
                "spent_model_calls": 0, "spent_tool_calls": 0, "spent_output_tokens": 0,
            }
            assert first.attempts == [] and first.events == []

            # case: the private origin reference is stored and never returned to a client
            assert await scalar(engine, "SELECT octet_length(origin_session_ref) "
                                        "FROM colony_missions WHERE id = :id", id=mission_id) == 32
            async with engine.connect() as conn:
                record = await get_mission(conn, owner_key=owner.key, mission_id=mission_id)
            assert record is not None and "origin_session_ref" not in record.model_dump()

            # case: the same session, request key and hash replay the stored mission
            assert await admitted(engine, owner, request_key=request_key,
                                  request_digest=request_digest) == mission_id
            assert await scalar(engine, "SELECT count(*) FROM colony_missions WHERE owner_key = :key",
                                key=owner.key) == 1
            assert await scalar(engine, "SELECT count(*) FROM colony_budgets WHERE mission_id = :id",
                                id=mission_id) == 1

            # case: the same request from a second live session of the same owner is refused
            other = Principal(owner.key, await add_session(engine, owner))
            assert await admitted(engine, other, request_key=request_key,
                                  request_digest=request_digest) is None

            # case: the same request key with a different hash is a conflict, not a replay
            with pytest.raises(MissionRequestConflict):
                await admitted(engine, owner, request_key=request_key, request_digest=digest("changed"))
            assert await scalar(engine, "SELECT count(*) FROM colony_missions WHERE owner_key = :key",
                                key=owner.key) == 1

    asyncio.run(case())


@requires_database
def test_admit_refuses_ineligible_requests_and_writes_nothing(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)

            # case: a data class that is not public
            assert await admitted(engine, owner, data_class="owner_private") is None
            # case: a mission that is not read_only
            assert await admitted(engine, owner, mission=mission_create(mode="shadow")) is None
            # case: a guard that does not plan, and one that does not execute
            assert await admitted(engine, owner, guard=worker.Guard(False, True, CAPABILITIES)) is None
            assert await admitted(engine, owner, guard=NO_EXECUTION) is None
            # case: a request hash that is not 32 bytes
            assert await admitted(engine, owner, request_digest=b"x" * 31) is None
            # case: a deadline that has already passed
            assert await admitted(engine, owner, mission=mission_create(deadline_in=-5)) is None

            # case: an expired session
            expired, = await principals(engine)
            await revoke(engine, expired)
            assert await admitted(engine, expired) is None
            # case: another owner's live session
            other, = await principals(engine)
            assert await worker.admit(
                engine, owner_key=owner.key, session_token_hash=other.session, request_key=uuid4(),
                request_hash=digest("borrowed"), mission=mission_create(), limits=LIMITS,
                data_class="public", guard=GUARD,
            ) is None
            # case: a disabled owner
            disabled, = await principals(engine, enabled=False)
            assert await admitted(engine, disabled) is None
            # case: an owner who is not an adult
            child, = await principals(engine, kind="child")
            assert await admitted(engine, child) is None

            # case: the second mission is admitted and the third is over the owner's queue limit
            assert await admitted(engine, owner) is not None
            assert await admitted(engine, owner) is not None
            assert await admitted(engine, owner) is None
            assert await scalar(engine, "SELECT count(*) FROM colony_missions WHERE owner_key = :key",
                                key=owner.key) == 2

            # every refusal above wrote nothing
            assert await scalar(engine, "SELECT count(*) FROM colony_missions "
                                        "WHERE owner_key LIKE :prefix", prefix=PREFIX + "%") == 2

    asyncio.run(case())


@requires_database
def test_admit_refuses_at_the_global_queue_limit(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            before = await scalar(engine, ACTIVE)
            owners = await principals(engine, 40)

            # case: the global executable queue admits at most 64 read-only missions
            admitted_missions, refusals = [], 0
            for owner in owners:
                for _ in range(2):
                    mission_id = await admitted(engine, owner)
                    if mission_id is None:
                        refusals += 1
                        break
                    admitted_missions.append(mission_id)
                if refusals:
                    break
            assert refusals == 1, f"{refusals} refusals before the queue filled"
            assert before + len(admitted_missions) == 64
            assert await scalar(engine, ACTIVE) == 64

            # case: one more owner's first mission is still refused while the queue is full
            fresh, = await principals(engine)
            assert await admitted(engine, fresh) is None
            assert await scalar(engine, ACTIVE) == 64

    asyncio.run(case())


# --- install_plan ----------------------------------------------------------------------------


@requires_database
def test_install_plan_stores_ceilings_and_releases_only_validated_roots(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None

            # case: execution off refuses to install a plan
            assert not await installed(engine, owner, mission_id, plan(tool_node("root")),
                                       guard=NO_EXECUTION)

            # case: an initial plan releases its root and keeps the dependent queued
            first = plan(tool_node("root", calls=2), tool_node("gather", needs=("root",), calls=1))
            assert await installed(engine, owner, mission_id, first)
            snapshot = await state(engine, mission_id)
            assert snapshot.mission["plan_version"] == 1
            root, dependent = assignment(snapshot, 1, "root"), assignment(snapshot, 1, "gather")
            assert (root["status"], dependent["status"]) == ("ready", "queued")
            assert root["ready_at"] is not None and dependent["ready_at"] is None
            assert (root["max_model_calls"], root["max_tool_calls"], root["max_output_tokens"]) == (0, 2, 0)
            assert dependent["max_tool_calls"] == 1
            assert snapshot.edges == {(1, "gather", "root")}
            assert snapshot.events == ["plan_installed"]

            # case: a capability the role may not use is refused and writes nothing
            with pytest.raises(PlanRejected) as denied:
                await installed(engine, owner, mission_id, plan({
                    "key": "bad", "role": "worker", "capability": "public_search",
                    "objective": "Synthetic denied observation", "needs": [], "required": True,
                    "budget": {"model_calls": 0, "tool_calls": 1, "output_tokens": 0},
                }))
            assert denied.value.reason == "capability_denied"
            # case: a plan over the mission's remaining budget is refused and writes nothing
            with pytest.raises(PlanRejected) as oversized:
                await installed(engine, owner, mission_id, plan(tool_node("big", calls=9)))
            assert oversized.value.reason == "budget_exceeded"
            unchanged = await state(engine, mission_id)
            assert unchanged.mission["plan_version"] == 1
            assert sorted(unchanged.assignments) == [(1, "gather"), (1, "root")]
            assert unchanged.events == ["plan_installed"]

            # case: a revoked session cannot install, even with the mission's own digest
            await revoke(engine, owner)
            assert not await installed(engine, owner, mission_id, plan(tool_node("again")))
            assert (await state(engine, mission_id)).mission["plan_version"] == 1
            await revive(engine, owner)

            # case: a replacement plan cancels the first version and stores its own ceilings
            second = plan(tool_node("root", calls=1), tool_node("gather", needs=("root",), calls=2))
            assert await installed(engine, owner, mission_id, second)
            replaced = await state(engine, mission_id)
            assert replaced.mission["plan_version"] == 2
            old = (assignment(replaced, 1, "root"), assignment(replaced, 1, "gather"))
            assert {row["status"] for row in old} == {"cancelled"}
            assert all(row["finished_at"] is not None for row in old)
            assert assignment(replaced, 2, "root")["max_tool_calls"] == 1
            assert assignment(replaced, 2, "gather")["max_tool_calls"] == 2
            assert assignment(replaced, 2, "root")["status"] == "ready"
            assert assignment(replaced, 2, "gather")["status"] == "queued"
            assert replaced.edges == {(1, "gather", "root"), (2, "gather", "root")}
            assert replaced.events == ["plan_installed", "plan_installed"]

            # case: a third plan version is refused
            assert not await installed(engine, owner, mission_id, plan(tool_node("third")))
            assert (await state(engine, mission_id)).mission["plan_version"] == 2

    asyncio.run(case())


# --- ready_candidates ------------------------------------------------------------------------


@requires_database
def test_ready_candidates_returns_only_ready_or_due_retryable_work(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(
                tool_node("root", calls=1), tool_node("gather", needs=("root",), calls=2),
            ))

            # case: only the released root is a candidate, and it carries its mission's identity
            found = await candidates(engine, mission_id)
            root = await candidate(engine, mission_id, "root")
            assert [item.assignment_id for item in found] == [root.assignment_id]
            assert (root.owner_key, root.mission_id) == (owner.key, mission_id)
            assert root.priority == 1
            assert root.ready_at <= datetime.now(timezone.utc) + timedelta(seconds=1)

            # case: the dependent becomes a candidate once the root succeeded
            claimed = await worker.claim(engine, root, guard=GUARD, want=TOOL)
            assert claimed is not None
            assert await worker.mark_started(engine, claimed, guard=GUARD, timeout=10) is not None
            assert await worker.complete(engine, claimed, guard=GUARD, usage=TOOL)
            gather = await candidate(engine, mission_id, "gather")
            assert [item.assignment_id for item in await candidates(engine, mission_id)] == [
                gather.assignment_id,
            ]

            # case: a retryable assignment is not a candidate before its retry delay
            failed = await worker.claim(engine, gather, guard=GUARD, want=TOOL)
            assert failed is not None
            assert await worker.mark_started(engine, failed, guard=GUARD, timeout=10) is not None
            assert await worker.complete(engine, failed, guard=GUARD, failure="transient")
            retrying = await state(engine, mission_id)
            assert assignment(retrying, 1, "gather")["status"] == "retryable"
            assert assignment(retrying, 1, "gather")["ready_at"] > datetime.now(timezone.utc)
            assert await candidates(engine, mission_id) == ()

            # case: the same assignment is a candidate once its delay has passed
            await execute(engine, "UPDATE colony_assignments SET ready_at = now() - interval '1 second' "
                                  "WHERE mission_id = :id AND node_key = 'gather'", id=mission_id)
            due = await candidates(engine, mission_id)
            assert len(due) == 1 and due[0].assignment_id == gather.assignment_id
            assert await worker.claim(engine, due[0], guard=GUARD, want=TOOL) is not None

    asyncio.run(case())


@requires_database
def test_ready_candidates_drops_cancelled_expired_disabled_and_stale_plans(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            cancelled, expired, disabled, replaced = await principals(engine, 4)

            # case: a cancelled mission leaves the scan and its plan is cancelled
            first = await admitted(engine, cancelled)
            assert first is not None
            assert await installed(engine, cancelled, first, plan(tool_node("root")))
            assert await worker.cancel(engine, owner_key=cancelled.key, mission_id=first,
                                       session_token_hash=cancelled.session)
            assert await candidates(engine, first) == ()
            assert assignment(await state(engine, first), 1, "root")["status"] == "cancelled"

            # case: a mission whose deadline passed leaves the scan
            second = await admitted(engine, expired)
            assert second is not None
            assert await installed(engine, expired, second, plan(tool_node("root")))
            assert len(await candidates(engine, second)) == 1
            await expire_mission(engine, second)
            assert await candidates(engine, second) == ()
            assert await worker.claim(engine, await fabricated(engine, second, "root"),
                                      guard=GUARD, want=TOOL) is None

            # case: a disabled owner leaves the scan
            third = await admitted(engine, disabled)
            assert third is not None
            assert await installed(engine, disabled, third, plan(tool_node("root")))
            assert len(await candidates(engine, third)) == 1
            await execute(engine, "UPDATE people SET enabled = false WHERE key = :key", key=disabled.key)
            assert await candidates(engine, third) == ()

            # case: an assignment of a replaced plan leaves the scan
            fourth = await admitted(engine, replaced)
            assert fourth is not None
            assert await installed(engine, replaced, fourth, plan(tool_node("root", calls=1)))
            stale = await candidate(engine, fourth, "root")
            assert await installed(engine, replaced, fourth, plan(tool_node("root", calls=2)))
            current = await candidates(engine, fourth)
            assert len(current) == 1 and current[0].assignment_id != stale.assignment_id
            assert (await state(engine, fourth)).mission["plan_version"] == 2
            assert await worker.claim(engine, stale, guard=GUARD, want=TOOL) is None

    asyncio.run(case())


@requires_database
def test_ready_candidates_is_bounded_and_skips_an_owner_with_running_work(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            wide = BudgetLimits(max_model_calls=2, max_tool_calls=16, max_output_tokens=32)
            busy, spread, lone = await principals(engine, 3)

            # case: work running for an owner hides that owner's other ready missions
            first, second = await admitted(engine, busy), await admitted(engine, busy)
            assert first is not None and second is not None
            assert await installed(engine, busy, first, plan(tool_node("root", calls=1)))
            assert await installed(engine, busy, second, plan(tool_node("root", calls=1)))
            running = await worker.claim(engine, await candidate(engine, first), guard=GUARD, want=TOOL)
            assert running is not None
            assert await candidates(engine, second) == ()
            withheld = await fabricated(engine, second, "root")
            assert await worker.claim(engine, withheld, guard=GUARD, want=TOOL) is None
            assert await scalar(engine, "SELECT reserved_tool_calls FROM colony_budgets "
                                        "WHERE mission_id = :id", id=second) == 0

            # case: the bounded scan reports at most sixteen candidates
            missions = []
            for owner, width in ((spread, 8), (spread, 8), (lone, 1)):
                mission_id = await admitted(engine, owner, limits=wide)
                assert mission_id is not None
                nodes = [tool_node(f"node{index}", calls=2) for index in range(width)]
                assert await installed(engine, owner, mission_id, plan(*nodes))
                missions.append(mission_id)
            ready = [item for item in await worker.ready_candidates(engine)
                     if item.mission_id in missions]
            assert worker.CANDIDATE_LIMIT == 16 and len(ready) == 16
            assert len({(item.mission_id, item.assignment_id) for item in ready}) == 16

    asyncio.run(case())


# --- claim -----------------------------------------------------------------------------------


@requires_database
def test_claim_reserves_one_tool_call_and_records_the_attempt(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            root = await candidate(engine, mission_id)

            claim = await worker.claim(engine, root, guard=GUARD, want=TOOL)
            assert claim is not None
            assert (claim.owner_key, claim.mission_id, claim.assignment_id) == (
                owner.key, mission_id, root.assignment_id,
            )
            assert (claim.attempt_no, claim.slot, claim.allowance) == (1, None, TOOL)

            snapshot = await state(engine, mission_id)
            assert claim.lease_until > await scalar(engine, "SELECT clock_timestamp()")
            attempt, = snapshot.attempts
            assert (attempt["status"], attempt["work_started_at"], attempt["endpoint_label"]) == (
                "running", None, None,
            )
            assert (attempt["charged_model_calls"], attempt["charged_tool_calls"],
                    attempt["charged_output_tokens"]) == (0, 0, 0)
            # the hold, the attempt, the assignment and the mission changed together
            assert snapshot.budget["reserved_tool_calls"] == 1
            assert snapshot.budget["spent_tool_calls"] == 0
            assert snapshot.budget["reserved_model_calls"] == 0
            assert snapshot.budget["reserved_output_tokens"] == 0
            assert assignment(snapshot, 1, "root")["status"] == "running"
            assert snapshot.mission["status"] == "running"
            assert snapshot.events == ["plan_installed", "assignment_state", "attempt_claimed"]

    asyncio.run(case())


@requires_database
def test_claim_refuses_a_model_attempt_without_a_matching_ticket(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            model_owner, tool_owner = await principals(engine, 2)
            model_mission = await admitted(engine, model_owner)
            tool_mission = await admitted(engine, tool_owner)
            assert model_mission is not None and tool_mission is not None
            assert await installed(engine, model_owner, model_mission, plan(model_node("summarise")))
            assert await installed(engine, tool_owner, tool_mission, plan(tool_node("root")))
            assert await scheduler.configure_pool(engine, pool=POOL, capacity=2, revision=1)
            deadline = datetime.now(timezone.utc) + timedelta(seconds=30)

            # case: model work without a capacity ticket is refused and reserves nothing
            model_candidate = await candidate(engine, model_mission, "summarise")
            assert await worker.claim(engine, model_candidate, guard=GUARD, want=MODEL) is None
            assert await scalar(engine, "SELECT reserved_model_calls FROM colony_budgets "
                                        "WHERE mission_id = :id", id=model_mission) == 0

            # case: a ticket bound to tool work cannot carry a model attempt
            tool_candidate = await candidate(engine, tool_mission)
            ticket = await scheduler.enqueue(engine, pool=POOL, revision=1, lane="background",
                                             deadline=deadline, owner_key=tool_owner.key,
                                             assignment=tool_candidate.queue_assignment())
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            assert await worker.claim(engine, tool_candidate, guard=GUARD,
                                      want=TOOL, slot=ticket) is None
            # the refused claim left no bound grant behind
            assert await scalar(engine, "SELECT count(*) FROM colony_capacity_tickets "
                                        "WHERE token = :token", token=ticket.token) == 0
            assert await scalar(engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :id",
                                id=tool_mission) == 0

            # case: a pool this guard does not map cannot serve model work
            unmapped = await scheduler.enqueue(engine, pool=POOL, revision=1, lane="background",
                                               deadline=deadline, owner_key=model_owner.key,
                                               assignment=model_candidate.queue_assignment())
            assert unmapped is not None and await scheduler.try_grant(engine, unmapped)
            assert await worker.claim(engine, model_candidate, guard=NO_POOL, want=MODEL,
                                      slot=unmapped) is None
            assert await scalar(engine, "SELECT count(*) FROM colony_capacity_tickets "
                                        "WHERE token = :token", token=unmapped.token) == 0

            # case: a model attempt asking for a tool call is refused
            mismatched = await scheduler.enqueue(engine, pool=POOL, revision=1, lane="background",
                                                 deadline=deadline, owner_key=model_owner.key,
                                                 assignment=model_candidate.queue_assignment())
            assert mismatched is not None and await scheduler.try_grant(engine, mismatched)
            assert await worker.claim(engine, model_candidate, guard=GUARD,
                                      want=budget.BudgetAmounts(tool_calls=1), slot=mismatched) is None
            # case: a tool attempt asking for output tokens is refused
            assert await worker.claim(engine, tool_candidate, guard=GUARD,
                                      want=budget.BudgetAmounts(tool_calls=1, output_tokens=8)) is None
            assert await scalar(engine, "SELECT reserved_output_tokens FROM colony_budgets "
                                        "WHERE mission_id = :id", id=tool_mission) == 0

    asyncio.run(case())


@requires_database
def test_model_claim_binds_one_ticket_and_a_bounded_output_reservation(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(
                model_node("summarise", calls=1, tokens=16), model_node("review", calls=1, tokens=16),
            ))
            assert await scheduler.configure_pool(engine, pool=POOL, capacity=3, revision=1)
            deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
            summarise = await candidate(engine, mission_id, "summarise")
            review = await candidate(engine, mission_id, "review")

            # case: a granted ticket lets the model claim bind one reservation
            ticket = await scheduler.enqueue(engine, pool=POOL, revision=1, lane="background",
                                             deadline=deadline, owner_key=owner.key,
                                             assignment=summarise.queue_assignment())
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            claim = await worker.claim(engine, summarise, guard=GUARD, want=MODEL, slot=ticket)
            assert claim is not None and claim.slot == ticket
            assert await scalar(engine, "SELECT attempt_token FROM colony_capacity_tickets "
                                        "WHERE token = :token", token=ticket.token) == claim.token
            bound = await state(engine, mission_id)
            assert bound.budget["reserved_model_calls"] == 1
            assert bound.budget["reserved_output_tokens"] == 16
            assert bound.budget["reserved_tool_calls"] == 0
            assert bound.attempts[0]["endpoint_label"] == POOL

            # case: the same candidate cannot be claimed twice, and the ticket is now bound
            assert await worker.claim(engine, summarise, guard=GUARD, want=MODEL, slot=ticket) is None
            assert await scalar(engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :id",
                                id=mission_id) == 1

            # case: a ticket for another assignment is refused and that grant survives
            foreign = await scheduler.enqueue(engine, pool=POOL, revision=1, lane="background",
                                              deadline=deadline, owner_key=owner.key,
                                              assignment=review.queue_assignment())
            assert foreign is not None and await scheduler.try_grant(engine, foreign)
            assert await worker.claim(engine, summarise, guard=GUARD, want=MODEL, slot=foreign) is None
            assert await scalar(engine, "SELECT count(*) FROM colony_capacity_tickets "
                                        "WHERE token = :token AND attempt_token IS NULL",
                                token=foreign.token) == 1

            # case: the work-start commit marks the bound ticket sent and bounds the call
            duration = await worker.mark_started(engine, claim, guard=GUARD, timeout=10)
            assert duration is not None and 0 < duration <= 15
            assert await scalar(engine, "SELECT state FROM colony_capacity_tickets WHERE token = :token",
                                token=ticket.token) == "sent"
            assert (await state(engine, mission_id)).attempts[0]["work_started_at"] is not None

    asyncio.run(case())


@requires_database
def test_claim_reserves_against_the_lifetime_ceiling_and_the_retry_delay(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=1)))

            # case: a transient failure releases the hold, charges it and schedules a retry
            first = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert first is not None
            assert await worker.mark_started(engine, first, guard=GUARD, timeout=10) is not None
            assert await worker.complete(engine, first, guard=GUARD, failure="transient")
            retry = await state(engine, mission_id)
            attempt, = retry.attempts
            assert (attempt["status"], attempt["failure_code"], attempt["charged_tool_calls"]) == (
                "failed", "transient", 1,
            )
            assert assignment(retry, 1, "root")["status"] == "retryable"
            assert retry.budget["reserved_tool_calls"] == 0
            assert retry.budget["spent_tool_calls"] == 1
            assert retry.events[-1] == "assignment_state"

            # case: the retry delay hides the assignment and refuses a hand-built candidate
            assert await candidates(engine, mission_id) == ()
            assert await worker.claim(engine, await fabricated(engine, mission_id, "root"),
                                      guard=GUARD, want=TOOL) is None
            assert await scalar(engine, "SELECT count(*) FROM colony_attempts WHERE mission_id = :id",
                                id=mission_id) == 1

            # case: the lifetime ceiling refuses the retry and ends the assignment
            await execute(engine, "UPDATE colony_assignments SET ready_at = now() - interval '1 second' "
                                  "WHERE mission_id = :id AND node_key = 'root'", id=mission_id)
            assert await worker.claim(engine, await candidate(engine, mission_id),
                                      guard=GUARD, want=TOOL) is None
            spent = await state(engine, mission_id)
            assert len(spent.attempts) == 1 and spent.budget["spent_tool_calls"] == 1
            assert spent.budget["reserved_tool_calls"] == 0
            assert assignment(spent, 1, "root")["status"] == "failed"
            assert assignment(spent, 1, "root")["failure_code"] == "budget_exhausted"
            assert assignment(spent, 1, "root")["finished_at"] is not None
            assert spent.mission["status"] == "failed" and spent.mission["finished"]

    asyncio.run(case())


@requires_database
def test_claim_reserves_against_the_mission_budget(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner, limits=BudgetLimits(
                max_model_calls=2, max_tool_calls=2, max_output_tokens=32,
            ))
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(
                tool_node("first", calls=1), tool_node("second", calls=1),
            ))
            first = await worker.claim(engine, await candidate(engine, mission_id, "first"),
                                       guard=GUARD, want=TOOL)
            assert first is not None
            assert await worker.mark_started(engine, first, guard=GUARD, timeout=10) is not None

            # case: an overage is charged, so the mission's budget is spent to its ceiling
            assert await worker.complete(engine, first, guard=GUARD,
                                        usage=budget.BudgetAmounts(tool_calls=2))
            over = await state(engine, mission_id)
            assert over.budget["spent_tool_calls"] == 2
            assert over.budget["max_tool_calls"] == 2
            assert over.budget["reserved_tool_calls"] == 0
            assert over.attempts[0]["charged_tool_calls"] == 2

            # case: the mission budget refuses the second assignment and fails it
            assert await worker.claim(engine, await candidate(engine, mission_id, "second"),
                                      guard=GUARD, want=TOOL) is None
            exhausted = await state(engine, mission_id)
            assert len(exhausted.attempts) == 1 and exhausted.budget["spent_tool_calls"] == 2
            assert exhausted.budget["reserved_tool_calls"] == 0
            assert assignment(exhausted, 1, "second")["status"] == "failed"
            assert assignment(exhausted, 1, "second")["failure_code"] == "budget_exhausted"
            assert exhausted.mission["status"] == "failed"

    asyncio.run(case())


@requires_database
def test_claim_rejects_cross_owner_cross_plan_and_unready_work(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, rival = await principals(engine, 2)
            mission_id, rival_mission = await admitted(engine, owner), await admitted(engine, rival)
            assert mission_id is not None and rival_mission is not None
            assert await installed(engine, owner, mission_id, plan(
                tool_node("root", calls=1), tool_node("gather", needs=("root",), calls=1),
            ))
            assert await installed(engine, rival, rival_mission, plan(tool_node("root")))
            real = await candidate(engine, mission_id)

            # case: a candidate attributed to another owner is refused
            assert await worker.claim(engine, replace(real, owner_key=rival.key),
                                      guard=GUARD, want=TOOL) is None
            # case: another mission's assignment under this mission's id is refused
            rival_assignment = await scalar(
                engine, "SELECT id FROM colony_assignments WHERE mission_id = :id", id=rival_mission,
            )
            assert await worker.claim(engine, replace(real, assignment_id=rival_assignment),
                                      guard=GUARD, want=TOOL) is None
            # case: a dependent that is still queued is refused even as a candidate
            assert await worker.claim(engine, await fabricated(engine, mission_id, "gather"),
                                      guard=GUARD, want=TOOL) is None
            untouched = await state(engine, mission_id)
            assert untouched.attempts == [] and untouched.budget["reserved_tool_calls"] == 0
            assert assignment(untouched, 1, "root")["status"] == "ready"

            # case: a scope that no longer names the tool is refused again at claim time
            await execute(engine, "UPDATE colony_missions SET scope = '{\"tool_ids\": []}'::jsonb "
                                  "WHERE id = :id", id=mission_id)
            assert await worker.claim(engine, await fabricated(engine, mission_id, "root"),
                                      guard=GUARD, want=TOOL) is None
            rescoped = await state(engine, mission_id)
            assert rescoped.attempts == [] and rescoped.budget["reserved_tool_calls"] == 0

    asyncio.run(case())


@requires_database
def test_independent_claimers_race_one_candidate(colony_database):
    async def case():
        async with database(colony_database, 2) as engines:
            first, second = engines
            owner, rival = await principals(first, 2)
            mission_id, rival_mission = await admitted(first, owner), await admitted(first, rival)
            assert mission_id is not None and rival_mission is not None
            assert await installed(first, owner, mission_id, plan(
                tool_node("root", calls=1), tool_node("second", calls=1),
            ))
            assert await installed(first, rival, rival_mission, plan(tool_node("root")))
            root = await candidate(first, mission_id)

            # case: six claims from two engines produce exactly one winner
            claims = await asyncio.gather(*(
                worker.claim(engine, root, guard=GUARD, want=TOOL)
                for engine in (first, second) for _ in range(3)
            ))
            winners = [claim for claim in claims if claim is not None]
            assert len(winners) == 1, f"{len(winners)} claimers won one candidate"
            winner, = winners

            # case: the losers reserved nothing and wrote no attempt
            after = await state(first, mission_id)
            assert len(after.attempts) == 1 and after.attempts[0]["status"] == "running"
            assert after.budget["reserved_tool_calls"] == 1
            assert after.budget["spent_tool_calls"] == 0
            assert after.events == ["plan_installed", "assignment_state", "attempt_claimed"]

            # case: a held mission row makes a claim skip instead of blocking
            async with first.connect() as conn:
                async with conn.begin():
                    await conn.execute(text("SELECT 1 FROM colony_missions WHERE id = :id FOR UPDATE"),
                                       {"id": rival_mission})
                    skipped = await asyncio.wait_for(worker.claim(
                        second, await candidate(second, rival_mission), guard=GUARD, want=TOOL,
                    ), 2)
                    assert skipped is None
            assert (await state(first, rival_mission)).attempts == []

            # case: a different owner claims after contended work on another owner's mission
            rival_claim = await worker.claim(second, await candidate(second, rival_mission),
                                             guard=GUARD, want=TOOL)
            assert rival_claim is not None and rival_claim.mission_id == rival_mission
            assert await scalar(first, "SELECT count(*) FROM colony_attempts "
                                       "WHERE status = 'running' AND mission_id IN (:one, :two)",
                                one=mission_id, two=rival_mission) == 2
            assert await scalar(first, "SELECT reserved_tool_calls FROM colony_budgets "
                                        "WHERE mission_id = :id", id=mission_id) == 1
            assert await scalar(first, "SELECT reserved_tool_calls FROM colony_budgets "
                                        "WHERE mission_id = :id", id=rival_mission) == 1

            # case: the winner's own second ready assignment is withheld while it runs
            assert await candidates(first, mission_id) == ()
            assert await worker.claim(first, await fabricated(first, mission_id, "second"),
                                      guard=GUARD, want=TOOL) is None
            assert await worker.mark_started(first, winner, guard=GUARD, timeout=10) is not None

    asyncio.run(case())


# --- mark_started and renew -------------------------------------------------------------------


@requires_database
def test_mark_started_grants_send_permission_exactly_once(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, revoked = await principals(engine, 2)
            mission_id, revoked_mission = await admitted(engine, owner), await admitted(engine, revoked)
            assert mission_id is not None and revoked_mission is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            assert await installed(engine, revoked, revoked_mission, plan(tool_node("root")))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None

            # case: the work-start commit returns the seconds one adapter call may use
            duration = await worker.mark_started(engine, claim, guard=GUARD, timeout=10)
            assert duration is not None and 0 < duration <= 15
            started = await state(engine, mission_id)
            assert started.attempts[0]["work_started_at"] is not None
            assert started.budget["reserved_tool_calls"] == 1

            # case: repeating the start supplies no second send permission
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is None
            assert (await state(engine, mission_id)).attempts[0]["work_started_at"] == \
                started.attempts[0]["work_started_at"]

            # case: a timeout outside the adapter window is refused before any transaction
            with pytest.raises(ValueError):
                await worker.mark_started(engine, claim, guard=GUARD, timeout=0)
            with pytest.raises(ValueError):
                await worker.mark_started(engine, claim, guard=GUARD, timeout=121)

            # case: a claim whose token is not the attempt's cannot start
            assert await worker.mark_started(engine, replace(claim, token=uuid4()),
                                             guard=GUARD, timeout=10) is None
            # case: a guard that no longer allows the capability cannot start
            assert await worker.mark_started(engine, claim, guard=worker.Guard(True, True, {}),
                                             timeout=10) is None

            # case: a revoked session cannot commit a start
            fresh = await worker.claim(engine, await candidate(engine, revoked_mission),
                                       guard=GUARD, want=TOOL)
            assert fresh is not None
            await revoke(engine, revoked)
            assert await worker.mark_started(engine, fresh, guard=GUARD, timeout=10) is None
            assert (await state(engine, revoked_mission)).attempts[0]["work_started_at"] is None

    asyncio.run(case())


@requires_database
def test_renew_extends_the_lease_and_refuses_a_stale_one(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, other = await principals(engine, 2)
            mission_id, revoked_mission = await admitted(engine, owner), await admitted(engine, other)
            assert mission_id is not None and revoked_mission is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            assert await installed(engine, other, revoked_mission, plan(tool_node("root")))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None
            before = (await state(engine, mission_id)).attempts[0]

            # case: a live attempt renews to a later expiry, and the row agrees
            until = await worker.renew(engine, claim, guard=GUARD)
            assert until is not None and until > before["lease_until"]
            renewed = (await state(engine, mission_id)).attempts[0]
            assert renewed["lease_until"] == until > before["lease_until"]

            # case: a lease moved into the past cannot renew, start or complete
            await age_lease(engine, mission_id)
            assert await worker.renew(engine, claim, guard=GUARD) is None
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is None
            assert await worker.complete(engine, claim, guard=GUARD, usage=TOOL) is False
            stale = await state(engine, mission_id)
            assert stale.attempts[0]["status"] == "running"
            assert stale.budget["spent_tool_calls"] == 0
            assert stale.budget["reserved_tool_calls"] == 1

            # case: a forged token cannot renew
            assert await worker.renew(engine, replace(claim, token=uuid4()), guard=GUARD) is None

            # case: a revoked session cannot renew a live lease
            fresh = await worker.claim(engine, await candidate(engine, revoked_mission),
                                       guard=GUARD, want=TOOL)
            assert fresh is not None
            assert await worker.renew(engine, fresh, guard=GUARD) is not None
            await revoke(engine, other)
            assert await worker.renew(engine, fresh, guard=GUARD) is None

    asyncio.run(case())


# --- complete --------------------------------------------------------------------------------


@requires_database
def test_complete_accepts_only_current_started_work(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None

            # case: completion before the work-start commit is refused
            assert await worker.complete(engine, claim, guard=GUARD, usage=TOOL) is False
            early = await state(engine, mission_id)
            assert early.attempts[0]["status"] == "running"
            assert early.attempts[0]["work_started_at"] is None
            assert early.budget["reserved_tool_calls"] == 1
            assert early.budget["spent_tool_calls"] == 0

            # case: a started attempt settles with its finding and zero usage
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None
            finding = worker.Finding(summary="Synthetic observation", provenance=Provenance(
                kind="public_search", reference="fixture-observation-0001",
            ))
            assert await worker.complete(engine, claim, guard=GUARD,
                                         usage=budget.BudgetAmounts(), findings=(finding,))
            done = await state(engine, mission_id)
            attempt, = done.attempts
            assert (attempt["status"], attempt["charged_tool_calls"]) == ("succeeded", 0)
            assert attempt["finished_at"] is not None
            assert done.budget == {
                "max_model_calls": 2, "max_tool_calls": 3, "max_output_tokens": 32,
                "reserved_model_calls": 0, "reserved_tool_calls": 0, "reserved_output_tokens": 0,
                "spent_model_calls": 0, "spent_tool_calls": 0, "spent_output_tokens": 0,
            }
            assert assignment(done, 1, "root")["status"] == "succeeded"
            assert assignment(done, 1, "root")["finished_at"] is not None
            assert done.mission["status"] == "succeeded" and done.mission["finished"]
            assert done.findings == 1
            assert done.events == ["plan_installed", "assignment_state", "attempt_claimed",
                                   "assignment_state", "mission_state"]

            # case: a second completion of the same claim changes nothing
            assert await worker.complete(engine, claim, guard=GUARD, usage=TOOL) is False
            assert (await state(engine, mission_id)).budget["spent_tool_calls"] == 0

    asyncio.run(case())


@requires_database
def test_complete_charges_unknown_usage_once(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None

            # case: a committed start with unknown usage charges the full hold once
            assert await worker.complete(engine, claim, guard=GUARD)
            settled = await state(engine, mission_id)
            assert settled.attempts[0]["charged_tool_calls"] == 1
            assert settled.budget["spent_tool_calls"] == 1
            assert settled.budget["reserved_tool_calls"] == 0
            assert assignment(settled, 1, "root")["status"] == "succeeded"

            # case: recovery does not charge the settled attempt a second time
            assert await worker.recover(engine) == 0
            assert await worker.complete(engine, claim, guard=GUARD) is False
            assert (await state(engine, mission_id)).budget["spent_tool_calls"] == 1

    asyncio.run(case())


@requires_database
def test_complete_charges_an_overage_and_releases_the_hold(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(model_node("summarise", tokens=16)))
            assert await scheduler.configure_pool(engine, pool=POOL, capacity=2, revision=1)
            item = await candidate(engine, mission_id, "summarise")
            ticket = await scheduler.enqueue(engine, pool=POOL, revision=1, lane="background",
                                             deadline=datetime.now(timezone.utc) + timedelta(seconds=30),
                                             owner_key=owner.key,
                                             assignment=item.queue_assignment())
            assert ticket is not None and await scheduler.try_grant(engine, ticket)
            claim = await worker.claim(engine, item, guard=GUARD, want=MODEL, slot=ticket)
            assert claim is not None and claim.allowance == MODEL
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None

            # case: usage above the reservation is charged, and only the hold is released
            assert await worker.complete(engine, claim, guard=GUARD,
                                         usage=budget.BudgetAmounts(model_calls=1, output_tokens=40))
            over = await state(engine, mission_id)
            assert over.attempts[0]["charged_output_tokens"] == 40
            assert over.budget["spent_output_tokens"] == 40
            assert over.budget["max_output_tokens"] == 32
            assert over.budget["reserved_output_tokens"] == 0
            assert over.budget["reserved_model_calls"] == 0
            assert over.budget["spent_model_calls"] == 1
            assert assignment(over, 1, "summarise")["status"] == "succeeded"
            assert over.mission["status"] == "succeeded"

    asyncio.run(case())


# --- recover ---------------------------------------------------------------------------------


@requires_database
def test_recover_releases_the_hold_for_running_work_without_a_committed_start(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None
            await age_lease(engine, mission_id)

            # case: the bounded sweep reconciles the one overdue mission
            assert await worker.recover(engine) == 1
            recovered = await state(engine, mission_id)
            attempt, = recovered.attempts
            assert (attempt["status"], attempt["failure_code"], attempt["work_started_at"]) == (
                "expired", "lease_expired", None,
            )
            assert attempt["charged_tool_calls"] == 0
            assert recovered.budget["reserved_tool_calls"] == 0
            assert recovered.budget["spent_tool_calls"] == 0
            assert assignment(recovered, 1, "root")["status"] == "retryable"
            assert assignment(recovered, 1, "root")["ready_at"] > datetime.now(timezone.utc)
            assert recovered.mission["status"] == "running" and not recovered.mission["cancelled"]
            assert recovered.events[-1] == "assignment_state"

            # case: the same sweep finds nothing left to reconcile
            assert await worker.recover(engine) == 0
            assert (await state(engine, mission_id)).budget["spent_tool_calls"] == 0

            # case: the released assignment is claimable again once its delay has passed
            await execute(engine, "UPDATE colony_assignments SET ready_at = now() - interval '1 second' "
                                  "WHERE mission_id = :id AND node_key = 'root'", id=mission_id)
            retried = await worker.claim(engine, await candidate(engine, mission_id),
                                         guard=GUARD, want=TOOL)
            assert retried is not None and retried.attempt_no == 2
            assert (await state(engine, mission_id)).budget["reserved_tool_calls"] == 1

    asyncio.run(case())


@requires_database
def test_recover_charges_unknown_usage_once_after_a_committed_start(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=3)))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None
            await age_lease(engine, mission_id)

            # case: a crashed attempt with a committed start charges its hold and nothing else
            assert await worker.recover(engine) == 1
            first = await state(engine, mission_id)
            attempt, = first.attempts
            assert (attempt["status"], attempt["charged_tool_calls"]) == ("expired", 1)
            assert first.budget["reserved_tool_calls"] == 0
            assert first.budget["spent_tool_calls"] == 1
            assert assignment(first, 1, "root")["status"] == "retryable"
            assert attempt["work_started_at"] is not None

            # case: a second sweep charges nothing again
            assert await worker.recover(engine) == 0
            assert (await state(engine, mission_id)).budget["spent_tool_calls"] == 1

            # case: each further crashed attempt is charged once, and the last retry is refused
            for _ in range(2):
                await execute(engine, "UPDATE colony_assignments SET ready_at = now() - interval '1 second' "
                                      "WHERE mission_id = :id AND node_key = 'root'", id=mission_id)
                again = await worker.claim(engine, await candidate(engine, mission_id),
                                           guard=GUARD, want=TOOL)
                if again is None:
                    break
                assert await worker.mark_started(engine, again, guard=GUARD, timeout=10) is not None
                await age_lease(engine, mission_id)
                assert await worker.recover(engine) == 1
                assert await worker.recover(engine) == 0
            settled = await state(engine, mission_id)
            assert [row["status"] for row in settled.attempts] == ["expired", "expired", "expired"]
            assert [row["charged_tool_calls"] for row in settled.attempts] == [1, 1, 1]
            assert settled.budget["spent_tool_calls"] == 3
            assert settled.budget["reserved_tool_calls"] == 0
            # the third attempt has no retry delay left, so the assignment and mission end
            assert assignment(settled, 1, "root")["status"] == "failed"
            assert settled.mission["status"] == "failed"

    asyncio.run(case())


@requires_database
def test_shortened_deadline_still_settles_a_started_hold(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=1)))
            claim = await worker.claim(engine, await candidate(engine, mission_id), guard=GUARD, want=TOOL)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None
            await execute(engine, """
                UPDATE colony_missions AS m
                SET created_at = a.started_at - interval '1 minute',
                    deadline_at = a.started_at - interval '1 second'
                FROM colony_attempts AS a WHERE m.id = :id AND a.lease_token = :token
            """, id=mission_id, token=claim.token)
            assert await worker.recover(engine) == 1
            settled = await state(engine, mission_id)
            assert settled.mission["status"] == "timed_out"
            assert settled.budget["reserved_tool_calls"] == 0
            assert settled.budget["spent_tool_calls"] == 1

    asyncio.run(case())


@requires_database
def test_recover_settles_cancelled_and_expired_missions_and_closes_proposals(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            cancelled, expired = await principals(engine, 2)
            first, second = await admitted(engine, cancelled), await admitted(engine, expired)
            assert first is not None and second is not None
            assert await installed(engine, cancelled, first, plan(tool_node("root", calls=2)))
            assert await installed(engine, expired, second, plan(tool_node("root", calls=2)))
            first_claim = await worker.claim(engine, await candidate(engine, first),
                                             guard=GUARD, want=TOOL)
            second_claim = await worker.claim(engine, await candidate(engine, second),
                                              guard=GUARD, want=TOOL)
            assert first_claim is not None and second_claim is not None
            assert await worker.mark_started(engine, first_claim, guard=GUARD, timeout=10) is not None
            assert await worker.mark_started(engine, second_claim, guard=GUARD, timeout=10) is not None
            assignment_id = await scalar(engine, "SELECT id FROM colony_assignments "
                                                 "WHERE mission_id = :id", id=first)
            await execute(engine, """
                INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key,
                    tool_id, arguments, status)
                VALUES (:mission, :id, :assignment, :key, 'fixture.light', '{}', 'proposed')
            """, mission=first, id=uuid4(), assignment=assignment_id, key=uuid4())

            # case: a console cancellation request is settled without a worker
            await execute(engine, "UPDATE colony_missions SET cancel_requested_at = now() "
                                  "WHERE id = :id", id=first)
            assert await worker.recover(engine) == 1
            stopped = await state(engine, first)
            attempt, = stopped.attempts
            assert (attempt["status"], attempt["charged_tool_calls"]) == ("cancelled", 1)
            assert stopped.budget["reserved_tool_calls"] == 0
            assert stopped.budget["spent_tool_calls"] == 1
            assert assignment(stopped, 1, "root")["status"] == "cancelled"
            assert stopped.mission["status"] == "cancelled" and stopped.mission["finished"]
            assert stopped.mission["cancelled"]
            assert await scalar(engine, "SELECT status FROM colony_proposals WHERE mission_id = :id",
                                id=first) == "cancelled"

            # case: an expired mission times out its attempt and its plan
            await expire_mission(engine, second)
            assert await worker.recover(engine) == 1
            timed_out = await state(engine, second)
            attempt, = timed_out.attempts
            assert (attempt["status"], attempt["charged_tool_calls"]) == ("expired", 1)
            assert timed_out.budget["reserved_tool_calls"] == 0
            assert timed_out.budget["spent_tool_calls"] == 1
            assert assignment(timed_out, 1, "root")["status"] == "timed_out"
            assert timed_out.mission["status"] == "timed_out" and timed_out.mission["finished"]

            # case: terminal missions are no longer swept
            assert await worker.recover(engine) == 0

    asyncio.run(case())


@requires_database
def test_recover_sweeps_at_most_one_bounded_batch(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owners = await principals(engine, 17)
            missions = []
            for owner in owners:
                mission_id = await admitted(engine, owner)
                assert mission_id is not None
                assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=1)))
                claim = await worker.claim(engine, await candidate(engine, mission_id),
                                           guard=GUARD, want=TOOL)
                assert claim is not None
                missions.append(mission_id)
            await execute(engine, """
                UPDATE colony_attempts SET started_at = now() - interval '30 seconds',
                    heartbeat_at = now() - interval '20 seconds', lease_until = now() - interval '1 second'
                WHERE status = 'running' AND mission_id IN (
                    SELECT id FROM colony_missions WHERE owner_key LIKE :prefix
                )
            """, prefix=PREFIX + "%")
            assert await attempts_with_status(engine, "running") == 17

            # case: one sweep reconciles at most CANDIDATE_LIMIT overdue missions
            assert await worker.recover(engine) == worker.CANDIDATE_LIMIT == 16
            assert await attempts_with_status(engine, "running") == 1
            # case: the next sweep reconciles the one left behind, and then there is none
            assert await worker.recover(engine) == 1
            assert await worker.recover(engine) == 0
            assert await attempts_with_status(engine, "running") == 0
            assert await attempts_with_status(engine, "expired") == 17
            assert len(set(missions)) == 17

    asyncio.run(case())


# --- cancel ----------------------------------------------------------------------------------


@requires_database
def test_cancel_from_the_current_owner_fences_a_running_attempt(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, = await principals(engine)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None

            # case: execution off refuses the plan but never the owner's cancellation
            assert not await installed(engine, owner, mission_id, plan(tool_node("root")),
                                       guard=NO_EXECUTION)
            assert await installed(engine, owner, mission_id, plan(tool_node("root", calls=2)))
            claim = await worker.claim(engine, await candidate(engine, mission_id),
                                       guard=GUARD, want=TOOL)
            assert claim is not None
            assert await worker.mark_started(engine, claim, guard=GUARD, timeout=10) is not None
            assignment_id = await scalar(engine, "SELECT id FROM colony_assignments "
                                                 "WHERE mission_id = :id", id=mission_id)
            await execute(engine, """
                INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key,
                    tool_id, arguments, status)
                VALUES (:mission, :id, :assignment, :key, 'fixture.light', '{}', 'proposed')
            """, mission=mission_id, id=uuid4(), assignment=assignment_id, key=uuid4())

            # case: the current owner cancels a started attempt, settling it once
            assert await worker.cancel(engine, owner_key=owner.key, mission_id=mission_id,
                                       session_token_hash=owner.session)
            stopped = await state(engine, mission_id)
            attempt, = stopped.attempts
            assert (attempt["status"], attempt["charged_tool_calls"]) == ("cancelled", 1)
            assert stopped.budget["reserved_tool_calls"] == 0
            assert stopped.budget["spent_tool_calls"] == 1
            assert assignment(stopped, 1, "root")["status"] == "cancelled"
            assert stopped.mission["status"] == "cancelled" and stopped.mission["finished"]
            assert stopped.mission["cancelled"]
            assert stopped.events[-1] == "mission_state"
            assert await scalar(engine, "SELECT status FROM colony_proposals WHERE mission_id = :id",
                                id=mission_id) == "cancelled"

            # case: a cancelled mission offers no candidate and refuses a claim
            assert await candidates(engine, mission_id) == ()
            assert await worker.claim(engine, await fabricated(engine, mission_id, "root"),
                                      guard=GUARD, want=TOOL) is None
            assert await scalar(engine, "SELECT reserved_tool_calls FROM colony_budgets "
                                        "WHERE mission_id = :id", id=mission_id) == 0

            # case: a terminal mission cannot be cancelled again
            assert not await worker.cancel(engine, owner_key=owner.key, mission_id=mission_id,
                                           session_token_hash=owner.session)

    asyncio.run(case())


@requires_database
def test_cancel_refuses_a_revoked_session_and_another_owner(colony_database):
    async def case():
        async with database(colony_database) as engines:
            engine, = engines
            owner, rival = await principals(engine, 2)
            mission_id = await admitted(engine, owner)
            assert mission_id is not None
            assert await installed(engine, owner, mission_id, plan(tool_node("root")))

            # case: a revoked session cannot cancel
            await revoke(engine, owner)
            assert not await worker.cancel(engine, owner_key=owner.key, mission_id=mission_id,
                                           session_token_hash=owner.session)
            assert not (await state(engine, mission_id)).mission["cancelled"]
            await revive(engine, owner)

            # case: another owner cannot cancel this mission
            assert not await worker.cancel(engine, owner_key=rival.key, mission_id=mission_id,
                                           session_token_hash=rival.session)
            # case: no session at all cannot cancel
            assert not await worker.cancel(engine, owner_key=owner.key, mission_id=mission_id,
                                           session_token_hash=uuid4().hex * 2)
            untouched = await state(engine, mission_id)
            assert not untouched.mission["cancelled"]
            assert assignment(untouched, 1, "root")["status"] == "ready"

            # case: the current owner can, with the plan cancelled and no attempt left
            assert await worker.cancel(engine, owner_key=owner.key, mission_id=mission_id,
                                       session_token_hash=owner.session)
            cancelled = await state(engine, mission_id)
            assert cancelled.mission["status"] == "cancelled" and cancelled.mission["finished"]
            assert assignment(cancelled, 1, "root")["status"] == "cancelled"
            assert cancelled.attempts == [] and cancelled.budget["reserved_tool_calls"] == 0

    asyncio.run(case())


@requires_database
def test_claim_and_cancel_serialize_on_the_mission_row(colony_database):
    async def case():
        async with database(colony_database, 3) as engines:
            first, second, third = engines
            owner, = await principals(first)
            mission_id = await admitted(first, owner)
            assert mission_id is not None
            assert await installed(first, owner, mission_id, plan(tool_node("root", calls=2)))
            item = await candidate(first, mission_id)

            # case: a held mission row makes both the claim and the cancellation skip it
            async with third.connect() as conn:
                async with conn.begin():
                    await conn.execute(text("SELECT 1 FROM colony_missions WHERE id = :id FOR UPDATE"),
                                       {"id": mission_id})
                    assert await asyncio.wait_for(worker.claim(
                        first, item, guard=GUARD, want=TOOL,
                    ), 2) is None
                    assert await asyncio.wait_for(worker.cancel(
                        second, owner_key=owner.key, mission_id=mission_id,
                        session_token_hash=owner.session,
                    ), 2) is False
            untouched = await state(first, mission_id)
            assert untouched.attempts == [] and untouched.budget["reserved_tool_calls"] == 0
            assert not untouched.mission["cancelled"]

            # case: the claim and the cancellation serialize on the same row
            claimed, cancelled = await asyncio.gather(
                worker.claim(second, item, guard=GUARD, want=TOOL),
                worker.cancel(third, owner_key=owner.key, mission_id=mission_id,
                              session_token_hash=owner.session),
            )
            assert claimed is not None or cancelled, "neither the claim nor the cancellation took the row"
            if cancelled:
                assert claimed is None
                after = await state(first, mission_id)
                assert after.mission["status"] == "cancelled"
                assert after.attempts == [] and after.budget["reserved_tool_calls"] == 0
            else:
                assert claimed is not None
                after = await state(first, mission_id)
                assert after.attempts[0]["status"] == "running"
                assert after.budget["reserved_tool_calls"] == 1
                # case: a later cancellation settles the claimed attempt instead of orphaning it
                assert await worker.cancel(third, owner_key=owner.key, mission_id=mission_id,
                                           session_token_hash=owner.session)
                settled = await state(first, mission_id)
                assert (settled.attempts[0]["status"],
                        settled.attempts[0]["charged_tool_calls"]) == ("cancelled", 0)
                assert settled.budget["reserved_tool_calls"] == 0
                assert settled.budget["spent_tool_calls"] == 0
                assert settled.mission["status"] == "cancelled"

    asyncio.run(case())
