"""The KWin helper: script life cycle, the two D-Bus slots and the fallback (04 §4.2.4).

No test here talks to KWin. `FakeScripting` stands in for `org.kde.KWin /Scripting`, `FakeBus`
for the session bus and `MappingProvider` for the live portal stream, so the load → run →
unload order, the compositor-pixels → frame-pixels conversion and the fallback path are all
checkable headless. The one piece of real Qt it exercises is the D-Bus object, called with
hand-built `QDBusMessage`s exactly as KWin's `callDBus` would deliver them.

The conversion is pinned as the exact inverse of `map_frame_to_stream()`, so the two directions
(the app clicks in frame pixels, KWin reports rectangles in compositor pixels) cannot drift
apart: `map_frame_to_stream(mapping.frame_point(x, y)) == (x, y)`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import logging
import stat
from pathlib import Path
from xml.etree.ElementTree import fromstring as xml_fromstring

import pytest

from biflok_desktop_bee.platform.base import Rect, WindowInfo
from biflok_desktop_bee.platform.kde_wayland import map_frame_to_stream
from biflok_desktop_bee.platform.kwin_helper import (
    DBUS_INTERFACE,
    DBUS_PATH,
    DBUS_SERVICE,
    OVERLAY_CAPTION_PREFIX,
    OVERLAY_RESOURCE_CLASS,
    SCRIPT_FILE_NAME,
    SCRIPT_NAME,
    FrameMapping,
    HelperBus,
    KWinCallFailed,
    KWinUnavailable,
    KwinHelper,
    OverlayGeometry,
    QtKWinScripting,
    QtSessionBus,
    ScriptingProxy,
    StreamSource,
    helper_object_class,
    script_source,
    script_target,
    write_script,
)

LOGGER_NAME = "biflok_desktop_bee.platform.kwin_helper"

FULL_FRAME = Rect(0.0, 0.0, 1280.0, 720.0)


def mapping_16_9() -> FrameMapping:
    """A 1920×1080 stream: it fills the 1280×720 frame exactly, so pixels scale by 2/3."""
    return FrameMapping(letterbox=FULL_FRAME, screen_width=1920.0, screen_height=1080.0)


def mapping_21_9() -> FrameMapping:
    """A 2560×1080 stream: letterboxed to 1280×540 at y=90 (01 "Coordinate model")."""
    return FrameMapping(
        letterbox=Rect(0.0, 90.0, 1280.0, 540.0), screen_width=2560.0, screen_height=1080.0
    )


class FakeScripting:
    """`org.kde.kwin.Scripting` as the helper sees it: records the calls, can refuse to exist."""

    def __init__(self, *, available: bool = True, script_id: int = 7) -> None:
        self.available = available
        self.script_id = script_id
        self.calls: list[tuple[object, ...]] = []

    def load_script(self, path: str, plugin_name: str) -> int:
        self._require()
        self.calls.append(("load", path, plugin_name))
        return self.script_id

    def unload_script(self, plugin_name: str) -> bool:
        self._require()
        self.calls.append(("unload", plugin_name))
        return True

    def run_script(self, script_id: int) -> None:
        self._require()
        self.calls.append(("run", script_id))

    def _require(self) -> None:
        if not self.available:
            raise KWinUnavailable("org.kde.KWin /Scripting is not on the session bus")


class FakeBus:
    """The session bus: records registering the name and the object, can refuse to take it."""

    def __init__(self, *, accept: bool = True) -> None:
        self.accept = accept
        self.handlers: list[KwinHelper] = []
        self.registers = 0
        self.unregisters = 0

    def register(self, handler: KwinHelper) -> bool:
        self.registers += 1
        if not self.accept:
            return False
        self.handlers.append(handler)
        return True

    def unregister(self) -> None:
        self.unregisters += 1


class MappingProvider:
    """Stands in for `lambda: FrameMapping.from_platform(platform)`: one switchable mapping."""

    def __init__(self, mapping: FrameMapping | None = None) -> None:
        self.mapping = mapping

    def __call__(self) -> FrameMapping | None:
        return self.mapping


class Harness:
    """One helper wired to a fake KWin, a fake bus and a fixed mapping."""

    def __init__(
        self,
        *,
        scripting: object | None = None,
        bus: object | None = None,
        mapping: FrameMapping | None = None,
        **kwargs: object,
    ) -> None:
        self.scripting = FakeScripting() if scripting is None else scripting
        self.bus = FakeBus() if bus is None else bus
        self.provider = MappingProvider(mapping_16_9() if mapping is None else mapping)
        self.helper = KwinHelper(
            scripting=self.scripting,  # type: ignore[arg-type]
            bus=self.bus,  # type: ignore[arg-type]
            mapping=self.provider,
            **kwargs,  # type: ignore[arg-type]
        )


def assert_rect(actual: Rect | None, expected: Rect) -> None:
    """Compare rectangles as floats: the conversion divides, so exact equality is brittle."""
    assert actual is not None
    assert (actual.x, actual.y, actual.w, actual.h) == pytest.approx(
        (expected.x, expected.y, expected.w, expected.h)
    )


# -- The script file ------------------------------------------------------------------------


def test_start_writes_the_packaged_script_into_the_private_data_dir():
    harness = Harness()

    assert harness.helper.start() is True

    target = script_target()
    assert target.name == SCRIPT_FILE_NAME
    assert target.read_text(encoding="utf-8") == script_source()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_an_explicit_target_is_written_instead(tmp_path):
    destination = tmp_path / "nested" / "helper.js"
    harness = Harness(target=destination)

    harness.helper.start()

    assert destination.read_text(encoding="utf-8") == script_source()
    assert harness.scripting.calls[3] == ("load", str(destination), SCRIPT_NAME)


def test_the_script_and_the_app_agree_on_the_dbus_names_and_the_overlay_match():
    # The two sides are a Python module and a JS file; nothing checks them against each other
    # except this test, and a drift here means the overlay is never marked keep-above.
    source = script_source()

    for constant in (DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE):
        assert f'"{constant}"' in source
    assert f'"{OVERLAY_RESOURCE_CLASS}"' in source
    assert f'"{OVERLAY_CAPTION_PREFIX}"' in source
    for method in ("ActiveWindow", "OverlayGeometry", "callDBus"):
        assert method in source


def test_the_script_does_what_04_4_2_4_asks_and_stays_quiet():
    source = script_source()

    for property_name in ("keepAbove", "skipTaskbar", "skipSwitcher", "onAllDesktops"):
        assert f"window.{property_name} = true" in source
    for hook in (
        "workspace.windowAdded",
        "workspace.windowActivated",
        "window.frameGeometryChanged",
    ):
        assert f"desktopBeeConnect({hook}" in source
    assert "print(" not in source  # a KWin script's print goes to the journal; no need


def test_the_script_drops_its_connections_before_it_connects_new_ones():
    # Reload safety: KWin has no unload callback, so a second run must replace the first run's
    # handlers instead of doubling them.
    source = script_source()

    assert "desktopBeeCleanup();" in source
    assert source.index("desktopBeeCleanup();") < source.index("workspace.windowAdded")
    assert source.count("signal.disconnect(connection.handler)") == 1


# -- Load, run and unload -------------------------------------------------------------------


def test_start_unloads_the_stale_copy_then_loads_and_runs():
    harness = Harness()

    assert harness.helper.start() is True

    assert [call[0] for call in harness.scripting.calls] == ["unload"] * 3 + ["load", "run"]
    assert harness.scripting.calls[0] == ("unload", SCRIPT_NAME)
    assert harness.scripting.calls[3] == ("load", str(script_target()), SCRIPT_NAME)
    assert harness.scripting.calls[4] == ("run", harness.scripting.script_id)
    assert harness.helper.scripting_active is True
    assert harness.helper.fallback_reason is None


def test_start_twice_loads_the_script_once():
    harness = Harness()

    assert harness.helper.start() is True
    assert harness.helper.start() is True

    assert [call[0] for call in harness.scripting.calls] == ["unload"] * 3 + ["load", "run"]
    assert harness.bus.registers == 1


def test_stop_unloads_the_script_and_gives_the_dbus_name_back():
    harness = Harness()
    harness.helper.start()
    harness.scripting.calls.clear()

    harness.helper.stop()

    assert harness.scripting.calls == [("unload", SCRIPT_NAME)]
    assert harness.bus.unregisters == 1
    assert harness.helper.scripting_active is False

    harness.helper.stop()  # on quit this may run twice; the second time must do nothing
    assert harness.scripting.calls == [("unload", SCRIPT_NAME)]
    assert harness.bus.unregisters == 1


def test_stop_before_start_does_nothing():
    harness = Harness()

    harness.helper.stop()

    assert harness.scripting.calls == []
    assert harness.bus.unregisters == 0


def test_the_helper_falls_back_when_the_dbus_name_cannot_be_taken():
    reasons: list[str] = []
    harness = Harness(bus=FakeBus(accept=False), on_fallback=reasons.append)

    assert harness.helper.start() is False

    assert harness.scripting.calls == []  # nothing was loaded, so nothing to unload
    assert reasons == [harness.helper.fallback_reason]
    assert harness.helper.scripting_active is False


def test_the_fallback_happens_once_when_kwin_has_no_scripting():
    reasons: list[str] = []
    harness = Harness(scripting=FakeScripting(available=False), on_fallback=reasons.append)

    assert harness.helper.start() is False
    assert harness.helper.start() is False

    assert harness.helper.fallback_reason == (
        "org.kde.KWin /Scripting is not on the session bus"
    )
    assert reasons == [harness.helper.fallback_reason]  # warned once, not once per call
    assert harness.bus.registers == 1
    harness.helper.stop()
    assert harness.scripting.calls == []
    assert harness.bus.unregisters == 1


@pytest.mark.parametrize(
    "error",
    [
        KWinCallFailed("loadScript: org.kde.KWin.Error: syntax error"),
        RuntimeError("something the helper did not expect"),
    ],
)
def test_a_script_kwin_refuses_to_load_also_falls_back(error):
    class BrokenScripting(FakeScripting):
        def load_script(self, path: str, plugin_name: str) -> int:
            raise error

    reasons: list[str] = []
    harness = Harness(scripting=BrokenScripting(), on_fallback=reasons.append)

    assert harness.helper.start() is False

    assert harness.helper.scripting_active is False
    assert harness.helper.fallback_reason is not None
    assert len(reasons) == 1


# -- The two slots --------------------------------------------------------------------------


def test_active_window_arrives_as_window_info():
    helper = Harness().helper

    helper.ActiveWindow("Notes — Kate", "org.kde.kate", 4242)

    assert helper.active_window() == WindowInfo(
        app="org.kde.kate", title="Notes — Kate", pid=4242
    )


def test_a_window_without_a_pid_is_reported_with_no_pid():
    helper = Harness().helper

    helper.ActiveWindow("Desktop", "org.kde.plasmashell", 0)

    window = helper.active_window()
    assert window is not None
    assert window.pid is None


def test_overlay_geometry_arrives_as_a_frame_rect():
    helper = Harness().helper

    helper.OverlayGeometry(96, 54, 576, 324, "eDP-1")

    assert_rect(helper.overlay_rect(), Rect(64.0, 36.0, 384.0, 216.0))


def test_the_overlay_moving_updates_the_rect():
    helper = Harness().helper
    helper.OverlayGeometry(96, 54, 576, 324, "eDP-1")

    helper.OverlayGeometry(0, 0, 960, 540, "eDP-1")

    assert_rect(helper.overlay_rect(), Rect(0.0, 0.0, 640.0, 360.0))


def test_a_wide_stream_puts_the_overlay_inside_the_letterbox():
    helper = Harness(mapping=mapping_21_9()).helper

    helper.OverlayGeometry(1280, 270, 1280, 540, "HDMI-A-1")

    # 2560×1080 → 1280×540 at y=90: half the screen, so the frame shows it at y=90.
    assert_rect(helper.overlay_rect(), Rect(640.0, 225.0, 640.0, 270.0))


def test_an_overlay_that_hangs_off_the_screen_is_clipped_to_it():
    helper = Harness().helper

    helper.OverlayGeometry(1800, 900, 400, 400, "eDP-1")

    # x 1800..2200 of 1920 → 1200..1280 in the frame; y 900..1300 of 1080 → 600..720.
    assert_rect(helper.overlay_rect(), Rect(1200.0, 600.0, 80.0, 120.0))


def test_an_overlay_outside_the_streamed_screen_is_unknown():
    helper = Harness().helper

    helper.OverlayGeometry(2000, 0, 400, 400, "HDMI-A-1")

    assert helper.overlay_rect() is None
    assert helper.refuses_click(640.0, 360.0) is False


def test_a_geometry_reported_before_the_stream_exists_is_converted_once_it_does():
    harness = Harness(mapping=None)
    harness.provider.mapping = None

    harness.helper.OverlayGeometry(96, 54, 576, 324, "eDP-1")
    assert harness.helper.overlay_rect() is None  # no stream yet: the honest answer

    harness.provider.mapping = mapping_16_9()
    assert_rect(harness.helper.overlay_rect(), Rect(64.0, 36.0, 384.0, 216.0))


def test_clicks_on_the_overlay_are_refused_and_survive_the_script_going_away():
    harness = Harness()
    harness.helper.start()
    harness.helper.OverlayGeometry(96, 54, 576, 324, "eDP-1")

    assert harness.helper.refuses_click(100.0, 100.0) is True
    assert harness.helper.refuses_click(10.0, 10.0) is False
    assert harness.helper.refuses_click(448.0, 252.0) is False  # just past the right edge

    harness.helper.stop()  # 04 §4.2.4: the fallback keeps the last known rectangle
    assert harness.helper.refuses_click(100.0, 100.0) is True


def test_no_geometry_means_nothing_is_refused():
    helper = Harness().helper

    assert helper.overlay_rect() is None
    assert helper.refuses_click(640.0, 360.0) is False


def test_the_two_slots_arrive_through_the_real_dbus_object():
    pytest.importorskip("PySide6.QtDBus")
    from PySide6.QtDBus import QDBusMessage

    harness = Harness()
    obj = helper_object_class()(harness.helper)

    geometry = QDBusMessage.createMethodCall(DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE, "OverlayGeometry")
    geometry.setArguments([96, 54, 576, 324, "eDP-1"])
    window = QDBusMessage.createMethodCall(DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE, "ActiveWindow")
    window.setArguments(["Notes — Kate", "org.kde.kate", 4242])

    assert obj.handleMessage(geometry, None) is True
    assert obj.handleMessage(window, None) is True

    assert_rect(harness.helper.overlay_rect(), Rect(64.0, 36.0, 384.0, 216.0))
    assert harness.helper.active_window() == WindowInfo(
        app="org.kde.kate", title="Notes — Kate", pid=4242
    )
    assert "OverlayGeometry" in obj.introspect(DBUS_PATH)
    assert "ActiveWindow" in obj.introspect(DBUS_PATH)
    assert obj.introspect(DBUS_PATH).startswith(f'<node name="{DBUS_PATH}">')


def test_an_unknown_dbus_method_changes_nothing():
    pytest.importorskip("PySide6.QtDBus")
    from PySide6.QtDBus import QDBusMessage

    harness = Harness()
    obj = helper_object_class()(harness.helper)
    message = QDBusMessage.createMethodCall(DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE, "ClickHere")
    message.setArguments([1, 2])

    assert obj.handleMessage(message, None) is True  # answered with an error
    assert harness.helper.handle_call("ClickHere", [1, 2]) is False
    assert harness.helper.overlay_rect() is None


# -- The conversion, pinned against the shared pointer mapping ------------------------------


@pytest.mark.parametrize(
    ("screen_width", "screen_height", "letterbox"),
    [
        (1920, 1080, Rect(0.0, 0.0, 1280.0, 720.0)),  # 16:9 fills the frame
        (2560, 1080, Rect(0.0, 90.0, 1280.0, 540.0)),  # 21:9 gets bars above and below
        (1920, 1200, Rect(64.0, 0.0, 1152.0, 720.0)),  # 16:10 gets side bars
    ],
)
def test_the_conversion_is_the_exact_inverse_of_the_pointer_mapping(
    screen_width, screen_height, letterbox
):
    mapping = FrameMapping(
        letterbox=letterbox, screen_width=float(screen_width), screen_height=float(screen_height)
    )

    for x, y in (
        (0.0, 0.0),
        (screen_width / 2.0, screen_height / 2.0),
        (float(screen_width), float(screen_height)),
        (137.0, 251.0),
    ):
        frame_x, frame_y = mapping.frame_point(x, y)
        back = map_frame_to_stream(
            frame_x,
            frame_y,
            letterbox=letterbox,
            stream_width=screen_width,
            stream_height=screen_height,
        )
        assert back == pytest.approx((x, y))


def test_the_pointer_scale_stays_out_of_the_geometry_conversion():
    # `map_frame_to_stream(scale=…)` exists because the portal may want physical pointer pixels
    # (04 §4.2.3); KWin's rectangles are already in the units the stream is reported in.
    mapping = mapping_16_9()
    frame_x, frame_y = mapping.frame_point(960.0, 540.0)

    assert (frame_x, frame_y) == pytest.approx((640.0, 360.0))
    assert map_frame_to_stream(
        frame_x, frame_y, letterbox=FULL_FRAME, stream_width=1920, stream_height=1080, scale=1.5
    ) == pytest.approx((1440.0, 810.0))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"screen_width": 0.0},
        {"screen_height": -1080.0},
        {"letterbox": Rect(0.0, 0.0, 0.0, 720.0)},
    ],
)
def test_a_nonsensical_mapping_is_rejected(kwargs):
    arguments = {
        "letterbox": FULL_FRAME,
        "screen_width": 1920.0,
        "screen_height": 1080.0,
    }
    arguments.update(kwargs)

    with pytest.raises(ValueError):
        FrameMapping(**arguments)


# -- The mapping as the platform reports it -------------------------------------------------


async def test_the_mapping_comes_from_the_kde_wayland_platform():
    from test_portal import FakeTransport

    from biflok_desktop_bee.platform.kde_wayland import KdeWaylandPlatform

    platform = KdeWaylandPlatform(transport=FakeTransport())
    assert isinstance(platform, StreamSource)
    assert FrameMapping.from_platform(platform) is None  # no stream before start()
    assert FrameMapping.from_platform(None) is None

    await platform.start(None)
    try:
        mapping = FrameMapping.from_platform(platform)
        assert mapping is not None
        assert (mapping.screen_width, mapping.screen_height) == (1920.0, 1080.0)
        assert mapping.letterbox == FULL_FRAME

        helper = KwinHelper(mapping=lambda: FrameMapping.from_platform(platform))
        helper.OverlayGeometry(96, 54, 576, 324, "eDP-1")
        assert_rect(helper.overlay_rect(), Rect(64.0, 36.0, 384.0, 216.0))
    finally:
        await platform.stop()
    assert FrameMapping.from_platform(platform) is None


# -- Logging (06 §6.5) ----------------------------------------------------------------------


def test_a_caption_is_logged_at_debug_level_only(caplog):
    caplog.set_level(logging.DEBUG)
    helper = Harness().helper
    caption = "KeePassXC — bank account 1234"

    helper.ActiveWindow(caption, "org.keepassxc.KeePassXC", 4242)

    ours = [record for record in caplog.records if record.name == LOGGER_NAME]
    assert all(caption not in record.getMessage() for record in ours if record.levelno >= logging.INFO)
    assert any(caption in record.getMessage() for record in ours if record.levelno < logging.INFO)


def test_geometry_facts_are_logged_at_info(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    helper = Harness().helper

    helper.OverlayGeometry(96, 54, 576, 324, "eDP-1")

    messages = [record.getMessage() for record in caplog.records if record.name == LOGGER_NAME]
    assert "overlay is 384x216 at (64, 36) in frame pixels (output 'eDP-1')" in messages


def test_the_fallback_warning_names_the_fallback_not_the_window(caplog):
    caplog.set_level(logging.DEBUG)
    harness = Harness(scripting=FakeScripting(available=False))

    harness.helper.start()
    harness.helper.ActiveWindow("KeePassXC — bank", "org.keepassxc.KeePassXC", 1)

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER_NAME and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert "Qt's keep-above hint" in warnings[0]
    assert "bank" not in warnings[0]


# -- The seams and the Qt implementations ---------------------------------------------------


def test_the_fakes_and_the_real_implementations_match_the_seams():
    assert isinstance(FakeScripting(), ScriptingProxy)
    assert isinstance(FakeBus(), HelperBus)
    for name in ("load_script", "unload_script", "run_script"):
        assert callable(getattr(QtKWinScripting, name))
    for name in ("register", "unregister"):
        assert callable(getattr(QtSessionBus, name))


def test_the_introspection_xml_documents_both_methods():
    from biflok_desktop_bee.platform.kwin_helper import interface_xml, node_xml

    xml = interface_xml()
    assert f'<interface name="{DBUS_INTERFACE}">' in xml
    assert '<arg name="caption" type="s" direction="in"/>' in xml
    assert '<arg name="resourceClass" type="s" direction="in"/>' in xml
    assert '<arg name="output" type="s" direction="in"/>' in xml

    # `gdbus introspect` and `busctl introspect` accept only a whole <node> element: Qt hands the
    # introspection call straight to handleMessage(), so the wrapping is ours to do.
    node = xml_fromstring(node_xml())
    assert node.tag == "node"
    assert node.get("name") == DBUS_PATH
    assert [child.get("name") for child in node] == [DBUS_INTERFACE]


# -- The one bit of Qt wiring app.py owns ---------------------------------------------------


def test_qt_keep_above_is_the_fallback_and_can_be_switched_off_again():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import Qt

    from biflok_desktop_bee import app as bee_app

    application = bee_app.create_application(["biflok-desktop-bee-tests"])
    overlay = bee_app.OverlayPlaceholder()
    hint = Qt.WindowType.WindowStaysOnTopHint
    try:
        overlay.show()
        application.processEvents()
        assert bool(overlay.windowFlags() & hint) is True

        bee_app.set_qt_keep_above(overlay, False)  # the KWin script is in charge now
        application.processEvents()
        assert bool(overlay.windowFlags() & hint) is False
        assert overlay.isVisible() is True

        bee_app.set_qt_keep_above(overlay, True)  # KWin is missing: the fallback again
        application.processEvents()
        assert bool(overlay.windowFlags() & hint) is True
        assert overlay.isVisible() is True
    finally:
        overlay.close()


def test_writing_the_script_again_replaces_the_previous_copy(tmp_path):
    destination = tmp_path / "helper.js"
    write_script(destination, source="// old")
    destination.chmod(0o644)

    written = write_script(destination)

    assert written == destination
    assert destination.read_text(encoding="utf-8") == script_source()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_the_overlay_geometry_value_is_immutable_and_named():
    geometry = OverlayGeometry(1, 2, 3, 4, "eDP-1")

    assert (geometry.x, geometry.y, geometry.w, geometry.h) == (1, 2, 3, 4)
    assert geometry.output == "eDP-1"
    with pytest.raises(AttributeError):
        geometry.x = 5  # type: ignore[misc]


# -- Where the user left the overlay -------------------------------------------------------


def test_a_moved_overlay_is_remembered_and_put_back_on_the_next_start(tmp_path):
    from biflok_desktop_bee.platform.kwin_helper import load_position

    position_file = tmp_path / "overlay-position.json"
    first = Harness(position_file=position_file).helper
    first.start()
    first.OverlayGeometry(1500, 40, 380, 520, "eDP-1")
    first.stop()
    assert load_position(position_file) == (1500, 40)

    target = tmp_path / "helper.js"
    second = Harness(position_file=position_file, target=target).helper
    second.start()
    script = target.read_text(encoding="utf-8")
    assert script.startswith("var DESKTOP_BEE_SAVED_POSITION = { x: 1500, y: 40 };")
    assert script.endswith(script_source())


def test_no_saved_position_leaves_the_script_as_packaged(tmp_path):
    target = tmp_path / "helper.js"
    Harness(position_file=tmp_path / "none.json", target=target).helper.start()
    assert target.read_text(encoding="utf-8") == script_source()


def test_an_unreadable_position_file_is_ignored(tmp_path):
    from biflok_desktop_bee.platform.kwin_helper import load_position

    broken = tmp_path / "overlay-position.json"
    broken.write_text("{not json", "utf-8")
    assert load_position(broken) is None


def test_the_script_places_the_overlay_inside_the_work_area():
    source = script_source()
    assert "desktopBeePlace(window)" in source
    assert "KWin.MaximizeArea" in source


# -- Handing the keyboard back ---------------------------------------------------------------


def test_refocus_runs_a_one_shot_script_that_skips_the_overlay(tmp_path):
    from biflok_desktop_bee.platform.kwin_helper import REFOCUS_SCRIPT_NAME

    harness = Harness(target=tmp_path / "helper.js", position_file=tmp_path / "p.json")
    harness.helper.start()
    harness.scripting.calls.clear()

    assert harness.helper.refocus_target() is True
    loads = [call for call in harness.scripting.calls if call[0] == "load"]
    assert loads and loads[0][2] == REFOCUS_SCRIPT_NAME
    script = Path(loads[0][1]).read_text(encoding="utf-8")
    assert "workspace.activeWindow = window" in script
    assert "org.biflok.desktopbee" in script
    assert ("run", harness.scripting.script_id) in harness.scripting.calls

    harness.helper.stop()
    assert ("unload", REFOCUS_SCRIPT_NAME) in harness.scripting.calls


def test_refocus_does_nothing_before_kwin_is_in_charge():
    assert Harness().helper.refocus_target() is False


def test_forward_script_quotes_the_names():
    from biflok_desktop_bee.platform.kwin_helper import forward_script

    source = forward_script(["LibreWolf", 'evil"); workspace.x=1; ("', "librewolf"])
    assert '["evil\\"); workspace.x=1; (\\"", "librewolf"]' in source
    assert "__NAMES__" not in source


def test_the_active_window_is_reported_in_frame_pixels():
    from biflok_desktop_bee.platform.kwin_helper import interface_xml

    helper = KwinHelper(mapping=lambda: FrameMapping(Rect(0.0, 0.0, 1280.0, 720.0), 1920.0, 1080.0))
    assert helper.active_area() is None
    helper.ActiveWindow("Home", "org.kde.dolphin", 1)
    assert helper.handle_call("ActiveGeometry", [960, 540, 480, 270])
    assert helper.active_area() == Rect(640.0, 360.0, 320.0, 180.0)
    helper.ActiveWindow("Desktop Bee", "org.biflok.DesktopBee", 2)
    assert helper.active_area() is None  # masked out of the frames
    assert "ActiveGeometry" in script_source() and "ActiveGeometry" in interface_xml()


# -- The scripts, run in node against a stand-in for KWin -----------------------------------

FAKE_KWIN = """
var calls = [];
function callDBus() { calls.push(Array.prototype.slice.call(arguments, 3)); }
function signal() {
    var held = [];
    return { connect: function (f) { held.push(f); },
             disconnect: function (f) { held = held.filter(function (g) { return g !== f; }); },
             fire: function (a) { held.slice().forEach(function (f) { f(a); }); } };
}
function win(cls, x, y, w, h, more) {
    return Object.assign({ resourceClass: cls, caption: cls, normalWindow: true, minimized: false,
        maximizable: true, resizeable: true, fullScreen: false, transient: false, pid: 1,
        frameGeometry: { x: x, y: y, width: w, height: h }, frameGeometryChanged: signal() }, more);
}
var KWin = { MaximizeArea: 2 };
var bee = win("org.biflok.DesktopBee", 1292, 238, 380, 520, { caption: "Desktop Bee — overlay" });
var dolphin = win("org.kde.dolphin", 810, 314, 407, 551);
var workspace = { windowAdded: signal(), windowActivated: signal(), activeWindow: dolphin,
    stackingOrder: [bee, dolphin], windowList: function () { return [bee, dolphin]; },
    clientArea: function () { return { x: 0, y: 24, width: 1920, height: 1056 }; } };
