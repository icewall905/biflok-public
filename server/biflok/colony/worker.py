"""Transactional colony plan, claim and recovery entry points (SOL-17)."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
import json
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import budget, scheduler
from .. import usage
from .dag import validate_plan
from .planner_schema import PlanSpec
from .schema import (
    ASSIGNMENT_TERMINAL, MISSION_TERMINAL, AssignmentRole, AssignmentStatus,
    MissionStatus, Provenance, Text2000, colony_assignments, colony_attempts, colony_budgets,
    colony_dependencies, colony_events, colony_findings, colony_missions, colony_proposals, MissionCreate, BudgetLimits,
)
from .state import assignment_readiness, mission_completion, retry_ready_at
from .repository import MissionRequestConflict, create_mission
from .policy import DataClass

LEASE = timedelta(seconds=15)
HEARTBEAT_SECONDS = 5
CANDIDATE_LIMIT = 16
MAX_MISSIONS = 64
MAX_OWNER_MISSIONS = 2
_ADMISSION_LOCK = 1831419701
_ACTIVE = ("queued", "running")
_CAPABILITIES = {
    "public_search": "scout", "public_fetch": "scout",
    "summarize_evidence": "worker", "verify_evidence": "verifier",
}
_TOOL_ONLY = {"public_search": "web_search", "public_fetch": "web.fetch"}
Failure = Literal["transient", "invalid_result", "policy_denied", "budget_exhausted"]
Settlement = Literal["succeeded", "failed", "expired", "cancelled"]


@dataclass(frozen=True)
class Guard:
    """Trusted, freshly resolved capability and flag snapshot. Never model input."""

    planning: bool
    execution: bool
    allowed: Mapping[str, Set[AssignmentRole]]
    model_pools: Mapping[str, Set[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Candidate:
    owner_key: str
    mission_id: UUID
    assignment_id: UUID
    mission_created_at: datetime
    priority: int
    ready_at: datetime

    def queue_assignment(self) -> scheduler.QueueAssignment:
        return scheduler.QueueAssignment(
            self.mission_id, self.assignment_id, self.mission_created_at, self.priority, self.ready_at,
        )


@dataclass(frozen=True)
class Claim:
    owner_key: str
    mission_id: UUID
    assignment_id: UUID
    attempt_no: int
    token: UUID
    lease_until: datetime
    slot: scheduler.Ticket | None
    allowance: budget.BudgetAmounts


class Finding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    summary: Text2000
    provenance: Provenance


class BudgetInvariantError(RuntimeError):
    """The aggregate counters disagree with the durable set of holds."""


def _session_ref(token_hash: str) -> bytes:
    return sha256(("colony-session-v1:" + token_hash).encode("ascii")).digest()


async def _now(conn: AsyncConnection) -> datetime:
    return (await conn.execute(text("SELECT clock_timestamp()"))).scalar_one()


async def _lock_mission(conn: AsyncConnection, *, owner: str, mission: UUID) -> RowMapping | None:
    # Serialize claims for the same owner across missions. Person deletion and all
    # other lifecycle operations take this row before a mission.
    held = await conn.scalar(text("""
        SELECT key FROM people WHERE key = :owner FOR NO KEY UPDATE SKIP LOCKED
    """), {"owner": owner})
    if not held:
        return None
    return (await conn.execute(select(colony_missions).where(
        colony_missions.c.id == mission, colony_missions.c.owner_key == owner,
    ).with_for_update(skip_locked=True))).mappings().one_or_none()


async def _lock_assignment(conn: AsyncConnection, mission: UUID, assignment: UUID) -> RowMapping | None:
    return (await conn.execute(select(colony_assignments).where(
        colony_assignments.c.mission_id == mission, colony_assignments.c.id == assignment,
    ).with_for_update(skip_locked=True))).mappings().one_or_none()


async def _origin_current(conn: AsyncConnection, owner: str, session_ref: bytes | None, now: datetime) -> bool:
    if session_ref is None:
        return False
    return bool(await conn.scalar(text("""
        SELECT true FROM admin_sessions AS s
        JOIN person_identities AS i ON i.kind = 'console_user' AND i.value = s.username
        JOIN people AS p ON p.key = i.person_key
        WHERE p.key = :owner AND p.enabled AND p.kind = 'adult' AND i.trust = 'verified'
          AND s.expires_at > :now
          AND sha256(convert_to('colony-session-v1:' || s.token_hash, 'UTF8')) = :ref
        FOR SHARE OF s, i SKIP LOCKED
    """), {"owner": owner, "now": now, "ref": session_ref}))


def _allows(guard: Guard, role: str, capability: str) -> bool:
    return (
        guard.planning and guard.execution and _CAPABILITIES.get(capability) == role
        and role in guard.allowed.get(capability, ())
    )


def _in_scope(mission: RowMapping, capability: str) -> bool:
    tool = _TOOL_ONLY.get(capability)
    if tool is None:
        return True
    scope = mission["scope"]
    if isinstance(scope, str):
        scope = json.loads(scope)
    return tool in scope.get("tool_ids", ())


def _active(mission: RowMapping, now: datetime) -> bool:
    return (
        mission["mode"] == "read_only" and mission["origin_channel"] == "web"
        and mission["initiator_trust"] == "verified" and mission["status"] in _ACTIVE
        and mission["cancel_requested_at"] is None and mission["deadline_at"] > now
    )


async def _event(
    conn: AsyncConnection, mission: UUID, kind: str, *, assignment: UUID | None = None, **details: str | int,
) -> None:
    await conn.execute(insert(colony_events).values(
        mission_id=mission, assignment_id=assignment, kind=kind, details=details,
    ))


async def _budget(conn: AsyncConnection, mission: Mapping[str, Any]) -> budget.BudgetState:
    values = (await conn.execute(select(colony_budgets).where(
        colony_budgets.c.mission_id == mission["id"],
    ).with_for_update())).mappings().one()
    attempts = (await conn.execute(select(colony_attempts).where(
        colony_attempts.c.mission_id == mission["id"], colony_attempts.c.status == "running",
    ))).mappings()
    # A shorter mission deadline can end the work, but cannot invalidate a hold
    # already granted under a later lease. Only admission uses the current deadline.
    holds = tuple(budget.Reservation(
        row["lease_token"], _amounts(row, "reserved"), row["started_at"],
        max(mission["deadline_at"], row["lease_until"]),
    ) for row in attempts)
    counters = {f"{prefix}_{name}": values[f"{prefix}_{name}"]
                for name in budget.DIMENSIONS for prefix in ("max", "reserved", "spent")}
    state = budget.BudgetState(**counters, reservations=holds)
    if any(sum(hold.amount(name) for hold in holds) != state.held(name) for name in budget.DIMENSIONS):
        raise BudgetInvariantError("Colony budget hold mismatch")
    return state


def _amounts(row: RowMapping, prefix: str) -> budget.BudgetAmounts:
    return budget.BudgetAmounts(**{name: row[f"{prefix}_{name}"] for name in budget.DIMENSIONS})


async def _store_budget(conn: AsyncConnection, mission: UUID, state: budget.BudgetState, now: datetime) -> None:
    counters = {f"{prefix}_{name}": count(name) for name in budget.DIMENSIONS
                for prefix, count in (("reserved", state.held), ("spent", state.spent))}
    await conn.execute(update(colony_budgets).where(colony_budgets.c.mission_id == mission).values(
        updated_at=now, **counters,
    ))


async def admit(
    engine: AsyncEngine, *, owner_key: str, session_token_hash: str, request_key: UUID,
    request_hash: bytes, mission: MissionCreate, limits: BudgetLimits, data_class: DataClass, guard: Guard,
) -> UUID | None:
    """Admit an explicitly public executable request from a trusted console caller."""
    if (mission.mode != "read_only" or mission.initiator_trust != "verified" or mission.origin_channel != "web"
            or data_class != "public" or not guard.planning or not guard.execution or len(request_hash) != 32):
        return None
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ADMISSION_LOCK})
        owner = await conn.scalar(text("""
            SELECT key FROM people WHERE key = :owner AND enabled AND kind = 'adult'
            FOR NO KEY UPDATE SKIP LOCKED
        """), {"owner": owner_key})
        now = await _now(conn)
        ref = _session_ref(session_token_hash)
        if not owner or not await _origin_current(conn, owner_key, ref, now):
            return None
        existing = (await conn.execute(text("""
            SELECT id, request_hash, origin_session_ref, mode FROM colony_missions
            WHERE owner_key = :owner AND request_key = :key
        """), {"owner": owner_key, "key": request_key})).mappings().one_or_none()
        if existing is not None:
            if existing["request_hash"] != request_hash or existing["mode"] != "read_only":
                raise MissionRequestConflict("This request key already belongs to a different mission")
            return existing["id"] if existing["origin_session_ref"] == ref else None
        counts = (await conn.execute(text("""
            SELECT count(*) AS total, count(*) FILTER (WHERE owner_key = :owner) AS own
            FROM colony_missions WHERE mode = 'read_only' AND status IN ('queued', 'running', 'awaiting_approval')
        """), {"owner": owner_key})).one()
        if counts.total >= MAX_MISSIONS or counts.own >= MAX_OWNER_MISSIONS or mission.deadline_at <= now:
            return None
        record, created = await create_mission(
            conn, owner_key=owner_key, request_key=request_key, request_hash=request_hash, mission=mission, limits=limits,
        )
        if not created:
            return None
        await conn.execute(update(colony_missions).where(colony_missions.c.id == record.id).values(
            origin_session_ref=ref,
        ))
        return record.id


async def install_plan(
    engine: AsyncEngine, *, owner_key: str, mission_id: UUID, session_token_hash: str,
    plan: PlanSpec, guard: Guard,
) -> bool:
    """Install a verified explicit public plan. Caller has authenticated and classified its input."""
    async with engine.begin() as conn:
        mission = await _lock_mission(conn, owner=owner_key, mission=mission_id)
        now = await _now(conn)
        if mission is None or mission["status"] != "queued" or not _active(mission, now):
            return False
        ref = _session_ref(session_token_hash)
        if mission["origin_session_ref"] != ref or not await _origin_current(conn, owner_key, ref, now):
            return False
        version = mission["plan_version"] + 1
        if version > 2 or await conn.scalar(text("""
            SELECT true FROM colony_attempts WHERE mission_id = :id LIMIT 1
        """), {"id": mission_id}):
            return False
        if not guard.planning or not guard.execution:
            return False
        available = await _budget(conn, mission)
        per_capability = {capability: frozenset({cast(AssignmentRole, role)})
                          for capability, role in _CAPABILITIES.items() if _allows(guard, role, capability) and _in_scope(mission, capability)}
        nodes = validate_plan(plan, allowed=per_capability, available=budget.BudgetAmounts(
            **{name: budget.remaining(available, name) for name in budget.DIMENSIONS},
        ))
        ids = {node.key: uuid4() for node in nodes}
        if version == 2:
            await conn.execute(update(colony_assignments).where(
                colony_assignments.c.mission_id == mission_id, colony_assignments.c.plan_version == 1,
                colony_assignments.c.status.in_(("queued", "ready")),
            ).values(status="cancelled", finished_at=now, updated_at=now))
        await conn.execute(insert(colony_assignments), [
            dict(mission_id=mission_id, id=ids[node.key], plan_version=version, node_key=node.key,
                 role=node.role, capability=node.capability, objective=node.objective, required=node.required,
                 status="queued" if node.needs else "ready", ready_at=None if node.needs else now,
                 **{f"max_{name}": node.budget.to_amounts().amount(name) for name in budget.DIMENSIONS})
            for node in nodes
        ])
        edges = [dict(mission_id=mission_id, assignment_id=ids[node.key], needs_id=ids[need])
                 for node in nodes for need in node.needs]
        if edges:
            await conn.execute(insert(colony_dependencies), edges)
        await conn.execute(update(colony_missions).where(colony_missions.c.id == mission_id).values(
            plan_version=version, origin_session_ref=ref, updated_at=now,
        ))
        await _event(conn, mission_id, "plan_installed", plan_version=version)
        return True


async def ready_candidates(engine: AsyncEngine) -> tuple[Candidate, ...]:
    """Advisory bounded scan. A candidate grants neither identity nor capacity."""
    async with engine.connect() as conn:
        rows = (await conn.execute(text("""
            SELECT m.owner_key, m.id AS mission_id, a.id AS assignment_id,
                m.created_at AS mission_created_at, a.priority, a.ready_at
            FROM colony_assignments AS a JOIN colony_missions AS m ON m.id = a.mission_id
            JOIN people AS p ON p.key = m.owner_key
            WHERE p.enabled AND p.kind = 'adult' AND m.mode = 'read_only'
              AND m.status IN ('queued', 'running') AND m.cancel_requested_at IS NULL
              AND m.deadline_at > clock_timestamp() AND a.plan_version = m.plan_version
              AND a.status IN ('ready', 'retryable') AND a.ready_at <= clock_timestamp()
              AND NOT EXISTS (
                  SELECT 1 FROM colony_attempts AS t JOIN colony_missions AS busy ON busy.id = t.mission_id
                  WHERE busy.owner_key = m.owner_key AND t.status = 'running'
              )
            ORDER BY a.priority, a.ready_at, m.id, a.id LIMIT :count
        """), {"count": CANDIDATE_LIMIT})).mappings()
        return tuple(Candidate(**row) for row in rows)


async def claim(
    engine: AsyncEngine, candidate: Candidate, *, guard: Guard, want: budget.BudgetAmounts,
    slot: scheduler.Ticket | None = None,
) -> Claim | None:
    """Claim one assignment and one durable budget hold in the same commit."""
    result = None
    try:
        async with engine.begin() as conn:
            pending = await _claim(conn, candidate, guard, want, slot)
        result = pending
        return result
    finally:
        if result is None and slot is not None:
            await scheduler.abandon_assignment(
                engine, slot, owner=candidate.owner_key, mission=candidate.mission_id,
                assignment=candidate.assignment_id,
            )


async def _claim(
    conn: AsyncConnection, candidate: Candidate, guard: Guard, want: budget.BudgetAmounts,
    slot: scheduler.Ticket | None,
) -> Claim | None:
    owner, mission_id, assignment_id = candidate.owner_key, candidate.mission_id, candidate.assignment_id
    grant = await scheduler.lock_grant(conn, slot) if slot else None
    if slot and (grant is None or grant["attempt_token"] is not None or (
        grant["owner_key"], grant["mission_id"], grant["assignment_id"],
    ) != (owner, mission_id, assignment_id)):
        return None
    mission = await _lock_mission(conn, owner=owner, mission=mission_id)
    if mission is None:
        return None
    assignment = await _lock_assignment(conn, mission_id, assignment_id)
    if assignment is None:
        return None
    now = await _now(conn)
    if (not _active(mission, now) or assignment["plan_version"] != mission["plan_version"]
            or assignment["status"] not in ("ready", "retryable") or assignment["ready_at"] is None
            or assignment["ready_at"] > now or (grant and grant["expires_at"] <= now)
            or not _allows(guard, assignment["role"], assignment["capability"])
            or not _in_scope(mission, assignment["capability"])
            or not await _origin_current(conn, owner, mission["origin_session_ref"], now)):
        return None
    model_work = assignment["capability"] not in _TOOL_ONLY
    if slot and assignment["capability"] not in guard.model_pools.get(slot.pool, ()):
        return None
    if model_work != bool(slot) or (model_work and (want.model_calls != 1 or want.tool_calls)) or (
        not model_work and (want.model_calls or want.output_tokens or want.tool_calls != 1)
    ):
        return None
    if await conn.scalar(text("""
        SELECT true FROM colony_dependencies d JOIN colony_assignments a
          ON a.id = d.needs_id AND a.mission_id = d.mission_id
        WHERE d.mission_id = :mission AND d.assignment_id = :assignment
          AND (a.status <> 'succeeded' OR a.plan_version <> :version) LIMIT 1
    """), {"mission": mission_id, "assignment": assignment_id, "version": mission["plan_version"]}):
        return None
    if await conn.scalar(text("""
        SELECT true FROM colony_attempts t JOIN colony_missions m ON m.id = t.mission_id
        WHERE t.status = 'running' AND m.owner_key = :owner LIMIT 1
    """), {"owner": owner}):
        return None
    previous = (await conn.execute(select(colony_attempts).where(
        colony_attempts.c.mission_id == mission_id, colony_attempts.c.assignment_id == assignment_id,
    ).order_by(colony_attempts.c.attempt_no))).mappings().all()
    number = (previous[-1]["attempt_no"] if previous else 0) + 1
    state = await _budget(conn, mission)
    allocated = _amounts(assignment, "max")
    fits = all(want.amount(name) <= allocated.amount(name) -
               sum(item[f"charged_{name}"] for item in previous) for name in budget.DIMENSIONS)
    shortage = any(want.amount(name) > budget.remaining(state, name) for name in budget.DIMENSIONS)
    if number > 3 or not fits or shortage:
        await _assignment_state(conn, assignment, "failed", now, failure="budget_exhausted")
        await _advance(conn, mission, now)
        return None
    token = uuid4()
    until = min(now + LEASE, mission["deadline_at"])
    held, _ = budget.reserve(state, want, deadline_at=mission["deadline_at"], now=now, reservation_id=token)
    await conn.execute(insert(colony_attempts).values(
        mission_id=mission_id, assignment_id=assignment_id, attempt_no=number, lease_token=token,
        lease_until=until, heartbeat_at=now, started_at=now, endpoint_label=slot.pool if slot else None,
        status="running", **{f"reserved_{name}": want.amount(name) for name in budget.DIMENSIONS},
    ))
    if slot:
        await conn.execute(text("""
            UPDATE colony_capacity_tickets SET attempt_token = :lease WHERE token = :slot
        """), {"lease": token, "slot": slot.token})
    await _store_budget(conn, mission_id, held, now)
    await _assignment_state(conn, assignment, "running", now)
    await conn.execute(update(colony_missions).where(colony_missions.c.id == mission_id).values(
        status="running", updated_at=now,
    ))
    await _event(conn, mission_id, "attempt_claimed", assignment=assignment_id, attempt=number)
    return Claim(owner, mission_id, assignment_id, number, token, until, slot, want)


async def _locked_attempt(
    conn: AsyncConnection, claim: Claim,
) -> tuple[RowMapping, RowMapping, RowMapping] | None:
    mission = await _lock_mission(conn, owner=claim.owner_key, mission=claim.mission_id)
    if mission is None:
        return None
    assignment = await _lock_assignment(conn, claim.mission_id, claim.assignment_id)
    if assignment is None or assignment["status"] != "running":
        return None
    attempt = (await conn.execute(select(colony_attempts).where(
        colony_attempts.c.mission_id == claim.mission_id, colony_attempts.c.assignment_id == claim.assignment_id,
        colony_attempts.c.attempt_no == claim.attempt_no, colony_attempts.c.lease_token == claim.token,
        colony_attempts.c.status == "running",
    ).with_for_update(skip_locked=True))).mappings().one_or_none()
    return (mission, assignment, attempt) if attempt is not None else None


async def _fence(
    conn: AsyncConnection, claim: Claim, guard: Guard,
) -> tuple[RowMapping, RowMapping, RowMapping, datetime] | None:
    rows = await _locked_attempt(conn, claim)
    if rows is None:
        return None
    mission, assignment, attempt = rows
    now = await _now(conn)
    if (not _active(mission, now) or assignment["plan_version"] != mission["plan_version"]
            or attempt["lease_until"] <= now or not _allows(guard, assignment["role"], assignment["capability"])
            or not _in_scope(mission, assignment["capability"])
            or (claim.slot is not None and assignment["capability"] not in guard.model_pools.get(claim.slot.pool, ()))
            or not await _origin_current(conn, claim.owner_key, mission["origin_session_ref"], now)):
        return None
    return mission, assignment, attempt, now


async def mark_started(
    engine: AsyncEngine, claim: Claim, *, guard: Guard, timeout: float,
) -> float | None:
    """Commit a work-start fence and return the maximum seconds available to the adapter."""
    if not 0 < timeout <= 120:
        raise ValueError("Invalid colony work timeout")
    async with engine.begin() as conn:
        grant = await scheduler.lock_grant(conn, claim.slot) if claim.slot else None
        if claim.slot and (grant is None or grant["attempt_token"] != claim.token):
            return None
        rows = await _fence(conn, claim, guard)
        if rows is None:
            return None
        mission, _, attempt, now = rows
        if attempt["work_started_at"] is not None or (grant and grant["expires_at"] <= now):
            return None
        if (attempt["endpoint_label"] is not None) != bool(claim.slot):
            return None
        deadline = min(mission["deadline_at"], attempt["lease_until"], now + timedelta(seconds=timeout))
        if claim.slot and grant:
            capacity = await conn.scalar(text("""
                SELECT capacity FROM colony_capacity_pools WHERE pool_key = :pool
            """), {"pool": claim.slot.pool})
            deadline = min(deadline, grant["expires_at"])
            if capacity == 1:
                deadline = min(deadline, now + timedelta(seconds=2))
            await conn.execute(text("""
                UPDATE colony_capacity_tickets SET state = 'sent', expires_at = :deadline
                WHERE token = :token
            """), {"token": claim.slot.token, "deadline": deadline})
        await conn.execute(update(colony_attempts).where(colony_attempts.c.lease_token == claim.token).values(
            work_started_at=now,
        ))
        return (deadline - now).total_seconds()


async def renew(engine: AsyncEngine, claim: Claim, *, guard: Guard) -> datetime | None:
    async with engine.begin() as conn:
        rows = await _fence(conn, claim, guard)
        if rows is None:
            return None
        mission, _, _, now = rows
        until = min(now + LEASE, mission["deadline_at"])
        await conn.execute(update(colony_attempts).where(colony_attempts.c.lease_token == claim.token).values(
            heartbeat_at=now, lease_until=until,
        ))
        return until


async def _assignment_state(
    conn: AsyncConnection, assignment: RowMapping, status: AssignmentStatus, now: datetime,
    *, failure: str | None = None, ready_at: datetime | None = None,
) -> None:
    await conn.execute(update(colony_assignments).where(
        colony_assignments.c.mission_id == assignment["mission_id"], colony_assignments.c.id == assignment["id"],
    ).values(status=status, updated_at=now, failure_code=failure,
             ready_at=ready_at if status == "retryable" else now if status == "ready" else None,
             finished_at=now if status in ASSIGNMENT_TERMINAL else None))
    await _event(conn, assignment["mission_id"], "assignment_state", assignment=assignment["id"], status=status)


async def _advance(conn: AsyncConnection, mission: Mapping[str, Any], now: datetime) -> None:
    mission_id = mission["id"]
    assignments = (await conn.execute(select(colony_assignments).where(
        colony_assignments.c.mission_id == mission_id, colony_assignments.c.plan_version == mission["plan_version"],
    ))).mappings().all()
    statuses: dict[UUID, AssignmentStatus] = {row["id"]: row["status"] for row in assignments}
    edges = (await conn.execute(select(colony_dependencies).where(
        colony_dependencies.c.mission_id == mission_id,
    ))).mappings().all()
    cancelled = mission["cancel_requested_at"] is not None
    expired = mission["deadline_at"] <= now
    # A validated plan is bounded and acyclic. Propagate through a chain in the same commit.
    for _ in assignments:
        changed = False
        for row in assignments:
            current = statuses[row["id"]]
            needs: list[AssignmentStatus] = [statuses.get(edge["needs_id"], "failed")
                                             for edge in edges if edge["assignment_id"] == row["id"]]
            decided = assignment_readiness(current, needs, cancelled=cancelled, expired=expired,
                                           retry_due=row["ready_at"] is not None and row["ready_at"] <= now)
            if decided != current:
                await _assignment_state(conn, row, decided, now)
                statuses[row["id"]] = decided
                changed = True
        if not changed:
            break
    usable = bool(await conn.scalar(text("""
        SELECT true FROM colony_findings f JOIN colony_attempts t
          ON t.mission_id = f.mission_id AND t.assignment_id = f.assignment_id AND t.attempt_no = f.attempt_no
        JOIN colony_assignments a ON a.mission_id = f.mission_id AND a.id = f.assignment_id
        WHERE f.mission_id = :mission AND a.plan_version = :version
          AND t.status = 'succeeded' AND a.status = 'succeeded' LIMIT 1
    """), {"mission": mission_id, "version": mission["plan_version"]}))
    status: MissionStatus = mission_completion(
        mission["status"], [(row["required"], statuses[row["id"]]) for row in assignments],
        cancelled=cancelled, expired=expired, has_usable_finding=usable,
    )
    if status != mission["status"]:
        await conn.execute(update(colony_missions).where(colony_missions.c.id == mission_id).values(
            status=status, updated_at=now, finished_at=now if status in MISSION_TERMINAL else None,
        ))
        await _event(conn, mission_id, "mission_state", status=status)


async def _settle(
    conn: AsyncConnection, mission: Mapping[str, Any], assignment: RowMapping, attempt: RowMapping,
    now: datetime, outcome: Settlement, *, reason: str | None = None,
    usage: budget.BudgetAmounts | None = None, retry: bool = False,
) -> None:
    state = await _budget(conn, mission)
    hold = next(item for item in state.reservations if item.reservation_id == attempt["lease_token"])
    settled = budget.settle(state, hold, started=attempt["work_started_at"] is not None, now=now, usage=usage)
    await _store_budget(conn, mission["id"], settled, now)
    await conn.execute(update(colony_attempts).where(colony_attempts.c.lease_token == attempt["lease_token"]).values(
        status=outcome, finished_at=now, failure_code=reason,
        **{f"charged_{name}": settled.spent(name) - state.spent(name) for name in budget.DIMENSIONS},
    ))
    ready = retry_ready_at(failed_attempt=attempt["attempt_no"], now=now, deadline_at=mission["deadline_at"]) if retry else None
    status: AssignmentStatus = (
        "succeeded" if outcome == "succeeded" else "cancelled" if outcome == "cancelled"
        else "retryable" if ready else "timed_out" if mission["deadline_at"] <= now else "failed"
    )
    await _assignment_state(conn, assignment, status, now, failure=reason, ready_at=ready)


async def complete(
    engine: AsyncEngine, claim: Claim, *, guard: Guard, usage: budget.BudgetAmounts | None = None,
    findings: tuple[Finding, ...] = (), failure: Failure | None = None,
) -> bool:
    """Accept only a live fenced completion and atomically settle its validated output."""
    if (len(findings) > 8 or (findings and failure is not None)
            or failure not in (None, "transient", "invalid_result", "policy_denied", "budget_exhausted")
            or any(item.provenance.kind not in ("public_search", "public_fetch") for item in findings)):
        raise ValueError("Invalid colony completion")
    async with engine.begin() as conn:
        rows = await _fence(conn, claim, guard)
        if rows is None:
            return False
        mission, assignment, attempt, now = rows
        if attempt["work_started_at"] is None:
            return False
        await _settle(conn, mission, assignment, attempt, now, "failed" if failure else "succeeded",
                      reason=failure, usage=usage, retry=failure == "transient")
        if findings:
            await conn.execute(insert(colony_findings), [
                dict(mission_id=claim.mission_id, assignment_id=claim.assignment_id,
                     attempt_no=claim.attempt_no, id=uuid4(), ordinal=ordinal,
                     summary=item.summary, provenance=item.provenance.model_dump(mode="json"))
                for ordinal, item in enumerate(findings, 1)
            ])
        await _advance(conn, mission, now)
        return True


async def _recover_mission(
    conn: AsyncConnection, mission: Mapping[str, Any], now: datetime,
) -> bool:
    mission_id = mission["id"]
    cancelled = mission["cancel_requested_at"] is not None
    expired = mission["deadline_at"] <= now
    origin = not (cancelled or expired) and await _origin_current(
        conn, mission["owner_key"], mission["origin_session_ref"], now,
    )
    attempts = (await conn.execute(select(colony_attempts).where(
        colony_attempts.c.mission_id == mission_id, colony_attempts.c.status == "running",
    ))).mappings().all()
    changed = False
    for attempt in attempts:
        if not cancelled and not expired and attempt["lease_until"] > now:
            continue
        assignment = await _lock_assignment(conn, mission_id, attempt["assignment_id"])
        if assignment is None:
            continue
        locked = await conn.scalar(select(colony_attempts.c.lease_token).where(
            colony_attempts.c.lease_token == attempt["lease_token"],
        ).with_for_update(skip_locked=True))
        if locked is None:
            continue
        await _settle(conn, mission, assignment, attempt, now, "cancelled" if cancelled else "expired",
                      reason="cancelled" if cancelled else "lease_expired", retry=origin)
        changed = True
    if cancelled or expired:
        await conn.execute(update(colony_proposals).where(
            colony_proposals.c.mission_id == mission_id, colony_proposals.c.ledger_id.is_(None),
            colony_proposals.c.status.in_(("proposed", "awaiting_approval")),
        ).values(status="cancelled", updated_at=now))
    if changed or cancelled or expired:
        await _advance(conn, mission, now)
    return changed or cancelled or expired


async def recover(engine: AsyncEngine) -> int:
    """Sweep a bounded batch of overdue missions or expired attempts without sending work."""
    async with engine.connect() as conn:
        rows = (await conn.execute(text("""
            SELECT m.id, m.owner_key FROM colony_missions m WHERE m.mode = 'read_only'
              AND m.status IN ('queued', 'running', 'awaiting_approval')
              AND (m.deadline_at <= clock_timestamp() OR m.cancel_requested_at IS NOT NULL OR EXISTS (
                    SELECT 1 FROM colony_attempts t WHERE t.mission_id = m.id AND t.status = 'running'
                      AND t.lease_until <= clock_timestamp()
                  ))
            ORDER BY m.deadline_at, m.id LIMIT :count
        """), {"count": CANDIDATE_LIMIT})).mappings().all()
    recovered = 0
    for row in rows:
        async with engine.begin() as conn:
            mission = await _lock_mission(conn, owner=row["owner_key"], mission=row["id"])
            if mission is not None and mission["status"] not in MISSION_TERMINAL:
                recovered += int(await _recover_mission(conn, mission, await _now(conn)))
    return recovered


async def cancel(
    engine: AsyncEngine, *, owner_key: str, mission_id: UUID, session_token_hash: str,
) -> bool:
    """Cancel an owned mission using a current private console session, even with flags off."""
    async with engine.begin() as conn:
        mission = await _lock_mission(conn, owner=owner_key, mission=mission_id)
        if mission is None or mission["mode"] != "read_only" or mission["status"] in MISSION_TERMINAL:
            return False
        now = await _now(conn)
        if not await _origin_current(conn, owner_key, _session_ref(session_token_hash), now):
            return False
        await conn.execute(update(colony_missions).where(colony_missions.c.id == mission_id).values(
            cancel_requested_at=mission["cancel_requested_at"] or now, updated_at=now,
        ))
        await _recover_mission(conn, dict(mission, cancel_requested_at=now), now)
        return True


@dataclass(frozen=True)
class ReadOnlyResult:
    """A trusted adapter's validated output and release evidence."""

    usage: budget.BudgetAmounts | None = None
    findings: tuple[Finding, ...] = ()
    failure: Failure | None = None
    provider_terminal: bool = False


