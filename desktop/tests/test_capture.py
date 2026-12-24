"""The capture pipeline, on `videotestsrc` in place of the portal's `pipewiresrc` (04 §4.3).

`Capture`'s only substitutable part is its video source, so these tests run the identical element
chain — videorate, videoconvert, videoscale with borders, the 1280×720 RGB caps, the appsink — and
check the frames the model would see: cadence, geometry, the overlay mask, the dHash, the private
placeholder and `settle()`.
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
from contextlib import asynccontextmanager

import numpy as np
import pytest
from PIL import Image

from biflok_desktop_bee.capture import (
    MAX_FRAME_BYTES,
    MASK_FILL,
    RING_SIZE,
    SETTLE_HAMMING,
    SETTLE_MAX_SECONDS,
    SETTLE_MIN_SECONDS,
    Capture,
    CaptureError,
    FrameRing,
    dhash,
    frame_from_rgb,
    hamming,
    letterbox_rect,
    mask_overlay,
    pipeline_description,
    rate_fraction,
    portal_source,
    private_frame,
)
from biflok_desktop_bee.platform.base import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    FrameMeta,
    Rect,
    frame_size_for,
)

#: A screen that does not change, a screen that never stops changing, and a 4:3 screen (so
#: videoscale has to letterbox it into 16:9). `is-live=true` paces them in real time, as the
#: portal's stream is paced. `smpte100` rather than `smpte`: the latter has a moving corner (a
#: pixel diff of 255 in the bottom-right block between frames), which is not a static screen.
STATIC_SOURCE = "videotestsrc pattern=smpte100 is-live=true ! video/x-raw,width=1280,height=720"
MOVING_SOURCE = "videotestsrc pattern=snow is-live=true"
FOUR_BY_THREE_SOURCE = "videotestsrc pattern=smpte100 is-live=true ! video/x-raw,width=320,height=240"

#: The overlay rectangle the fake platform reports (DB-01), in frame coordinates.
OVERLAY = Rect(x=880.0, y=180.0, w=380.0, h=520.0)

#: Tests other than the cadence one run faster than the shipped 1 fps to keep the suite quick;
#: the element chain and the per-sample work are identical.
FAST_FPS = 4

JPEG_MAGIC = b"\xff\xd8"


@asynccontextmanager
async def running(capture: Capture):
    """Start a capture and always stop it, so no GStreamer thread outlives the test."""
    await capture.start()
    try:
        yield capture
    finally:
        await capture.stop()


def decode(frame: Frame) -> np.ndarray:
    """The frame's pixels, as a test can see them."""
    with Image.open(io.BytesIO(frame.jpeg)) as image:
        return np.asarray(image.convert("RGB"))


async def wait_for_frames(capture: Capture, count: int, *, timeout: float = 8.0) -> tuple[Frame, ...]:
    """The ring's frames once it holds `count` of them."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        frames = capture.frames()
        if len(frames) >= count:
            return frames
        if loop.time() > deadline:
            raise AssertionError(f"only {len(frames)} of {count} frames arrived within {timeout}s")
        await asyncio.sleep(0.02)


async def wait_for_frame_newer_than(
    capture: Capture, timestamp: float, *, timeout: float = 8.0
) -> Frame:
    """The first frame captured strictly after `timestamp`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        frame = capture.latest_frame()
        if frame is not None and frame.timestamp > timestamp:
            return frame
        if loop.time() > deadline:
            raise AssertionError(f"no frame newer than {timestamp} arrived within {timeout}s")
        await asyncio.sleep(0.02)


def fake_frame(meta: FrameMeta, index: int) -> Frame:
    """A stand-in frame for ring tests: no pixels, a recognisable timestamp and dHash."""
    return Frame(jpeg=b"", dhash=index, timestamp=float(index), meta=meta)


# -- The pipeline itself ----------------------------------------------------------------


