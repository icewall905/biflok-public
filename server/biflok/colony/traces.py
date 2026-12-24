"""One redacted trace of one mission: its root, its current plan and the attempts recorded (SOL-20).

The durable records already carry every lifecycle boundary a trace needs — when a mission was
admitted, when each assignment of its current plan was written, when each lease was granted and
when it finished — so nothing here stores a span, opens a stream or calls a provider. A read
projects those columns into a bounded hierarchy and drops everything else, and the trusted writer
of an originating turn links that turn to the mission it started.

Three models are the whole schema, and the console route and the future agent route both answer
with them, so a span means the same thing on either surface: a mission root (`mission:{id}`, from
`created_at`), one assignment per node of the mission's *current* plan (`assignment:{id}`, from
`created_at`, with its persisted role) and one attempt per lease (`attempt:{assignment_id}:{n}`,
from `started_at`). Only an attempt carries `work_started_at`, which keeps the moment the lease
was granted apart from the moment the adapter was actually used. A completed span's duration is
truncated to whole milliseconds and clamped at zero; an unfinished span has none.

What a span may say is a closed set. The status is the one the row persists, the reason is a
`failure_code` only while it is one of the six codes the worker writes, and nothing else is
projected at all: no goal, result summary, objective, finding text or reference, persona, owner
identifier, endpoint or model label, scope, request hash, event payload, proposal argument, raw
request or response, lease or auth token. A trace is metadata about persisted work, never a copy
of what the work contained.

Reads take the connection the caller owns and issue no `SET`, take no lock and start no engine,
so a caller that has already opened a repeatable-read read-only snapshot (the console does, in
`colony_api._snapshot`) reads the mission, its origin and its children at one instant. The owner
is applied in the mission query, before any child is loaded, and the owner must be an enabled
person; `None` is not "anonymous" but the already-authorized full agent token, which reads
redacted metadata across owners and never widens what a span contains.

The origin link is the one thing here that is written, and it is written by its own conditional
statement: the retained turn must be the mission's own `origin_turn_id` and the turn's persisted
`messages.context.principal` must confirm that exact person signing in through the console, as a
verified adult, shared with no room and not a guessed voice. That is `policy.may_admit` in SQL.
A missing key fails closed, a different already-linked trace is left alone, and an exact replay
is a success that writes nothing. The same predicate answers the read, so a link the console
shows is a link the writer accepted; a pruned turn (the FK is `ON DELETE SET NULL`) or a turn
whose principal no longer matches resolves to no origin at all rather than to a guessed anchor.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from .schema import AssignmentRole, colony_assignments, colony_attempts, colony_missions

__all__ = [
    "MAX_ASSIGNMENTS",
    "MAX_ATTEMPTS",
    "REASONS",
    "MissionTrace",
    "TraceOrigin",
    "TraceSpan",
    "attach_origin_trace",
    "read_mission_trace",
    "read_origin",
    "validated_origin",
]

# The stage a span belongs to. The root is the mission, a child is one node of the current plan,
# a leaf is one lease on that node.
Stage = Literal["mission", "assignment", "attempt"]

# The only reasons a span may report, exactly the failure codes the worker persists (SOL-15).
# Anything else — a diagnostic, a provider message, a free-text error — is not a reason here.
REASONS: Final[frozenset[str]] = frozenset({
    "transient", "invalid_result", "policy_denied", "budget_exhausted", "lease_expired", "cancelled",
})

# A plan is bounded and so is the fan-out under each of its nodes, so one trace has a known
# ceiling: eight assignments and at most eight attempts each.
MAX_ASSIGNMENTS: Final = 8
MAX_ATTEMPTS: Final = 8

# The one validated origin join.
#
# `v` is the retained `turns` row and `$mission` the mission row it is being checked against.
# Every term fails closed: a pruned link leaves the comparison NULL, a missing `context.principal`
# is not an object, a missing key reads NULL, and a JSON string "false" is a different `jsonb`
# value from the boolean, so only the boolean false passes. The person key must be the mission's
# own owner, which the FK already holds in `people`, and the principal must be the console
# principal of an enabled adult because that is the only principal `identity.console_account`
# resolves — nothing here reads `context.user_id`, a speaker match or a caller-supplied id.
_ORIGIN_MATCH: Final = """
        v.turn_id = $mission.origin_turn_id
        AND jsonb_typeof(v.messages::jsonb -> 'context' -> 'principal') = 'object'
        AND v.messages::jsonb #>> '{context,principal,person_key}' = $mission.owner_key
        AND v.messages::jsonb #>> '{context,principal,source}' = 'console_user'
        AND v.messages::jsonb #>> '{context,principal,trust}' = 'verified'
        AND v.messages::jsonb #>> '{context,principal,kind}' = 'adult'
        AND v.messages::jsonb -> 'context' -> 'principal' -> 'shared' = 'false'::jsonb
        AND v.messages::jsonb -> 'context' -> 'principal' -> 'sticky' = 'false'::jsonb
