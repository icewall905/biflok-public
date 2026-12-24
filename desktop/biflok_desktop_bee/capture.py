"""Capture: the portal's PipeWire stream becomes 1 fps 1280×720 JPEG frames in a ring buffer.

04 §4.3 fixes the pipeline; only the video source is substitutable, so tests run the identical
element chain on `videotestsrc`. This module never imports `platform/portal.py`: the portal's
remote `fd` (an int) and the stream's `node_id` plus the stream width/height are the whole seam
DB-05 hands over.

On every sample, on GStreamer's streaming thread: numpy RGB → mask the overlay rectangle (filled
grey, labelled "Desktop Bee") → 64-bit dHash over a 9×8 greyscale → JPEG q70 through Pillow → a
`Frame` into the ring buffer. Frames live in memory only (01 "Frame budget", 06 §6.5); when the
caller says a blocklisted window is active, the real pixels are never even read and a cached
"Private window — hidden" placeholder takes their place (06 §6.3).

Frames are handed to the asyncio loop with `loop.call_soon_threadsafe`, so nothing in here ever
blocks the loop: the streaming thread does the work and the loop only fans the finished `Frame`
out to listeners and to `settle()`.
"""

from __future__ import annotations

import asyncio
import io
import logging
import threading
import time
from collections import deque
from fractions import Fraction
from functools import lru_cache
from typing import Callable

import gi
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .platform.base import FRAME_HEIGHT, FRAME_WIDTH, Frame, FrameMeta, Rect, clamp_fps

# The version pin has to run before the typelib is imported, which puts this import behind a
# statement instead of at the top of the block.
gi.require_version("Gst", "1.0")

from gi.repository import GLib, Gst  # noqa: E402  (needs the version pin above)

log = logging.getLogger(__name__)

#: One frame per second by default, into a 30-slot ring of JPEGs (01 "Frame budget"). Settings
#: may pick 0.1–2 fps and a bigger frame; during a turn the rate is raised to `BOOST_FPS`.
CAPTURE_FPS = 1
BOOST_FPS = 2.0
RING_SIZE = 30
JPEG_QUALITY = 70

#: The pipeline always runs at this rate, and `Capture._due` drops what the current rate does not
#: want. The rate caps must never change while it plays: that renegotiates `pipewiresrc`, which
#: then stops delivering for good, and everyone downstream keeps the last frame for ever.
PIPELINE_FPS = BOOST_FPS

#: The pipeline 04 §4.3 fixes. `{source}` is the source (tests use videotestsrc); the trailing
#: caps pin the frame size, which is the model's coordinate space.
PIPELINE = (
    "{source} "
    "! videorate "
    "! video/x-raw,framerate={rate} "
    "! videoconvert "
    "! videoscale add-borders=true "
    "! video/x-raw,format=RGB,width={width},height={height},pixel-aspect-ratio=1/1 "
    "! appsink name=sink max-buffers=1 drop=true emit-signals=true"
)


def rate_fraction(fps: float) -> str:
    """GStreamer's `N/D` for a rate in 0.1–2 fps (0.1 → `1/10`, 0.5 → `1/2`, 2 → `2/1`)."""
    value = Fraction(clamp_fps(fps)).limit_denominator(10)
    return f"{value.numerator}/{value.denominator}"

#: dHash geometry: resampling to 9×8 greyscale gives 8×8 neighbour comparisons, one bit each.
DHASH_WIDTH = 9
DHASH_HEIGHT = 8

#: `settle()` bounds (04 §4.3): at least 300 ms, at most 1.5 s, "stable" is a Hamming distance ≤ 2.
SETTLE_MIN_SECONDS = 0.3
SETTLE_MAX_SECONDS = 1.5
SETTLE_HAMMING = 2

#: How often the capture logs how many frames it got and how many of them differed.
CAPTURE_HEALTH_SECONDS = 60.0

#: How often `settle()` looks again when no new frame woke it (a missed wake-up is harmless).
SETTLE_POLL_SECONDS = 0.05

#: What the frame shows while a blocklisted window is active (06 §6.3), never the real screen.
PRIVATE_LABEL = "Private window — hidden"
PRIVATE_CAPTION = "Desktop Bee"
PRIVATE_BACKGROUND = (32, 34, 40)
PRIVATE_BORDER = (110, 120, 140)
PRIVATE_TEXT = (236, 239, 244)
PRIVATE_MUTED = (150, 160, 175)

