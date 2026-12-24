"""One screen for the owner's phone: `remote.snapshot` → `snapshot.result` (android-app-plan/04 §4.4).

The capture pipeline already keeps the newest frame with the overlay masked out, so a snapshot
is that frame, waited for briefly when capture has not produced one yet. A blocklisted window
in front (06 §6.3) answers `private: true` with no frame. Nothing is written to disk: the frame
lives in this message and nowhere else, and the debug-frames option does not apply.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from . import protocol

log = logging.getLogger(__name__)

#: How long a snapshot waits for capture's first frame.
FIRST_FRAME_SECONDS = 5.0
POLL_SECONDS = 0.1


async def take_snapshot(
    snapshot_id: str,
    *,
    latest_frame: Callable[[], Any],
    is_private: Callable[[], bool],
    active_window: Callable[[], protocol.ActiveWindow | None],
    wait: float = FIRST_FRAME_SECONDS,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> protocol.SnapshotResult:
    """The `snapshot.result` for one phone request; never raises."""
    try:
        if is_private():
            return protocol.SnapshotResult(re=snapshot_id, frame=None, private=True)
        frame = latest_frame()
        waited = 0.0
        while frame is None and waited < wait:
            await sleep(POLL_SECONDS)
            waited += POLL_SECONDS
            frame = latest_frame()
        if frame is None or is_private():
            return protocol.SnapshotResult(re=snapshot_id, frame=None, private=frame is not None)
        jpeg = getattr(frame, "jpeg", None)
        if not jpeg or len(jpeg) > protocol.FRAME_MAX_BYTES:
            return protocol.SnapshotResult(re=snapshot_id, frame=None)
        data = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        return protocol.SnapshotResult(re=snapshot_id, frame=data, active_window=active_window())
    except Exception as error:  # noqa: BLE001 - a failed snapshot is no frame, not a crash
        log.warning("the snapshot failed (%s)", type(error).__name__)
        return protocol.SnapshotResult(re=snapshot_id, frame=None)


__all__ = ["FIRST_FRAME_SECONDS", "take_snapshot"]