"""


class TraceOrigin(BaseModel):
    """The retained turn a mission came from: its turn id and the numeric trace id."""

    model_config = ConfigDict(extra="forbid")

    turn_id: UUID
    trace_id: int


class TraceSpan(BaseModel):
    """One redacted interval: the mission, one assignment of its current plan, or one attempt."""

    model_config = ConfigDict(extra="forbid")

    id: str
    parent_id: str | None
    stage: Stage
    assignment_id: UUID | None
    attempt_no: int | None
    role: AssignmentRole | None
    status: str
    reason: str | None
    started_at: AwareDatetime
    work_started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    duration_ms: int | None


class MissionTrace(BaseModel):
    """One mission's hierarchy, as the console and the agent reads both return it."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    collected_at: AwareDatetime
    origin: TraceOrigin | None
    spans: list[TraceSpan]


def validated_origin(mission: str = "m", *, turn: str | None = None) -> str:
    """The condition that makes one retained ``turns`` row ``v`` a mission's validated origin.

    ``mission`` names the mission alias in the caller's statement. ``turn`` names the expression
    that ties the turn row to that mission: on a read it is the stored link
    (``v.id = {mission}.trace_id``, the default) and on the conditional write it is the id the
    caller offers, because the link is what is being established.
    """
    identity = turn if turn is not None else f"v.id = {mission}.trace_id"
    return f"({identity}) AND" + _ORIGIN_MATCH.replace("$mission", mission)


def _reason(code: str | None) -> str | None:
    """A persisted failure code, kept only while it is one of the closed reason set."""
    return code if code in REASONS else None


