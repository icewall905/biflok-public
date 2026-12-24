"""The fake platform, against the contract everything above the platform layer relies on."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from biflok_desktop_bee.platform.base import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Platform,
    Rect,
    WindowInfo,
)
from biflok_desktop_bee.platform.fake import FakePlatform

JPEG_MAGIC = b"\xff\xd8"
FRAME_LIMIT_BYTES = 1_572_864  # 1.5 MiB, the protocol's frame limit (02 session "Limits")


async def test_frame_is_a_1280x720_jpeg():
    platform = FakePlatform()
    info = await platform.start(None)

    frame = platform.latest_frame()

    assert info.platform == "fake"
    assert (info.screen_width, info.screen_height) == (FRAME_WIDTH, FRAME_HEIGHT)
    assert frame is not None
    assert frame.jpeg.startswith(JPEG_MAGIC)
    assert len(frame.jpeg) <= FRAME_LIMIT_BYTES
    with Image.open(io.BytesIO(frame.jpeg)) as image:
        assert image.format == "JPEG"
        assert image.size == (1280, 720)
    assert (frame.width, frame.height) == (1280, 720)
    assert 0 <= frame.dhash < 2**64
    assert frame.meta.letterbox == Rect(0.0, 0.0, 1280.0, 720.0)
    assert frame.timestamp > 0


async def test_a_click_is_recorded_with_its_position():
    platform = FakePlatform()
    await platform.start(None)

    await platform.pointer_move(640.0, 360.0)
    await platform.pointer_button("left", True)
    await platform.pointer_button("left", False)

    buttons = platform.events_of("button")
    assert [(event.button, event.pressed) for event in buttons] == [("left", True), ("left", False)]
    assert (buttons[0].x, buttons[0].y) == (640.0, 360.0)
    assert (buttons[1].x, buttons[1].y) == (640.0, 360.0)
    assert [(event.x, event.y) for event in platform.events_of("move")] == [(640.0, 360.0)]


async def test_a_key_is_recorded():
    platform = FakePlatform()
    await platform.start(None)

    await platform.key(0x61, True)  # "a"
    await platform.key(0x61, False)

    assert [(event.keysym, event.pressed) for event in platform.events_of("key")] == [
        (0x61, True),
        (0x61, False),
    ]


async def test_scroll_is_recorded():
    platform = FakePlatform()
    await platform.start(None)

    await platform.scroll(dx=0, dy=-3)

    (event,) = platform.events_of("scroll")
    assert (event.dx, event.dy) == (0, -3)


async def test_unknown_button_is_refused():
    platform = FakePlatform()
    await platform.start(None)

    with pytest.raises(ValueError, match="button must be one of"):
        await platform.pointer_button("thumb", True)
    assert platform.events == []


async def test_hotkeys_reach_listeners():
    platform = FakePlatform()
    activated: list[str] = []
    deactivated: list[str] = []
    platform.hotkey_activated.connect(activated.append)
    platform.hotkey_deactivated.connect(deactivated.append)

    platform.press_hotkey("talk")
    platform.release_hotkey("talk")

    assert activated == ["talk"]
    assert deactivated == ["talk"]
    with pytest.raises(ValueError, match="hotkey must be one of"):
        platform.press_hotkey("dance")


async def test_no_frame_before_start_and_none_after_stop():
    platform = FakePlatform()
    assert platform.latest_frame() is None

    await platform.start(None)
    assert platform.latest_frame() is not None

    await platform.stop()
    assert platform.latest_frame() is None


async def test_a_new_frame_follows_an_input_event():
    platform = FakePlatform()
    await platform.start(None)
    before = platform.latest_frame()
    assert before is not None

    await platform.pointer_move(1180.0, 60.0)
    after = platform.latest_frame()

    assert after is not None
    assert after.jpeg != before.jpeg
    # The 9×8 dHash deliberately ignores a change as small as the pointer marker: that is what
    # keeps the observer quiet on a nearly static screen (05 §5.2).
    assert after.dhash == before.dhash
    # Reading twice without input must not re-render.
    assert platform.latest_frame() is after


async def test_active_window_and_overlay_rect_come_from_the_fake():
    platform = FakePlatform(active_window=WindowInfo(app="kate", title="scratch.txt", pid=42))
    await platform.start(None)

    assert platform.active_window() == WindowInfo(app="kate", title="scratch.txt", pid=42)
    platform.set_active_window(None)
    assert platform.active_window() is None
    assert platform.overlay_rect() == Rect(880.0, 180.0, 380.0, 520.0)
    platform.set_overlay_rect(Rect(0.0, 0.0, 10.0, 10.0))
    assert platform.overlay_rect() == Rect(0.0, 0.0, 10.0, 10.0)


async def test_fake_platform_conforms_to_the_platform_protocol():
    platform = FakePlatform()

    assert isinstance(platform, Platform)
    assert await platform.start("a-restore-token") is not None
    assert platform.restore_token == "a-restore-token"
    assert platform.start_count == 1
