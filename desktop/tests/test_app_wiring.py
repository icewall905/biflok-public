"""DB-23: the app builds the live stack, and a portal that says no does not take it down.

Every portal, KWin script, shortcut session and microphone here is a stand-in: `RunFactories`
carries all five seams, so a test hands `app.run()` fakes and nothing opens a consent dialog,
talks to the compositor, binds a real shortcut or opens an audio device. What is real is the
wiring under test — `app.run()` itself, the guarded start, the `Wiring` it assembles — and, where
it matters, the real `KdeWaylandPlatform`, `GlobalShortcuts`, `Recorder`, `Transcriber`, `Player`
and `PushToTalk` classes, so "the app builds the live stack" is checked against the objects it
really builds.

The rules these tests pin (04 §4.2.1, §4.2.4, §4.2.5, §4.3, §4.6, 06 §6.6):

* without `--fake-platform`: the portal platform (with the KWin helper answering its two window
  questions), the capture pipeline bound through the platform's seam, `GlobalShortcuts` on the
  platform's hotkey signals and push-to-talk on the mic button and the `talk` shortcut;
* a cancelled consent dialog logs, shows the tray's error state and an overlay notice, and leaves
  the app running with a working tray;
* the portal's fd step is known to hang, so capture gives up after a few seconds, says
  `capture did not start: <reason>` and leaves the app usable;
* `--fake-platform` builds none of it, and still exits 0 after `--exit-after`.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from argparse import Namespace
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from biflok_desktop_bee import app as bee_app
from biflok_desktop_bee import protocol
from biflok_desktop_bee.__main__ import build_parser
from biflok_desktop_bee.client import TurnResult
from biflok_desktop_bee.config import Config
from biflok_desktop_bee.hotkeys import GlobalShortcuts
from biflok_desktop_bee.platform.base import Frame, Rect, Signal, StartInfo, WindowInfo
from biflok_desktop_bee.platform.fake import FakePlatform
from biflok_desktop_bee.platform.kde_wayland import KdeWaylandPlatform
from biflok_desktop_bee.platform.portal import PortalResponseError
from biflok_desktop_bee.safety import REASON_SCREEN_LOCKED
from biflok_desktop_bee.ui.tray import TrayState, tray_state
from biflok_desktop_bee.voice import (
    Player,
    PushToTalk,
    Recorder,
    Transcriber,
    Transcript,
)

#: A distinctive token, so a leak into a log line or a message is unmistakable (06 §6.5).
TOKEN = "rtn_DB23-not-a-real-token-71ab42"


# -- What the tests beat on -------------------------------------------------------------------


@pytest.fixture(scope="module")
def application():
    """The one `QApplication` a hand-built overlay needs."""
    return bee_app.create_application(["biflok-desktop-bee-tests"])


def parsed(*argv: str) -> Namespace:
    """The parsed command line, exactly as `__main__` hands it to `run()`."""
    return build_parser().parse_args(list(argv))


@pytest.fixture(autouse=True)
def no_biflok_session(monkeypatch):
    """No keyring and no websocket: these tests are about the desktop side of the run."""
    monkeypatch.setattr(bee_app, "create_client", lambda config: None)


@pytest.fixture
def wirings(monkeypatch) -> list[Any]:
    """Every `Wiring` the run under test assembled, in order of creation."""
    seen: list[Any] = []
    real = bee_app.build_wiring

    def build(**kwargs):
        wiring = real(**kwargs)
        seen.append(wiring)
        return wiring

    monkeypatch.setattr(bee_app, "build_wiring", build)
    return seen


def no_kwin(**_kwargs):
    """The KWin factory for the tests: no script, no D-Bus, no helper."""
    return None


def no_voice(_config):
    """The voice factory for the tests: no microphone, no speech routes."""
    return None


def refused_platform() -> FakePlatform:
    """A platform whose portal session the user cancelled (04 §4.2.1 step 1)."""

    class RefusingPlatform(FakePlatform):
        async def start(self, restore_token: str | None = None) -> StartInfo:
            raise PortalResponseError("Start", 1, {})

    return RefusingPlatform()


def slow_capture_platform() -> FakePlatform:
    """A platform that gets a session but whose stream never arrives (DB-05's fd step)."""

    class SlowCapturePlatform(FakePlatform):
        async def start(self, restore_token: str | None = None) -> StartInfo:
            self.session = object()
            self.stream = SimpleNamespace(node_id=98, width=3840, height=2160)
            self.letterbox = Rect(0.0, 0.0, 1280.0, 720.0)
            await asyncio.Event().wait()  # `OpenPipeWireRemote` never answers
            raise AssertionError("the guarded start was supposed to cancel this")

    return SlowCapturePlatform()


class StubKWin:
    """A KWin helper stand-in: it knows a window and the overlay's rectangle."""

    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0

    def start(self) -> bool:
        self.starts += 1
        return True

    def stop(self) -> None:
        self.stops += 1

    def active_window(self) -> WindowInfo | None:
        return WindowInfo("kate", "notes.txt", 4711)

    def overlay_rect(self) -> Rect | None:
        return Rect(600.0, 100.0, 300.0, 200.0)


class StubCapture:
    """The `capture.Capture` `LiveCapture` builds, with no GStreamer under it."""

    def __init__(self) -> None:
        self.handed: tuple[int, Any] | None = None
        self.started = False
        self.stopped = False
        self.rects: list[Rect | None] = []
        self.private_calls: list[bool] = []
        self.frame = Frame(b"jpeg", 0, 0.0, SimpleNamespace())

    @classmethod
    def for_stream(cls, fd: int, stream: object, **settings: object) -> StubCapture:
        capture = cls()
        capture.handed = (fd, stream)
        capture.settings = settings
        return capture

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    def watch_overlay(self, source: object) -> None:
        self.overlay_source = source

    def set_overlay_rect(self, rect: Rect | None) -> None:
        self.rects.append(rect)

    def set_private(self, private: bool) -> None:
        self.private_calls.append(bool(private))

    def latest_frame(self) -> Frame | None:
        return self.frame if self.started else None


# -- The platform and its capture seam (04 §4.2.4, §4.3) -------------------------------------


def test_create_platform_is_the_portal_platform_with_the_kwin_answers():
    platform = bee_app.create_platform()

    assert isinstance(platform, KdeWaylandPlatform)
    assert isinstance(platform, bee_app.KdeWaylandWithKWin)
    assert not isinstance(platform, FakePlatform)
    assert isinstance(platform.capture, bee_app.LiveCapture)
    # Nothing is known until the KWin helper says so: 04 §4.2.4's honest fallback.
    assert platform.active_window() is None
    assert platform.overlay_rect() is None

    helper = StubKWin()
    bee_app.attach_kwin(platform, helper)

    assert platform.helper is helper
    assert platform.active_window() == WindowInfo("kate", "notes.txt", 4711)
    assert platform.overlay_rect() == Rect(600.0, 100.0, 300.0, 200.0)


async def test_live_capture_binds_the_platform_seam_to_the_capture_module(monkeypatch):
    from biflok_desktop_bee import capture as capture_module

    monkeypatch.setattr(capture_module, "Capture", StubCapture)
    stream = SimpleNamespace(node_id=98, width=3840, height=2160)
    capture = bee_app.LiveCapture()
    capture.watch_overlay(lambda: Rect(1.0, 2.0, 3.0, 4.0))

    assert capture.latest_frame() is None  # nothing to hand up before start
    await capture.start(9, stream)
    pipeline = capture.capture
    assert isinstance(pipeline, StubCapture)
    assert pipeline.handed == (9, stream)
    assert pipeline.started is True
    assert capture.latest_frame() is pipeline.frame
    assert pipeline.rects == [Rect(1.0, 2.0, 3.0, 4.0)]  # the overlay mask comes from KWin

    await capture.stop()
    assert pipeline.stopped is True
    assert capture.capture is None


async def test_live_capture_remembers_the_privacy_flag_across_a_start(monkeypatch):
    """06 §6.3: the adapter passes `set_private` on, and a pipeline that starts late starts hidden."""
    from biflok_desktop_bee import capture as capture_module

    monkeypatch.setattr(capture_module, "Capture", StubCapture)
    capture = bee_app.LiveCapture()

    capture.set_private(True)  # a password manager took the focus before capture came up
    assert capture.private is True
    assert capture.latest_frame() is None  # no pipeline yet: nothing to hide, nothing raises

    await capture.start(9, SimpleNamespace(node_id=98, width=3840, height=2160))
    pipeline = capture.capture
    assert pipeline.private_calls == [True]  # the pipeline starts hidden

    capture.set_private(False)  # the password manager went away
    assert capture.private is False
    assert pipeline.private_calls == [True, False]

    await capture.stop()


def test_the_controller_hides_the_capture_the_platform_reports():
    """The controller finds the live adapter on the platform, with no wiring of its own."""

    class CapturePlatform:
        """The two things the privacy check reads: the focused window and the pipeline."""

        def __init__(self, window: WindowInfo | None, capture: Any) -> None:
            self._window = window
            self.capture = capture

        def active_window(self) -> WindowInfo | None:
            return self._window

        def latest_frame(self) -> Frame | None:
            return None

        def overlay_rect(self) -> Rect | None:
            return None

    capture = bee_app.LiveCapture()
    platform = CapturePlatform(
        WindowInfo("org.keepassxc.KeePassXC", "Passwords.kdbx"), capture
    )
    controller = bee_app.SessionController(platform=platform)

    assert controller.private_window() is True  # the blocklist said so (safety.py)
    assert capture.private is True  # and the pipeline was told

    platform._window = WindowInfo("org.kde.dolphin", "Home")

    assert controller.private_window() is False
    assert capture.private is False


async def test_live_capture_reports_a_pipeline_that_cannot_be_built(monkeypatch):
    from biflok_desktop_bee import capture as capture_module

    def broken(*_args, **_kwargs):
        raise ValueError("a stream needs node_id, width and height")

    monkeypatch.setattr(capture_module, "Capture", type("Broken", (), {"for_stream": broken}))
    capture = bee_app.LiveCapture()

    with pytest.raises(bee_app.CaptureStartError):
        await capture.start(9, SimpleNamespace(node_id=1, width=1280, height=720))


async def test_live_capture_reports_a_machine_without_gstreamer(monkeypatch):
    # `capture.py` imports GStreamer at import time; a machine without it must not crash the app.
    monkeypatch.setitem(sys.modules, "biflok_desktop_bee.capture", None)
    capture = bee_app.LiveCapture()

    with pytest.raises(bee_app.CaptureStartError) as raised:
        await capture.start(9, SimpleNamespace(node_id=1, width=1280, height=720))
    assert "cannot be loaded" in str(raised.value)


async def test_the_live_platform_hands_the_portal_fd_to_the_capture_pipeline(monkeypatch):
    """The real platform class, the real adapter, a fake portal: the descriptor gets through."""
    from biflok_desktop_bee import capture as capture_module
    from test_portal import STREAM_NODE, FakeTransport

    monkeypatch.setattr(capture_module, "Capture", StubCapture)
    transport = FakeTransport()
    transport.pipewire_fd = 77
    platform = bee_app.create_platform(transport=transport)

    outcome = await bee_app.start_platform(platform)

    assert outcome.failure is None and outcome.capture_error is None
    assert outcome.info is not None
    assert (outcome.info.screen_width, outcome.info.screen_height) == (1920, 1080)
    assert outcome.info.letterbox == Rect(0.0, 0.0, 1280.0, 720.0)  # 16:9 fills the frame
    pipeline = platform.capture.capture  # type: ignore[union-attr]
    assert isinstance(pipeline, StubCapture)
    assert pipeline.handed[0] == 77
    assert pipeline.handed[1].node_id == STREAM_NODE
    assert pipeline.started is True
    assert platform.latest_frame() is pipeline.frame

    await platform.stop()
    assert pipeline.stopped is True


async def test_the_guarded_start_gives_up_when_the_portal_never_sends_its_stream():
    platform = slow_capture_platform()

    outcome = await bee_app.start_platform(platform, capture_timeout=0.05, poll=0.01)

    assert outcome.refused is False
    assert outcome.capture_error is not None
    assert "did not hand over" in outcome.capture_error
    # The session (and therefore input) is still reported, with the stream's own geometry.
    assert outcome.info is not None
    assert (outcome.info.screen_width, outcome.info.screen_height) == (3840, 2160)


# -- A real start builds the live stack (04 §4.2.4, §4.2.5, §4.6) ----------------------------

async def _shortcuts_started(self) -> bool:
    """`GlobalShortcuts.start` in a test: no D-Bus, just the answer a bound portal gives."""
    self.available = True
    return True


async def _shortcuts_stopped(self) -> None:
    """`GlobalShortcuts.stop` in a test: nothing was opened, so nothing is given back."""
    self.available = False



def test_a_real_start_builds_the_portal_platform_the_shortcuts_and_the_voice(
    monkeypatch, wirings
):
    monkeypatch.setattr(
        bee_app, "_load_config", lambda: Config(biflok_url="https://biflok.example")
    )
    monkeypatch.setattr(bee_app, "get_token", lambda: TOKEN)
    # The shortcuts portal and KWin belong to the compositor; only their wiring is under test.
    monkeypatch.setattr(GlobalShortcuts, "start", _shortcuts_started)
    monkeypatch.setattr(GlobalShortcuts, "stop", _shortcuts_stopped)
    helper = StubKWin()
    started: list[Any] = []

    async def start(platform):
        started.append(platform)
        return bee_app.PlatformStart(info=StartInfo("kde-wayland", 3840, 2160))

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform_start=start,
        kwin=lambda **_kwargs: helper,
    )

    assert bee_app.run(parsed("--exit-after", "0.3"), factories=factories) == 0

    wiring = wirings[-1]
    platform = wiring.platform
    assert isinstance(platform, KdeWaylandPlatform)
    assert type(platform) is bee_app.KdeWaylandWithKWin
    assert isinstance(platform.capture, bee_app.LiveCapture)
    assert started == [platform]
    # 04 §4.2.4: the helper's answers reach the platform the controller and observer read.
    assert helper.starts == 1
    assert platform.helper is helper
    assert platform.active_window() == WindowInfo("kate", "notes.txt", 4711)
    assert platform.overlay_rect() == Rect(600.0, 100.0, 300.0, 200.0)
    # 04 §4.2.5: the real shortcuts object, on the platform's hotkey signals — the controller's
    # `bind_hotkeys` (overlay/ask/watch/stop) and the voice wiring (`talk`) both hear them.
    assert isinstance(wiring.hotkeys, GlobalShortcuts)
    assert wiring.hotkeys.tray_menu_only is False
    assert len(wiring.platform.hotkey_activated.listeners) == 2
    assert len(wiring.platform.hotkey_deactivated.listeners) == 2
    # 04 §4.6: the real recorder, transcriber, player and push-to-talk.
    voice = wiring.voice
    assert voice is not None
    assert isinstance(voice.recorder, Recorder)
    assert isinstance(voice.transcriber, Transcriber)
    assert isinstance(voice.player, Player)
    assert isinstance(voice.talk, PushToTalk)
    assert wiring.overlay.mic_button.isEnabled() is True