#: The mask that hides our own overlay from the model (01 "Coordinate model").
MASK_LABEL = "Desktop Bee"
MASK_FILL = (100, 100, 100)
MASK_TEXT = (245, 245, 245)
MASK_MIN_FONT = 11
MASK_MAX_FONT = 26

#: Sans fonts to try before Pillow's bundled default (which lacks the private label's em dash).
_FONT_CANDIDATES = ("DejaVuSans.ttf", "NotoSans-Regular.ttf", "LiberationSans-Regular.ttf")

#: The protocol's frame limit (02 "Limits"); a bigger JPEG would be refused as `bad_frame`.
MAX_FRAME_BYTES = 3_145_728

#: What one frame should stay under, so an `observe` carrying two of them (base64, +33 %) fits
#: the protocol's 8 MiB message cap. A text-dense high-resolution screen at q70 can pass that;
#: such a frame is re-encoded at the next lower quality until it fits.
FRAME_BUDGET_BYTES = 2_400_000
FALLBACK_QUALITIES = (55, 40, 30)

_gst_lock = threading.Lock()
_gst_ready = False


class CaptureError(RuntimeError):
    """The pipeline could not be built, started or understood."""


def gst_init() -> None:
    """Initialise GStreamer once per process (`Gst.init` is idempotent but not free)."""
    global _gst_ready
    with _gst_lock:
        if not _gst_ready:
            Gst.init(None)
            _gst_ready = True


def portal_source(fd: int, node_id: int) -> str:
    """The `pipewiresrc` element for a portal remote, exactly as 04 §4.3 writes it.

    `fd` is `ScreenCast.OpenPipeWireRemote`'s file descriptor and `node_id` the stream node from
    `RemoteDesktop.Start` (04 §4.2.1 steps 3 and 4). Nothing here closes the descriptor:
    `pipewiresrc` connects through `pw_context_connect_fd()`, whose contract is that "the socket
    will be closed automatically on disconnect or error", so stopping the pipeline (NULL) releases
    it. A second `os.close()` would shut a descriptor that may already belong to someone else.
    """
    return f"pipewiresrc fd={int(fd)} path={int(node_id)} do-timestamp=true keepalive-time=1000"


def pipeline_description(
    source: str,
    *,
    fps: float = PIPELINE_FPS,
    width: int = FRAME_WIDTH,
    height: int = FRAME_HEIGHT,
) -> str:
    """The launch line for `source` at `fps`, producing `width`×`height` frames."""
    return PIPELINE.format(source=source, rate=rate_fraction(fps), width=int(width), height=int(height))


def letterbox_rect(
    screen_width: int,
    screen_height: int,
    *,
    frame_width: int = FRAME_WIDTH,
    frame_height: int = FRAME_HEIGHT,
) -> Rect:
    """Where the screen sits inside the letterboxed frame (01 "Coordinate model").

    `videoscale add-borders=true` scales the stream to fit and pads the rest with black, so the
    content rect is the aspect-preserving fit, centred. The input layer maps frame → stream
    coordinates through exactly this rectangle (04 §4.2.3).
    """
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError(
            f"the stream size must be positive, not {screen_width}x{screen_height}"
        )
    scale = min(frame_width / screen_width, frame_height / screen_height)
    width = min(frame_width, max(1, round(screen_width * scale)))
    height = min(frame_height, max(1, round(screen_height * scale)))
    return Rect(
        x=(frame_width - width) / 2.0,
        y=(frame_height - height) / 2.0,
        w=float(width),
        h=float(height),
    )