def _duration_ms(start: datetime, finish: datetime | None) -> int | None:
    """A completed interval truncated to whole milliseconds, never below zero.

    An unfinished span has no duration: a running attempt's age is a lifecycle question the
    console answers with the state and `started_at`, not with a number this read invents.
    """
    if finish is None:
        return None
    return max(0, (finish - start) // timedelta(milliseconds=1))


def mission_span_id(mission_id: UUID) -> str:
    return f"mission:{mission_id}"


def assignment_span_id(assignment_id: UUID) -> str:
    return f"assignment:{assignment_id}"


def attempt_span_id(assignment_id: UUID, attempt_no: int) -> str:
    return f"attempt:{assignment_id}:{attempt_no}"


def _mission_statement(mission_id: UUID, owner_key: str | None) -> Select:
    """The owner-qualified root, with the snapshot instant read in the same statement.

    The owner is applied here, before a single child is loaded, and the owner must be an enabled
    person in the directory. ``None`` is the full agent token, which names no person and reads
    the redacted projection across owners.
    """
    statement = select(
        colony_missions.c.id,
        colony_missions.c.mode,
        colony_missions.c.plan_version,
        colony_missions.c.status,
        colony_missions.c.created_at,
        colony_missions.c.finished_at,
        func.transaction_timestamp().label("collected_at"),
    ).where(colony_missions.c.id == mission_id)
    if owner_key is not None:
        statement = statement.where(
            colony_missions.c.owner_key == owner_key,
            text("EXISTS (SELECT 1 FROM people p "
                 "WHERE p.key = colony_missions.owner_key AND p.enabled)"),
        )
    return statement


def _origin_statement(owner_key: str | None) -> str:
    """The read of the mission's validated origin, through the same join the writer applies."""
    scoped = " AND m.owner_key = :owner_key" if owner_key is not None else ""
    return f"""
        SELECT v.turn_id, v.id AS trace_id
        FROM colony_missions m JOIN turns v ON v.id = m.trace_id
        WHERE m.id = :mission_id{scoped} AND {validated_origin()}
    """


# The link is attached only to a mission that has none, and only to a read-only mission: a shadow
# observation is a record that research was asked for, with no originating turn to correlate.
# The row's `updated_at` is left alone, because a correlation is not a lifecycle transition.
_ATTACH: Final = f"""
    UPDATE colony_missions m SET trace_id = :trace_id
    FROM turns v
    WHERE m.id = :mission_id AND m.owner_key = :owner_key AND m.mode = 'read_only'
        AND m.trace_id IS NULL
        AND {validated_origin(turn="v.id = :trace_id")}
    RETURNING m.id
"""
# An exact replay of the link the mission already carries changes nothing and still succeeds.
_ATTACHED: Final = f"""
    SELECT true
    FROM colony_missions m JOIN turns v ON v.id = m.trace_id
    WHERE m.id = :mission_id AND m.owner_key = :owner_key AND m.mode = 'read_only'
        AND m.trace_id = :trace_id
        AND {validated_origin()}
"""


def _assignments_of(mission_id: UUID, plan_version: int) -> Select:
    """The mission's current-plan nodes, in creation order, bounded to one screen's worth.

    The plan version is the mission's own, so a retired plan's nodes are not part of the trace
    even while their rows are still retained.
    """
    return (
        select(
            colony_assignments.c.id,
            colony_assignments.c.role,
            colony_assignments.c.status,
            colony_assignments.c.failure_code,
            colony_assignments.c.created_at,
            colony_assignments.c.finished_at,
        )
        .where(
            colony_assignments.c.mission_id == mission_id,
            colony_assignments.c.plan_version == plan_version,
        )
        .order_by(colony_assignments.c.created_at, colony_assignments.c.id)
        .limit(MAX_ASSIGNMENTS)
    )


def _attempts_of(mission_id: UUID, assignment_ids: list[UUID]) -> Select:
    """The leases recorded against those nodes only, in attempt order, bounded per node."""
    return (
        select(
            colony_attempts.c.assignment_id,
            colony_attempts.c.attempt_no,
            colony_attempts.c.status,
            colony_attempts.c.failure_code,
            colony_attempts.c.started_at,
            colony_attempts.c.work_started_at,
            colony_attempts.c.finished_at,
        )
        .where(
            colony_attempts.c.mission_id == mission_id,
            colony_attempts.c.assignment_id.in_(assignment_ids),
        )
        .order_by(colony_attempts.c.assignment_id, colony_attempts.c.attempt_no)
        .limit(MAX_ASSIGNMENTS * MAX_ATTEMPTS)
    )


async def read_origin(
    connection: AsyncConnection, *, mission_id: UUID, owner_key: str | None = None,
) -> TraceOrigin | None:
    """The mission's validated origin, or ``None`` when it has none that still checks out.

    ``None`` covers every case the link must not be trusted in: no link, a turn pruned by
    retention, a different turn than the mission's own `origin_turn_id`, and a persisted
    principal that no longer confirms the mission owner as a verified console adult. The console
    asks this before it shows a numeric trace link; nothing else about the mission is read.
    """
    params: dict[str, object] = {"mission_id": mission_id}
    if owner_key is not None:
        params["owner_key"] = owner_key
    row = (await connection.execute(text(_origin_statement(owner_key)), params)).mappings().one_or_none()
    return None if row is None else TraceOrigin(turn_id=row["turn_id"], trace_id=row["trace_id"])


async def attach_origin_trace(
    connection: AsyncConnection, *, owner_key: str, mission_id: UUID, trace_id: int,
) -> bool:
    """Link one retained turn to the mission it started, if it is still that mission's origin.

    Returns whether the mission now carries this trace: a fresh link and an exact replay are both
    ``True``, while a missing or foreign mission, a shadow mission, a turn that is not the
    mission's own origin, a principal that does not confirm the owner and a different trace the
    mission is already linked to are all ``False`` with the stored link untouched. Every check is
    in the conditional statement; no transcript is selected or parsed.
    """
    params = {"mission_id": mission_id, "owner_key": owner_key, "trace_id": trace_id}
    if (await connection.execute(text(_ATTACH), params)).first() is not None:
        return True
    return bool(await connection.scalar(text(_ATTACHED), params))


async def _children(
    connection: AsyncConnection, *, mission_id: UUID, plan_version: int, parent_id: str,
) -> list[TraceSpan]:
    """The current plan's assignments, each followed by its own attempts in attempt order.

    Both queries are filtered by the authorized root: an assignment must belong to the mission
    and to the plan version the mission is on now, so a retired plan's nodes are never stitched
    into the trace, and an attempt must belong to one of those assignments.
    """
    assignments = (await connection.execute(
        _assignments_of(mission_id, plan_version)
    )).mappings().all()
    if not assignments:
        return []
    attempts = (await connection.execute(
        _attempts_of(mission_id, [row["id"] for row in assignments])
    )).mappings().all()
    children: dict[UUID, list[TraceSpan]] = {row["id"]: [] for row in assignments}
    roles = {row["id"]: row["role"] for row in assignments}
    for row in attempts:
        bucket = children[row["assignment_id"]]
        if len(bucket) < MAX_ATTEMPTS:
            bucket.append(TraceSpan(
                id=attempt_span_id(row["assignment_id"], row["attempt_no"]),
                parent_id=assignment_span_id(row["assignment_id"]),
                stage="attempt",
                assignment_id=row["assignment_id"],
                attempt_no=row["attempt_no"],
                role=roles[row["assignment_id"]],
                status=row["status"],
                reason=_reason(row["failure_code"]),
                started_at=row["started_at"],
                work_started_at=row["work_started_at"],
                finished_at=row["finished_at"],
                duration_ms=_duration_ms(row["started_at"], row["finished_at"]),
            ))
    spans: list[TraceSpan] = []
    for row in assignments:
        spans.append(TraceSpan(
            id=assignment_span_id(row["id"]),
            parent_id=parent_id,
            stage="assignment",
            assignment_id=row["id"],
            attempt_no=None,
            role=row["role"],
            status=row["status"],
            reason=_reason(row["failure_code"]),
            started_at=row["created_at"],
            work_started_at=None,
            finished_at=row["finished_at"],
            duration_ms=_duration_ms(row["created_at"], row["finished_at"]),
        ))
        spans.extend(children[row["id"]])
    return spans


async def read_mission_trace(
    connection: AsyncConnection, *, mission_id: UUID, owner_key: str | None,
) -> MissionTrace | None:
    """One mission's redacted hierarchy, or ``None`` when this caller may not read it.

    ``owner_key`` is the authenticated person's key and is applied in the mission query before
    any child is loaded; the person must be enabled. ``None`` is reserved for an already
    authorized full agent token and reads the same redacted projection across owners. The whole
    projection is read from the transaction the caller owns, so a caller inside one read-only
    repeatable-read snapshot sees the mission, its origin and its children at a single instant.
    """
    mission = (await connection.execute(_mission_statement(mission_id, owner_key))).mappings().one_or_none()
    if mission is None:
        return None
    leaves = (
        await _children(connection, mission_id=mission["id"], plan_version=mission["plan_version"],
                        parent_id=mission_span_id(mission["id"]))
        if mission["mode"] != "shadow" and mission["plan_version"] > 0 else []
    )
    root = TraceSpan(
        id=mission_span_id(mission["id"]),
        parent_id=None,
        stage="mission",
        assignment_id=None,
        attempt_no=None,
        role=None,
        status=mission["status"],
        # A mission carries no failure code of its own: its reason is settled by its assignments.
        reason=None,
        started_at=mission["created_at"],
        work_started_at=None,
        finished_at=mission["finished_at"],
        duration_ms=_duration_ms(mission["created_at"], mission["finished_at"]),
    )
    return MissionTrace(
        mission_id=mission["id"],
        collected_at=mission["collected_at"],
        origin=await read_origin(connection, mission_id=mission["id"], owner_key=owner_key),
        spans=[root, *leaves],
    )