# -- A cancelled consent dialog does not take the app down (06 §6.6) -------------------------


def test_a_cancelled_consent_leaves_the_app_running_in_the_error_state(
    monkeypatch, wirings, caplog
):
    seen: dict[str, Any] = {}

    async def start(portal):
        outcome = await bee_app.start_platform(portal)
        loop = asyncio.get_running_loop()

        def look() -> None:
            # Look at the running app, not at what the shutdown left behind.
            wiring = wirings[-1]
            seen["tray_error"] = wiring.tray.error
            seen["tray_state"] = tray_state(
                wiring.tray.mode, watching=wiring.tray.watching, error=wiring.tray.error
            )
            seen["transcript"] = wiring.overlay.transcript_view.toPlainText()
            seen["quit_wired"] = wiring.controller.on_quit is not None

        loop.call_later(0.1, look)
        return outcome

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform=refused_platform,
        platform_start=start,
        kwin=no_kwin,
        shortcuts=lambda _platform: None,
        voice=no_voice,
    )

    with caplog.at_level(logging.WARNING):
        code = bee_app.run(parsed("--exit-after", "0.3"), factories=factories)

    assert code == 0  # not a failure: the app is up and the user can retry or quit
    assert "consent was refused" in caplog.text
    # The tray shows the app's own error, the overlay says what happened, Quit still works.
    assert seen["tray_error"] == bee_app.CONSENT_REFUSED_TEXT
    assert seen["tray_state"] is TrayState.ERROR
    assert "screen sharing was cancelled" in seen["transcript"].lower()
    assert seen["quit_wired"] is True
    wiring = wirings[-1]
    assert wiring.tray is not None
    assert wiring.tray.action("quit") is not None
    assert wiring.windows_connected is True


