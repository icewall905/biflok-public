"""Saved per-run limits for background watches."""

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .settings_store import timestamp, write_settings_row

KEY = "standing_task_limits"
DEFAULT_TOOL_CALLS = 6


class StandingTaskLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_seconds: int = Field(default=60, ge=5, le=300)
    max_output_tokens: int = Field(default=4096, ge=128, le=32768)
    max_tool_calls: int = Field(default=DEFAULT_TOOL_CALLS, ge=0, le=32)


async def get(engine) -> StandingTaskLimits:
    if engine is None:
        return StandingTaskLimits()
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    return StandingTaskLimits.model_validate(value or {})


async def public(engine) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return public_value(row)


def public_value(row) -> dict:
    limits = StandingTaskLimits.model_validate(row["value"] if row else {})
    return {**limits.model_dump(), "updated_at": timestamp(row["updated_at"]) if row else None,
            "updated_by": row["updated_by"] if row else None}


async def save(engine, author: str, limits: StandingTaskLimits) -> dict:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        row = await write_settings_row(connection, author, KEY, KEY, limits.model_dump())
    return public_value(row)
