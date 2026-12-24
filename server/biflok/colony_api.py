"""Additive, owner-scoped console projections for the colony (SOL-19)."""

from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import Select, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from . import auth
from .admin import User
from .colony import traces, worker
from .colony.schema import (
    MISSION_TERMINAL, AssignmentRole, AssignmentStatus, MissionMode, MissionStatus, OriginChannel,
    ProposalStatus, colony_assignments, colony_attempts, colony_budgets, colony_dependencies, colony_findings,
    colony_missions, colony_proposals,
)

router = APIRouter(prefix="/admin/api/colony", tags=["Colony console"])
_NO_STORE = {"Cache-Control": "no-store"}
_ACTIVE = ("running", "awaiting_approval")


class ColonyAccess(BaseModel):
    colony: bool
    missions: bool
    capacity: bool


class MissionSummary(BaseModel):
    id: UUID
    mode: MissionMode
    status: MissionStatus
    goal: str | None
    persona_id: str
    origin_channel: OriginChannel
    created_at: AwareDatetime
    updated_at: AwareDatetime
    deadline_at: AwareDatetime
    finished_at: AwareDatetime | None


class MissionPage(BaseModel):
    collected_at: AwareDatetime
    items: list[MissionSummary]
    next_cursor: str | None


class MissionBudget(BaseModel):
    max_model_calls: int
    max_tool_calls: int
    max_output_tokens: int
    spent_model_calls: int
    spent_tool_calls: int
    spent_output_tokens: int
    reserved_model_calls: int
    reserved_tool_calls: int
    reserved_output_tokens: int


class AssignmentView(BaseModel):
    id: UUID
    role: AssignmentRole
    capability: str
    objective: str
    required: bool
    status: AssignmentStatus
    ready_at: AwareDatetime | None
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None


class DependencyView(BaseModel):
    assignment_id: UUID
    needs_id: UUID


class FindingView(BaseModel):
    id: UUID
    assignment_id: UUID
    summary: str
    source: Literal["public_search", "public_fetch"]
    created_at: AwareDatetime


class ProposalView(BaseModel):
    id: UUID
    assignment_id: UUID
    status: ProposalStatus


class MissionDetail(BaseModel):
    collected_at: AwareDatetime
    mission: MissionSummary
    result_summary: str | None
    budget: MissionBudget
    assignments: list[AssignmentView]
    dependencies: list[DependencyView]
    findings: list[FindingView]
    proposals: list[ProposalView]
    can_cancel: bool
    can_retry: bool
    trace_id: int | None


class PoolView(BaseModel):
    pool: str
    capacity: int
    used: int
    foreground: int
    background: int
    queued: int
    quarantined: int
    state: Literal["idle", "busy", "degraded", "offline"]


class SlotView(BaseModel):
    mission_id: UUID
    assignment_id: UUID
    role: AssignmentRole
    capability: str
    started_at: AwareDatetime
    pool: str | None
    trace_id: int | None


class ColonySlots(BaseModel):
    collected_at: AwareDatetime
    pools: list[PoolView] | None
    assignments: list[SlotView]


class ColonyOverview(BaseModel):
    collected_at: AwareDatetime
    queued: int | None
    active: int | None
    recent_missions: list[MissionSummary]
    pools: list[PoolView] | None


@dataclass(frozen=True)
class _Access:
    owner: str | None
    capacity: bool

    def flags(self) -> ColonyAccess:
        return ColonyAccess(
            colony=self.capacity or self.owner is not None, missions=self.owner is not None, capacity=self.capacity,
        )


def _missing() -> HTTPException:
    return HTTPException(404, "Colony resource not found", headers=_NO_STORE)


@asynccontextmanager
async def _snapshot(request: Request, response: Response) -> AsyncIterator[AsyncConnection]:
    response.headers.update(_NO_STORE)
    async with request.app.state.db.begin() as conn:
        await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        yield conn