async def run_attempt(
    engine: AsyncEngine, claim: Claim, *, guard_now: Callable[[], Guard], timeout: float,
    adapter: Callable[[budget.BudgetAmounts], Awaitable[ReadOnlyResult]],
) -> bool:
    """Run one fenced read-only adapter and account for its terminal response.

    The caller supplies the approved adapter and the trusted current guard factory.
    Uncertain returns are never evidence that provider capacity is free.
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    allowed = await mark_started(engine, claim, guard=guard_now(), timeout=timeout)
    if allowed is None:
        if claim.slot:
            # Leave any valid grant for another in-flight copy of this claim alone.
            await scheduler.sweep_pool(engine, pool=claim.slot.pool)
        return False

    slot_outcome: scheduler.SlotOutcome = "uncertain"
    try:
        try:
            deadline = started + allowed
            if loop.time() >= deadline:
                raise TimeoutError
            async with asyncio.timeout_at(deadline):
                with usage.scope("colony", claim.owner_key, f"mission:{claim.mission_id}", override=False):
                    result = await adapter(claim.allowance)
        except (TimeoutError, OSError):
            result = ReadOnlyResult(failure="transient", provider_terminal=False)
        if result.provider_terminal:
            slot_outcome = "terminal"
        elif result.failure is None:
            result = ReadOnlyResult(failure="invalid_result", provider_terminal=False)
        return await complete(engine, claim, guard=guard_now(), usage=result.usage,
                              findings=result.findings, failure=result.failure)
    finally:
        if claim.slot:
            await asyncio.shield(scheduler.finish(engine, claim.slot, outcome=slot_outcome))