def test_the_pipeline_is_the_one_the_plan_fixes():
    source = portal_source(7, 42)

    assert source == "pipewiresrc fd=7 path=42 do-timestamp=true keepalive-time=1000"
    assert pipeline_description(source) == (
        "pipewiresrc fd=7 path=42 do-timestamp=true keepalive-time=1000 "
        "! videorate "
        "! video/x-raw,framerate=2/1 "
        "! videoconvert "
        "! videoscale add-borders=true "
        "! video/x-raw,format=RGB,width=1280,height=720,pixel-aspect-ratio=1/1 "
        "! appsink name=sink max-buffers=1 drop=true emit-signals=true"
    )


def test_only_the_video_source_is_substitutable():
    description = pipeline_description(STATIC_SOURCE)

    assert description.startswith(STATIC_SOURCE + " ! videorate")
    assert description.endswith("! appsink name=sink max-buffers=1 drop=true emit-signals=true")
    assert "video/x-raw,format=RGB,width=1280,height=720,pixel-aspect-ratio=1/1" in description


def test_capture_takes_the_portal_hand_off_and_masks_the_stream_size():
    capture = Capture(fd=7, node_id=42, screen_width=2560, screen_height=1440)

    assert capture.source == portal_source(7, 42)
    assert capture.meta.screen_width == 2560
    assert capture.meta.screen_height == 1440
    assert (capture.meta.frame_width, capture.meta.frame_height) == (FRAME_WIDTH, FRAME_HEIGHT)


@pytest.mark.parametrize(
    ("fps", "boosted", "kept"), [(1, False, 10), (1, True, 20), (0.5, False, 5), (0.1, False, 1)]
)
def test_the_rate_is_kept_by_dropping_samples(fps, boosted, kept):
    capture = Capture(source=STATIC_SOURCE, fps=fps)
    capture.set_boost(boosted)

    arrivals = [index * 0.5 + (0.03 if index % 3 else 0.0) for index in range(20)]

    assert sum(capture._due(now) for now in arrivals) == kept


async def test_a_boost_never_touches_the_running_pipeline():
    """New rate caps renegotiate pipewiresrc, which then never delivers another frame."""
    capture = Capture(source=STATIC_SOURCE)
    async with running(capture):
        await wait_for_frames(capture, 1)
        renegotiated: list[object] = []
        pad = capture._pipeline.get_by_name("sink").get_static_pad("sink")
        pad.connect("notify::caps", lambda *_: renegotiated.append(1))
        capture.set_boost(True)
        capture.set_fps(0.5)
        await wait_for_frames(capture, 4)
        assert renegotiated == []


def test_the_rate_and_size_settings_reach_the_pipeline():
    line = pipeline_description("videotestsrc", fps=0.1, width=3440, height=1440)

    assert "framerate=1/10 " in line
    assert "width=3440,height=1440" in line
    assert rate_fraction(2) == "2/1"
    assert rate_fraction(0.5) == "1/2"
    assert rate_fraction(5) == "2/1"  # held at the 2 fps ceiling


def test_frame_sizes_keep_the_screen_shape_and_the_protocol_cap():
    assert frame_size_for(1920, 1080) == (1280, 720)
    assert frame_size_for(3440, 1440) == (1280, 536)
    assert frame_size_for(3440, 1440, 0) == (3440, 1440)
    assert frame_size_for(3440, 1440, 1920) == (1920, 804)
    assert frame_size_for(5120, 2880, 0) == (3840, 2160)
    assert frame_size_for(1280, 720, 3840) == (1280, 720)  # never upscaled


def test_capture_with_neither_a_source_nor_the_portal_hand_off_is_refused():
    with pytest.raises(ValueError, match="fd and node_id"):
        Capture()
    with pytest.raises(ValueError, match="a positive frame rate"):
        Capture(fd=7, node_id=42, fps=0)


