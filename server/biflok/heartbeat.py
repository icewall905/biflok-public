"""The worker's sign of life, for the container's health check.

The API has ``/healthz``; the worker serves nothing, so a loop that hung kept looking fine while
timers and reminders stood still. The loop touches a file on every pass and the check reads its age.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

# One pass may deliver notifications and curate memories with a model, so it can take minutes.
STALE_SECONDS = 300.0


def path() -> Path:
    return Path(tempfile.gettempdir()) / "biflok-worker-heartbeat"


def beat() -> None:
    try:
        path().touch()
        os.utime(path())
    except OSError:
        pass  # A full or read-only disk must not stop reminders; the check reports it.


# The file is only seen inside the worker's own container, so the database hears of it as well.
KEY = "worker_state"
SAVE_SECONDS = 30.0
_saved = 0.0


async def save(engine) -> None:
    """Tell the API that the loop turns, at most twice a minute."""
    global _saved
    if time.monotonic() - _saved < SAVE_SECONDS and _saved:
        return
    from sqlalchemy import text

    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO settings (key, value, updated_by) VALUES (:key, jsonb_build_object('at', now()), 'worker')
            ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = now(), updated_by = excluded.updated_by
        """), {"key": KEY})
    _saved = time.monotonic()


def alive(now: float | None = None) -> bool:
    try:
        return (time.time() if now is None else now) - path().stat().st_mtime < STALE_SECONDS
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(0 if alive() else 1)
