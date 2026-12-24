"""The KDE Wayland `Platform`: the portal session behind `base.Platform`, without a bus.

`FakeTransport` (from `test_portal.py`) answers the portal calls, so this checks what the
platform asks the portal for — the stream geometry it reports, the input calls it makes after
mapping frame to stream coordinates, and the two stubs DB-14 will fill.
"""

from __future__ import annotations

import stat

import pytest
from test_portal import SESSION_HANDLE, STREAM_NODE, FakeTransport

from biflok_desktop_bee.platform import portal
from biflok_desktop_bee.platform.base import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    FrameMeta,
    Platform,
    Rect,
    Signal,
    StartInfo,
)
from biflok_desktop_bee.platform.kde_wayland import (
    KdeWaylandPlatform,
    letterbox_rect,
    map_frame_to_stream,
)
from biflok_desktop_bee.platform.portal import (
    IFACE_REMOTE_DESKTOP,
    IFACE_SESSION,
    PortalError,
    StreamGeometry,
    restore_token_path,
    write_restore_token,
)


class FakeCapture:
    """The DB-12 seam: records the descriptor and geometry, hands back one frame."""

    def __init__(self, frame: Frame | None = None) -> None:
        self.started: list[tuple[int, StreamGeometry]] = []
        self.stops = 0
        self.frame = frame

    async def start(self, fd: int, stream: StreamGeometry) -> None:
        self.started.append((fd, stream))

    async def stop(self) -> None:
        self.stops += 1

    def latest_frame(self) -> Frame | None:
        return self.frame


def make_platform(**kwargs) -> tuple[KdeWaylandPlatform, FakeTransport]:
    fake = FakeTransport()
    return KdeWaylandPlatform(transport=fake, **kwargs), fake


def file_mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# -- The Platform protocol ----------------------------------------------------------------


def test_the_platform_implements_the_base_protocol():
    platform, _ = make_platform()

    assert isinstance(platform, Platform)
    assert isinstance(platform.hotkey_activated, Signal)
    assert isinstance(platform.hotkey_deactivated, Signal)
    assert isinstance(platform.session_closed, Signal)
    assert platform.name == "kde-wayland"


# -- Starting ----------------------------------------------------------------------------


async def test_start_reports_the_stream_geometry_as_the_screen():
    platform, fake = make_platform()

    info = await platform.start(None)

    assert isinstance(info, StartInfo)
    assert info.platform == "kde-wayland"
    assert (info.screen_width, info.screen_height) == (1920, 1080)
    assert (info.frame_width, info.frame_height) == (FRAME_WIDTH, FRAME_HEIGHT)
    assert info.letterbox == Rect(0.0, 0.0, 1280.0, 720.0)
    assert info.restore_token == "portal-restore-token"
    assert platform.stream == StreamGeometry(node_id=STREAM_NODE, width=1920, height=1080)
    assert platform.connected is True
    assert fake.last(IFACE_REMOTE_DESKTOP, "SelectDevices").body[1]["types"] == ("u", 3)
    await platform.stop()


async def test_a_wide_stream_gets_a_frame_of_its_own_shape():
    platform, fake = make_platform()
    fake.stream_results = {
        "streams": ("a(ua{sv})", [(7, {"size": ("(ii)", (2560, 1080)), "position": ("(ii)", (0, 0))})])
    }

    info = await platform.start(None)

    assert (info.frame_width, info.frame_height) == (1280, 540)
    assert info.letterbox == Rect(0.0, 0.0, 1280.0, 540.0)
    assert platform.letterbox == info.letterbox
    await platform.stop()


async def test_a_bigger_frame_setting_sends_the_screen_at_its_own_size():
    platform, fake = make_platform()
    platform.frame_max_width = 0
    fake.stream_results = {
        "streams": ("a(ua{sv})", [(7, {"size": ("(ii)", (3440, 1440)), "position": ("(ii)", (0, 0))})])
    }

    info = await platform.start(None)

    assert (info.frame_width, info.frame_height) == (3440, 1440)
    assert platform.frame_size == (3440, 1440)
    await platform.stop()


async def test_start_saves_the_new_restore_token_with_mode_600():
    platform, _ = make_platform()

    await platform.start(None)

    assert restore_token_path().read_text(encoding="utf-8") == "portal-restore-token"
    assert file_mode(restore_token_path()) == 0o600
    await platform.stop()


async def test_a_saved_restore_token_is_reused():
    write_restore_token("saved-token")
    platform, fake = make_platform()

    await platform.start(None)

    options = fake.last(IFACE_REMOTE_DESKTOP, "SelectDevices").body[1]
    assert options["restore_token"] == ("s", "saved-token")
    await platform.stop()


async def test_an_explicit_restore_token_argument_wins():
    write_restore_token("saved-token")
    platform, fake = make_platform()

    await platform.start("explicit-token")

    options = fake.last(IFACE_REMOTE_DESKTOP, "SelectDevices").body[1]
    assert options["restore_token"] == ("s", "explicit-token")
    await platform.stop()


