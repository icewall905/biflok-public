"""KDE Plasma Wayland: the `Platform` from `base.py` over the xdg-desktop-portal session.

Capture and input both come from one combined portal session (`platform/portal.py`, 04 §4.2.1);
nothing here uses `ydotool`, uinput or root. Two pieces are still other tickets' work and are
deliberately honest stubs rather than fake successes:

* `active_window()` / `overlay_rect()` return None until the KWin helper lands (DB-14). The
  caller has to cope: with no overlay rect nothing is masked out of frames, and with no active
  window the privacy blocklist by window class is off (04 §4.2.4 says exactly this).
* `latest_frame()` returns None until a capture pipeline is injected (DB-12). The seam is
  `CapturePipeline`: `start(fd, stream)` receives the PipeWire file descriptor and the stream
  geometry from the portal, `stop()` gives them back, `latest_frame()` hands up `Frame`s.

Coordinate mapping (04 §4.2.3, 01 "Coordinate model"): the model always sees a 1280×720 frame
with the screen's content letterboxed inside it, and tool calls use frame pixels.
`map_frame_to_stream()` converts one frame point to the stream pixels
`NotifyPointerMotionAbsolute` wants, including the letterbox and a scale factor. The scale
factor is a measured fact, not a guess: `--calibrate` (DB-05) clicks known points and prints the
factor the portal turns out to use, and `derive_pointer_scale()` computes it from a run.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Protocol, runtime_checkable

from .base import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    Rect,
    Signal,
    StartInfo,
    WindowInfo,
    frame_size_for,
)
from .portal import (
    AXIS_HORIZONTAL,
    AXIS_VERTICAL,
    DEFAULT_APP_ID,
    DEVICE_KEYBOARD,
    DEVICE_POINTER,
    REQUEST_TIMEOUT,
    FdJeepneyTransport,
    PortalError,
    PortalSession,
    PortalTransport,
    StreamGeometry,
    button_code,
    read_restore_token,
    write_restore_token,
)

log = logging.getLogger(__name__)

#: Relative positions (u, v) inside the visible screen area that `--calibrate` clicks, as a
#: fraction of the letterbox: four corners and the centre, inset from the screen edges so that
#: no compositor edge gesture interferes.
CALIBRATION_POINTS: tuple[tuple[float, float], ...] = (
    (0.1, 0.1),
    (0.9, 0.1),
    (0.1, 0.9),
    (0.9, 0.9),
    (0.5, 0.5),
)

#: The acceptance target from 07-tickets DB-05, in stream pixels.
CALIBRATION_TOLERANCE_PX = 3.0


@runtime_checkable
class CapturePipeline(Protocol):
    """The capture seam DB-12 implements (04 §4.3).

    `start()` receives the raw PipeWire file descriptor the portal returned and the stream
    geometry it belongs to. The pipeline owns the descriptor from then on and closes it in
    `stop()` — GStreamer's `pipewiresrc fd=<fd>` keeps it for the lifetime of the pipeline.
    `stop()` may be called even when `start()` never ran, so the platform can clean up after a
    half-finished start.
    """

    async def start(self, fd: int, stream: StreamGeometry) -> None:
        """Start capturing from this PipeWire descriptor and node."""
        ...

    async def stop(self) -> None:
        """Stop capturing and close the descriptor."""
        ...

    def latest_frame(self) -> Frame | None:
        """The newest `Frame`, or None before the first sample and after `stop()`."""
        ...


# -- Coordinate mapping (pure functions, no portal needed) --------------------------------


def letterbox_rect(
    screen_width: int,
    screen_height: int,
    frame_width: int = FRAME_WIDTH,
    frame_height: int = FRAME_HEIGHT,
) -> Rect:
    """Where the screen's content sits inside the 1280×720 frame (01 "Coordinate model").

    The capture pipeline scales the stream with its aspect ratio kept and borders added
    (`videoscale add-borders=true`, 04 §4.3), so a 16:9 monitor fills the frame and a 21:9 one
    is centred with bars above and below.
    """
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError(f"screen size must be positive, not {screen_width}x{screen_height}")
    if frame_width <= 0 or frame_height <= 0:
        raise ValueError(f"frame size must be positive, not {frame_width}x{frame_height}")
    scale = min(frame_width / screen_width, frame_height / screen_height)
    width = screen_width * scale
    height = screen_height * scale
    return Rect(
        x=(frame_width - width) / 2.0,
        y=(frame_height - height) / 2.0,
        w=width,
        h=height,
    )


def map_frame_to_stream(
    x: float,
    y: float,
    *,
    letterbox: Rect,
    stream_width: int,
    stream_height: int,
    scale: float = 1.0,
) -> tuple[float, float]:
    """One point in 1280×720 frame pixels → the coordinate to send the portal (04 §4.2.3).

    The point is expressed relative to the visible area (the letterbox rect), moved into the
    stream's pixel space, and multiplied by `scale`. `scale` is 1.0 when the portal expects the
    same units as the stream size it reported; pass `derive_pointer_scale()`'s answer when
    calibration shows the portal wants the output's physical pixels instead (a 150 % monitor is
    then `scale=1.5`).

    Points outside the visible area (in the letterbox bars, or off the frame) are clamped to the
    screen's edges: the compositor clamps the far edge to the last pixel itself.
    """
    if letterbox.w <= 0 or letterbox.h <= 0:
        raise ValueError(f"letterbox must have a positive size, not {letterbox.w}x{letterbox.h}")
    if stream_width <= 0 or stream_height <= 0:
        raise ValueError(f"stream size must be positive, not {stream_width}x{stream_height}")
    if scale <= 0:
        raise ValueError(f"scale must be positive, not {scale}")
    u = min(max((x - letterbox.x) / letterbox.w, 0.0), 1.0)
    v = min(max((y - letterbox.y) / letterbox.h, 0.0), 1.0)
    return (u * stream_width * scale, v * stream_height * scale)


def letterbox_point(letterbox: Rect, u: float, v: float) -> tuple[float, float]:
    """A relative position inside the visible area (0…1, 0…1), in frame pixels."""
    return (letterbox.x + u * letterbox.w, letterbox.y + v * letterbox.h)


def point_error(
    expected: tuple[float, float], measured: tuple[float, float]
) -> float:
    """Euclidean distance between where a click should have landed and where it did, in px."""
    return math.hypot(measured[0] - expected[0], measured[1] - expected[1])


def derive_pointer_scale(
    requested: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    measured: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    *,
    low: float = 0.5,
    high: float = 4.0,
) -> float:
    """The `scale` a calibration run implies for `map_frame_to_stream`.

    `requested` are the stream coordinates we sent, `measured` the logical pixels the pointer
    actually landed on. When the pointer lands at `requested / k`, the portal divides by `k`
    (it treats the number as physical pixels on a `k` monitor), so the mapping has to
    pre-multiply by `k`; when the pointer lands where we asked, `k` is 1. Coordinates within
    2 px of the origin are ignored, because their relative error explodes, and the answer is
    the median of what is left, clamped to `[low, high]` so one wild click cannot run away.
    """
    factors: list[float] = []
    for (requested_x, requested_y), (measured_x, measured_y) in zip(requested, measured):
        for asked, got in ((requested_x, measured_x), (requested_y, measured_y)):
            if asked > 2.0 and got > 2.0:
                factors.append(asked / got)
    if not factors:
        return 1.0
    factors.sort()
    middle = len(factors) // 2
    median = (
        factors[middle]
        if len(factors) % 2
        else (factors[middle - 1] + factors[middle]) / 2.0
    )
    return min(max(median, low), high)


# -- The platform ------------------------------------------------------------------------


class KdeWaylandPlatform:
    """KDE Plasma Wayland: portal capture and portal input (04 §4.2).

    Pass `transport=` to use an existing bus connection (the tests pass a recorder, and the
    calibration mode passes none so `start()` opens one); pass `capture=` once DB-12 exists.
    `scale` is the pointer scale factor `--calibrate` measures; it only affects
    `pointer_move()`.
    """

    name = "kde-wayland"

    def __init__(
        self,
        *,
        transport: PortalTransport | None = None,
        capture: CapturePipeline | None = None,
        scale: float = 1.0,
        app_id: str = DEFAULT_APP_ID,
        restore_token_file: Path | None = None,
        cursor_mode: int | None = None,
        device_types: int = DEVICE_KEYBOARD | DEVICE_POINTER,
        request_timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        self.hotkey_activated: Signal[str] = Signal("hotkey_activated")
        self.hotkey_deactivated: Signal[str] = Signal("hotkey_deactivated")
        #: Fires when the compositor ends the portal session (04 §4.2.1 step 6): the app should
        #: show the disconnected state and offer "Reconnect".
        self.session_closed: Signal[None] = Signal("session_closed")
        self.app_id = app_id
        self.scale = scale
        #: Settings › frame size: the widest frame to send (0 = the screen's own width). Read at
        #: `start()`; the capture seam computes the same size from the same setting.
        self.frame_max_width = FRAME_WIDTH
        self._frame_size: tuple[int, int] = (FRAME_WIDTH, FRAME_HEIGHT)
        self.cursor_mode = cursor_mode
        self.device_types = device_types
        self.request_timeout = request_timeout
        self._capture = capture
        self._transport = transport
        self._transport_is_ours = False
        self._token_file = restore_token_file
        self._session: PortalSession | None = None
        self._stream: StreamGeometry | None = None
        self._letterbox: Rect | None = None

    # -- Platform interface ----------------------------------------------------------

    async def start(self, restore_token: str | None = None) -> StartInfo:
        """Open the combined portal session, save the restore token and hand DB-12 its fd."""
        if self._session is not None:
            raise PortalError("the KDE Wayland platform is already started")
        if self._transport is None:
            self._transport = await FdJeepneyTransport.open("SESSION")
            self._transport_is_ours = True
        token = restore_token if restore_token is not None else read_restore_token(
            self._token_file
        )
        if token:
            log.info("reusing the saved portal restore token")
        try:
            session = await PortalSession.open(
                transport=self._transport,
                app_id=self.app_id,
                restore_token=token,
                cursor_mode=self.cursor_mode,
                device_types=self.device_types,
                timeout=self.request_timeout,
            )
        except Exception:
            await self._close_own_transport()
            raise
        try:
            stream = session.stream
            if stream is None:  # pragma: no cover - PortalSession.open always sets it
                raise PortalError("the portal returned no screen-cast stream")
            session.closed.connect(self._on_session_closed)
            self._session = session
            self._stream = stream
            frame_width, frame_height = frame_size_for(
                stream.width, stream.height, self.frame_max_width
            )
            self._frame_size = (frame_width, frame_height)
            self._letterbox = letterbox_rect(
                stream.width, stream.height, frame_width=frame_width, frame_height=frame_height
            )
            if session.restore_token:
                try:
                    saved = write_restore_token(session.restore_token, self._token_file)
                except OSError as error:
                    log.warning("cannot save the portal restore token: %s", error)
                else:
                    log.info("saved the portal restore token to %s (mode 600)", saved)
            if self._capture is not None:
                descriptor = await session.open_pipewire_remote()
                await self._capture.start(descriptor, stream)
                log.info("capture pipeline started on stream node %s", stream.node_id)
        except Exception:
            await self.stop()
            raise
        return StartInfo(
            platform=self.name,
            screen_width=stream.width,
            screen_height=stream.height,
            frame_width=self._frame_size[0],
            frame_height=self._frame_size[1],
            letterbox=self._letterbox,
            restore_token=session.restore_token,
        )

    async def stop(self) -> None:
        """Stop capture, close the portal session and forget the stream."""
        if self._capture is not None:
            try:
                await self._capture.stop()
            except Exception:  # noqa: BLE001 - a broken pipeline must not block shutdown
                log.exception("stopping the capture pipeline failed")
        session, self._session = self._session, None
        self._stream = None
        self._letterbox = None
        if session is not None:
            session.closed.disconnect(self._on_session_closed)
            await session.close()
        await self._close_own_transport()

    @property
    def frame_size(self) -> tuple[int, int]:
        """The frame's (width, height) for the current stream (1280×720 before `start()`)."""
        return self._frame_size

    def set_capture_boost(self, boosted: bool) -> None:
        """Run capture at its turn rate (or back at the configured one); no-op without capture."""
        setter = getattr(self._capture, "set_boost", None)
        if callable(setter):
            setter(bool(boosted))

    def latest_frame(self) -> Frame | None:
        """The newest frame from the capture pipeline, or None while there is none (DB-12)."""
        if self._capture is None:
            return None
        return self._capture.latest_frame()

    async def pointer_move(self, x: float, y: float) -> None:
        """Move the pointer to frame coordinates, through the mapping in 04 §4.2.3."""
        stream_x, stream_y = self.map_to_stream(x, y)
        await self._require_session().notify_pointer_motion_absolute(
            stream_x, stream_y, node_id=self._require_stream().node_id
        )

    async def pointer_button(self, button: str, pressed: bool) -> None:
        """Press or release `left`/`middle`/`right` at the current pointer position."""
        code = button_code(button)
        await self._require_session().notify_pointer_button(code, pressed)

    async def scroll(self, dx: int, dy: int) -> None:
        """Turn the wheel by whole steps; positive is right/down (04 §4.2.1)."""
        session = self._require_session()
        if dx:
            await session.notify_pointer_axis_discrete(AXIS_HORIZONTAL, int(dx))
        if dy:
            await session.notify_pointer_axis_discrete(AXIS_VERTICAL, int(dy))

    async def key(self, keysym: int, pressed: bool) -> None:
        """Press or release one keysym (04 §4.2.2)."""
        await self._require_session().notify_keyboard_keysym(int(keysym), pressed)

    def active_window(self) -> WindowInfo | None:
        """None until the KWin helper reports the focused window (DB-14)."""
        return None

    def overlay_rect(self) -> Rect | None:
        """None until the KWin helper reports the overlay's geometry (DB-14)."""
        return None

    # -- Extra surface, for the calibration mode and DB-13 ---------------------------

    @property
    def session(self) -> PortalSession | None:
        """The live portal session, for the calibration mode (DB-05) to inspect and probe."""
        return self._session

    @property
    def stream(self) -> StreamGeometry | None:
        """The stream geometry from the portal, or None while not started."""
        return self._stream

    @property
    def letterbox(self) -> Rect | None:
        """The letterbox of the current stream inside the 1280×720 frame."""
        return self._letterbox

    @property
    def connected(self) -> bool:
        """True while a stream is live: after a successful `start()`, not after `stop()` and
        not after the portal sent `Session.Closed` (input would go nowhere)."""
        return self._session is not None and self._stream is not None

    def map_to_stream(self, x: float, y: float) -> tuple[float, float]:
        """Frame coordinates → stream coordinates, with this session's letterbox and scale."""
        stream = self._require_stream()
        letterbox = self._letterbox
        if letterbox is None:  # pragma: no cover - set together with the stream
            raise PortalError("the platform is not started")
        return map_frame_to_stream(
            x,
            y,
            letterbox=letterbox,
            stream_width=stream.width,
            stream_height=stream.height,
            scale=self.scale,
        )

    # -- Internals -------------------------------------------------------------------

    async def _close_own_transport(self) -> None:
        """Close the bus connection, but only when `start()` opened it."""
        if self._transport_is_ours and self._transport is not None:
            transport, self._transport = self._transport, None
            self._transport_is_ours = False
            await transport.close()

    def _on_session_closed(self, _value: None) -> None:
        self._stream = None
        self._letterbox = None
        self.session_closed.emit(None)

    def _require_session(self) -> PortalSession:
        if self._session is None:
            raise PortalError("the KDE Wayland platform is not started")
        return self._session

    def _require_stream(self) -> StreamGeometry:
        if self._stream is None:
            raise PortalError("the KDE Wayland platform has no stream")
        return self._stream


__all__ = [
    "CALIBRATION_POINTS",
    "CALIBRATION_TOLERANCE_PX",
    "CapturePipeline",
    "KdeWaylandPlatform",
    "derive_pointer_scale",
    "letterbox_point",
    "letterbox_rect",
    "map_frame_to_stream",
    "point_error",
]