async def _access(conn: AsyncConnection, request: Request, user: dict) -> _Access:
    # Resolve console linkage and its role in the same snapshot used for the projection.
    # An administrator without a verified adult link still has the operational pool view.
    if not request.app.state.settings.colony_ui:
        return _Access(None, False)
    cookie = auth.session_token(request)
    row = (await conn.execute(text("""
        SELECT u.role, p.key
        FROM admin_sessions s JOIN local_users u ON u.username = s.username
        LEFT JOIN person_identities i ON i.kind = 'console_user'
            AND i.trust = 'verified' AND i.value = u.username
        LEFT JOIN people p ON p.key = i.person_key AND p.enabled AND p.kind = 'adult'
        WHERE s.token_hash = :token AND s.username = :username AND s.expires_at > now()
    """), {"token": auth.digest(cookie), "username": user["username"]})).mappings().one_or_none()
    if row is None:
        return _Access(None, False)
    return _Access(row["key"], row["role"] == "admin")


def _owner(access: _Access) -> str:
    if access.owner is None:
        raise _missing()
    return access.owner


async def _now(conn: AsyncConnection) -> datetime:
    return (await conn.execute(text("SELECT transaction_timestamp()"))).scalar_one()


def _mission_list(owner: str) -> Select:
    return (select(*(colony_missions.c[name] for name in MissionSummary.model_fields))
            .where(colony_missions.c.owner_key == owner)
            .order_by(colony_missions.c.created_at.desc(), colony_missions.c.id.desc()))


def _encode_cursor(item: MissionSummary) -> str:
    return urlsafe_b64encode(json.dumps([item.created_at.isoformat(), str(item.id)]).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        payload = b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        values = json.loads(payload)
        if not isinstance(values, list) or len(values) != 2 or not all(isinstance(v, str) for v in values):
            raise ValueError
        stamp, identifier = datetime.fromisoformat(values[0]), UUID(values[1])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError
        return stamp, identifier
    except (ValueError, Base64Error, OverflowError):
        raise HTTPException(422, "Invalid colony cursor", headers=_NO_STORE) from None


async def _mine(conn: AsyncConnection, statement: Select) -> list[MissionSummary]:
    return [MissionSummary.model_validate(row) for row in (await conn.execute(statement)).mappings()]


async def _pools(conn: AsyncConnection) -> list[PoolView]:
    rows = (await conn.execute(text("""
        WITH counts AS (
            SELECT pool_key, capacity,
                count(token) FILTER (WHERE is_active) AS used,
                count(token) FILTER (WHERE is_active AND lane = 'foreground') AS foreground,
                count(token) FILTER (WHERE is_active AND lane = 'background') AS background,
                count(token) FILTER (WHERE state = 'waiting' AND expires_at > now()
                    AND ticket_revision = pool_revision) AS queued,
                count(token) FILTER (WHERE state = 'quarantined'
                    OR (state = 'sent' AND expires_at <= now())) AS quarantined
            FROM (
                SELECT p.pool_key, p.capacity, p.revision AS pool_revision,
                    t.revision AS ticket_revision, t.token, t.lane, t.state, t.expires_at,
                    t.state IN ('sent', 'quarantined')
                    OR (t.state = 'granted' AND t.expires_at > now() AND t.revision = p.revision) AS is_active
                FROM colony_capacity_pools p LEFT JOIN colony_capacity_tickets t USING (pool_key)
            ) tickets GROUP BY pool_key, capacity
        )
        SELECT pool_key AS pool, capacity, used, foreground, background, queued, quarantined,
            CASE WHEN capacity = 0 THEN 'offline'
                 WHEN quarantined > 0 OR used > capacity THEN 'degraded'
                 WHEN used > 0 OR queued > 0 THEN 'busy' ELSE 'idle' END AS state
        FROM counts ORDER BY pool_key LIMIT 32
    """))).mappings()
    return [PoolView.model_validate(row) for row in rows]


@router.get("/access")
async def access(request: Request, response: Response, user: User) -> ColonyAccess:
    async with _snapshot(request, response) as conn:
        return (await _access(conn, request, user)).flags()


@router.get("/overview")
async def overview(request: Request, response: Response, user: User) -> ColonyOverview:
    async with _snapshot(request, response) as conn:
        permissions = await _access(conn, request, user)
        if not permissions.flags().colony:
            raise _missing()
        queued = active = None
        recent = []
        if permissions.owner is not None:
            queued, active = (await conn.execute(text("""
                SELECT count(*) FILTER (WHERE status = 'queued'),
                    count(*) FILTER (WHERE status IN ('running', 'awaiting_approval'))
                FROM colony_missions WHERE owner_key = :owner
            """), {"owner": permissions.owner})).one()
            recent = await _mine(conn, _mission_list(permissions.owner).limit(5))
        return ColonyOverview(
            collected_at=await _now(conn), queued=queued, active=active, recent_missions=recent,
            pools=await _pools(conn) if permissions.capacity else None,
        )


@router.get("/slots")
async def slots(request: Request, response: Response, user: User) -> ColonySlots:
    async with _snapshot(request, response) as conn:
        permissions = await _access(conn, request, user)
        if not permissions.flags().colony:
            raise _missing()
        own = []
        if permissions.owner is not None:
            rows = (await conn.execute(text(f"""
                SELECT a.mission_id, a.id AS assignment_id, a.role, a.capability,
                    t.started_at, CASE WHEN :capacity THEN t.endpoint_label ELSE NULL END AS pool,
                    CASE WHEN :capacity THEN (
                        SELECT v.id FROM turns v WHERE {traces.validated_origin()}
                    ) END AS trace_id
                FROM colony_attempts t JOIN colony_assignments a
                    ON a.mission_id = t.mission_id AND a.id = t.assignment_id
                JOIN colony_missions m ON m.id = a.mission_id AND m.plan_version = a.plan_version
                WHERE m.owner_key = :owner AND m.mode = 'read_only' AND m.status = 'running'
                    AND m.cancel_requested_at IS NULL AND m.deadline_at > now()
                    AND a.status = 'running' AND t.status = 'running' AND t.lease_until > now()
                ORDER BY t.started_at DESC, a.mission_id, a.id LIMIT 16
            """), {"owner": permissions.owner, "capacity": permissions.capacity})).mappings()
            own = [SlotView.model_validate(row) for row in rows]
        return ColonySlots(
            collected_at=await _now(conn), pools=await _pools(conn) if permissions.capacity else None,
            assignments=own,
        )


@router.get("/missions")
async def missions(
    request: Request, response: Response, user: User,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(min_length=1, max_length=192)] = None,
    status: MissionStatus | None = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
) -> MissionPage:
    async with _snapshot(request, response) as conn:
        owner = _owner(await _access(conn, request, user))
        statement = _mission_list(owner)
        if key := _decode_cursor(cursor):
            statement = statement.where(tuple_(colony_missions.c.created_at, colony_missions.c.id) < key)
        if status is not None:
            statement = statement.where(colony_missions.c.status == status)
        if q and (term := q.strip()):
            statement = statement.where(colony_missions.c.goal.icontains(term, autoescape=True))
        items = await _mine(conn, statement.limit(limit + 1))
        return MissionPage(
            collected_at=await _now(conn), items=items[:limit],
            next_cursor=_encode_cursor(items[limit - 1]) if len(items) > limit else None,
        )


