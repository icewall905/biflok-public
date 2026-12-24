"""Claim durable writes before dispatch and preserve uncertain outcomes."""

from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

Status = Literal["running", "applied", "unverified", "refused", "uncertain"]
TerminalStatus = Literal["applied", "unverified", "refused", "uncertain"]


@dataclass(frozen=True)
class Action:
    id: str
    turn_id: UUID
    actor_id: str
    tool: str
    target: str


class Ledger(Protocol):
    async def claim(self, action: Action) -> Status | None:
        """Return the existing status or None if this is a new claim."""

    async def finish(self, action_id: str, status: TerminalStatus) -> None: ...


class MemoryLedger:
    """Unshared ledger for a single isolated replay."""

    def __init__(self) -> None:
        self.actions: dict[str, Status] = {}

    async def claim(self, action: Action) -> Status | None:
        if action.id in self.actions:
            return self.actions[action.id]
        self.actions[action.id] = "running"
        return None

    async def finish(self, action_id: str, status: TerminalStatus) -> None:
        if self.actions[action_id] != "running":
            raise RuntimeError("Only a running action may be finalized")
        self.actions[action_id] = status


class PostgresLedger:
    """Durable per-action deduplication across workers and restarts."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def claim(self, action: Action) -> Status | None:
        async with self.engine.begin() as conn:
            inserted = await conn.scalar(text("""
                INSERT INTO tool_actions (id, turn_id, actor_id, tool_id, target)
                VALUES (:id, :turn_id, :actor, :tool, :target)
                ON CONFLICT (id) DO NOTHING RETURNING id
            """), {"id": action.id, "turn_id": action.turn_id, "actor": action.actor_id,
                   "tool": action.tool, "target": action.target})
            if inserted is not None:
                return None
            return (await conn.execute(text("SELECT status FROM tool_actions WHERE id = :id"), {
                "id": action.id,
            })).scalar_one()

    async def finish(self, action_id: str, status: TerminalStatus) -> None:
        async with self.engine.begin() as conn:
            updated = await conn.scalar(text("""
                UPDATE tool_actions SET status = :status, finished_at = now()
                WHERE id = :id AND status = 'running' RETURNING id
            """), {"id": action_id, "status": status})
            if updated is None:
                raise RuntimeError("Only a running action may be finalized")


STALE_AFTER_MINUTES = 10


async def settle_stale(engine: AsyncEngine, minutes: int = STALE_AFTER_MINUTES) -> int:
    """Mark actions still "running" long after any tool deadline as uncertain.

    A request cancelled at the wrong moment can leave its row running; nothing would ever
    finish it, and the logs would report it stuck for ever. Its outcome is unknown, which
    is exactly what "uncertain" says.
    """
    async with engine.begin() as conn:
        rows = await conn.execute(text("""
            UPDATE tool_actions SET status = 'uncertain', finished_at = now()
            WHERE status = 'running' AND created_at < now() - make_interval(mins => :minutes)
        """), {"minutes": minutes})
    return rows.rowcount or 0

