"""Turns an administrator marked for a later look."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .db import mail_turn

FIELDS = "turn_id, comment, created_by, created_at, updated_at"


async def for_traces(engine: AsyncEngine, turn_ids: list[int]) -> dict[int, dict]:
    if not turn_ids:
        return {}
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {FIELDS} FROM turn_followups WHERE turn_id = ANY(:turn_ids)
        """), {"turn_ids": turn_ids})
        return {row["turn_id"]: dict(row) for row in rows.mappings()}


async def for_trace(engine: AsyncEngine, turn_id: int) -> dict | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM turn_followups WHERE turn_id = :turn_id
        """), {"turn_id": turn_id})).mappings().first()
        return dict(row) if row is not None else None


async def mark(engine: AsyncEngine, turn_id: int, comment: str | None, actor: str) -> dict | None:
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO turn_followups (turn_id, comment, created_by)
            SELECT :turn_id, :comment, :actor
            WHERE EXISTS (SELECT 1 FROM turns WHERE id = :turn_id)
            ON CONFLICT (turn_id) DO UPDATE SET comment = EXCLUDED.comment, updated_at = now()
            RETURNING {FIELDS}
        """), {"turn_id": turn_id, "comment": comment, "actor": actor})).mappings().first()
        return dict(row) if row is not None else None


async def unmark(engine: AsyncEngine, turn_id: int) -> bool:
    async with engine.begin() as connection:
        deleted = await connection.scalar(text("""
            DELETE FROM turn_followups WHERE turn_id = :turn_id RETURNING turn_id
        """), {"turn_id": turn_id})
        return deleted is not None


async def listing(engine: AsyncEngine, limit: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT t.id, t.created_at, t.source, t.outcome, t.duration_ms,
                f.comment, f.created_by AS marked_by, f.created_at AS marked_at, f.updated_at,
                t.messages->>'input' AS input, t.messages->>'output' AS output,
                {mail_turn("t.spans")} AS used_mail
            FROM turn_followups f JOIN turns t ON t.id = f.turn_id
            ORDER BY f.created_at DESC, t.id DESC LIMIT :limit
        """), {"limit": limit})
        return [dict(row) for row in rows.mappings()]