async def _mission_row(conn: AsyncConnection, owner: str, mission_id: UUID):
    row = (await conn.execute(select(
        *(colony_missions.c[name] for name in MissionSummary.model_fields),
        colony_missions.c.result_summary, colony_missions.c.plan_version, colony_missions.c.cancel_requested_at,
    ).where(colony_missions.c.owner_key == owner, colony_missions.c.id == mission_id))).mappings().one_or_none()
    if row is None:
        raise _missing()
    return row


def _cancellable(row, now: datetime) -> bool:
    return (
        row["mode"] == "read_only" and row["status"] not in MISSION_TERMINAL
        and row["cancel_requested_at"] is None and row["deadline_at"] > now
    )


@router.get("/missions/{mission_id}")
async def mission(request: Request, response: Response, user: User, mission_id: UUID) -> MissionDetail:
    async with _snapshot(request, response) as conn:
        permissions = await _access(conn, request, user)
        owner = _owner(permissions)
        row = await _mission_row(conn, owner, mission_id)
        now = await _now(conn)
        # The numeric turn link is the administrator's own mission only, and only while the
        # retained turn still confirms this owner as its origin (SOL-20). A Basic account reads
        # the redacted trace route instead and never the old admin-only turn link.
        origin = await traces.read_origin(conn, mission_id=mission_id, owner_key=owner) \
            if permissions.capacity else None
        current_plan = (
            colony_assignments.c.mission_id == mission_id, colony_assignments.c.plan_version == row["plan_version"],
        )
        assignments = (await conn.execute(
            select(*(colony_assignments.c[name] for name in AssignmentView.model_fields))
            .where(*current_plan).order_by(colony_assignments.c.created_at, colony_assignments.c.id).limit(8)
        )).mappings().all()
        current_ids = [item["id"] for item in assignments]
        dependencies = (await conn.execute(select(
            colony_dependencies.c.assignment_id, colony_dependencies.c.needs_id,
        ).where(
            colony_dependencies.c.mission_id == mission_id,
            colony_dependencies.c.assignment_id.in_(current_ids), colony_dependencies.c.needs_id.in_(current_ids),
        ).order_by(colony_dependencies.c.assignment_id, colony_dependencies.c.needs_id))).mappings()
        source = colony_findings.c.provenance["kind"].astext
        findings = (await conn.execute(select(
            colony_findings.c.id, colony_findings.c.assignment_id, colony_findings.c.summary,
            source.label("source"), colony_findings.c.created_at,
        ).join(colony_attempts, (
            (colony_attempts.c.mission_id == colony_findings.c.mission_id)
            & (colony_attempts.c.assignment_id == colony_findings.c.assignment_id)
            & (colony_attempts.c.attempt_no == colony_findings.c.attempt_no)
        )).where(
            colony_findings.c.mission_id == mission_id, colony_findings.c.assignment_id.in_(current_ids),
            colony_attempts.c.status == "succeeded", source.in_(("public_search", "public_fetch")),
        ).order_by(colony_findings.c.created_at, colony_findings.c.id).limit(64))).mappings()
        proposals = (await conn.execute(select(*(colony_proposals.c[name] for name in ProposalView.model_fields))
            .where(colony_proposals.c.mission_id == mission_id, colony_proposals.c.assignment_id.in_(current_ids))
            .order_by(colony_proposals.c.created_at, colony_proposals.c.id).limit(64))).mappings()
        budget = (await conn.execute(select(*(colony_budgets.c[name] for name in MissionBudget.model_fields))
            .where(colony_budgets.c.mission_id == mission_id))).mappings().one()
        return MissionDetail(
            collected_at=now, mission=MissionSummary.model_validate(row), result_summary=row["result_summary"],
            budget=MissionBudget.model_validate(budget), assignments=[AssignmentView.model_validate(a) for a in assignments],
            dependencies=[DependencyView.model_validate(d) for d in dependencies],
            findings=[FindingView.model_validate(f) for f in findings],
            proposals=[ProposalView.model_validate(p) for p in proposals],
            can_cancel=_cancellable(row, now), can_retry=False,
            trace_id=None if origin is None else origin.trace_id,
        )


