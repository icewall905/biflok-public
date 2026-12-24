"""The platform layer: capture, input and window/hotkey events behind one interface.

Everything above this package talks to `Platform` only (04 §4.2), so the whole app runs on
the fake platform in tests and with `--fake-platform` on a machine without portals.

`KdeWaylandPlatform` is the v1 implementation: one combined xdg-desktop-portal session
(`platform/portal.py`) for capture and input, with the KWin helper's window information still
to come (DB-14). `map_frame_to_stream` is the frame → stream coordinate mapping (04 §4.2.3).
"""

from __future__ import annotations

from .base import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    HOTKEYS,
    Frame,
    FrameMeta,
    Platform,
    Rect,
    Signal,
    StartInfo,
    WindowInfo,
)
from .fake import FakePlatform
from .kde_wayland import (
    CALIBRATION_POINTS,
    CALIBRATION_TOLERANCE_PX,
    CapturePipeline,
    KdeWaylandPlatform,
    derive_pointer_scale,
    letterbox_rect,
    map_frame_to_stream,
)
from .portal import (
    DEFAULT_APP_ID,
    JeepneyTransport,
    PortalCallError,
    PortalError,
    PortalResponseError,
    PortalSession,
    PortalTransport,
    PortalUnavailable,
    StreamGeometry,
    delete_restore_token,
    read_restore_token,
    restore_token_path,
    write_restore_token,
)

__all__ = [
    "CALIBRATION_POINTS",
    "CALIBRATION_TOLERANCE_PX",
    "DEFAULT_APP_ID",
    "FRAME_HEIGHT",
    "FRAME_WIDTH",
    "HOTKEYS",
    "CapturePipeline",
    "FakePlatform",
    "Frame",
    "FrameMeta",
    "JeepneyTransport",
    "KdeWaylandPlatform",
    "Platform",
    "PortalCallError",
    "PortalError",
    "PortalResponseError",
    "PortalSession",
    "PortalTransport",
    "PortalUnavailable",
    "Rect",
    "Signal",
    "StartInfo",
    "StreamGeometry",
    "WindowInfo",
    "delete_restore_token",
    "derive_pointer_scale",
    "letterbox_rect",
    "map_frame_to_stream",
    "read_restore_token",
    "restore_token_path",
    "write_restore_token",
]