def test_for_stream_takes_db_05s_hand_off_without_naming_the_portal():
    class HandOff:  # stands in for platform.portal.StreamGeometry
        node_id = 12
        width = 2560
        height = 1080
        position = (0, 0)

    capture = Capture.for_stream(9, HandOff())

    assert capture.source == "pipewiresrc fd=9 path=12 do-timestamp=true keepalive-time=1000"
    assert capture.meta.screen_width == 2560
    assert capture.meta.letterbox == Rect(0.0, 90.0, 1280.0, 540.0)  # 21:9 gets bars
    with pytest.raises(ValueError, match="node_id, width and height"):
        Capture.for_stream(9, object())


async def test_a_pipeline_that_cannot_be_built_is_reported():
    capture = Capture(source="no-such-element name=nope")

    with pytest.raises(CaptureError, match="cannot build the capture pipeline"):
        await capture.start()
    assert capture.running is False


# -- Geometry ---------------------------------------------------------------------------


def test_the_letterbox_is_the_aspect_preserving_fit():
    assert letterbox_rect(1920, 1080) == Rect(0.0, 0.0, 1280.0, 720.0)
    assert letterbox_rect(2560, 1080) == Rect(0.0, 90.0, 1280.0, 540.0)  # 21:9 → bars top and bottom
    assert letterbox_rect(320, 240) == Rect(160.0, 0.0, 960.0, 720.0)  # 4:3 → bars left and right
    with pytest.raises(ValueError, match="must be positive"):
        letterbox_rect(0, 720)


async def test_the_letterbox_in_the_meta_matches_where_the_picture_really_is():
    capture = Capture(source=FOUR_BY_THREE_SOURCE, screen_width=320, screen_height=240, fps=FAST_FPS)

    async with running(capture):
        frame = await capture.wait_for_frame(5.0)

    assert frame is not None
    assert frame.meta.letterbox == Rect(160.0, 0.0, 960.0, 720.0)
    pixels = decode(frame)
    assert pixels[:, :150].max() <= 2  # the padded bar left of the picture (JPEG ringing aside)
    assert pixels[:, 1130:].max() <= 2  # and right of it
    assert pixels[:, 200:1080].max() > 100  # the picture itself
    assert frame.meta.letterbox.contains(640.0, 360.0)
    assert not frame.meta.letterbox.contains(60.0, 360.0)


# -- The per-sample work ----------------------------------------------------------------


def test_the_dhash_is_64_bits_and_hamming_counts_the_difference():
    assert hamming(0, 0) == 0
    assert hamming(0b1010, 0b0001) == 3
    assert dhash(Image.new("RGB", (1280, 720), (0, 0, 0))) == 0  # one flat colour: no differences

    ramp = np.tile(np.arange(FRAME_WIDTH, dtype=np.uint8), (FRAME_HEIGHT, 1))
    brightening = Image.fromarray(np.dstack((ramp, ramp, ramp)))
    assert 0 <= dhash(brightening) < 2**64
    assert dhash(brightening) == dhash(brightening.copy())  # deterministic


def test_the_mask_paints_the_overlay_rect_grey_and_labels_it():
    canvas = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0))

    masked = np.asarray(mask_overlay(canvas, OVERLAY))

    assert masked[400, 950].tolist() == list(MASK_FILL)  # filled grey
    assert masked[100, 100].tolist() == [0, 0, 0]  # the rest of the screen is untouched
    label = masked[180:700, 880:1260].min(axis=2) > 200  # "Desktop Bee", drawn bright
    assert int(label.sum()) > 100
    rows = np.nonzero(label)[0]
    assert 200 < int(rows.mean()) < 320  # near the middle of the rect, not on its edge


def test_the_mask_clips_to_the_frame_and_ignores_empty_rects():
    blank = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0))

    assert np.asarray(mask_overlay(blank.copy(), None)).max() == 0
    assert np.asarray(mask_overlay(blank.copy(), Rect(-500.0, -500.0, 40.0, 40.0))).max() == 0
    clipped = np.asarray(mask_overlay(blank.copy(), Rect(1200.0, 600.0, 800.0, 800.0)))
    assert clipped[700, 1270].tolist() == list(MASK_FILL)
    assert clipped[100, 100].tolist() == [0, 0, 0]


