"""The household's locale: how the console and the assistant write times, dates and units.

Denmark is the default: English text with Danish conventions, a 24-hour clock, Central
European Time, metric units and weeks that start on Monday.
"""

import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator
from sqlalchemy import text

from .settings_store import timestamp, write_settings_row

KEY = "locale"
CACHE_SECONDS = 30.0


class LocaleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A BCP 47 tag for number and date formats; en-DK keeps English words in Danish order.
    region: Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(?:-[A-Z]{2})?$")] = "en-DK"
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=64)] = "Europe/Copenhagen"
    clock: Literal["24h", "12h"] = "24h"
    units: Literal["metric", "imperial"] = "metric"
    temperature: Literal["celsius", "fahrenheit"] = "celsius"
    week_start: Literal["monday", "sunday"] = "monday"

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown time zone") from None
        return value


_cache: tuple[float, LocaleSettings] | None = None


async def get(engine) -> LocaleSettings:
    if engine is None:
        return LocaleSettings()
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    try:
        return LocaleSettings.model_validate(value or {})
    except ValueError:
        return LocaleSettings()


async def cached(engine) -> LocaleSettings:
    """The saved locale, read at most every half minute, for code on the turn path."""
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[0] > CACHE_SECONDS:
        _cache = (now, await get(engine))
    return _cache[1]


async def public(engine) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return public_value(row)


def public_value(row) -> dict:
    try:
        locale = LocaleSettings.model_validate(row["value"] if row else {})
    except ValueError:
        locale = LocaleSettings()
    return {**locale.model_dump(), "updated_at": timestamp(row["updated_at"]) if row else None,
            "updated_by": row["updated_by"] if row else None}


async def save(engine, author: str, locale: LocaleSettings) -> dict:
    global _cache
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        row = await write_settings_row(connection, author, KEY, KEY, locale.model_dump())
    _cache = None
    return public_value(row)


def guidance(locale: LocaleSettings, units: str | None = None) -> str:
    """One line for the turn context, so replies use the household's clock and units.

    ``units`` is the person's own preference, which wins over the household's.
    """
    system = units if units in {"metric", "imperial"} else locale.units
    clock = "the 24-hour clock (14:30)" if locale.clock == "24h" else "the 12-hour clock (2:30 pm)"
    measures = "metric units (km, kg, litres)" if system == "metric" else "imperial units (miles, pounds, gallons)"
    degrees = "Celsius" if locale.temperature == "celsius" else "Fahrenheit"
    return (f"Household conventions: write times with {clock}, use {measures} and temperatures in {degrees}, "
            f"and weeks start on {locale.week_start.capitalize()}, unless the person asks otherwise.")
