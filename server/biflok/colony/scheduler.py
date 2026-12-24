"""Shared model capacity with durable, fenced grants (SOL-16/17).

Transactions serialize decisions on one pool row. A caller can send only after
the sent marker commits. Expiry never makes an ambiguous provider call free.
"""

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

Lane = Literal["foreground", "background"]
SlotOutcome = Literal["unsent", "terminal", "uncertain"]
MAX_WAITERS = 64
MAX_BACKGROUND_WAITERS = 32
FOREGROUND_BURST = 4
_POOL_KEY = re.compile(r"[a-zA-Z0-9_-]{1,64}")


@dataclass(frozen=True)
class QueueAssignment:
    mission_id: UUID
    assignment_id: UUID
    mission_created_at: datetime
    priority: int
    ready_at: datetime


@dataclass(frozen=True)
class Ticket:
    pool: str
    token: UUID
    revision: int


async def configure_pool(engine: AsyncEngine, *, pool: str, capacity: int, revision: int) -> bool:
    """Apply a newer trusted pool revision. Capacity zero retires the pool."""
    if not _POOL_KEY.fullmatch(pool) or not 0 <= capacity <= 16 or revision < 0:
        raise ValueError("Invalid colony capacity configuration")
    async with engine.begin() as conn:
        changed = await conn.scalar(text("""
            INSERT INTO colony_capacity_pools (pool_key, capacity, revision)
            VALUES (:pool, :capacity, :revision)
            ON CONFLICT (pool_key) DO UPDATE SET capacity = excluded.capacity,
                revision = excluded.revision, foreground_streak = 0
            WHERE colony_capacity_pools.revision < excluded.revision
            RETURNING true
        """), {"pool": pool, "capacity": capacity, "revision": revision})
        if changed:
            await _reap(conn, pool, revision, await _now(conn))
        return bool(changed)


async def _lock_pool(conn: AsyncConnection, pool: str) -> RowMapping | None:
    return (await conn.execute(text("""
        SELECT * FROM colony_capacity_pools WHERE pool_key = :pool FOR UPDATE
    """), {"pool": pool})).mappings().one_or_none()


async def _now(conn: AsyncConnection) -> datetime:
    return (await conn.execute(text("SELECT clock_timestamp()"))).scalar_one()


async def _reap(conn: AsyncConnection, pool: str, revision: int, now: datetime) -> None:
    params = {"pool": pool, "revision": revision, "now": now}
    await conn.execute(text("""
        DELETE FROM colony_capacity_tickets WHERE pool_key = :pool
            AND state IN ('waiting', 'granted')
            AND (expires_at <= :now OR revision <> :revision OR (
                attempt_token IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM colony_attempts a
                    WHERE a.lease_token = attempt_token AND a.status = 'running'
                )
            ))
    """), params)
    await conn.execute(text("""
        UPDATE colony_capacity_tickets SET state = 'quarantined' WHERE pool_key = :pool
            AND state = 'sent' AND (expires_at <= :now OR (
                attempt_token IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM colony_attempts a
                    WHERE a.lease_token = attempt_token AND a.status = 'running'
                )
            ))
    """), params)


async def enqueue(
    engine: AsyncEngine, *, pool: str, revision: int, lane: Lane, deadline: datetime,
    owner_key: str = "", assignment: QueueAssignment | None = None,
) -> Ticket | None:
    """Queue one bounded wait. An empty owner key is the legacy system bucket."""
    if lane not in ("foreground", "background") or (assignment and (lane != "background" or not owner_key)):
        raise ValueError("Invalid colony capacity lane")
    ticket = Ticket(pool, uuid4(), revision)
    async with engine.begin() as conn:
        row = await _lock_pool(conn, pool)
        if row is None or row["revision"] != revision or row["capacity"] == 0:
            return None
        now = await _now(conn)
        if deadline <= now:
            return None
        await _reap(conn, pool, revision, now)
        waiting = (await conn.execute(text("""
            SELECT count(*) AS total, count(*) FILTER (WHERE lane = 'background') AS background
            FROM colony_capacity_tickets WHERE pool_key = :pool AND state = 'waiting'
        """), {"pool": pool})).one()
        if waiting.total >= MAX_WAITERS or (lane == "background" and waiting.background >= MAX_BACKGROUND_WAITERS):
            return None
        inserted = await conn.scalar(text("""
            INSERT INTO colony_capacity_tickets (
                token, pool_key, lane, owner_key, mission_id, assignment_id, mission_created_at,
                assignment_priority, assignment_ready_at, created_at, expires_at, state, revision
            )
            VALUES (:token, :pool, :lane, :owner, :mission, :assignment, :mission_created,
                :priority, :ready, :now, :deadline, 'waiting', :revision)
            ON CONFLICT DO NOTHING RETURNING true
        """), {
            "token": ticket.token, "pool": pool, "lane": lane, "owner": owner_key,
            "mission": assignment.mission_id if assignment else None,
            "assignment": assignment.assignment_id if assignment else None,
            "mission_created": assignment.mission_created_at if assignment else None,
            "priority": assignment.priority if assignment else None,
            "ready": assignment.ready_at if assignment else None,
            "now": now, "deadline": deadline, "revision": revision,
        })
        return ticket if inserted else None