# -- The screen lock (06 §6.2 item 1, defect 3) ---------------------------------------------


class FakeScreenSaver:
    """The `org.freedesktop.ScreenSaver` proxy a test can lock the screen with, no bus at all."""

    def __init__(self) -> None:
        self.ActiveChanged: Signal[bool] = Signal("ActiveChanged")

    @property
    def listeners(self) -> tuple:
        return self.ActiveChanged.listeners

    def lock(self) -> None:
        """What the screensaver emits when the user locks the screen."""
        self.ActiveChanged.emit(True)

    def unlock(self) -> None:
        self.ActiveChanged.emit(False)


class LockObserver:
    """DB-19's observer, as far as the screen lock is concerned: it reads `screen_lock`."""

    def __init__(self) -> None:
        self.screen_lock = None
        self.calls: list[str] = []

    def start(self) -> None:
        self.calls.append("start")

    def stop(self) -> None:
        self.calls.append("stop")

    def pause(self) -> None:
        self.calls.append("pause")

    def resume(self) -> None:
        self.calls.append("resume")

    @property
    def paused(self) -> bool:
        return self.locked

    @property
    def locked(self) -> bool:
        """What `observer.Observer.locked` answers from the source the controller assigns."""
        return bool(self.screen_lock is not None and self.screen_lock())

    def observe_now(self) -> None:
        self.calls.append("observe_now")

    def note_task_turn(self, request: str, reply: str) -> None:
        self.calls.append("note_task_turn")