"""


def in_kwin(script: str, before: str, result: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("needs node")
    source = f"{FAKE_KWIN}\n{before}\n{script}\nconsole.log(JSON.stringify({result}));"
    done = subprocess.run([node, "-e", source], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_an_overlay_that_was_there_first_is_kept_above_and_reported():
    above, calls = in_kwin(script_source(), "", "[bee.keepAbove, calls]")
    assert above is True
    assert ["OverlayGeometry", 1292, 238, 380, 520, ""] in calls
    assert ["ActiveGeometry", 810, 314, 407, 551] in calls


def test_only_the_focused_window_is_followed():
    calls = in_kwin(
        script_source()
        + "\nvar other = win('kate', 1, 2, 3, 4); workspace.windowActivated.fire(other); calls = [];"
        + "dolphin.frameGeometryChanged.fire(); other.frameGeometryChanged.fire();",
        "", "calls")
    assert calls == [["ActiveGeometry", 1, 2, 3, 4]]


@pytest.mark.parametrize(("before", "expected"), [
    ("", [0, 24, 1292, 1056]),  # left of the overlay
    ("bee.frameGeometry.x = 100;", [480, 24, 1440, 1056]),  # right of it
    ("bee.minimized = true;", [0, 24, 1920, 1056]),
    # Large enough already, and clear of the overlay.
    ("dolphin.frameGeometry = {x: 100, y: 314, width: 1000, height: 551};", [100, 314, 1000, 551]),
    # Large enough, but opened under the overlay (seen live, 23 December 2026).
    ("bee.frameGeometry = {x: 557, y: 24, width: 380, height: 520};"
     "dolphin.frameGeometry = {x: 472, y: 24, width: 976, height: 1056};", [937, 24, 983, 1056]),
    # Neither side has room for a readable window.
    ("bee.frameGeometry = {x: 600, y: 24, width: 700, height: 520};"
     "dolphin.frameGeometry = {x: 472, y: 24, width: 976, height: 1056};", [472, 24, 976, 1056]),
    ("dolphin.frameGeometry = {x: 0, y: 24, width: 1920, height: 1056};", [0, 24, 1920, 1056]),
    ("dolphin.maximizable = false;", [810, 314, 407, 551]),  # a dialog or a fixed size
])
def test_a_small_or_covered_window_gets_the_free_side_of_the_screen(before, expected):
    from biflok_desktop_bee.platform.kwin_helper import forward_script

    rect = in_kwin(forward_script(["org.kde.dolphin"]), before, "dolphin.frameGeometry")
    assert [rect[key] for key in ("x", "y", "width", "height")] == expected


#: Seen live on 23 December 2026: Dolphin on the left half, the overlay right beside it, and
#: Dolphin's menu opening to the right, under the overlay.
MENU_UNDER_THE_OVERLAY = """
bee.captionChanged = signal();
bee.caption = "Desktop Bee — driving — Desktop Bee";  // as KWin reports it
bee.frameGeometry = { x: 960, y: 24, width: 380, height: 520 };
dolphin.frameGeometry = { x: 0, y: 24, width: 957, height: 1056 };
var menu = win("org.kde.dolphin", 914, 90, 330, 380, { normalWindow: false, popupWindow: true });
"""


def spot(rect):
    return [rect[key] for key in ("x", "y", "width", "height")]


def test_the_overlay_leaves_a_menu_that_opens_under_it_and_comes_back_after_the_turn():
    aside, back = in_kwin(
        script_source()
        + "\nworkspace.windowAdded.fire(menu); var aside = bee.frameGeometry;"
        + "bee.caption = 'Desktop Bee — overlay — Desktop Bee'; bee.captionChanged.fire();",
        MENU_UNDER_THE_OVERLAY, "[aside, bee.frameGeometry]")
    assert spot(aside) == [1244, 24, 380, 520]  # beside the menu, and off Dolphin
    assert spot(back) == [960, 24, 380, 520]


@pytest.mark.parametrize("before", [
    "bee.caption = 'Desktop Bee — overlay';",  # nobody drives: the person's window stays put
    "menu.frameGeometry.x = 300;",  # beside the overlay
    "menu.popupWindow = false;",  # an ordinary window; `desktop.open` makes room for those
    "menu.resourceClass = 'org.biflok.desktopbee';",  # the overlay's own tooltip
])
def test_the_overlay_stays_where_it_is_otherwise(before):
    rect = in_kwin(script_source() + "\nworkspace.windowAdded.fire(menu);",
                   MENU_UNDER_THE_OVERLAY + before, "bee.frameGeometry")
    assert spot(rect) == [960, 24, 380, 520]


def test_a_submenu_moves_the_overlay_on_and_the_first_place_is_kept():
    second, back = in_kwin(
        script_source()
        + "\nworkspace.windowAdded.fire(menu);"
        + "var sub = win('org.kde.dolphin', 1244, 200, 300, 200, { popupWindow: true });"
        + "workspace.windowList = function () { return [bee, dolphin, menu]; };"
        + "workspace.windowAdded.fire(sub); var second = bee.frameGeometry;"
        + "bee.caption = 'Desktop Bee — overlay — Desktop Bee'; bee.captionChanged.fire();",
        MENU_UNDER_THE_OVERLAY, "[second, bee.frameGeometry]")
    # Clear of both menus and of Dolphin: straight down, below the submenu and the menu.
    assert spot(second) == [1244, 400, 380, 520]
    assert spot(back) == [960, 24, 380, 520]


def test_an_overlay_the_person_moved_during_the_turn_stays_there():
    rect = in_kwin(
        script_source()
        + "\nworkspace.windowAdded.fire(menu);"
        + "bee.frameGeometry = { x: 1500, y: 500, width: 380, height: 520 };"
        + "bee.caption = 'Desktop Bee — overlay — Desktop Bee'; bee.captionChanged.fire();",
        MENU_UNDER_THE_OVERLAY, "bee.frameGeometry")
    assert spot(rect) == [1500, 500, 380, 520]


def test_the_script_and_the_overlay_agree_on_the_driving_caption():
    from biflok_desktop_bee.ui.overlay import DRIVING_TITLE

    assert f'DESKTOP_BEE_DRIVING_CAPTION = "{DRIVING_TITLE}"' in script_source()
    assert DRIVING_TITLE.startswith(OVERLAY_CAPTION_PREFIX)


def test_a_script_is_started_without_its_number():
    # KWin gives a number out twice after an unload; running by number then runs the other script.
    from biflok_desktop_bee.platform.kwin_helper import QtKWinScripting

    scripting = QtKWinScripting.__new__(QtKWinScripting)
    scripting._scripting = "scripting"
    called: list[tuple] = []
    scripting._call = lambda interface, member, *rest: called.append((interface, member, *rest))
    scripting.run_script(2)
    assert called == [("scripting", "start")]