async def try_grant(engine: AsyncEngine, ticket: Ticket) -> bool:
    """Grant only the selected waiter. Polling a different waiter never jumps the queue."""
    async with engine.begin() as conn:
        pool = await _lock_pool(conn, ticket.pool)
        if pool is None or pool["revision"] != ticket.revision or not pool["capacity"]:
            return False
        now = await _now(conn)
        await _reap(conn, ticket.pool, ticket.revision, now)
        rows = (await conn.execute(text("""
            SELECT * FROM colony_capacity_tickets WHERE pool_key = :pool
            ORDER BY created_at, token
        """), {"pool": ticket.pool})).mappings().all()
        current = next((row for row in rows if row["token"] == ticket.token), None)
        if current is None or current["state"] != "waiting":
            return current is not None and current["state"] == "granted"
        active = [row for row in rows if row["state"] != "waiting"]
        capacity = pool["capacity"]
        if len(active) >= capacity:
            return False
        foreground = next((row for row in rows if row["state"] == "waiting" and row["lane"] == "foreground"), None)
        waiting = [row for row in rows if row["state"] == "waiting" and row["lane"] == "background"]
        background_room = sum(row["lane"] == "background" for row in active) < max(1, capacity - 1)
        streak = pool["foreground_streak"] if waiting else 0
        owner = pool["last_owner"]
        pick = foreground
        if waiting and background_room and (foreground is None or streak >= FOREGROUND_BURST):
            def order(row: RowMapping) -> tuple:
                return (
                    owner is not None and row["owner_key"] <= owner, row["owner_key"],
                    row["mission_created_at"] or row["created_at"], row["mission_id"] or UUID(int=0),
                    row["assignment_priority"] or 0, row["assignment_ready_at"] or row["created_at"],
                    row["assignment_id"] or row["token"],
                )
            pick = min(waiting, key=order)
        if pick is None or pick["token"] != ticket.token:
            return False
        if pick["lane"] == "background":
            streak, owner = 0, pick["owner_key"]
        elif waiting:
            streak = min(FOREGROUND_BURST, streak + 1)
        await conn.execute(text("""
            UPDATE colony_capacity_pools SET foreground_streak = :streak, last_owner = :owner
            WHERE pool_key = :pool
        """), {"streak": streak, "owner": owner, "pool": ticket.pool})
        await conn.execute(text("""
            UPDATE colony_capacity_tickets SET state = 'granted' WHERE token = :token
        """), {"token": ticket.token})
        return True


async def lock_grant(
    conn: AsyncConnection, ticket: Ticket,
) -> RowMapping | None:
    """Take the pool lock before lifecycle locks and resolve a still-unsent grant."""
    pool = await _lock_pool(conn, ticket.pool)
    if pool is None or pool["revision"] != ticket.revision or not pool["capacity"]:
        return None
    now = await _now(conn)
    return (await conn.execute(text("""
        SELECT * FROM colony_capacity_tickets WHERE token = :token AND pool_key = :pool
            AND revision = :revision AND state = 'granted' AND expires_at > :now
    """), {"token": ticket.token, "pool": ticket.pool, "revision": ticket.revision, "now": now})).mappings().one_or_none()


async def mark_sent(engine: AsyncEngine, ticket: Ticket) -> bool:
    """Fence one non-colony provider request. Colony marks both leases together."""
    async with engine.begin() as conn:
        row = await lock_grant(conn, ticket)
        if row is None or row["mission_id"] is not None:
            return False
        await conn.execute(text("""
            UPDATE colony_capacity_tickets SET state = 'sent' WHERE token = :token
        """), {"token": ticket.token})
        return True


async def finish(engine: AsyncEngine, ticket: Ticket, *, outcome: SlotOutcome) -> bool:
    """Release known-done capacity or retain an indeterminate request in quarantine."""
    if outcome not in ("terminal", "unsent", "uncertain"):
        raise ValueError("Invalid colony capacity outcome")
    async with engine.begin() as conn:
        if await _lock_pool(conn, ticket.pool) is None:
            return False
        params = {"pool": ticket.pool, "token": ticket.token, "revision": ticket.revision}
        if outcome == "uncertain":
            statement = """
                UPDATE colony_capacity_tickets SET state = 'quarantined'
                WHERE token = :token AND pool_key = :pool AND revision = :revision AND state = 'sent'
                RETURNING true
            """
        else:
            states = ("waiting", "granted") if outcome == "unsent" else ("sent", "quarantined")
            statement = """
                DELETE FROM colony_capacity_tickets WHERE token = :token AND pool_key = :pool
                    AND revision = :revision AND state IN (:first, :second) RETURNING true
            """
            params.update(first=states[0], second=states[1])
        return bool(await conn.scalar(text(statement), params))


async def abandon_assignment(
    engine: AsyncEngine, ticket: Ticket, *, owner: str, mission: UUID, assignment: UUID,
) -> None:
    """Drop a failed claim's ticket only if it never bound to an attempt."""
    async with engine.begin() as conn:
        if await _lock_pool(conn, ticket.pool) is not None:
            await conn.execute(text("""
                DELETE FROM colony_capacity_tickets WHERE pool_key = :pool AND token = :token
                  AND revision = :revision AND state IN ('waiting', 'granted')
                  AND owner_key = :owner AND mission_id = :mission AND assignment_id = :assignment
                  AND attempt_token IS NULL
            """), {"pool": ticket.pool, "token": ticket.token, "revision": ticket.revision,
                   "owner": owner, "mission": mission, "assignment": assignment})


async def sweep_pool(engine: AsyncEngine, *, pool: str) -> None:
    async with engine.begin() as conn:
        row = await _lock_pool(conn, pool)
        if row is not None:
            await _reap(conn, pool, row["revision"], await _now(conn))