async def test_start_twice_is_refused():
    platform, _ = make_platform()
    await platform.start(None)

    with pytest.raises(PortalError):
        await platform.start(None)

    await platform.stop()


# -- Input, through the coordinate mapping -----------------------------------------------


async def test_pointer_move_maps_frame_to_stream_pixels():
    platform, fake = make_platform()
    await platform.start(None)

    await platform.pointer_move(640.0, 360.0)
    await platform.pointer_move(0.0, 0.0)

    centre = fake.calls[-2]
    assert centre.method == "NotifyPointerMotionAbsolute"
    assert centre.signature == "oa{sv}udd"
    assert centre.body == (SESSION_HANDLE, {}, STREAM_NODE, 960.0, 540.0)
    corner = fake.calls[-1]
    assert corner.body == (SESSION_HANDLE, {}, STREAM_NODE, 0.0, 0.0)
    await platform.stop()


async def test_pointer_move_honours_the_scale_factor():
    platform, fake = make_platform(scale=1.5)
    await platform.start(None)

    await platform.pointer_move(640.0, 360.0)

    assert fake.calls[-1].body == (SESSION_HANDLE, {}, STREAM_NODE, 1440.0, 810.0)
    await platform.stop()


async def test_pointer_move_maps_a_wide_stream_frame_to_the_screen():
    platform, fake = make_platform()
    fake.stream_results = {
        "streams": ("a(ua{sv})", [(7, {"size": ("(ii)", (2560, 1080)), "position": ("(ii)", (0, 0))})])
    }
    await platform.start(None)

    await platform.pointer_move(640.0, 270.0)  # the centre of the 1280×540 frame
    await platform.pointer_move(0.0, 0.0)

    assert fake.calls[-2].body[3:] == (1280.0, 540.0)
    assert fake.calls[-1].body[3:] == (0.0, 0.0)
    await platform.stop()


async def test_buttons_go_out_as_evdev_codes():
    platform, fake = make_platform()
    await platform.start(None)

    await platform.pointer_button("left", True)
    await platform.pointer_button("left", False)
    await platform.pointer_button("right", True)
    await platform.pointer_button("middle", True)

    bodies = [call.body for call in fake.calls if call.method == "NotifyPointerButton"]
    assert bodies == [
        (SESSION_HANDLE, {}, 0x110, 1),
        (SESSION_HANDLE, {}, 0x110, 0),
        (SESSION_HANDLE, {}, 0x111, 1),
        (SESSION_HANDLE, {}, 0x112, 1),
    ]
    await platform.stop()


async def test_an_unknown_button_is_refused_before_anything_is_sent():
    platform, fake = make_platform()
    await platform.start(None)
    before = len(fake.calls)

    with pytest.raises(ValueError):
        await platform.pointer_button("back", True)

    assert len(fake.calls) == before
    await platform.stop()


async def test_scroll_uses_the_two_axes_and_skips_empty_axes():
    platform, fake = make_platform()
    await platform.start(None)

    await platform.scroll(0, 3)
    await platform.scroll(-2, 0)
    await platform.scroll(0, 0)

    calls = [call for call in fake.calls if call.method == "NotifyPointerAxisDiscrete"]
    assert [(call.signature, call.body) for call in calls] == [
        ("oa{sv}ui", (SESSION_HANDLE, {}, portal.AXIS_VERTICAL, 3)),
        ("oa{sv}ui", (SESSION_HANDLE, {}, portal.AXIS_HORIZONTAL, -2)),
    ]
    await platform.stop()


async def test_keysyms_pass_through_unchanged():
    platform, fake = make_platform()
    await platform.start(None)

    await platform.key(0x61, True)  # 'a'
    await platform.key(0x61, False)
    await platform.key(0x01000000 + 0xE6, True)  # 'æ' as 0x01000000 + code point

    bodies = [call.body for call in fake.calls if call.method == "NotifyKeyboardKeysym"]
    assert bodies == [
        (SESSION_HANDLE, {}, 0x61, 1),
        (SESSION_HANDLE, {}, 0x61, 0),
        (SESSION_HANDLE, {}, 0x010000E6, 1),
    ]
    await platform.stop()


async def test_input_before_start_is_a_portal_error():
    platform, _ = make_platform()

    with pytest.raises(PortalError):
        await platform.pointer_move(1.0, 1.0)
    with pytest.raises(PortalError):
        await platform.key(0x61, True)


# -- The stubs DB-14 fills ---------------------------------------------------------------


async def test_window_information_is_unknown_until_the_kwin_helper_lands():
    platform, _ = make_platform()
    await platform.start(None)

    assert platform.active_window() is None
    assert platform.overlay_rect() is None
    await platform.stop()


async def test_without_a_capture_pipeline_there_is_no_frame():
    platform, fake = make_platform()
    await platform.start(None)

    assert platform.latest_frame() is None
    # No consumer: the PipeWire descriptor must not even be opened.
    assert "OpenPipeWireRemote" not in [call.method for call in fake.calls]
    await platform.stop()