class ActionClient:
    """The `BiflokClient` calls one turn makes, with one scripted `action.request` (02)."""

    def __init__(self, request: protocol.ActionRequest) -> None:
        self.request = request
        self.connected = True
        self.results: list[protocol.ActionResult] = []
        self.cancelled = 0

    async def start(self) -> None:
        self.connected = True

    async def wait_connected(self, timeout: float | None = None) -> None:
        return None

    async def close(self) -> None:
        self.connected = False

    async def cancel(self, turn_id: str | None = None) -> bool:
        self.cancelled += 1
        return True

    async def turn(self, text: str, **options: Any) -> TurnResult:
        self.results.append(await options["on_action"](self.request))
        return TurnResult(turn_id="turn-1", text="done")


def a_click(request_id: str = "action-1") -> protocol.ActionRequest:
    """One `desktop.click` the server would send while "Let it drive" is on."""
    return protocol.ActionRequest(
        id=request_id, re="turn-1", tool="desktop.click", args={"x": 600, "y": 400}
    )


async def test_a_lock_on_the_session_bus_refuses_the_action_and_stops_the_notes(application):
    """Defect 3: nothing fed `set_screen_locked()`; the screensaver signal now does."""
    platform = FakePlatform()
    await platform.start(None)
    observer = LockObserver()
    client = ActionClient(a_click())
    overlay = bee_app.Overlay()
    wiring = bee_app.build_wiring(
        platform=platform,
        config=Config(),
        client=client,
        store=None,
        overlay=overlay,
        tray=None,
        observer=observer,
    )
    screensaver = FakeScreenSaver()
    watch = bee_app.create_screen_lock(wiring.controller)
    assert isinstance(watch, bee_app.ScreenLockWatch)
    watch = bee_app.ScreenLockWatch(
        wiring.controller.set_screen_locked, interface=screensaver
    )
    try:
        assert watch.start() is True
        assert watch.subscribed is True
        assert screensaver.listeners == (watch.locked_changed,)  # one listener, the lock
        wiring.controller.set_allow_actions(True)
        assert wiring.controller.state.notes_paused is False

        screensaver.lock()  # the user presses the screensaver's lock
        assert observer.locked is True  # 05 §5.2: the observer stops looking...
        assert wiring.controller.state.notes_paused is True

        await wiring.controller.ask("Click it")

        result = client.results[0]
        assert result.ok is False  # ...and 06 §6.2 item 1 refuses the action
        assert result.error == REASON_SCREEN_LOCKED
        assert platform.events == []

        screensaver.unlock()
        assert observer.locked is False
        assert wiring.controller.state.notes_paused is False

        await wiring.controller.ask("Click it again")

        assert client.results[1].ok is True
        assert len(platform.events_of("button")) == 2  # the click really went out
    finally:
        watch.stop()
        await wiring.controller.close()
        overlay.close()


