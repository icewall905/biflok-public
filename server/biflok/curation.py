"""Curate memories from the worker on a schedule the console owns."""

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .memory import Curator, MemoryStore
from .settings_store import timestamp

LOGGER = logging.getLogger(__name__)
KEY = "curation"
STATE_KEY = "curation_state"
SECTION = "curation"
LOCK = "biflok.curation"
WORKER = "worker"
DEFAULT_INTERVAL_HOURS = 24
MAX_INTERVAL_HOURS = 168
UPSERT_SETTINGS = """
    INSERT INTO settings (key, value, updated_by)
    VALUES (:key, CAST(:value AS jsonb), :author)
    ON CONFLICT (key) DO UPDATE SET
        value = EXCLUDED.value,
        updated_at = now(),
        updated_by = EXCLUDED.updated_by
    RETURNING value, updated_at, updated_by
"""


class CurationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    interval_hours: int = Field(default=DEFAULT_INTERVAL_HOURS, ge=1, le=MAX_INTERVAL_HOURS)


def stored_settings(value: dict | None) -> dict[str, Any]:
    """Read a stored section as the fields the model owns, ignoring anything else."""
    stored = value or {}
    return {
        "enabled": stored.get("enabled", False),
        "interval_hours": stored.get("interval_hours", DEFAULT_INTERVAL_HOURS),
    }


def stored_curation(value: dict | None) -> CurationSettings | None:
    """Return the saved schedule, or nothing when its value cannot be read."""
    try:
        return CurationSettings.model_validate(stored_settings(value))
    except ValidationError:
        return None


def whole_number(value: Any) -> int:
    """Read a stored counter, treating anything that is not a whole number as zero."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def stored_state(value: dict | None) -> dict[str, Any]:
    """Read the worker bookkeeping as the fields the console shows."""
    stored = value or {}
    last_run_at = stored.get("last_run_at")
    return {
        "last_run_at": last_run_at if isinstance(last_run_at, str) else None,
        "removed": whole_number(stored.get("removed")),
        "decisions": whole_number(stored.get("decisions")),
    }


def public_curation_value(
    value: dict | None, state: dict | None = None,
    updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe the schedule and its last run with nothing but what the console needs."""
    settings = stored_curation(value) or CurationSettings()
    bookkeeping = stored_state(state)
    return {
        "enabled": settings.enabled,
        "interval_hours": settings.interval_hours,
        "last_run_at": bookkeeping["last_run_at"],
        "removed": bookkeeping["removed"],
        "decisions": bookkeeping["decisions"],
        "updated_at": timestamp(updated_at),
        "updated_by": updated_by,
    }


def due(settings: CurationSettings, last_run_at: datetime | None, now: datetime) -> bool:
    """Say whether the interval has elapsed; a stamp from the future counts as due."""
    if not settings.enabled:
        return False
    if last_run_at is None or last_run_at > now:
        return True
    return now - last_run_at >= timedelta(hours=settings.interval_hours)


def parse_stamp(value: Any) -> datetime | None:
    """Read a stored run stamp, treating anything unreadable as never run."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


async def read_curation(engine: AsyncEngine) -> CurationSettings:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    if row is None:
        return CurationSettings()
    settings = stored_curation(row["value"])
    if settings is None:
        LOGGER.warning("Biflok could not read the saved curation schedule; scheduled curation is paused")
        return CurationSettings()
    return settings


async def public_curation(engine: AsyncEngine) -> dict:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT key, value, updated_at, updated_by FROM settings WHERE key IN (:key, :state_key)
        """), {"key": KEY, "state_key": STATE_KEY})
        stored = {row["key"]: row for row in rows.mappings()}
    config, state = stored.get(KEY), stored.get(STATE_KEY)
    return public_curation_value(
        config["value"] if config is not None else None,
        state["value"] if state is not None else None,
        config["updated_at"] if config is not None else None,
        config["updated_by"] if config is not None else None,
    )


async def save_curation(engine: AsyncEngine, author: str, data: CurationSettings) -> dict:
    """Upsert the section and append its snapshot in one transaction."""
    value = {"enabled": data.enabled, "interval_hours": data.interval_hours}
    snapshot = json.dumps(value)
    async with engine.begin() as connection:
        await connection.execute(text("SELECT value FROM settings WHERE key = :key FOR UPDATE"), {"key": KEY})
        saved = (await connection.execute(text(UPSERT_SETTINGS), {
            "key": KEY, "value": snapshot, "author": author,
        })).mappings().one()
        await connection.execute(text("""
            INSERT INTO settings_revisions (author, section, snapshot)
            VALUES (:author, :section, CAST(:snapshot AS jsonb))
        """), {"author": author, "section": SECTION, "snapshot": snapshot})
        state = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": STATE_KEY})).mappings().one_or_none()
    return public_curation_value(
        saved["value"], state["value"] if state is not None else None, saved["updated_at"], saved["updated_by"],
    )


async def claim_due(engine: AsyncEngine, now: datetime | None = None) -> bool:
    """Take the run lock and stamp it, but only when the interval has elapsed."""
    stamp = now or datetime.now(timezone.utc)
    async with engine.begin() as connection:
        taken = await connection.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(CAST(:name AS text)))"), {"name": LOCK},
        )
        if not taken:
            return False
        rows = await connection.execute(text("""
            SELECT key, value FROM settings WHERE key IN (:key, :state_key)
        """), {"key": KEY, "state_key": STATE_KEY})
        stored = {row["key"]: row["value"] for row in rows.mappings()}
        settings = stored_curation(stored.get(KEY)) or CurationSettings()
        state = stored.get(STATE_KEY) or {}
        if not due(settings, parse_stamp(state.get("last_run_at")), stamp):
            return False
        value = json.dumps({**state, "last_run_at": stamp.isoformat()}, separators=(",", ":"), ensure_ascii=False)
        await connection.execute(text(UPSERT_SETTINGS), {"key": STATE_KEY, "value": value, "author": WORKER})
    return True


async def record_run(engine: AsyncEngine, *, removed: int, decisions: int) -> None:
    """Record what the pass did, leaving the stamped run time alone."""
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key FOR UPDATE
        """), {"key": STATE_KEY})).mappings().one_or_none()
        state = dict(row["value"]) if row is not None else {}
        value = json.dumps(
            {**state, "removed": removed, "decisions": decisions}, separators=(",", ":"), ensure_ascii=False,
        )
        await connection.execute(text(UPSERT_SETTINGS), {"key": STATE_KEY, "value": value, "author": WORKER})


async def curation_pass(engine: AsyncEngine) -> dict:
    """Curate the live memories once, when the schedule allows it."""
    if not await claim_due(engine):
        return {"ran": False}
    curator = Curator(MemoryStore(engine))
    decisions = await curator.plan()
    removed = await curator.apply_decisions(decisions)
    await record_run(engine, removed=removed, decisions=len(decisions))
    return {"ran": True, "removed": removed, "decisions": len(decisions)}