@router.get("/missions/{mission_id}/trace")
async def mission_trace(
    request: Request, response: Response, user: User, mission_id: UUID,
) -> traces.MissionTrace:
    """One owned mission's redacted hierarchy: its root, current plan and recorded attempts (SOL-20).

    The owner is always the current verified console person — a linked administrator reads their
    own mission exactly like a linked Basic account, and neither role widens the owner. A
    nonexistent mission and somebody else's answer with the same 404.
    """
    async with _snapshot(request, response) as conn:
        owner = _owner(await _access(conn, request, user))
        trace = await traces.read_mission_trace(conn, mission_id=mission_id, owner_key=owner)
    if trace is None:
        raise _missing()
    return trace


@router.post("/missions/{mission_id}/cancel")
async def cancel(request: Request, response: Response, user: User, mission_id: UUID) -> MissionSummary:
    async with _snapshot(request, response) as conn:
        owner = _owner(await _access(conn, request, user))
        before = await _mission_row(conn, owner, mission_id)
        if before["status"] == "cancelled" or before["cancel_requested_at"] is not None:
            return MissionSummary.model_validate(before)
        if not _cancellable(before, await _now(conn)):
            raise HTTPException(409, "Mission cannot be cancelled", headers=_NO_STORE)
    accepted = await worker.cancel(
        request.app.state.db, owner_key=owner, mission_id=mission_id,
        session_token_hash=auth.digest(auth.session_token(request)),
    )
    async with _snapshot(request, response) as conn:
        current_owner = _owner(await _access(conn, request, user))
        if current_owner != owner:
            raise _missing()
        after = await _mission_row(conn, current_owner, mission_id)
        if not accepted and after["status"] != "cancelled" and after["cancel_requested_at"] is None:
            raise HTTPException(409, "Mission cannot be cancelled", headers=_NO_STORE)
        return MissionSummary.model_validate(after)