class NotConnectedBus:
    """A `QDBusConnection` stand-in for a machine with no session bus at all."""

    def isConnected(self) -> bool:  # noqa: N802 - Qt's own name
        return False


def test_a_machine_without_a_session_bus_has_no_lock_watch(caplog):
    """A desktop with no bus keeps working: the factory says why, once, and answers None."""
    with caplog.at_level(logging.WARNING):
        assert bee_app.create_screensaver_interface(connection=NotConnectedBus()) is None

    assert "the screen lock cannot be watched" in caplog.text
    assert "no session bus" in caplog.text


def test_a_lock_signal_that_is_not_there_is_just_a_warning_said_once(caplog):
    """A proxy that carries no `ActiveChanged` is a warning, not a crash — and not a repeat."""

    class NoSignal:
        """A proxy for the right service that carries no `ActiveChanged` at all."""

    asked: list[bool] = []
    watch = bee_app.ScreenLockWatch(asked.append, interface=NoSignal())

    with caplog.at_level(logging.WARNING):
        assert watch.start() is False
        assert watch.start() is False

    assert watch.subscribed is False
    assert asked == []  # nothing was ever delivered
    assert caplog.text.count("the screen lock cannot be watched") == 1
    assert "no ActiveChanged signal" in caplog.text


def test_a_real_start_subscribes_the_lock_and_gives_it_back(monkeypatch, wirings):
    """`run()` builds the watch on the live path — and releases it on the way out."""
    screensaver = FakeScreenSaver()
    seen: dict[str, Any] = {}

    def screen_lock(controller):
        watch = bee_app.ScreenLockWatch(controller.set_screen_locked, interface=screensaver)
        seen["watch"] = watch
        return watch

    async def start(platform):
        seen["subscribed_mid_run"] = seen["watch"].subscribed
        return bee_app.PlatformStart(info=StartInfo("kde-wayland", 3840, 2160))

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform_start=start,
        kwin=no_kwin,
        shortcuts=lambda _platform: None,
        voice=no_voice,
        screen_lock=screen_lock,
    )

    assert bee_app.run(parsed("--exit-after", "0.2"), factories=factories) == 0

    assert seen["subscribed_mid_run"] is True  # it was watching while the app ran
    assert seen["watch"].subscribed is False  # and let go on shutdown
    assert screensaver.listeners == ()
    assert wirings[-1].screen_lock is seen["watch"]