# -- The pipe to DB-12 -------------------------------------------------------------------


async def test_the_capture_pipeline_receives_the_fd_and_the_stream_geometry():
    frame = Frame(
        jpeg=b"jpeg",
        dhash=1,
        timestamp=0.0,
        meta=FrameMeta(screen_width=1920, screen_height=1080),
    )
    capture = FakeCapture(frame)
    platform, fake = make_platform(capture=capture)
    fake.pipewire_fd = 77

    await platform.start(None)

    assert capture.started == [(77, StreamGeometry(node_id=STREAM_NODE, width=1920, height=1080))]
    assert platform.latest_frame() is frame
    await platform.stop()
    assert capture.stops == 1


async def test_a_failing_capture_start_cleans_up_the_session():
    class BrokenCapture(FakeCapture):
        async def start(self, fd, stream):
            raise RuntimeError("no pipewire today")

    platform, fake = make_platform(capture=BrokenCapture())

    with pytest.raises(RuntimeError):
        await platform.start(None)

    assert platform.connected is False
    assert platform.stream is None
    assert fake.last(IFACE_SESSION, "Close").path == SESSION_HANDLE


async def test_a_failing_session_open_closes_the_bus_the_platform_opened(monkeypatch):
    fake = FakeTransport()
    fake.versions = {}  # RemoteDesktop is missing -> PortalSession.open raises

    async def open_transport(bus: str = "SESSION"):
        assert bus == "SESSION"
        return fake

    monkeypatch.setattr(
        "biflok_desktop_bee.platform.kde_wayland.FdJeepneyTransport.open", open_transport
    )
    platform = KdeWaylandPlatform()

    with pytest.raises(portal.PortalUnavailable):
        await platform.start(None)

    assert fake.closed is True
    assert platform.connected is False


async def test_stop_closes_the_portal_session_and_forgets_the_stream():
    platform, fake = make_platform()
    await platform.start(None)

    await platform.stop()

    close = fake.last(IFACE_SESSION, "Close")
    assert close.path == SESSION_HANDLE
    assert platform.connected is False
    assert platform.stream is None
    assert platform.letterbox is None
    assert platform.latest_frame() is None


async def test_stop_without_start_is_harmless():
    platform, fake = make_platform()

    await platform.stop()

    assert fake.calls == []
    assert platform.connected is False


async def test_the_portal_ending_the_session_fires_the_signal():
    import asyncio

    platform, fake = make_platform()
    await platform.start(None)
    seen: list[None] = []
    platform.session_closed.connect(seen.append)

    await asyncio.sleep(0)  # let the Session.Closed watcher subscribe first
    fake.emit_session_closed()

    for _ in range(5):
        await asyncio.sleep(0)
    assert seen == [None]
    assert platform.connected is False
    assert platform.stream is None
    await platform.stop()


# -- Coordinate helpers used by the platform ---------------------------------------------


def test_map_to_stream_uses_the_current_session():
    platform = KdeWaylandPlatform(transport=FakeTransport(), scale=2.0)
    platform._stream = StreamGeometry(node_id=1, width=1000, height=500)
    platform._letterbox = Rect(0.0, 0.0, 1280.0, 640.0)

    assert platform.map_to_stream(640.0, 320.0) == (1000.0, 500.0)


def test_map_to_stream_before_start_is_an_error():
    platform = KdeWaylandPlatform(transport=FakeTransport())

    with pytest.raises(PortalError):
        platform.map_to_stream(1.0, 1.0)


# -- The calibration window (Qt, headless) -----------------------------------------------


def test_the_calibration_window_records_local_clicks_and_paints():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from biflok_desktop_bee import app as bee_app
    from biflok_desktop_bee.__main__ import calibration_window_class
    from biflok_desktop_bee.platform.kde_wayland import CALIBRATION_POINTS

    application = bee_app.create_application(["biflok-desktop-bee-tests"])
    window = calibration_window_class()(CALIBRATION_POINTS)
    try:
        window.resize(800, 600)
        window.show()
        application.processEvents()
        assert window.windowTitle() == "Desktop Bee calibration"
        assert window.width() == 800 and window.height() == 600

        event = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10.0, 20.0),
            QPointF(10.0, 20.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.mousePressEvent(event)

        assert window.clicks == [(10.0, 20.0)]  # local, logical pixels: what calibration wants
        painted = window.grab()  # runs paintEvent for real
        assert painted.isNull() is False
    finally:
        window.close()


def test_the_platform_mapping_is_the_shared_pure_function():
    letterbox = letterbox_rect(1920, 1080)
    platform = KdeWaylandPlatform(transport=FakeTransport())

    assert letterbox == Rect(0.0, 0.0, 1280.0, 720.0)
    assert map_frame_to_stream(
        640.0, 360.0, letterbox=letterbox, stream_width=1920, stream_height=1080
    ) == (960.0, 540.0)
    assert platform.scale == 1.0