def dhash(image: Image.Image) -> int:
    """A 64-bit difference hash: 9×8 greyscale, one bit per horizontal neighbour pair."""
    pixels = np.asarray(
        image.convert("L").resize((DHASH_WIDTH, DHASH_HEIGHT), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )
    bits = (pixels[:, :-1] > pixels[:, 1:]).reshape(-1)
    return int.from_bytes(np.packbits(bits).tobytes(), "big")


def hamming(left: int, right: int) -> int:
    """How many bits two dHashes differ in (0 for identical frames)."""
    return int(left ^ right).bit_count()


def encode_jpeg(image: Image.Image, *, quality: int = JPEG_QUALITY) -> bytes:
    """Encode a frame as baseline JPEG at `quality` (01 "Frame budget": q70)."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def mask_overlay(image: Image.Image, rect: Rect | None) -> Image.Image:
    """Fill `rect` with grey and label it, so our own overlay never reaches the model.

    `rect` is in 1280×720 frame coordinates (`Platform.overlay_rect`, 04 §4.2.4). It is clamped to
    the image; the image is modified in place and returned, because this runs on the freshly
    converted capture buffer where a copy would just cost 2.7 MB per frame.
    """
    if rect is None:
        return image
    left = max(0, round(rect.x))
    top = max(0, round(rect.y))
    right = min(image.width, round(rect.x + rect.w))
    bottom = min(image.height, round(rect.y + rect.h))
    if right - left < 2 or bottom - top < 2:
        return image

    draw = ImageDraw.Draw(image)
    draw.rectangle((left, top, right - 1, bottom - 1), fill=MASK_FILL)
    size = min(MASK_MAX_FONT, max(MASK_MIN_FONT, round(min(right - left, bottom - top) * 0.06)))
    font = _label_font(size)
    box = draw.textbbox((0, 0), MASK_LABEL, font=font)
    if box[2] - box[0] > right - left - 8:
        font = _label_font(MASK_MIN_FONT)
        box = draw.textbbox((0, 0), MASK_LABEL, font=font)
    text_width, text_height = box[2] - box[0], box[3] - box[1]
    draw.text(
        (
            left + (right - left - text_width) / 2 - box[0],
            top + (bottom - top - text_height) / 2 - box[1],
        ),
        MASK_LABEL,
        font=font,
        fill=MASK_TEXT,
    )
    return image


def frame_from_rgb(
    rgb: np.ndarray,
    *,
    meta: FrameMeta,
    timestamp: float,
    overlay_rect: Rect | None = None,
    quality: int = JPEG_QUALITY,
) -> Frame:
    """One sample → one `Frame`: mask, then hash, then JPEG, in that order (04 §4.3).

    Masking before hashing is what keeps the bee's own overlay from flapping the dHash; masking
    before encoding is what keeps the overlay's chat out of the model's view.
    """
    if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8:
        raise ValueError(f"expected an RGB uint8 array, not {rgb.dtype}{rgb.shape}")
    image = mask_overlay(Image.fromarray(rgb), overlay_rect)
    jpeg = encode_jpeg(image, quality=quality)
    for lower in FALLBACK_QUALITIES:
        if len(jpeg) <= FRAME_BUDGET_BYTES or lower >= quality:
            break
        jpeg = encode_jpeg(image, quality=lower)
    if len(jpeg) > MAX_FRAME_BYTES:  # pragma: no cover - needs a pathological screen
        log.warning("capture: a frame of %s bytes exceeds the protocol limit", len(jpeg))
    return Frame(jpeg=jpeg, dhash=dhash(image), timestamp=timestamp, meta=meta)


def private_frame(meta: FrameMeta, *, timestamp: float, quality: int = JPEG_QUALITY) -> Frame:
    """The placeholder that replaces a frame while a blocklisted window is active (06 §6.3).

    The artwork is drawn once and cached: the placeholder is byte-identical every time, which is
    also what lets a test prove that no real pixels were stored.
    """
    jpeg, hash_value = _placeholder_artwork(meta.frame_width, meta.frame_height, quality)
    return Frame(jpeg=jpeg, dhash=hash_value, timestamp=timestamp, meta=meta)


@lru_cache(maxsize=4)
def _placeholder_artwork(width: int, height: int, quality: int) -> tuple[bytes, int]:
    """The private-window placeholder's JPEG and dHash, rendered once per size and quality."""
    image = Image.new("RGB", (width, height), PRIVATE_BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.rectangle((62, 62, width - 62, height - 62), outline=PRIVATE_BORDER, width=3)
    label = _label_font(30)
    box = draw.textbbox((0, 0), PRIVATE_LABEL, font=label)
    draw.text(
        (
            (width - (box[2] - box[0])) / 2 - box[0],
            height / 2 - (box[3] - box[1]) / 2 - box[1],
        ),
        PRIVATE_LABEL,
        font=label,
        fill=PRIVATE_TEXT,
    )
    caption = _label_font(18)
    cap_box = draw.textbbox((0, 0), PRIVATE_CAPTION, font=caption)
    draw.text(
        ((width - (cap_box[2] - cap_box[0])) / 2 - cap_box[0], height / 2 + 46 - cap_box[1]),
        PRIVATE_CAPTION,
        font=caption,
        fill=PRIVATE_MUTED,
    )
    return encode_jpeg(image, quality=quality), dhash(image)


@lru_cache(maxsize=8)
def _label_font(size: int) -> ImageFont.ImageFont:
    """A sans font at `size`, found through fontconfig when the system has one.

    Pillow's bundled default font cannot draw the em dash in `PRIVATE_LABEL` (it renders as a
    box), so a real sans font is preferred; without one the label still says what it means.
    """
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except (OSError, ValueError):
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


class FrameRing:
    """The last `capacity` frames, in memory only and safe to read from another thread."""

    __slots__ = ("_frames", "_lock")

    def __init__(self, capacity: int = RING_SIZE) -> None:
        if capacity < 1:
            raise ValueError(f"a ring needs at least one slot, not {capacity}")
        self._frames: deque[Frame] = deque(maxlen=int(capacity))
        self._lock = threading.Lock()

    @property
    def capacity(self) -> int:
        """How many frames the ring keeps."""
        return int(self._frames.maxlen or 0)

    def append(self, frame: Frame) -> None:
        """Add a frame, dropping the oldest one once the ring is full."""
        with self._lock:
            self._frames.append(frame)

    def latest(self) -> Frame | None:
        """The newest frame, or None while the ring is empty."""
        with self._lock:
            return self._frames[-1] if self._frames else None

    def recent(self, count: int) -> tuple[Frame, ...]:
        """The newest `count` frames, oldest first."""
        with self._lock:
            if count <= 0:
                return ()
            return tuple(self._frames)[-count:]

    def snapshot(self) -> tuple[Frame, ...]:
        """Every frame in the ring, oldest first."""
        with self._lock:
            return tuple(self._frames)

    def clear(self) -> None:
        """Drop every frame (called when capture stops: nothing outlives the stream)."""
        with self._lock:
            self._frames.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._frames)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"FrameRing(capacity={self.capacity}, frames={len(self)})"


class Capture:
    """The capture pipeline: a PipeWire stream in, `Frame`s in a ring buffer out (04 §4.3).

    Construct it from the portal's hand-off (`fd`, `node_id`, stream `width`/`height`) or with an
    explicit `source` element description, which is how tests run on `videotestsrc`. `start` and
    `stop` are async because building and tearing down a pipeline is I/O; they never block the
    loop, and the per-sample work happens on GStreamer's streaming thread.
    """

    def __init__(
        self,
        *,
        fd: int | None = None,
        node_id: int | None = None,
        screen_width: int = FRAME_WIDTH,
        screen_height: int = FRAME_HEIGHT,
        source: str | None = None,
        overlay_rect: Rect | None = None,
        ring_size: int = RING_SIZE,
        fps: float = CAPTURE_FPS,
        quality: int = JPEG_QUALITY,
        frame_width: int = FRAME_WIDTH,
        frame_height: int = FRAME_HEIGHT,
    ) -> None:
        if source is None:
            if fd is None or node_id is None:
                raise ValueError(
                    "capture needs the portal's fd and node_id, or an explicit source element"
                )
            source = portal_source(fd, node_id)
        if fps <= 0:
            raise ValueError(f"capture needs a positive frame rate, not {fps}")
        self._source = source
        self._fps = clamp_fps(fps)
        self._boosted = False
        self._last_kept: float | None = None  # GStreamer thread only, see `_due`
        self._quality = int(quality)
        self._meta = FrameMeta(
            screen_width=int(screen_width),
            screen_height=int(screen_height),
            frame_width=int(frame_width),
            frame_height=int(frame_height),
            letterbox=letterbox_rect(
                int(screen_width),
                int(screen_height),
                frame_width=int(frame_width),
                frame_height=int(frame_height),
            ),
        )
        self.ring = FrameRing(ring_size)
        self._overlay_rect = overlay_rect
        self._overlay_source: Callable[[], Rect | None] | None = None
        self._private = False
        self._listeners: list[Callable[[Frame], None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._new_frame: asyncio.Event | None = None
        self._pipeline: Gst.Pipeline | None = None
        self._bus_thread: threading.Thread | None = None
        self._bus_stop = threading.Event()
        self._running = False
        self.last_error: str | None = None
        # Capture health (GStreamer thread only): frames and distinct pictures since the last
        # line. A live screen changes at least once a minute (the panel clock), so a minute of
        # identical frames is a frozen stream, which nothing else would show.
        self._health_since = time.monotonic()
        self._health_frames = 0
        self._health_digests: set[int] = set()

    # -- Geometry and settings ----------------------------------------------------------

    @classmethod
    def for_stream(
        cls,
        fd: int,
        stream: object,
        *,
        fps: float = CAPTURE_FPS,
        frame_width: int = FRAME_WIDTH,
        frame_height: int = FRAME_HEIGHT,
    ) -> Capture:
        """The capture for DB-05's hand-off: a PipeWire `fd` plus its stream geometry.

        `stream` is anything carrying `node_id`, `width` and `height` — the portal's
        `StreamGeometry` — so this module never imports `platform/portal.py` to name the type.
        """
        try:
            node_id = int(getattr(stream, "node_id"))
            width = int(getattr(stream, "width"))
            height = int(getattr(stream, "height"))
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError(
                "a stream needs node_id, width and height, as the portal reports them"
            ) from error
        return cls(
            fd=fd,
            node_id=node_id,
            screen_width=width,
            screen_height=height,
            fps=fps,
            frame_width=frame_width,
            frame_height=frame_height,
        )

    @property
    def source(self) -> str:
        """The video source element description the pipeline is built from."""
        return self._source

    @property
    def meta(self) -> FrameMeta:
        """The geometry every frame carries: stream size plus the letterbox inside 1280×720."""
        return self._meta

    @property
    def fps(self) -> float:
        """The configured frames per second (0.1–2), before any turn boost."""
        return self._fps

    @property
    def effective_fps(self) -> float:
        """The rate frames are kept at now: the configured rate, or `BOOST_FPS` during a turn."""
        return max(self._fps, BOOST_FPS) if self._boosted else self._fps

    def set_boost(self, boosted: bool) -> None:
        """Raise the rate to `BOOST_FPS` while a turn runs, so an action's result shows quickly.

        At 1 frame per 10 seconds the bee would otherwise wait up to 10 s for the screen after
        each click. Only `_due` reads the rate; the running pipeline is left alone.
        """
        self._boosted = bool(boosted)

    def set_fps(self, fps: float) -> None:
        """Change the configured rate (0.1–2 fps) while running; Settings › capture rate."""
        self._fps = clamp_fps(fps)

    def _due(self, now: float) -> bool:
        """Whether the sample that arrived at `now` is kept at the current rate.

        Half a pipeline tick of slack keeps arrival jitter from skipping a wanted sample.
        """
        slack = 0.5 / PIPELINE_FPS
        if self._last_kept is not None and now - self._last_kept < 1 / self.effective_fps - slack:
            return False
        self._last_kept = now
        return True

    @property
    def running(self) -> bool:
        """True between a successful `start` and `stop` (or a pipeline failure)."""
        return self._running

    @property
    def private(self) -> bool:
        """True while a blocklisted window is active, so only the placeholder is stored."""
        return self._private

    def set_private(self, private: bool) -> None:
        """Hide the screen from now on (or show it again): 06 §6.3's placeholder frame.

        The caller decides — `safety.py` checks the blocklist against the active window — and this
        only records the decision. While it is set, the pipeline's pixels are never read, so a
        private frame cannot leak into the ring even transiently.
        """
        if self._private != private:
            log.info("capture: private windows %s", "active — screen hidden" if private else "clear")
        self._private = bool(private)

    @property
    def overlay_rect(self) -> Rect | None:
        """The overlay's rectangle in frame coordinates, as last set (04 §4.2.4)."""
        return self._overlay_rect

    def watch_overlay(self, source: Callable[[], Rect | None]) -> None:
        """Ask `source` where the overlay is for every frame, so no frame has it unmasked."""
        self._overlay_source = source

    def _mask_rect(self) -> Rect | None:
        """The overlay's place for the frame being made; the last known one if asking fails."""
        if self._overlay_source is not None:
            try:
                self._overlay_rect = self._overlay_source()
            except Exception as error:  # noqa: BLE001 - a mask must never stop a frame
                log.debug("the overlay mask could not be updated (%s)", type(error).__name__)
        return self._overlay_rect

    def set_overlay_rect(self, rect: Rect | None) -> None:
        """Move the mask; None masks nothing (the KWin helper does not know the overlay yet)."""
        self._overlay_rect = rect

    # -- Lifecycle ----------------------------------------------------------------------

    async def start(self) -> FrameMeta:
        """Build and play the pipeline and return the geometry its frames will carry."""
        if self._running:
            raise CaptureError("capture is already running")
        gst_init()
        loop = asyncio.get_running_loop()
        description = pipeline_description(
            self._source,
            width=self._meta.frame_width,
            height=self._meta.frame_height,
        )
        try:
            pipeline = Gst.parse_launch(description)
        except GLib.Error as error:
            raise CaptureError(f"cannot build the capture pipeline: {error.message}") from error
        sink = pipeline.get_by_name("sink")
        if sink is None:
            raise CaptureError("the capture pipeline has no appsink named 'sink'")

        self._loop = loop
        self._new_frame = asyncio.Event()
        self.last_error = None
        self._last_kept = None
        self._pipeline = pipeline
        sink.connect("new-sample", self._on_sample)
        self._bus_stop.clear()
        self._bus_thread = threading.Thread(
            target=self._watch_bus, args=(pipeline,), name="capture-bus", daemon=True
        )
        self._bus_thread.start()
        # Running is set before PLAYING so the first sample is not dropped on the floor; a refused
        # state change puts it back through the teardown below.
        self._running = True
        state = pipeline.set_state(Gst.State.PLAYING)
        if state == Gst.StateChangeReturn.FAILURE:
            await asyncio.to_thread(self._teardown)
            raise CaptureError("the capture pipeline refused to start")
        log.info(
            "capture started: %s fps, %sx%s frame, letterbox %s, ring %s",
            self._fps,
            self._meta.frame_width,
            self._meta.frame_height,
            self._meta.letterbox,
            self.ring.capacity,
        )
        return self._meta

    async def stop(self) -> None:
        """Stop the pipeline, drop the ring, and let a pending `settle` return at once."""
        if self._pipeline is None and not self._running:
            return
        self._running = False
        self._wake()
        await asyncio.to_thread(self._teardown)
        log.info("capture stopped")

    def _teardown(self) -> None:
        """Release the pipeline; runs off the loop, because `set_state` can wait for a frame.

        NULL disconnects `pipewiresrc`, and PipeWire closes the portal's descriptor with that
        connection (`portal_source`), so there is no descriptor to close by hand here.
        """
        pipeline, self._pipeline = self._pipeline, None
        self._running = False
        self._bus_stop.set()
        if pipeline is not None:
            pipeline.set_state(Gst.State.NULL)
        thread = self._bus_thread
        self._bus_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self.ring.clear()

    # -- Frames -------------------------------------------------------------------------

    def latest_frame(self) -> Frame | None:
        """The newest frame, or None before `start` and after `stop`."""
        return self.ring.latest() if self._running else None

    def frames(self) -> tuple[Frame, ...]:
        """The frames in the ring, oldest first (empty while capture is not running)."""
        return self.ring.snapshot() if self._running else ()

    def add_frame_listener(self, callback: Callable[[Frame], None]) -> None:
        """Call `callback` on the event loop thread for every new frame."""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_frame_listener(self, callback: Callable[[Frame], None]) -> None:
        """Stop calling `callback`."""
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    @property
    def frame_listeners(self) -> tuple[Callable[[Frame], None], ...]:
        """The connected frame listeners, in connection order."""
        return tuple(self._listeners)

    async def wait_for_frame(self, timeout: float | None = 5.0) -> Frame | None:
        """The next frame, awaited on the loop; None on timeout or when capture stops."""
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            frame = self.latest_frame()
            if frame is not None:
                return frame
            if not self._running:
                return None
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                return None
            event = self._frame_event()
            event.clear()
            try:
                await asyncio.wait_for(event.wait(), remaining)
            except TimeoutError:
                return self.latest_frame()

    async def settle(
        self,
        *,
        min_wait: float = SETTLE_MIN_SECONDS,
        max_wait: float = SETTLE_MAX_SECONDS,
        threshold: int = SETTLE_HAMMING,
    ) -> bool:
        """Wait for the screen to stop changing after an action (04 §4.3, 01 step 6).

        True as soon as the two newest frames are within `threshold` bits of each other (and at
        least `min_wait` has passed), False when `max_wait` runs out first. Capture runs at 1 fps,
        so a frame showing the action's effect can take up to a second to arrive: the caller gets
        "nothing moved as far as we could see", which is all a 1 fps ring can promise.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        minimum = started + max(0.0, min_wait)
        deadline = started + max(0.0, max_wait)
        while True:
            now = loop.time()
            if now >= minimum and self._stable(threshold):
                return True
            if not self._running:
                return False
            remaining = deadline - now
            if remaining <= 0:
                return False
            event = self._frame_event()
            event.clear()
            try:
                await asyncio.wait_for(event.wait(), min(remaining, SETTLE_POLL_SECONDS))
            except TimeoutError:
                pass

    def _stable(self, threshold: int) -> bool:
        """True when the two newest frames in the ring are within `threshold` bits."""
        recent = self.ring.recent(2)
        return len(recent) == 2 and hamming(recent[0].dhash, recent[1].dhash) <= threshold

    # -- Streaming thread ---------------------------------------------------------------

    def _on_sample(self, sink: Gst.Element) -> Gst.FlowReturn:
        """appsink's `new-sample`: runs on GStreamer's streaming thread, must return a FlowReturn.

        A failure is logged and swallowed: one bad sample must not take the whole stream down.
        Nothing here is ever logged with pixel content (06 §6.5).
        """
        try:
            sample = sink.emit("pull-sample")
            if sample is None or not self._due(time.monotonic()):
                return Gst.FlowReturn.OK
            frame = self._frame_from_sample(sample)
        except Exception:  # noqa: BLE001 - a broken sample must not kill the stream
            log.exception("capture: a sample could not be processed")
            return Gst.FlowReturn.OK
        if frame is not None:
            self._publish(frame)
        return Gst.FlowReturn.OK

    def _frame_from_sample(self, sample: Gst.Sample) -> Frame | None:
        """Turn one appsink sample into a `Frame`, or None when it is not what we pinned."""
        timestamp = time.monotonic()
        if self._private:
            # Never touch the pixels: a private frame must not exist even transiently.
            return private_frame(self._meta, timestamp=timestamp, quality=self._quality)

        caps = sample.get_caps()
        structure = caps.get_structure(0) if caps is not None else None
        if structure is None:
            raise CaptureError("the sample has no caps")
        width = int(structure.get_value("width"))
        height = int(structure.get_value("height"))
        pixel_format = structure.get_value("format")
        if (width, height) != (self._meta.frame_width, self._meta.frame_height):
            log.warning(
                "capture: a %sx%s sample does not fit the pinned %sx%s caps",
                width,
                height,
                self._meta.frame_width,
                self._meta.frame_height,
            )
            return None
        if pixel_format != "RGB":
            log.warning("capture: the sample is %s, not RGB", pixel_format)
            return None

        buffer = sample.get_buffer()
        mapped, mapinfo = buffer.map(Gst.MapFlags.READ)
        if not mapped:
            raise CaptureError("the sample buffer could not be mapped")
        try:
            data = mapinfo.data
            stride = len(data) // height
            if stride < width * 3:
                raise CaptureError(f"a {len(data)}-byte buffer is too small for {width}x{height} RGB")
            rows = np.frombuffer(data, dtype=np.uint8, count=height * stride).reshape(height, stride)
            rgb = np.ascontiguousarray(rows[:, : width * 3]).reshape(height, width, 3)
            return frame_from_rgb(
                rgb,
                meta=self._meta,
                timestamp=timestamp,
                overlay_rect=self._mask_rect(),
                quality=self._quality,
            )
        finally:
            buffer.unmap(mapinfo)

    def _publish(self, frame: Frame) -> None:
        """Store the frame in the ring, then hand it to the loop without blocking it."""
        if not self._running:
            return  # stopping: a sample in flight is dropped rather than delivered after stop
        self.ring.append(frame)
        self._note_health(frame)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._deliver, frame)
        except RuntimeError:  # pragma: no cover - the loop closed in between
            log.debug("capture: the event loop is gone; the frame stays in the ring")

    def _note_health(self, frame: Frame, *, now: float | None = None) -> None:
        """Count frames and distinct pictures; log one line a minute (no picture is logged)."""
        self._health_frames += 1
        self._health_digests.add(hash(frame.jpeg))
        current = time.monotonic() if now is None else now
        elapsed = current - self._health_since
        if elapsed < CAPTURE_HEALTH_SECONDS:
            return
        distinct = len(self._health_digests)
        line = "capture: %d frames in %.0f s, %d different"
        if distinct <= 1:
            log.warning(line + " (the picture has not changed: is the stream frozen?)",
                        self._health_frames, elapsed, distinct)
        else:
            log.info(line, self._health_frames, elapsed, distinct)
        self._health_since = current
        self._health_frames = 0
        self._health_digests.clear()

    def _deliver(self, frame: Frame) -> None:
        """Loop-thread side of `_publish`: listeners first, then anything waiting for a frame."""
        for callback in tuple(self._listeners):
            try:
                callback(frame)
            except Exception:  # noqa: BLE001 - one listener must not break capture
                log.exception("capture: a frame listener failed")
        self._wake()

    def _wake(self) -> None:
        """Wake `settle` and `wait_for_frame` (loop thread only)."""
        event = self._new_frame
        if event is not None:
            event.set()

    def _frame_event(self) -> asyncio.Event:
        """The "a frame arrived" event, created on the loop thread."""
        if self._new_frame is None:
            self._new_frame = asyncio.Event()
        return self._new_frame

    # -- Bus ----------------------------------------------------------------------------

    def _watch_bus(self, pipeline: Gst.Pipeline) -> None:
        """Report pipeline errors and EOS instead of letting capture go silently dead."""
        bus = pipeline.get_bus()
        if bus is None:  # pragma: no cover - a pipeline always has a bus
            return
        watched = Gst.MessageType.ERROR | Gst.MessageType.EOS | Gst.MessageType.WARNING
        while not self._bus_stop.is_set():
            message = bus.timed_pop_filtered(200 * Gst.MSECOND, watched)
            if message is None:
                continue
            if message.type == Gst.MessageType.WARNING:
                warning, _ = message.parse_warning()
                log.warning("capture: %s", warning.message)
                continue
            if message.type == Gst.MessageType.EOS:
                self._report_failure("the capture stream ended")
            else:
                error, _ = message.parse_error()
                self._report_failure(error.message)

    def _report_failure(self, reason: str) -> None:
        """Record a pipeline failure and wake the loop's waiters (any thread)."""
        log.error("capture: pipeline failed: %s", reason)
        loop = self._loop
        if loop is None or loop.is_closed():
            self.last_error = reason
            self._running = False
            return
        try:
            loop.call_soon_threadsafe(self._fail, reason)
        except RuntimeError:  # pragma: no cover - the loop closed in between
            self.last_error = reason
            self._running = False

    def _fail(self, reason: str) -> None:
        """Loop-thread side of `_report_failure`: stop serving frames and wake the waiters."""
        self.last_error = reason
        self._running = False
        self._wake()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Capture(source={self._source.split()[0]!r}, fps={self._fps}, running={self._running})"


__all__ = [
    "CAPTURE_FPS",
    "DHASH_HEIGHT",
    "DHASH_WIDTH",
    "JPEG_QUALITY",
    "MAX_FRAME_BYTES",
    "PIPELINE",
    "PRIVATE_LABEL",
    "RING_SIZE",
    "SETTLE_HAMMING",
    "SETTLE_MAX_SECONDS",
    "SETTLE_MIN_SECONDS",
    "Capture",
    "CaptureError",
    "FrameRing",
    "dhash",
    "encode_jpeg",
    "frame_from_rgb",
    "gst_init",
    "hamming",
    "letterbox_rect",
    "mask_overlay",
    "pipeline_description",
    "portal_source",
    "private_frame",
]
