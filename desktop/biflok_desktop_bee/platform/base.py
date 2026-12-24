"""The `Platform` protocol and the value types that cross it.

`platform/base.py` (04 §4.2) is the seam between the app and the desktop: one combined
xdg-desktop-portal session gives the PipeWire stream and pointer/keyboard injection (DB-05),
a KWin script reports the active window and the overlay rectangle (DB-14), and global
shortcuts arrive as `hotkey_activated` / `hotkey_deactivated` (DB-15).

The fake platform (`platform/fake.py`) implements the same interface, so every ticket above
this layer is testable without a display or a consent dialog.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass
from typing import Any, Callable, Generic, Protocol, TypeVar, runtime_checkable

FRAME_WIDTH = 1280
FRAME_HEIGHT = 720

#: The largest frame the app sends (the server refuses bigger ones): 4K wide, 2400 tall.
FRAME_MAX_WIDTH = 3840
FRAME_MAX_HEIGHT = 2400

#: Frame width choices for Settings: 0 is the screen's own width (capped at `FRAME_MAX_WIDTH`).
FRAME_WIDTH_CHOICES = (1280, 1920, 2560, 3440, 0)

#: Capture rate bounds: at most 2 frames a second, at least one every 10 seconds.
CAPTURE_FPS_MIN = 0.1
CAPTURE_FPS_MAX = 2.0
CAPTURE_FPS_DEFAULT = 1.0


def clamp_fps(fps: float) -> float:
    """`fps` held inside 0.1–2 frames a second."""
    return min(CAPTURE_FPS_MAX, max(CAPTURE_FPS_MIN, float(fps)))


def frame_size_for(screen_width: int, screen_height: int, max_width: int = FRAME_WIDTH) -> tuple[int, int]:
    """The frame for a screen: its own aspect, `max_width` wide at most (0 = the screen's width).

    The frame keeps the screen's shape, so an ultrawide screen is not letterboxed into 16:9 and
    every frame pixel shows the screen. It never upscales, never passes `FRAME_MAX_WIDTH` ×
    `FRAME_MAX_HEIGHT`, and both sides are even (the video caps need that).
    """
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError(f"the screen size must be positive, not {screen_width}x{screen_height}")
    target = screen_width if max_width <= 0 else min(int(max_width), screen_width)
    target = min(target, FRAME_MAX_WIDTH)
    scale = target / screen_width
    if screen_height * scale > FRAME_MAX_HEIGHT:
        scale = FRAME_MAX_HEIGHT / screen_height
    width = max(2, round(screen_width * scale) // 2 * 2)
    height = max(2, round(screen_height * scale) // 2 * 2)
    return width, height

#: Buttons `Platform.pointer_button` accepts, in evdev terms (04 §4.2.1).
BUTTONS = ("left", "middle", "right")

#: Global shortcut ids from 04 §4.2.5.
HOTKEYS = ("ask", "overlay", "stop", "talk", "watch")

#: What `hello.capabilities` can advertise (02, client → server).
CAPABILITIES = ("click", "drag", "key", "scroll", "type")

Payload = TypeVar("Payload")

log = logging.getLogger(__name__)


class Signal(Generic[Payload]):
    """A minimal callback registry used instead of a Qt signal.

    Both the Qt implementation and tests use it the same way: `connect` a plain callable,
    `emit` a value, `disconnect` when the listener goes away. A listener that returns an
    awaitable is scheduled on the running event loop; listeners run in connection order.
    """

    __slots__ = ("_callbacks", "name")

    def __init__(self, name: str) -> None:
        self.name = name
        self._callbacks: list[Callable[[Payload], Any]] = []

    def connect(self, callback: Callable[[Payload], Any]) -> None:
        """Listen to this signal. Connecting the same callable twice is a no-op."""
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def disconnect(self, callback: Callable[[Payload], Any]) -> None:
        """Stop listening. Disconnecting an unknown callable is a no-op."""
        try:
            self._callbacks.remove(callback)
        except ValueError:
            pass

    @property
    def listeners(self) -> tuple[Callable[[Payload], Any], ...]:
        """The connected callables, in connection order."""
        return tuple(self._callbacks)

    def emit(self, value: Payload) -> None:
        """Call every listener with `value`; an awaitable result runs as a task."""
        for callback in tuple(self._callbacks):
            result = callback(value)
            if inspect.isawaitable(result):
                _schedule(result, self.name, callback)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Signal({self.name!r}, listeners={len(self._callbacks)})"


def _schedule(awaitable: Any, name: str, callback: Callable[..., Any]) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        close = getattr(awaitable, "close", None)
        if close is not None:
            close()
        log.warning(
            "signal %s: listener %r returned a coroutine with no running event loop; dropped",
            name,
            callback,
        )
        return
    loop.create_task(awaitable)


@dataclass(frozen=True, slots=True)
class Rect:
    """A rectangle in 1280×720 frame coordinates (float pixels, top-left origin)."""

    x: float
    y: float
    w: float
    h: float

    def contains(self, x: float, y: float) -> bool:
        """True when the point is inside the rectangle (left/top inclusive, right/bottom not)."""
        return self.x <= x < self.x + self.w and self.y <= y < self.y + self.h


@dataclass(frozen=True, slots=True)
class FrameMeta:
    """The geometry that goes with a frame: screen size and the letterbox inside the frame."""

    screen_width: int
    screen_height: int
    frame_width: int = FRAME_WIDTH
    frame_height: int = FRAME_HEIGHT
    letterbox: Rect = Rect(0.0, 0.0, float(FRAME_WIDTH), float(FRAME_HEIGHT))


@dataclass(frozen=True, slots=True)
class Frame:
    """One captured frame: JPEG bytes, a 64-bit dHash, the capture time and its geometry."""

    jpeg: bytes
    dhash: int
    timestamp: float
    meta: FrameMeta

    @property
    def width(self) -> int:
        """Frame width in pixels (always 1280 for v1)."""
        return self.meta.frame_width

    @property
    def height(self) -> int:
        """Frame height in pixels (always 720 for v1)."""
        return self.meta.frame_height


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """The active window, as the KWin helper reports it (04 §4.2.4)."""

    app: str
    title: str = ""
    pid: int | None = None


@dataclass(frozen=True, slots=True)
class StartInfo:
    """What `Platform.start` reports once capture and input are live."""

    platform: str
    screen_width: int
    screen_height: int
    frame_width: int = FRAME_WIDTH
    frame_height: int = FRAME_HEIGHT
    letterbox: Rect = Rect(0.0, 0.0, float(FRAME_WIDTH), float(FRAME_HEIGHT))
    restore_token: str | None = None
    capabilities: tuple[str, ...] = CAPABILITIES


@runtime_checkable
class Platform(Protocol):
    """Capture, input and window/hotkey reporting for one desktop (04 §4.2)."""

    hotkey_activated: Signal[str]
    hotkey_deactivated: Signal[str]

    async def start(self, restore_token: str | None) -> StartInfo:
        """Open the capture stream and input injection, reusing `restore_token` if given."""
        ...

    async def stop(self) -> None:
        """Close capture and input and drop the current frame."""
        ...

    def latest_frame(self) -> Frame | None:
        """The newest frame, or None before `start` and after `stop`."""
        ...

    async def pointer_move(self, x: float, y: float) -> None:
        """Move the pointer to frame coordinates."""
        ...

    async def pointer_button(self, button: str, pressed: bool) -> None:
        """Press or release a `BUTTONS` button at the current pointer position."""
        ...

    async def scroll(self, dx: int, dy: int) -> None:
        """Turn the wheel by whole steps; positive is right/down."""
        ...

    async def key(self, keysym: int, pressed: bool) -> None:
        """Press or release a keysym (X11 keysym values, 04 §4.2.2)."""
        ...

    def active_window(self) -> WindowInfo | None:
        """The focused window, or None while unknown."""
        ...

    def overlay_rect(self) -> Rect | None:
        """The overlay's rectangle in frame coordinates, or None while unknown."""
        ...


__all__ = [
    "BUTTONS",
    "CAPABILITIES",
    "CAPTURE_FPS_DEFAULT",
    "CAPTURE_FPS_MAX",
    "CAPTURE_FPS_MIN",
    "FRAME_HEIGHT",
    "FRAME_MAX_HEIGHT",
    "FRAME_MAX_WIDTH",
    "FRAME_WIDTH",
    "FRAME_WIDTH_CHOICES",
    "HOTKEYS",
    "Frame",
    "FrameMeta",
    "Platform",
    "Rect",
    "Signal",
    "StartInfo",
    "WindowInfo",
    "clamp_fps",
    "frame_size_for",
]
