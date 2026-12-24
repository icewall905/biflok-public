"""Read and write one household's colony missions over a connection the caller owns.

Four functions, no more than the storage SOL-10 describes needs: a mission is created with the
single budget row it reserves against, one mission or its plan is read back, and an owner's
missions page newest first. Admission, claiming, leases, status transitions, deletion,
retention and events are later stages, so nothing here opens an engine, starts a session,
speaks HTTP, or changes a row that already exists.

Every read is owner-scoped in SQL before a page is cut, so another household's mission is not
readable even given its id. A creation refuses an owner whose `people` row is missing or
disabled, rather than writing a mission for somebody who is not there. A page is a keyset on
`(created_at DESC, id DESC)`, so a tie on `created_at` still has one order and two pages neither
repeat nor skip a mission.

The first two columns of a mission are server-assigned: the id is `uuid4()` from trusted code,
`created_at` and `updated_at` default to the database's `now()`, and `trace_id` is written NULL
because the correlated trace writer (SOL-20) attaches that link once the row it points at
exists. The connection is the caller's, so the transaction is the caller's too; nothing here
commits. Both rows of a creation land inside one savepoint of that transaction, so a budget row
the table refuses leaves no mission behind and no transaction the caller still owns dead.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, and_, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from .schema import (
    AssignmentRecord,
    BudgetLimits,
    MissionCreate,
    MissionRecord,
    colony_assignments,
    colony_budgets,
    colony_missions,
)

# A request hash is the SHA-256 of canonical JSON (SOL-10), which is the width of the column.
HASH_BYTES: Final = 32
# A page holds at least one mission and at most a hundred, so one caller cannot ask for all of
# a household's history in one answer.
MIN_PAGE: Final = 1
MAX_PAGE: Final = 100
# The plan reads back in plan order: the version first, then the assignment priority (lower
# sorts first, as SOL-10 states), then the id, so the same plan twice reads the same way.
PLAN_ORDER: Final = (
    colony_assignments.c.plan_version,
    colony_assignments.c.priority,
    colony_assignments.c.id,
)


class MissionRequestConflict(ValueError):
    """A request key this owner already used, with a different request hash.

    Mission-level idempotency is `(owner_key, request_key)`: the same key and the same hash is a
    retry and returns the stored mission, while the same key with a different hash is a caller
    that changed its mind under an old key. Reading the stored mission back would hand that
    caller somebody else's answer, so it is refused and the stored mission is left untouched.
    """


def _json_object(value: Any) -> Any:
    """A `jsonb` column as the object it holds.

    ``jsonb`` has no fixed row shape, so a driver may hand the column back either as the object
    it is or as its text; this reads both forms as the object.
    """
    return json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value


def _mission(row: RowMapping) -> MissionRecord:
    """One `colony_missions` row as the record the caller reads."""
    values = dict(row)
    values.pop("origin_session_ref", None)
    values["scope"] = _json_object(values["scope"])
    return MissionRecord.model_validate(values)


def _assignment(row: RowMapping) -> AssignmentRecord:
    """One `colony_assignments` row as the record the caller reads."""
    return AssignmentRecord.model_validate(dict(row))


async def _require_owner(connection: AsyncConnection, owner_key: str) -> None:
    """Refuse an owner a mission cannot belong to: no row, or a row that is switched off.

    The row is read inside the caller's transaction, so a person erased in the same transaction
    is already gone by the time a mission is written.
    """
    enabled = await connection.scalar(
        text("SELECT enabled FROM people WHERE key = :key FOR SHARE"), {"key": owner_key},
    )
    if enabled is None:
        raise ValueError(f"no person named {owner_key!r}, so a mission cannot belong to them")
    if not enabled:
        raise ValueError(
            f"the person {owner_key!r} is disabled, so a mission cannot belong to them")


async def _require_source(
    connection: AsyncConnection, *, owner_key: str, job_id: int | None, watch_run_id: int | None,
) -> None:
    """Refuse a source link the owner does not hold.

    A mission may name one source: a job (`jobs.person_key`) or a run of a watch
    (`watches.person_key` through `watch_runs.watch_id`). The row is read in the caller's
    transaction, so a mission never borrows another person's schedule or standing run, and a
    source that is already gone is refused the same way rather than left to the foreign key.
    """
    if job_id is not None:
        holder = await connection.scalar(
            text("SELECT person_key FROM jobs WHERE id = :id FOR SHARE"), {"id": job_id},
        )
        if holder != owner_key:
            raise ValueError(
                f"job {job_id} does not belong to {owner_key!r}, so a mission cannot link to it")
    if watch_run_id is not None:
        holder = await connection.scalar(text("""
            SELECT a.person_key FROM automation_runs r JOIN automations a ON a.id = r.automation_id
            WHERE r.id = :id FOR SHARE OF r, a
        """), {"id": watch_run_id})
        if holder is None:
            # Rows linked before the Hive migration still point at the frozen legacy tables.
            holder = await connection.scalar(text("""
                SELECT w.person_key FROM watch_runs r JOIN watches w ON w.id = r.watch_id
                WHERE r.id = :id FOR SHARE OF r, w
            """), {"id": watch_run_id})
        if holder != owner_key:
            raise ValueError(
                f"watch run {watch_run_id} does not belong to {owner_key!r}, "
                "so a mission cannot link to it")


async def _insert_budget(
    connection: AsyncConnection, *, mission_id: UUID, limits: BudgetLimits,
) -> None:
    """Start the mission's one budget row: three ceilings, nothing reserved and nothing spent.

    The reservations, the spend and their `updated_at` are the table's defaults. This is a
    function of its own because it is the second half of a creation: the transaction around it
    is what makes a mission and its budget one write.
    """
    await connection.execute(pg_insert(colony_budgets).values(
        mission_id=mission_id,
        max_model_calls=limits.max_model_calls,
        max_tool_calls=limits.max_tool_calls,
        max_output_tokens=limits.max_output_tokens,
    ))


async def _request_retry(
    connection: AsyncConnection, owner_key: str, request_key: UUID, request_hash: bytes,
) -> MissionRecord | None:
    row = (await connection.execute(select(colony_missions).where(
        colony_missions.c.owner_key == owner_key,
        colony_missions.c.request_key == request_key,
    ))).mappings().one_or_none()
    if row is None:
        return None
    if bytes(row["request_hash"]) != request_hash:
        raise MissionRequestConflict("This request key already belongs to a different mission of this owner")
    return _mission(row)


def _enabled_owner(owner_key: str):
    return text("EXISTS (SELECT 1 FROM people WHERE key = :enabled_owner_key AND enabled)").bindparams(
        enabled_owner_key=owner_key,
    )


async def create_mission(
    connection: AsyncConnection,
    *,
    owner_key: str,
    request_key: UUID,
    request_hash: bytes,
    mission: MissionCreate,
    limits: BudgetLimits,
) -> tuple[MissionRecord, bool]:
    """Create one mission with its budget row, or return the mission its request already made.

    `True` says the mission was created; `False` says this is an exact retry — the same owner,
    the same request key and the same request hash — and the stored mission is what comes back.
    The same key with a different hash raises :class:`MissionRequestConflict` and changes
    nothing. The key is per owner, so an independent owner may reuse it.

    An owner with no `people` row, a disabled owner, a job or watch run the owner does not hold,
    a hash that is not 32 bytes or a goal in shadow mode are refused before a row is written. The mission and its budget are inserted inside one savepoint of the caller's
    transaction: a budget the table refuses leaves no mission behind, and the caller's
    transaction stays usable.
    """
    if len(request_hash) != HASH_BYTES:
        raise ValueError(f"a request hash is {HASH_BYTES} bytes, not {len(request_hash)}")
    if mission.mode == "shadow" and mission.goal is not None:
        raise ValueError("shadow missions store metadata only")
    await _require_owner(connection, owner_key)
    retry = await _request_retry(connection, owner_key, request_key, request_hash)
    if retry is not None:
        return retry, False
    await _require_source(
        connection, owner_key=owner_key, job_id=mission.job_id, watch_run_id=mission.watch_run_id,
    )
    mission_id = uuid4()
    statement = (
        pg_insert(colony_missions)
        .values(
            id=mission_id,
            owner_key=owner_key,
            request_key=request_key,
            request_hash=request_hash,
            initiator_trust=mission.initiator_trust,
            scope=mission.scope.model_dump(mode="json"),
            persona_id=mission.persona_id,
            config_revision=mission.config_revision,
            origin_channel=mission.origin_channel,
            origin_turn_id=mission.origin_turn_id,
            job_id=mission.job_id,
            watch_run_id=mission.watch_run_id,
            mode=mission.mode,
            goal=mission.goal,
            deadline_at=mission.deadline_at,
            expires_at=mission.expires_at,
        )
        # The composite unique `(owner_key, request_key)` is the whole of mission idempotency:
        # a retry writes nothing and reads the row that is already there.
        .on_conflict_do_nothing(index_elements=["owner_key", "request_key"])
        .returning(*colony_missions.c)
    )
    async with connection.begin_nested():
        created = (await connection.execute(statement)).mappings().first()
        if created is None:
            retry = await _request_retry(connection, owner_key, request_key, request_hash)
            if retry is None:
                raise MissionRequestConflict("Retry the mission request after the concurrent change")
            return retry, False
        await _insert_budget(connection, mission_id=mission_id, limits=limits)
        return _mission(created), True


async def get_mission(
    connection: AsyncConnection, *, owner_key: str, mission_id: UUID,
) -> MissionRecord | None:
    """One mission of this owner, or `None` when the owner has no mission with that id.

    The owner is part of the lookup rather than a check afterwards, so another household's
    mission is not readable even given its id.
    """
    row = (await connection.execute(select(colony_missions).where(
        colony_missions.c.id == mission_id,
        colony_missions.c.owner_key == owner_key,
        _enabled_owner(owner_key),
    ))).mappings().one_or_none()
    return _mission(row) if row is not None else None


async def list_missions(
    connection: AsyncConnection,
    *,
    owner_key: str,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[MissionRecord]:
    """One keyset page of this owner's missions, newest first.

    `before` is the `(created_at, id)` of the last mission of the page already read, or `None`
    for the first page. Both parts of the keyset are needed because two missions can share a
    `created_at` under a coarse clock: the id breaks the tie, so a page boundary never repeats
    or skips a row. `limit` is checked here rather than clamped, so a caller asking for more
    than a page is told what the bound is.
    """
    if not MIN_PAGE <= limit <= MAX_PAGE:
        raise ValueError(f"a page holds {MIN_PAGE} to {MAX_PAGE} missions, not {limit}")
    statement = select(colony_missions).where(colony_missions.c.owner_key == owner_key, _enabled_owner(owner_key))
    if before is not None:
        created_at, mission_id = before
        statement = statement.where(or_(
            colony_missions.c.created_at < created_at,
            and_(colony_missions.c.created_at == created_at, colony_missions.c.id < mission_id),
        ))
    statement = statement.order_by(
        colony_missions.c.created_at.desc(), colony_missions.c.id.desc(),
    ).limit(limit)
    return [_mission(row) for row in (await connection.execute(statement)).mappings()]


async def list_assignments(
    connection: AsyncConnection, *, owner_key: str, mission_id: UUID,
) -> list[AssignmentRecord]:
    """The plan of one mission of this owner, in plan order.

    The owner comes from the mission row the assignments join, so a plan is readable only
    through the household that owns it, and an unknown mission is an empty plan rather than an
    error. Grouping the plan, and moving an assignment through its states, belongs to SOL-11.
    """
    statement = (
        select(colony_assignments)
        .select_from(colony_assignments.join(
            colony_missions,
            and_(
                colony_missions.c.id == colony_assignments.c.mission_id,
                colony_missions.c.owner_key == owner_key,
            ),
        ))
        .where(colony_assignments.c.mission_id == mission_id, _enabled_owner(owner_key))
        .order_by(*PLAN_ORDER)
    )
    return [_assignment(row) for row in (await connection.execute(statement)).mappings()]