def test_masking_keeps_what_is_behind_the_overlay_out_of_the_hash_and_the_jpeg():
    meta = FrameMeta(screen_width=FRAME_WIDTH, screen_height=FRAME_HEIGHT)
    plain = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
    changed = plain.copy()
    changed[180:700, 880:1260] = 255  # differs *only* inside the overlay rect

    masked_plain = frame_from_rgb(plain, meta=meta, timestamp=0.0, overlay_rect=OVERLAY)
    masked_changed = frame_from_rgb(changed, meta=meta, timestamp=1.0, overlay_rect=OVERLAY)
    visible_plain = frame_from_rgb(plain, meta=meta, timestamp=2.0)
    visible_changed = frame_from_rgb(changed, meta=meta, timestamp=3.0)

    assert masked_plain.dhash == masked_changed.dhash
    assert masked_plain.jpeg == masked_changed.jpeg
    # Without the mask the very same change does move the hash, so the mask is what hides it.
    assert hamming(visible_plain.dhash, visible_changed.dhash) > SETTLE_HAMMING
    assert visible_plain.jpeg != visible_changed.jpeg


async def test_a_captured_frame_has_the_overlay_painted_over_it():
    capture = Capture(source=STATIC_SOURCE, fps=FAST_FPS, overlay_rect=OVERLAY)

    async with running(capture):
        frame = await capture.wait_for_frame(5.0)

    pixels = decode(frame)
    patch = pixels[400:430, 950:980].reshape(-1, 3)
    assert np.abs(patch.mean(axis=0) - np.array(MASK_FILL)).max() <= 12  # our grey, JPEG and all
    assert patch.std(axis=0).max() <= 8  # and flat, so the screen behind it is gone
    assert pixels[:, :200].std() > 10  # while the rest of the screen is still there


# -- The ring buffer --------------------------------------------------------------------


def test_the_ring_keeps_thirty_frames_and_evicts_the_oldest():
    meta = FrameMeta(screen_width=FRAME_WIDTH, screen_height=FRAME_HEIGHT)
    ring = FrameRing()

    assert ring.capacity == RING_SIZE == 30
    assert ring.latest() is None and len(ring) == 0
    for index in range(RING_SIZE + 5):
        ring.append(fake_frame(meta, index))

    assert len(ring) == RING_SIZE
    assert [frame.timestamp for frame in ring.snapshot()] == [
        float(index) for index in range(5, RING_SIZE + 5)
    ]
    assert ring.latest() is not None and ring.latest().timestamp == float(RING_SIZE + 4)
    assert ring.recent(2) == ring.snapshot()[-2:]
    assert ring.recent(0) == ()

    ring.clear()
    assert len(ring) == 0 and ring.latest() is None
    with pytest.raises(ValueError, match="at least one slot"):
        FrameRing(0)


# -- Cadence, size, dHash over a real stream --------------------------------------------


async def test_the_stream_produces_one_1280x720_jpeg_per_second():
    capture = Capture(source=STATIC_SOURCE)  # the shipped 1 fps

    assert capture.fps == 1
    async with running(capture):
        frames = await wait_for_frames(capture, 3, timeout=8.0)

    assert [frame.width for frame in frames] == [FRAME_WIDTH] * 3
    assert [frame.height for frame in frames] == [FRAME_HEIGHT] * 3
    assert all(frame.jpeg.startswith(JPEG_MAGIC) for frame in frames)
    assert all(0 < len(frame.jpeg) <= MAX_FRAME_BYTES for frame in frames)
    assert all(0 <= frame.dhash < 2**64 for frame in frames)
    assert all(frame.meta == capture.meta for frame in frames)
    assert all(frame.meta.letterbox == Rect(0.0, 0.0, 1280.0, 720.0) for frame in frames)
    deltas = [later.timestamp - earlier.timestamp for earlier, later in zip(frames, frames[1:])]
    assert all(0.6 <= delta <= 1.5 for delta in deltas), deltas
    with Image.open(io.BytesIO(frames[-1].jpeg)) as image:
        assert image.format == "JPEG"
        assert image.size == (FRAME_WIDTH, FRAME_HEIGHT)


