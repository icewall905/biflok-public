"""Week Desk settings: the household's switches, and what each adult shares.

Everything is off until an administrator turns it on and each adult joins. ``writes`` is a second
switch at both levels: without both, nothing is written to a calendar or a reminder list.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text

from ..settings_store import timestamp, write_settings_row

KEY = "week"
PREFERENCE = "week_desk"
CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
Clock = Annotated[str, StringConstraints(pattern=CLOCK)]


class WeekSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    writes: bool = False
    draft_weekday: int = Field(default=6, ge=0, le=6)
    draft_time: Clock = "17:00"
    # When somebody has to be home for a dinner that was chosen.
    dinner_time: Clock = "17:30"


class Sharing(BaseModel):
    """What one adult shares. A calendar that is not listed counts as ``busy``."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    messages: bool = True
    writes: bool = False
    parcels: bool = False
    calendars: dict[Annotated[str, StringConstraints(max_length=2000)],
                    Literal["busy", "titles", "off"]] = Field(default_factory=dict, max_length=50)


def _public(row) -> dict:
    settings = WeekSettings.model_validate(row["value"] if row else {})
    return {**settings.model_dump(), "updated_at": timestamp(row["updated_at"]) if row else None,
            "updated_by": row["updated_by"] if row else None}


async def get(engine) -> WeekSettings:
    if engine is None:
        return WeekSettings()
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    return WeekSettings.model_validate(value or {})


async def save(engine, author: str, settings: WeekSettings) -> dict:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        row = await write_settings_row(connection, author, KEY, KEY, settings.model_dump())
    return _public(row)


def sharing_of(value) -> Sharing:
    """A saved choice that cannot be read shares nothing, rather than guessing."""
    try:
        return Sharing.model_validate(value or {})
    except ValidationError:
        return Sharing()


async def sharing(engine, person: str) -> Sharing:
    async with engine.connect() as connection:
        return sharing_of(await connection.scalar(text(
            "SELECT value FROM person_preferences WHERE person_key = :person AND key = :key"
        ), {"person": person, "key": PREFERENCE}))


async def save_sharing(engine, person: str, data: Sharing) -> Sharing:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, :key, CAST(:value AS jsonb), 'explicit', 1)
            ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value, source = 'explicit',
                confidence = 1, source_turn_id = NULL, updated_at = clock_timestamp()
        """), {"person": person, "key": PREFERENCE, "value": data.model_dump_json()})
    return data


async def members(engine) -> dict[str, tuple[str, Sharing]]:
    """Every adult who joined: their name and what they share."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, p.display_name, s.value FROM people p
            JOIN person_preferences s ON s.person_key = p.key AND s.key = :key
            WHERE p.enabled AND p.kind = 'adult' ORDER BY p.key
        """), {"key": PREFERENCE})).all()
    found = {str(key): (str(name), sharing_of(value)) for key, name, value in rows}
    return {key: item for key, item in found.items() if item[1].enabled}


def minutes_of(clock: str) -> tuple[int, int]:
    assert re.match(CLOCK, clock)
    return int(clock[:2]), int(clock[3:])