def test_the_fake_platform_never_touches_the_lock_signal(monkeypatch):
    def refuse(_controller):
        raise AssertionError("the screen lock must not be built with --fake-platform")

    factories = replace(bee_app.DEFAULT_FACTORIES, screen_lock=refuse)

    assert bee_app.run(parsed("--fake-platform", "--exit-after", "0.1"), factories=factories) == 0


# -- Push to talk (04 §4.6) ------------------------------------------------------------------


class PacedMic:
    """An `AudioBackend` that hands out silent blocks at a human pace, opening once."""

    def __init__(self, pause: float = 0.005) -> None:
        self.pause = pause
        self.opened = 0
        self.streams: list[SimpleNamespace] = []

    def open(self, *, samplerate: int, channels: int, blocksize: int) -> Any:
        self.opened += 1
        stream = _PacedStream(int(blocksize), self.pause)
        self.streams.append(stream)
        return stream


class _PacedStream:
    """One fake input stream: a little silence per read, so a recording has a length."""

    def __init__(self, frames: int, pause: float) -> None:
        self.frames = frames
        self.pause = pause
        self.reads = 0
        self.closed = False

    def read(self, frames: int) -> bytes:
        self.reads += 1
        time.sleep(self.pause)
        return b"\x00\x00" * int(frames)

    def close(self) -> None:
        self.closed = True