async def test_the_dhash_is_stable_on_a_static_screen():
    capture = Capture(source=STATIC_SOURCE, fps=FAST_FPS)

    async with running(capture):
        frames = await wait_for_frames(capture, 3)

    assert len({frame.dhash for frame in frames}) == 1
    assert len({frame.jpeg for frame in frames}) == 1  # the identical frames cost nothing new


async def test_the_dhash_changes_when_the_screen_changes():
    capture = Capture(source=MOVING_SOURCE, fps=FAST_FPS)

    async with running(capture):
        frames = await wait_for_frames(capture, 3)

    distances = [hamming(earlier.dhash, later.dhash) for earlier, later in zip(frames, frames[1:])]
    assert max(distances) > SETTLE_HAMMING  # more than "the screen settled": it really moved
    assert len({frame.jpeg for frame in frames}) == 3


# -- Handing frames to the loop ---------------------------------------------------------


async def test_frames_reach_listeners_on_the_event_loop_thread():
    capture = Capture(source=STATIC_SOURCE, fps=FAST_FPS)
    seen: list[Frame] = []
    threads: set[int] = set()

    def listener(frame: Frame) -> None:
        seen.append(frame)
        threads.add(threading.get_ident())

    capture.add_frame_listener(listener)
    async with running(capture):
        frame = await capture.wait_for_frame(5.0)
        await asyncio.sleep(0.3)
        assert capture.frame_listeners == (listener,)
        assert capture.latest_frame() is seen[-1]  # the loop sees what the ring holds
        capture.remove_frame_listener(listener)
        delivered = len(seen)
        await asyncio.sleep(0.4)
        assert len(seen) == delivered  # and stops when unsubscribed

    assert frame is not None
    assert threads == {threading.get_ident()}  # the streaming thread never called us
    assert seen[0].jpeg.startswith(JPEG_MAGIC)
    delivered = len(seen)
    await asyncio.sleep(0.4)
    assert len(seen) == delivered  # and nothing is delivered after stop()


async def test_no_frame_before_start_and_none_after_stop():
    capture = Capture(source=STATIC_SOURCE, fps=FAST_FPS)

    assert capture.running is False
    assert capture.latest_frame() is None
    assert capture.frames() == ()

    await capture.start()
    try:
        assert await capture.wait_for_frame(5.0) is not None
    finally:
        await capture.stop()

    assert capture.running is False
    assert capture.latest_frame() is None
    assert capture.frames() == ()
    assert len(capture.ring) == 0  # nothing of the screen outlives the capture


# -- settle() ---------------------------------------------------------------------------


async def test_settle_returns_as_soon_as_the_minimum_has_passed_on_a_static_screen():
    capture = Capture(source=STATIC_SOURCE, fps=FAST_FPS)

    async with running(capture):
        await wait_for_frames(capture, 2)
        started = time.monotonic()
        settled = await capture.settle()
        waited = time.monotonic() - started

    assert settled is True
    assert SETTLE_MIN_SECONDS - 0.02 <= waited < SETTLE_MIN_SECONDS + 0.5


async def test_settle_gives_up_at_the_cap_when_the_screen_keeps_changing():
    capture = Capture(source=MOVING_SOURCE, fps=FAST_FPS)

    async with running(capture):
        await wait_for_frames(capture, 2)
        started = time.monotonic()
        settled = await capture.settle()
        waited = time.monotonic() - started

    assert settled is False
    assert SETTLE_MAX_SECONDS - 0.02 <= waited < SETTLE_MAX_SECONDS + 0.5


