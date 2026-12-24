"""The memory v2 switches, read from the settings row and kept for a moment.

Every turn that runs while memory v2 is on reads these switches, so the section is
cached for ``CACHE_SECONDS`` and a failed read falls back to the last known values: a
turn never fails over settings. Values come back clamped, because the console, a hand
edit of the row and an older release may all leave something out of range behind.
"""

from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, fields
import logging
import math
from time import monotonic
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .settings_store import timestamp, write_settings_row

LOGGER = logging.getLogger(__name__)
KEY = "memory_v2"
SECTION = "memory_v2"
CACHE_SECONDS = 30.0


def between(default: int | float, low: int | float, high: int | float):
    """A number kept inside the range the console and a stored row are held to."""
    return field(default=default, metadata={"low": low, "high": high})


def flag(default: bool = False):
    """A switch that reads back as a switch, or as its default."""
    return field(default=default, metadata={"kind": "bool"})


def kept(item: Any, value: Any) -> Any:
    """One stored value inside its field's range, or the field's default."""
    if item.metadata.get("kind") == "bool":
        return value if isinstance(value, bool) else item.default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return item.default
    low, high = item.metadata["low"], item.metadata["high"]
    return type(item.default)(min(max(value, low), high))


@dataclass(frozen=True)
class MemoryV2Settings:
    """What memory v2 may use in a turn: how much history, how much recall, how sticky a voice."""

    # Off means every prompt path behaves exactly as it did before memory v2.
    enabled: bool = flag()
    # A run of turns closer together than this is one session; a longer gap closes it.
    session_gap_min: int = between(30, 1, 1_440)
    # How many past exchanges of the person's own thread go in front of the turn.
    personal_history_turns: int = between(12, 0, 30)
    satellite_thread_turns: int = between(6, 0, 30)
    satellite_window_min: int = between(10, 0, 1_440)
    # An unrecognized voice on the same satellite this soon after a recognized one keeps the thread.
    sticky_seconds: int = between(180, 0, 3_600)
    recall_budget_chars: int = between(1_600, 0, 8_000)
    recall_max_items: int = between(6, 0, 20)
    recall_min_score: float = between(0.35, 0.0, 1.0)
    # A session with fewer exchanges than this is not worth an episode.
    episode_min_turns: int = between(2, 1, 50)

    def __post_init__(self) -> None:
        for item in fields(self):
            object.__setattr__(self, item.name, kept(item, getattr(self, item.name)))


def from_value(value: Any) -> MemoryV2Settings:
    """Read a stored section as the switches a turn uses, ignoring anything else in it."""
    saved = value if isinstance(value, dict) else {}
    known = {item.name for item in fields(MemoryV2Settings)}
    return MemoryV2Settings(**{name: saved[name] for name in saved if name in known})


@asynccontextmanager
async def connection(source: Any):
    """Run against the caller's session, or against a connection of the engine's own."""
    if isinstance(source, AsyncEngine):
        async with source.connect() as opened:
            yield opened
    else:
        yield source


async def stored(source: Any) -> Any:
    """The stored section, read from a session or from an engine."""
    async with connection(source) as opened:
        return await opened.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})


_cached: tuple[float, MemoryV2Settings] | None = None


def invalidate() -> None:
    """Make the next load read the settings row again."""
    global _cached
    _cached = None


def peek() -> MemoryV2Settings | None:
    """The switches the last turn loaded, for code that cannot wait on the database."""
    return _cached[1] if _cached is not None else None


async def load(source: Any) -> MemoryV2Settings:
    """The switches for this turn, re-read at most every ``CACHE_SECONDS``.

    A read that fails keeps the switches this process last saw, or the defaults, and the
    next turn tries the row again.
    """
    global _cached
    cached = _cached
    if cached is not None and cached[0] > monotonic():
        return cached[1]
    try:
        saved = from_value(await stored(source))
    except (SQLAlchemyError, TimeoutError):
        LOGGER.warning("Could not read the memory v2 settings; keeping the switches this process has.")
        return cached[1] if cached is not None else MemoryV2Settings()
    _cached = (monotonic() + CACHE_SECONDS, saved)
    return saved


def public_value(
    saved: dict | None, updated_at: Any = None, updated_by: str | None = None,
) -> dict:
    """Describe the section for the console."""
    return {**asdict(from_value(saved)), "updated_at": timestamp(updated_at), "updated_by": updated_by}


async def public(source: Any) -> dict:
    """The console's view of the saved section, read straight from the row."""
    async with connection(source) as opened:
        row = (await opened.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    if row is None:
        return public_value(None)
    return public_value(row["value"], row["updated_at"], row["updated_by"])


async def save(engine: AsyncEngine, author: str, data: MemoryV2Settings) -> dict:
    """Store the clamped section and the revision that says who changed it."""
    async with engine.begin() as opened:
        saved = await write_settings_row(opened, author, KEY, SECTION, asdict(data))
    invalidate()
    return public_value(saved["value"], saved["updated_at"], saved["updated_by"])