class FakeTranscriber:
    """`Transcriber.transcribe` without Biflok: it answers the words it was given."""

    def __init__(self, text: str = "hello bee") -> None:
        self.text = text
        self.calls: list[bytes] = []

    async def transcribe(self, wav: bytes) -> Transcript:
        self.calls.append(wav)
        return Transcript(self.text)


def test_the_talk_shortcut_records_and_releases_through_the_recorder(
    monkeypatch, wirings, caplog
):
    monkeypatch.setattr(bee_app, "_load_config", lambda: Config(send_immediately=False))
    mic = PacedMic()
    recorder = Recorder(mic)
    transcriber = FakeTranscriber("hello bee")
    talk = PushToTalk(recorder, transcriber, send_immediately=False)
    platform = FakePlatform()
    seen: dict[str, Any] = {}

    async def start(portal):
        outcome = await bee_app.start_platform(portal)
        loop = asyncio.get_running_loop()

        def press() -> None:
            portal.press_hotkey("talk")  # what GlobalShortcuts emits (04 §4.2.5)
            seen["recording"] = recorder.recording
            seen["opened"] = mic.opened

        loop.call_soon(press)
        loop.call_later(0.2, portal.release_hotkey, "talk")
        return outcome

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform=lambda: platform,
        platform_start=start,
        kwin=no_kwin,
        shortcuts=lambda _platform: None,
        voice=lambda _config: bee_app.VoiceStack(
            recorder=recorder, transcriber=transcriber, talk=talk, player=None
        ),
    )

    with caplog.at_level(logging.INFO):
        code = bee_app.run(parsed("--exit-after", "0.6"), factories=factories)

    assert code == 0
    assert seen["recording"] is True  # the press started the recorder...
    assert seen["opened"] == 1  # ...which opened the microphone through its own backend
    assert len(transcriber.calls) == 1  # the release finished it and transcribed the WAV
    assert transcriber.calls[0][:4] == b"RIFF"
    # "send immediately" is off, so the transcript waits in the input box (04 §4.6).
    assert wirings[-1].overlay.input.text() == "hello bee"
    assert "hello bee" not in caplog.text  # the words never reach a log line (06 §6.5)


class StubTalk:
    """`PushToTalk` without a recorder: it counts what the mic button and the key asked for."""

    def __init__(self) -> None:
        self.presses = 0
        self.releases = 0
        self.stops = 0
        self.utterances: Signal[Any] = Signal("utterances")
        self.errors: Signal[str] = Signal("errors")

    def press(self) -> bool:
        self.presses += 1
        return True

    async def release(self) -> None:
        self.releases += 1

    def stop(self) -> None:
        self.stops += 1


class StubPlayer:
    """`Player` without Biflok: it counts the STOPs that silenced it."""

    def __init__(self) -> None:
        self.stops = 0

    def stop(self) -> None:
        self.stops += 1