async def test_settle_returns_at_once_when_capture_is_not_running():
    capture = Capture(source=STATIC_SOURCE)

    started = time.monotonic()
    assert await capture.settle() is False
    assert time.monotonic() - started < SETTLE_MIN_SECONDS


# -- Private windows --------------------------------------------------------------------


async def test_a_private_window_stores_the_placeholder_and_no_real_pixels():
    capture = Capture(source=FOUR_BY_THREE_SOURCE, screen_width=320, screen_height=240, fps=FAST_FPS)
    placeholder = private_frame(capture.meta, timestamp=0.0)

    capture.set_private(True)
    assert capture.private is True
    async with running(capture):
        hidden = await capture.wait_for_frame(5.0)
        # Byte-identical to the artwork rendered from the same geometry: no real pixel survived.
        assert hidden is not None
        assert hidden.jpeg == placeholder.jpeg
        assert hidden.dhash == placeholder.dhash
        assert hidden.meta == capture.meta
        # A dark, near-neutral placeholder: none of the colour bars behind it are in the frame.
        pixels = decode(hidden).astype(int)
        assert pixels.mean() < 60
        assert np.ptp(pixels, axis=2).max() <= 40  # the bars are fully saturated (255), this is not

        capture.set_private(False)
        flipped = time.monotonic()
        visible = await wait_for_frame_newer_than(capture, flipped)
        assert visible.jpeg != placeholder.jpeg
        assert hamming(visible.dhash, hidden.dhash) > SETTLE_HAMMING
        assert capture.frames()[-1].jpeg != placeholder.jpeg


def test_a_dense_frame_is_reencoded_under_the_budget_so_two_fit_one_message(monkeypatch):
    from biflok_desktop_bee import capture

    monkeypatch.setattr(capture, "FRAME_BUDGET_BYTES", 300_000)

    meta = FrameMeta(screen_width=FRAME_WIDTH, screen_height=FRAME_HEIGHT)
    noise = np.random.default_rng(7).integers(0, 256, (FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
    frame = frame_from_rgb(noise, meta=meta, timestamp=0.0)
    full = capture.encode_jpeg(capture.Image.fromarray(noise), quality=capture.JPEG_QUALITY)

    assert len(full) > capture.FRAME_BUDGET_BYTES  # q70 noise really is over the budget
    assert len(frame.jpeg) < len(full)


def test_an_ordinary_frame_keeps_the_default_quality():
    from biflok_desktop_bee import capture

    meta = FrameMeta(screen_width=FRAME_WIDTH, screen_height=FRAME_HEIGHT)
    plain = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
    frame = frame_from_rgb(plain, meta=meta, timestamp=0.0)
    assert frame.jpeg == capture.encode_jpeg(capture.Image.fromarray(plain))


def test_a_frozen_stream_is_warned_about_once_a_minute(caplog):
    import logging
    from types import SimpleNamespace

    from biflok_desktop_bee import capture as capture_module

    capture = Capture(fd=7, node_id=42, screen_width=2560, screen_height=1440)
    start = capture._health_since
    same = SimpleNamespace(jpeg=b"same")
    with caplog.at_level(logging.INFO, logger=capture_module.__name__):
        for second in range(60):
            capture._note_health(same, now=start + second)
        assert not caplog.records
        capture._note_health(same, now=start + 61)
        assert "has not changed" in caplog.records[-1].getMessage()
        capture._note_health(SimpleNamespace(jpeg=b"a"), now=start + 70)
        capture._note_health(SimpleNamespace(jpeg=b"b"), now=start + 122)
        assert "2 different" in caplog.records[-1].getMessage()
        assert caplog.records[-1].levelno == logging.INFO


def test_every_frame_asks_where_the_overlay_is():
    capture = Capture(source=STATIC_SOURCE, fps=FAST_FPS)
    places = [None, OVERLAY]
    capture.watch_overlay(lambda: places.pop(0))

    assert capture._mask_rect() is None
    assert capture._mask_rect() == OVERLAY
    assert capture._mask_rect() == OVERLAY  # asking failed: the last known place stays masked
