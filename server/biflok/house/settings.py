"""Saved settings for house events. Everything is off until an administrator turns it on."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from ..settings_store import timestamp, write_settings_row

KEY = "house"


class HouseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    retention_days: int = Field(default=60, ge=7, le=180)
    daily_messages: int = Field(default=5, ge=0, le=50)


def public_value(row) -> dict:
    settings = HouseSettings.model_validate(row["value"] if row else {})
    return {**settings.model_dump(), "updated_at": timestamp(row["updated_at"]) if row else None,
            "updated_by": row["updated_by"] if row else None}


async def get(engine) -> HouseSettings:
    if engine is None:
        return HouseSettings()
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    return HouseSettings.model_validate(value or {})


async def public(engine) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            "SELECT value, updated_at, updated_by FROM settings WHERE key = :key"
        ), {"key": KEY})).mappings().one_or_none()
    return public_value(row)


async def save(engine, author: str, settings: HouseSettings) -> dict:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        row = await write_settings_row(connection, author, KEY, KEY, settings.model_dump())
    return public_value(row)