def test_the_mic_button_and_stop_drive_the_voice_stack(monkeypatch, wirings):
    talk = StubTalk()
    player = StubPlayer()
    recorder = SimpleNamespace(close=lambda: None)
    platform = FakePlatform()
    seen: dict[str, Any] = {"stops": 0, "player_stops": 0}

    async def start(portal):
        outcome = await bee_app.start_platform(portal)
        loop = asyncio.get_running_loop()
        overlay = wirings[-1].overlay

        def press() -> None:
            overlay.mic_pressed.emit()
            seen["presses"] = talk.presses

        def release() -> None:
            overlay.mic_released.emit()

        def stop() -> None:
            overlay.stop_clicked.emit()
            seen["stops"] = talk.stops
            seen["player_stops"] = player.stops

        def after_release() -> None:
            seen["releases"] = talk.releases

        loop.call_soon(press)
        loop.call_later(0.05, release)
        loop.call_later(0.15, stop)
        loop.call_later(0.25, after_release)
        return outcome

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform=lambda: platform,
        platform_start=start,
        kwin=no_kwin,
        shortcuts=lambda _platform: None,
        voice=lambda _config: bee_app.VoiceStack(
            recorder=recorder, transcriber=SimpleNamespace(), talk=talk, player=player
        ),
    )

    assert bee_app.run(parsed("--exit-after", "0.4"), factories=factories) == 0

    assert seen["presses"] == 1  # hold to talk, from the overlay's mic button
    assert seen["releases"] == 1  # letting go finishes the recording
    assert seen["stops"] == 1  # STOP drops the recording...
    assert seen["player_stops"] == 1  # ...and silences a spoken reply


# -- The portal's fd step hangs (DB-05) ------------------------------------------------------


def test_a_portal_without_its_stream_keeps_the_app_usable(monkeypatch, wirings, caplog):
    platform = slow_capture_platform()

    async def start(portal):
        return await bee_app.start_platform(portal, capture_timeout=0.05, poll=0.01)

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform=lambda: platform,
        platform_start=start,
        kwin=no_kwin,
        shortcuts=lambda _platform: None,
        voice=no_voice,
    )

    with caplog.at_level(logging.WARNING):
        code = bee_app.run(parsed("--exit-after", "0.4"), factories=factories)

    assert code == 0  # a picture that did not start is not a reason to quit
    assert "capture did not start:" in caplog.text
    wiring = wirings[-1]
    assert "screen picture did not start" in wiring.overlay.transcript_view.toPlainText()
    assert wiring.tray.error is not None
    # The stream geometry still reached the input mapping, so keys and clicks go where meant.
    mapping = wiring.controller.input.mapping
    assert mapping is not None
    assert mapping.stream_width == 3840 and mapping.stream_height == 2160


# -- `--fake-platform` is untouched by any of it ---------------------------------------------


def test_the_fake_platform_builds_none_of_the_live_stack(monkeypatch, wirings):
    built: list[str] = []

    def refuse(name: str):
        def factory(*_args, **_kwargs):
            built.append(name)
            raise AssertionError(f"{name} must not be built with --fake-platform")

        return factory

    factories = replace(
        bee_app.DEFAULT_FACTORIES,
        platform=refuse("platform"),
        kwin=refuse("kwin"),
        shortcuts=refuse("shortcuts"),
        voice=refuse("voice"),
    )

    assert bee_app.run(parsed("--fake-platform", "--exit-after", "0.2"), factories=factories) == 0

    assert built == []
    wiring = wirings[-1]
    assert type(wiring.platform) is FakePlatform
    assert wiring.hotkeys is None
    assert wiring.voice is None
    assert wiring.overlay.mic_button.isEnabled() is False
    # DB-20's wiring is the same as ever: one controller over this platform, overlay and tray.
    assert wiring.controller.input is not None
    assert wiring.controller.view is wiring.overlay
    assert wiring.controller.state.connected is False


def test_fake_platform_with_exit_after_one_exits_zero():
    assert bee_app.run(parsed("--fake-platform", "--exit-after", "1")) == 0
