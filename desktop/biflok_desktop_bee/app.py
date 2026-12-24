"""QApplication bootstrap: one Qt event loop, asyncio through qasync, the overlay and the session.

04 §4.1: one process, Qt event loop with asyncio through `qasync`; blocking work (GStreamer,
audio) later runs in threads and hands results back with `loop.call_soon_threadsafe`.

This module is the app's wiring, and nothing else: it picks the platform, builds the note store
and the Biflok client from the config, hands them to `controller.SessionController` together with
the overlay (`ui/overlay.py`), the tray (`ui/tray.py`) and the overlay's confirm card, connects
the widgets' signals to the controller's methods, and owns the shutdown (platform, KWin script,
note store and session all close before the Qt loop ends).

It also owns the two windows of DB-21 (`connect_windows`): the tray's **Notes…** and
**Settings…** items open `ui/notes_window.py` and `ui/settings_window.py`, the notes window's
pause and forget actions reach the controller and the note store, the settings window's "test
connection" and "choose monitor" reach the Biflok client and the platform, and retention is
applied through the store's own `purge`/`purge_if_due` — at startup (in the store), daily (a
timer below) and whenever the retention in the settings changes.

Without `--fake-platform` it builds the live stack (DB-23): `platform/kde_wayland.py`'s
`KdeWaylandPlatform` over the xdg-desktop-portal session, with the KWin helper
(`platform/kwin_helper.py`) answering its `active_window` and `overlay_rect` (04 §4.2.4); the
capture pipeline of `capture.py` bound through the platform's `CapturePipeline` seam (04 §4.3);
the five global shortcuts of `hotkeys.py` bound to the platform's hotkey signals (04 §4.2.5);
and push-to-talk (`voice.py`) behind the overlay's mic button and the `talk` shortcut (04 §4.6).

Two things the live path has to survive, or the app would be unusable: the portal's fd hand-off
(`ScreenCast.OpenPipeWireRemote`) can fail to produce a stream (it needs the fd-passing
`FdJeepneyTransport`; see `notes/DB-05-calibration.md`) — and the user can cancel the consent
dialog. So capture is started behind a guard that logs `capture did not start: <reason>`
and leaves the app usable for questions that need no frames, and a cancelled dialog is logged,
shown in the overlay and in the tray's error state, with the app still running and the tray still
working, so the user can retry (Settings… › Choose monitor…) or quit.

`--fake-platform` runs the whole thing on `platform/fake.py`: no portal, no consent dialog, and
every click or key the bee would send is recorded by the fake instead. Pointed at a fake
`/v1/desktop` server (`biflok_url` in the config, token in the keyring) it is an end-to-end run:
ask a question and watch the reply stream in, turn "Let it drive" on and let the server's
`desktop.click` land in the fake platform's event list, answer the confirm card, press STOP. It
builds none of the live stack: no portal, no KWin script, no shortcut session, no microphone.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import logging.handlers
import signal
import sys
from argparse import Namespace
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

# PySide6 is imported before qasync on purpose. qasync binds to the first Qt wrapper it can
# import, trying PyQt5, PyQt6, PySide2, PySide6 in that order, and this distribution ships a
# PyQt5 (a different Qt runtime, from system site-packages). Binding to that one leaves our
# timers and socket notifiers dead: the loop then never delivers anything and the app hangs.
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

import qasync

from . import __version__
from .client import BiflokClient, BiflokError, desktop_url
from .config import (
    Config,
    ConfigError,
    config_home,
    config_path,
    data_path,
    device_label,
    ensure_data_dir,
    load_config,
)
from .controller import Observer, SessionController
from .hotkeys import GlobalShortcuts
from .input import StreamMapping
from .notes import NOTES_DB_FILE_NAME, NotesError, NotesStore
from .platform.base import (
    CAPTURE_FPS_DEFAULT,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    Platform,
    Rect,
    StartInfo,
    WindowInfo,
    clamp_fps,
    frame_size_for,
)
from .platform.fake import FakePlatform
from .platform.kde_wayland import CapturePipeline, KdeWaylandPlatform, letterbox_rect
from .platform.kwin_helper import FrameMapping, KwinHelper
from .platform.portal import PortalResponseError, PortalTransport, StreamGeometry
from .history import HistoryError, HistoryReader
from .secrets import SecretError, TokenStore, get_token, token_store
from .ui.notes_window import NotesWindow
from .ui.overlay import Overlay
from .ui.settings_window import SettingsWindow
from .ui.tray import Tray
from .voice import (
    Playback,
    PlaybackUnavailableError,
    Player,
    PushToTalk,
    QtPlayback,
    Recorder,
    Transcriber,
    Utterance,
    VoiceError,
)

#: App id for the .desktop file, the Wayland app_id, portal registration and D-Bus (04).
APP_ID = "org.biflok.DesktopBee"

LOG_FILE_NAME = "biflok-desktop-bee.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 3

log = logging.getLogger(__name__)


class _Unset:
    """The "the caller said nothing, build it yourself" marker for `build_wiring`."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "UNSET"


#: Pass this as `client=`, `store=` or `tray=` to let `build_wiring` build it.
UNSET = _Unset()


@dataclass(slots=True)
class VoiceStack:
    """Push-to-talk, built from `config` by `create_voice` (04 §4.6).

    `talk` is the object the mic button and the `talk` shortcut drive; it owns the recorder's
    level and stop listeners. `player` is there even when "speak replies" is off — a `Player`
    with no playback is silent on purpose — so the STOP path has one object to silence.
    """

    recorder: Recorder
    transcriber: Transcriber
    talk: PushToTalk
    player: Player | None = None


@dataclass(slots=True)
class Wiring:
    """Everything `run()` assembles, so a test can assemble the same thing.

    `store` and `client` are None when the app is running without notes or without Biflok; the
    controller handles both. `hotkeys` and `voice` are the live stack of DB-23 and stay None on
    `--fake-platform`, where no portal, KWin script, shortcut session or microphone is touched.
    """

    platform: Platform | None
    config: Config
    overlay: Overlay
    controller: SessionController
    tray: Tray | None = None
    store: NotesStore | None = None
    client: BiflokClient | None = None
    observer: Observer | None = None
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    #: The GlobalShortcuts portal session, once `run()` has built it (04 §4.2.5).
    hotkeys: GlobalShortcuts | None = None
    #: The push-to-talk stack, once `run()` has built it (04 §4.6).
    voice: VoiceStack | None = None
    #: Reads the person's own thread with Biflok, recognised voice turns included.
    history: HistoryReader | None = None
    #: The screen-lock watch, once `run()` has subscribed it (06 §6.2 item 1).
    screen_lock: ScreenLockWatch | None = None
    #: The two windows of DB-21, built on first use by `connect_windows` and kept alive here.
    notes_window: NotesWindow | None = None
    settings_window: SettingsWindow | None = None
    #: Whether `connect_windows` has already taken the tray's two items over.
    windows_connected: bool = False


# `OverlayPlaceholder` was DB-01's empty always-on-top window. DB-20 replaced it with the real
# overlay (`ui/overlay.py`) and keeps the name, so anything that looked the placeholder up still
# gets a window with the same title and the same window attributes.
OverlayPlaceholder = Overlay


def set_qt_keep_above(overlay: QWidget, enabled: bool) -> None:
    """Turn Qt's own keep-above hint on or off for the overlay (04 §4.2.4).

    The KWin script sets keep-above itself, so this is the fallback mechanism only; turning it
    off when the script works keeps two mechanisms from fighting over one window. Qt hides a
    window to change its flags, so a visible overlay is shown again afterwards.
    """
    wanted = Qt.WindowType.WindowStaysOnTopHint
    if bool(overlay.windowFlags() & wanted) == enabled:
        return
    was_visible = overlay.isVisible()
    overlay.setWindowFlag(wanted, enabled)  # this hides the window...
    if was_visible:
        overlay.show()  # ...so put it back on screen


def create_application(argv: list[str] | None = None) -> QApplication:
    """Create (or reuse) the one `QApplication` and set its identity."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        app = existing
    else:
        app = QApplication([sys.argv[0]] if argv is None else list(argv))
    app.setApplicationName("biflok-desktop-bee")
    app.setApplicationDisplayName("Desktop Bee")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(APP_ID)
    return app


def setup_logging(*, level: int = logging.INFO) -> Path:
    """Log to a rotating file under the data directory; never frames, note text or tokens.

    The log level for the file is `level`; the console copy shows warnings and errors only.
    Frames, typed text, note text and tokens must not be logged at any level (04 §4.1, 06 §6.5).
    """
    log_dir = data_path("logs")
    ensure_data_dir()
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = log_dir / LOG_FILE_NAME
    root = logging.getLogger()
    root.setLevel(level)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    known = {
        Path(handler.baseFilename)
        for handler in root.handlers
        if isinstance(handler, logging.handlers.RotatingFileHandler)
    }
    if path not in known:
        file_handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        console.setFormatter(formatter)
        root.addHandler(console)
    return path


# -- What the wiring builds -----------------------------------------------------------------


def create_notes_store(config: Config) -> NotesStore | None:
    """Open the local note store, or None when it cannot be opened (05 §5.1).

    A note store that will not open is not a reason to refuse to run: the session still works,
    it just cannot send notes as context or write the task note.
    """
    try:
        return NotesStore(
            data_path(NOTES_DB_FILE_NAME), retention_days=config.retention_days
        )
    except (NotesError, OSError) as error:
        log.warning("the note store could not be opened (%s)", type(error).__name__)
        return None


def create_client(config: Config) -> BiflokClient | None:
    """The Biflok client for this config, or None when no session can be opened (04 §4.4).

    Both halves have to be there: a URL in the config and a token in the Secret Service (06 §6.5
    — the token is never in the config file). A URL that is not `wss://` to another host is
    refused by `desktop_url`.
    """
    base = (config.biflok_url or "").strip()
    if not base:
        log.info("no Biflok URL is configured; running without a session")
        return None
    try:
        token = get_token()
    except SecretError as error:
        log.warning("the Biflok token is not available: %s", error)
        return None
    if not token:
        log.info("no Biflok token is stored yet; running without a session")
        return None
    try:
        return BiflokClient(desktop_url(base), token, device_name=device_label(config))
    except BiflokError as error:
        log.warning("the Biflok URL is not usable: %s", error)
        return None


def create_observer(
    *,
    platform: Platform | None,
    store: NotesStore | None,
    client: BiflokClient | None,
    config: Config,
) -> Observer | None:
    """Build DB-19's observer, or None ("observer unavailable") when it cannot be had.

    DB-19 (`observer.py`) lands in the same wave as this ticket, so the import is deliberately
    late and every way of not having an observer — the module missing, a constructor this build
    does not match, no note store, no Biflok session — ends in the same logged, harmless state:
    nothing observes the screen, and the controller writes the task note itself.

    DB-19's injection is `Observer(store, client, capture, active_window=…, config=…)`, where
    `capture` only has to expose `latest_frame()` — the platform does (04 §4.2).
    """
    if platform is None or store is None or client is None:
        log.info("observer unavailable: it needs the platform, the note store and a session")
        return None
    try:
        from .observer import Observer as observer_class
    except Exception as error:  # noqa: BLE001 - ImportError today, anything a partial module does
        log.info("observer unavailable (%s); no background notes this run", type(error).__name__)
        return None
    try:
        observer = observer_class(
            store,
            client,
            platform,
            active_window=platform.active_window,
            config=config,
        )
    except Exception as error:  # noqa: BLE001 - a broken observer must not stop the app
        log.warning("observer unavailable (%s); no background notes this run", type(error).__name__)
        return None
    log.info("observer ready")
    return observer


def create_tray() -> Tray:
    """The tray icon; it stays an object even where the desktop shows no StatusNotifier host."""
    tray = Tray()
    if not tray.show_in_tray():
        log.info("no system tray here; the overlay and the hotkeys are the way in (04 §4.2.5)")
    return tray

# -- The screen lock (06 §6.2 item 1, 05 §5.2) -----------------------------------------------

#: What a screensaver announces when it locks the screen, and again when it unlocks it: the
#: session bus' `org.freedesktop.ScreenSaver.ActiveChanged(bool)`.
SCREENSAVER_SERVICE = "org.freedesktop.ScreenSaver"
SCREENSAVER_PATH = "/ScreenSaver"
SCREENSAVER_INTERFACE = "org.freedesktop.ScreenSaver"
SCREENSAVER_SIGNAL = "ActiveChanged"

#: Said once when the lock signal cannot be had. The app runs on without it — but then nothing
#: tells the gate the screen is locked, so it is a warning, not a debug line.
SCREEN_LOCK_UNAVAILABLE_TEXT = (
    "the screen lock cannot be watched (%s), so Desktop Bee will not notice a locked screen"
)


def create_screensaver_interface(connection: Any = None) -> Any:
    """The session bus' `org.freedesktop.ScreenSaver` proxy, or None when QtDBus cannot be had.

    A `QDBusAbstractInterface` subclass instead of `QDBusConnection.connect(...)`: the declared
    `ActiveChanged` is then a real Qt signal, connected with `.connect(callable)` — no D-Bus slot
    name to get wrong, and a fake with the same shape is all a test needs to run without a bus.
    `connection` is the `QDBusConnection` to use; None takes the session bus.
    """
    try:
        from PySide6.QtCore import Signal
        from PySide6.QtDBus import QDBusAbstractInterface, QDBusConnection
    except Exception as error:  # noqa: BLE001 - a Qt build without QtDBus
        log.warning(SCREEN_LOCK_UNAVAILABLE_TEXT, type(error).__name__)
        return None
    try:
        bus = QDBusConnection.sessionBus() if connection is None else connection
        if not bus.isConnected():
            log.warning(SCREEN_LOCK_UNAVAILABLE_TEXT, "no session bus")
            return None

        class ScreenSaver(QDBusAbstractInterface):
            """`org.freedesktop.ScreenSaver`, whose `ActiveChanged(bool)` is the lock."""

            # The D-Bus signal's own name, so PySide can map it onto this Qt signal.
            ActiveChanged = Signal(bool)

            def __init__(self) -> None:
                super().__init__(
                    SCREENSAVER_SERVICE, SCREENSAVER_PATH, SCREENSAVER_INTERFACE, bus, None
                )

        return ScreenSaver()
    except Exception as error:  # noqa: BLE001 - a bus that will not take the subscription
        log.warning(SCREEN_LOCK_UNAVAILABLE_TEXT, type(error).__name__)
        return None


class ScreenLockWatch:
    """`org.freedesktop.ScreenSaver.ActiveChanged` → `controller.set_screen_locked()` (06 §6.2).

    A locked screen refuses every action (06 §6.2 item 1) and pauses the notes (05 §5.2), and
    `SessionController.set_screen_locked()` is the only thing that makes either true — nothing
    else told it. The signal lives on the session bus, so this is a QtDBus subscription, optional
    in both directions on purpose: the proxy can be injected (or built by `factory`), so tests run
    with no bus at all, and a bus, a service or a signal that is not there is logged once and then
    ignored, because a desktop without a screensaver must still run Desktop Bee.

    The proxy only has to carry an `ActiveChanged` with `connect`/`disconnect` — `QDBusConnection`
    gives a Qt signal, a test gives it `platform.base.Signal`, and `locked_changed()` is the one
    line both mean.
    """

    __slots__ = ("_factory", "_interface", "_on_change", "_slot", "_subscribed", "_warned")

    def __init__(
        self,
        on_change: Callable[[bool], None],
        *,
        interface: Any = None,
        factory: Callable[[], Any] = create_screensaver_interface,
    ) -> None:
        self._on_change = on_change
        self._factory = factory
        self._interface = interface
        self._slot = self.locked_changed
        self._subscribed = False
        self._warned = False

    @property
    def subscribed(self) -> bool:
        """Whether the signal is being delivered to the listener right now."""
        return self._subscribed

    @property
    def interface(self) -> Any:
        """The proxy the signal is connected to, or None before a successful `start()`."""
        return self._interface

    def start(self) -> bool:
        """Subscribe; False (and one log line) when there is nothing to subscribe to."""
        interface = self._interface
        if interface is None:
            try:
                interface = self._factory()
            except Exception as error:  # noqa: BLE001 - a broken factory is a missing signal
                return self._unavailable(type(error).__name__)
            if interface is None:
                self._warned = True  # the factory logged the one line that matters
                return False
            self._interface = interface
        signal = getattr(interface, SCREENSAVER_SIGNAL, None)
        connect = getattr(signal, "connect", None)
        if not callable(connect):
            return self._unavailable(f"no {SCREENSAVER_SIGNAL} signal")
        try:
            connect(self._slot)
        except Exception as error:  # noqa: BLE001 - a closed connection cannot be subscribed
            return self._unavailable(type(error).__name__)
        self._subscribed = True
        log.info("the screen lock is watched (%s)", SCREENSAVER_SIGNAL)
        return True

    def stop(self) -> None:
        """Give the subscription back (the app quits with it)."""
        subscribed, self._subscribed = self._subscribed, False
        interface = self._interface
        if not subscribed or interface is None:
            return
        signal = getattr(interface, SCREENSAVER_SIGNAL, None)
        disconnect = getattr(signal, "disconnect", None)
        if not callable(disconnect):
            return
        try:
            disconnect(self._slot)
        except Exception as error:  # noqa: BLE001 - quitting must finish
            log.debug("the screen lock could not be released (%s)", type(error).__name__)

    def locked_changed(self, active: bool) -> None:
        """The screensaver locked (`True`) or unlocked (`False`) the screen: tell the listener."""
        try:
            self._on_change(bool(active))
        except Exception as error:  # noqa: BLE001 - a broken listener must not kill the bus
            log.warning("the screen lock listener failed (%s)", type(error).__name__)

    def _unavailable(self, reason: str) -> bool:
        """Log the one warning and answer False: the app keeps running without the lock watch."""
        self._subscribed = False
        if not self._warned:
            self._warned = True
            log.warning(SCREEN_LOCK_UNAVAILABLE_TEXT, reason)
        return False


def create_screen_lock(controller: SessionController) -> ScreenLockWatch:
    """The screen-lock watcher for a run: 06 §6.2 item 1, wired to the controller's own gate."""
    return ScreenLockWatch(controller.set_screen_locked)


# -- The live stack (DB-23) ------------------------------------------------------------------

#: How long the portal gets to hand over its PipeWire stream once the consent dialog is done.
#: `ScreenCast.OpenPipeWireRemote` answers with a Unix fd, which only `FdJeepneyTransport` can
#: receive; this keeps a live start from waiting forever if the stream never arrives — without
#: it the overlay would never even show. The consent dialog itself is *not*
#: timed out: a human answers it, so the clock only starts once the portal session exists.
CAPTURE_START_TIMEOUT_SECONDS = 5.0

#: How often the guarded start looks whether the consent dialog is over and the session is there.
CAPTURE_POLL_SECONDS = 0.1

#: What the overlay and the tray say when the user cancels the portal's consent dialog (06 §6.6).
CONSENT_REFUSED_TEXT = (
    "Screen sharing was cancelled, so Desktop Bee cannot see the screen this time. "
    "Open Settings… and press “Choose monitor…” to ask again, or quit from the tray."
)

#: What they say when the session came up but its picture did not (04 §4.3, DB-05).
CAPTURE_MISSING_TEXT = (
    "The screen picture did not start ({reason}). Asking questions still works, but the bee "
    "cannot see the screen: open Settings… and press “Choose monitor…” to try again."
)


class CaptureStartError(RuntimeError):
    """The capture pipeline could not be built or started here (04 §4.3).

    Raised by `LiveCapture` only, so the caller can tell "the screen picture failed" apart from
    "the portal failed": the first leaves the app usable, the second is a platform failure.
    """


class LiveCapture:
    """`capture.Capture` behind the platform's `CapturePipeline` seam (04 §4.2.1 step 4, §4.3).

    `KdeWaylandPlatform(capture=…)` hands its PipeWire descriptor and stream geometry to
    `start(fd, stream)` and takes frames back from `latest_frame()`. `capture.py` is imported
    inside `start()` because that module imports GStreamer at import time, and `--fake-platform`
    must run on a machine without it (DB-01). `watch_overlay` is how the platform feeds the
    overlay mask in: 01's coordinate model lets the bee see what it is doing, never click itself.
    """

    __slots__ = ("_boosted", "_capture", "_fps", "_frame_max_width", "_overlay_rect", "_private")

    def __init__(
        self,
        *,
        overlay_rect: Callable[[], Rect | None] | None = None,
        fps: float = CAPTURE_FPS_DEFAULT,
        frame_max_width: int = FRAME_WIDTH,
    ) -> None:
        self._capture: Any = None
        self._overlay_rect = overlay_rect
        self._private = False
        self._boosted = False
        self._fps = clamp_fps(fps)
        self._frame_max_width = int(frame_max_width)

    def configure(self, *, fps: float, frame_max_width: int) -> None:
        """Settings › screen capture. The rate applies now; the frame size from the next start."""
        self._fps = clamp_fps(fps)
        self._frame_max_width = int(frame_max_width)
        pipeline = self._capture
        if pipeline is not None:
            pipeline.set_fps(self._fps)

    def set_boost(self, boosted: bool) -> None:
        """Capture at the turn rate while a turn runs (`capture.BOOST_FPS`)."""
        self._boosted = bool(boosted)
        pipeline = self._capture
        if pipeline is not None:
            pipeline.set_boost(self._boosted)

    def watch_overlay(self, provider: Callable[[], Rect | None]) -> None:
        """Mask `provider()`'s rectangle out of every frame from now on (01 "Coordinate model")."""
        self._overlay_rect = provider

    @property
    def capture(self) -> Any:
        """The `capture.Capture` behind this adapter, or None before `start()`."""
        return self._capture

    @property
    def private(self) -> bool:
        """Whether the screen is hidden right now (06 §6.3)."""
        return self._private

    def set_private(self, private: bool) -> None:
        """Hide the screen from the pipeline: 06 §6.3's placeholder frame.

        The controller calls this whenever the focused window moves into or out of the privacy
        blocklist. The flag is remembered, so a pipeline that starts later begins hidden, and a
        run without frames (DB-05: the portal's fd step never answers) does not raise.
        """
        self._private = bool(private)
        pipeline = self._capture
        if pipeline is not None:
            pipeline.set_private(self._private)

    async def start(self, fd: int, stream: StreamGeometry) -> None:
        """Build the pipeline for this descriptor and node and start it."""
        try:
            from .capture import Capture
        except Exception as error:  # noqa: BLE001 - GStreamer or numpy missing on this machine
            raise CaptureStartError(
                f"the capture pipeline cannot be loaded ({type(error).__name__})"
            ) from error
        try:
            frame_width, frame_height = frame_size_for(
                int(stream.width), int(stream.height), self._frame_max_width
            )
            pipeline = Capture.for_stream(
                int(fd),
                stream,
                fps=self._fps,
                frame_width=frame_width,
                frame_height=frame_height,
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise CaptureStartError(str(error)) from error
        self._capture = pipeline
        if self._overlay_rect is not None:
            pipeline.watch_overlay(self._overlay_rect)
        try:
            await pipeline.start()
        except Exception as error:  # noqa: BLE001 - CaptureError, or GStreamer refusing
            self._capture = None
            raise CaptureStartError(
                f"the capture pipeline refused to start ({type(error).__name__})"
            ) from error
        if self._private:
            # A blocklisted window took the focus while the consent dialog was up: start hidden.
            pipeline.set_private(True)

    async def stop(self) -> None:
        """Stop the pipeline and drop it; safe when `start()` never ran."""
        pipeline, self._capture = self._capture, None
        if pipeline is not None:
            await pipeline.stop()

    def latest_frame(self) -> Frame | None:
        """The newest frame, with the overlay masked out, or None while there is none."""
        pipeline = self._capture
        if pipeline is None:
            return None
        provider = self._overlay_rect
        if provider is not None:
            try:
                pipeline.set_overlay_rect(provider())
            except Exception as error:  # noqa: BLE001 - a mask must never stop a frame
                log.debug("the overlay mask could not be updated (%s)", type(error).__name__)
        return pipeline.latest_frame()


class KdeWaylandWithKWin(KdeWaylandPlatform):
    """The portal platform with the KWin helper's two window answers delegated onto it.

    `KdeWaylandPlatform.active_window()` and `overlay_rect()` are DB-14's seam and answer None —
    they are deliberately honest stubs. The KWin helper (`platform/kwin_helper.py`) is what really
    knows the focused window and the overlay's rectangle, so the app builds the pair together and
    reads through to the helper every time; until it is attached both methods answer None, which
    is exactly 04 §4.2.4's fallback ("overlay rect unknown", "active window unknown").

    The helper is attached after it exists, because it needs the overlay, which needs this
    platform: `create_platform()` builds the platform, `run()` builds the helper and attaches it.
    """

    def __init__(self, *, helper: KwinHelper | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._helper = helper

    def attach_helper(self, helper: KwinHelper | None) -> None:
        """Answer `active_window()` and `overlay_rect()` from `helper` from now on."""
        self._helper = helper

    @property
    def helper(self) -> KwinHelper | None:
        """The KWin helper this platform reads through, if one is attached."""
        return self._helper

    @property
    def capture(self) -> CapturePipeline | None:
        """The capture pipeline bound to this platform (04 §4.3), or None."""
        return self._capture

    def active_window(self) -> WindowInfo | None:
        """The focused window, as KWin last reported it, or None while unknown (04 §4.2.4)."""
        helper = self._helper
        return None if helper is None else helper.active_window()

    def overlay_rect(self) -> Rect | None:
        """The overlay's rectangle in frame pixels, or None while unknown (04 §4.2.4)."""
        helper = self._helper
        return None if helper is None else helper.overlay_rect()

    def refocus_target(self) -> bool:
        """Hand the keyboard from the overlay back to the window under it (KWin only)."""
        helper = self._helper
        return False if helper is None else helper.refocus_target()

    def bring_forward(self, names: Sequence[str]) -> bool:
        """Show and activate a window of the program `names` name (KWin only)."""
        helper = self._helper
        return False if helper is None else helper.bring_forward(names)

    def active_area(self) -> Rect | None:
        """Where the focused window is, in frame pixels (KWin only)."""
        helper = self._helper
        return None if helper is None else helper.active_area()


def create_platform(
    *,
    capture: CapturePipeline | None = None,
    helper: KwinHelper | None = None,
    transport: PortalTransport | None = None,
) -> KdeWaylandPlatform:
    """The live platform: the portal session plus the capture seam (04 §4.2.1, §4.3).

    `capture` defaults to a `LiveCapture`, and that object is handed the platform's own
    `overlay_rect` so the KWin helper's rectangle masks our overlay out of the frames. `transport`
    is the portal's D-Bus connection: `None` (the app) lets the platform open its own, and the
    tests pass a recorder so the whole hand-off runs without a bus or a consent dialog. Nothing
    here connects anything: `KdeWaylandPlatform` does that in `start()`, which `start_platform()`
    guards.
    """
    live = LiveCapture() if capture is None else capture
    platform = KdeWaylandWithKWin(capture=live, helper=helper, transport=transport)
    watch = getattr(live, "watch_overlay", None)
    if callable(watch):
        watch(platform.overlay_rect)
    return platform


def create_kwin_helper(
    *, mapping: Callable[[], FrameMapping | None], on_fallback: Callable[[str], None]
) -> KwinHelper:
    """The KWin script: keep-above, the active window and the overlay rect (04 §4.2.4)."""
    return KwinHelper(mapping=mapping, on_fallback=on_fallback)


def create_shortcuts(platform: Platform) -> GlobalShortcuts:
    """The five global shortcuts, fed into the platform's hotkey signals (04 §4.2.5)."""
    return GlobalShortcuts(platform, app_id=APP_ID)


def create_playback() -> Playback | None:
    """The Qt player for spoken replies, or None where QtMultimedia is not installed (04 §4.6)."""
    try:
        return QtPlayback()
    except PlaybackUnavailableError as error:
        log.info("replies cannot be spoken here: %s", error)
        return None


def create_voice(config: Config) -> VoiceStack | None:
    """Push-to-talk for this config, or None when it cannot be had (04 §4.6).

    Voice goes through Biflok's own speech routes, so it needs the same two things the session
    does: a URL in the config and a token in the Secret Service (06 §6.5 — never in the config).
    Without them the mic button stays disabled and the `talk` shortcut does nothing, which is the
    starting state of every run; the app itself keeps working.
    """
    base = (config.biflok_url or "").strip()
    if not base:
        log.info("voice unavailable: no Biflok URL is configured")
        return None
    try:
        token = get_token()
    except SecretError as error:
        log.warning("voice unavailable: the Biflok token is not available: %s", error)
        return None
    if not token:
        log.info("voice unavailable: no Biflok token is stored yet")
        return None
    try:
        transcriber = Transcriber(base, token)
        player = Player(
            base,
            token,
            playback=create_playback() if config.speak_replies else None,
            voice=config.voice,
        )
    except VoiceError as error:
        log.warning("voice unavailable: %s", error)
        return None
    recorder = Recorder()
    talk = PushToTalk(recorder, transcriber, send_immediately=config.send_immediately)
    log.info(
        "push-to-talk ready (%s, %s)",
        "replies are spoken" if config.speak_replies else "replies are not spoken",
        "send at once" if config.send_immediately else "fill the input box first",
    )
    return VoiceStack(recorder=recorder, transcriber=transcriber, talk=talk, player=player)


def create_history(config: Config) -> HistoryReader | None:
    """The reader of the person's own thread, or None without a URL and a token (06 §6.5)."""
    base = (config.biflok_url or "").strip()
    if not base:
        return None
    try:
        token = get_token()
    except SecretError as error:
        log.info("history unavailable: the Biflok token is not available: %s", error)
        return None
    if not token:
        return None
    try:
        return HistoryReader(base, token)
    except (VoiceError, BiflokError) as error:
        log.warning("history unavailable: %s", error)
        return None


async def refresh_history(wiring: Wiring) -> None:
    """Show what the person said to Biflok elsewhere — by voice above all — since last time."""
    reader = wiring.history
    if reader is None:
        return
    try:
        entries = await reader.read()
    except HistoryError as error:
        log.info("the conversation history could not be read: %s", error)
        return
    wiring.overlay.add_history(entries)


def connect_history(wiring: Wiring) -> None:
    """Read the thread whenever the overlay comes on screen."""
    if wiring.history is None:
        return
    wiring.overlay.opened.connect(
        lambda: _spawn(wiring.tasks, refresh_history(wiring), "conversation history")
    )


def attach_kwin(platform: Platform | None, helper: KwinHelper | None) -> None:
    """Let `helper` answer `platform`'s window questions, when it can (04 §4.2.4)."""
    attach = getattr(platform, "attach_helper", None)
    if helper is None or not callable(attach):
        return
    attach(helper)


@dataclass(frozen=True, slots=True)
class PlatformStart:
    """What came of `Platform.start()`: a session, a missing picture, or a refusal (04 §4.2.1)."""

    info: StartInfo | None = None
    capture_error: str | None = None
    failure: BaseException | None = None

    @property
    def refused(self) -> bool:
        """True when the user cancelled the portal's consent dialog."""
        return isinstance(self.failure, PortalResponseError)


def _session_open(platform: Platform) -> bool:
    """True once the portal session exists, i.e. once the consent dialog is done (04 §4.2.1)."""
    return getattr(platform, "session", None) is not None


def _start_info(platform: Platform) -> StartInfo | None:
    """The `StartInfo` a platform would report, from the stream it already holds.

    The guarded start cancels `Platform.start()` before it returns its own `StartInfo`, but the
    session and its geometry are already there — reading them keeps the frame → stream mapping
    right (04 §4.2.3), so clicks and keys still land where the model means them.
    """
    stream = getattr(platform, "stream", None)
    try:
        width = int(getattr(stream, "width"))
        height = int(getattr(stream, "height"))
    except (AttributeError, TypeError, ValueError):
        return None
    name = str(getattr(platform, "name", "kde-wayland"))
    frame_width, frame_height = getattr(platform, "frame_size", (FRAME_WIDTH, FRAME_HEIGHT))
    letterbox = getattr(platform, "letterbox", None)
    if letterbox is None:
        try:
            letterbox = letterbox_rect(
                width, height, frame_width=frame_width, frame_height=frame_height
            )
        except ValueError:
            return StartInfo(platform=name, screen_width=width, screen_height=height)
    return StartInfo(
        platform=name,
        screen_width=width,
        screen_height=height,
        frame_width=frame_width,
        frame_height=frame_height,
        letterbox=letterbox,
    )


async def start_platform(
    platform: Platform,
    *,
    capture_timeout: float = CAPTURE_START_TIMEOUT_SECONDS,
    poll: float = CAPTURE_POLL_SECONDS,
) -> PlatformStart:
    """Start the platform, but never wait for ever on the portal's PipeWire hand-off.

    See `CAPTURE_START_TIMEOUT_SECONDS`: on this machine the fd step does not return, so the start
    is cancelled once the session has existed for `capture_timeout` seconds and the app carries on
    with input and without frames. The portal session is left open on purpose — it is what makes
    `pointer_move`, `key` and the stream mapping work — so `Platform.stop()` still cleans up.

    A platform without a `session` attribute (the fake, a test double) has no consent step to
    distinguish, so it is simply awaited and its answer or failure is reported as it comes.
    """
    task = asyncio.ensure_future(platform.start(None))
    deadline: float | None = None
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=poll)
            if task in done:
                break
            loop = asyncio.get_running_loop()
            if deadline is None:
                if _session_open(platform):
                    deadline = loop.time() + capture_timeout
                    log.debug("the portal session is open; capture has %g s", capture_timeout)
                continue
            if loop.time() >= deadline:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                reason = (
                    "the portal did not hand over its PipeWire stream within "
                    f"{capture_timeout:g} s"
                )
                return PlatformStart(info=_start_info(platform), capture_error=reason)
    finally:
        if not task.done():
            task.cancel()
    try:
        info = task.result()
    except Exception as error:  # noqa: BLE001 - the caller decides what a failure means
        return PlatformStart(failure=error)
    return PlatformStart(info=info)


# -- The voice stack's wiring (04 §4.6) -----------------------------------------------------


def connect_voice(wiring: Wiring) -> None:
    """Wire push-to-talk to the mic button, the `talk` shortcut and STOP (04 §4.6).

    The mic button is hold-to-talk, so a press starts the recording and the release finishes and
    transcribes it; the `talk` shortcut does the same through the platform's hotkey signals. With
    no voice stack — no Biflok URL, no token, `--fake-platform` — the button stays disabled, which
    is what it says when it is not available.
    """
    voice = wiring.voice
    overlay = wiring.overlay
    if voice is None:
        overlay.set_mic_available(False)
        return
    talk = voice.talk
    overlay.set_mic_available(True)
    overlay.mic_pressed.connect(talk.press)
    overlay.mic_released.connect(lambda: _spawn(wiring.tasks, talk.release(), "push to talk"))
    overlay.stop_clicked.connect(lambda: stop_voice(wiring))
    talk.utterances.connect(lambda utterance: _on_utterance(wiring, utterance))
    talk.errors.connect(overlay.notice)
    platform = wiring.platform
    if platform is not None:
        platform.hotkey_activated.connect(lambda name: _on_shortcut(wiring, name))
        platform.hotkey_deactivated.connect(lambda name: _on_shortcut_released(wiring, name))


def _on_shortcut(wiring: Wiring, name: str) -> None:
    """The shortcuts the voice stack owns: `talk` records, `stop` silences (04 §4.2.5, §4.6).

    `overlay`, `ask`, `watch` and `stop`'s turn handling are the controller's (`bind_hotkeys`);
    this listener only adds the audio half, and both hear every shortcut because a `Signal` can
    carry more than one listener.
    """
    if name == "talk":
        voice = wiring.voice
        if voice is not None:
            voice.talk.press()
    elif name == "stop":
        stop_voice(wiring)


def _on_shortcut_released(wiring: Wiring, name: str) -> None:
    """`talk` came back up: finish the recording and transcribe it (04 §4.6)."""
    voice = wiring.voice
    if name == "talk" and voice is not None:
        _spawn(wiring.tasks, voice.talk.release(), "push to talk")


def _on_utterance(wiring: Wiring, utterance: Utterance) -> None:
    """One finished push-to-talk: send it at once, or leave it in the input box to edit."""
    if utterance.send:
        _spawn(wiring.tasks, wiring.controller.ask(utterance.text), "ask")
        return
    wiring.overlay.input.setText(utterance.text)
    wiring.overlay.focus_input()


def stop_voice(wiring: Wiring) -> None:
    """STOP's audio half: drop the recording in flight and silence a spoken reply (04 §4.6)."""
    voice = wiring.voice
    if voice is None:
        return
    try:
        voice.talk.stop()
    except Exception as error:  # noqa: BLE001 - STOP must never raise
        log.warning("dropping the recording failed (%s)", type(error).__name__)
    player = voice.player
    if player is not None:
        try:
            player.stop()
        except Exception as error:  # noqa: BLE001 - as above
            log.warning("silencing the player failed (%s)", type(error).__name__)


def close_voice(voice: VoiceStack | None) -> None:
    """Let go of the microphone and the player before the app quits (04 §4.6)."""
    if voice is None:
        return
    try:
        voice.talk.stop()
    except Exception as error:  # noqa: BLE001 - quitting must finish
        log.warning("dropping the recording failed (%s)", type(error).__name__)
    if voice.player is not None:
        try:
            voice.player.stop()
        except Exception as error:  # noqa: BLE001 - as above
            log.warning("silencing the player failed (%s)", type(error).__name__)
    try:
        voice.recorder.close()
    except Exception as error:  # noqa: BLE001 - as above
        log.warning("closing the microphone failed (%s)", type(error).__name__)


# -- What the app itself reports (04 §4.5) ----------------------------------------------------


def show_error(wiring: Wiring, text: str) -> None:
    """Show an app-level failure in the overlay and in the tray's error state (04 §4.5).

    The controller shows its own failures (`_fail`); this is for the ones the app owns — a
    cancelled consent dialog, a portal that never handed over its stream. The app keeps running:
    the user retries from the settings window or quits from the tray.
    """
    try:
        wiring.overlay.notice(text)
    except Exception as error:  # noqa: BLE001 - a closed widget must not stop the app
        log.warning("showing the error in the overlay failed (%s)", type(error).__name__)
    push_error_state(wiring, text)


def push_error_state(wiring: Wiring, text: str) -> None:
    """Put `text` in the tray's and the overlay's error state, without a new transcript line."""
    state = replace(wiring.controller.state, error=text)
    for listener in (wiring.overlay, wiring.tray):
        if listener is None:
            continue
        try:
            listener.set_state(state)
        except Exception as error:  # noqa: BLE001 - as above
            log.warning("showing the error state failed (%s)", type(error).__name__)


def _spawn(tasks: set[asyncio.Task[Any]], awaitable: Awaitable[Any], name: str) -> None:
    """Run a widget signal's coroutine on the running loop and keep the task referenced."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        close = getattr(awaitable, "close", None)
        if callable(close):
            close()
        log.warning("%s needs a running event loop; dropped", name)
        return
    task = loop.create_task(_logged(awaitable, name))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def _logged(awaitable: Awaitable[Any], name: str) -> None:
    """Await `awaitable`, logging a failure by type only (never a frame or a typed word)."""
    try:
        await awaitable
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - a background task's failure is not fatal
        log.warning("%s failed (%s)", name, type(error).__name__)


def connect_overlay(
    overlay: Overlay, controller: SessionController, tasks: set[asyncio.Task[Any]]
) -> None:
    """Connect the overlay's signals to the controller (04 §4.5)."""

    def ask(text: str) -> None:
        _spawn(tasks, controller.ask(text), "ask")

    overlay.submitted.connect(ask)
    overlay.stop_clicked.connect(controller.request_stop)
    overlay.clear_clicked.connect(controller.clear_chat)
    overlay.drive_toggled.connect(controller.set_allow_actions)
    overlay.watch_toggled.connect(controller.set_watching)


# -- The notes and settings windows (DB-21) --------------------------------------------------

#: 04 §4.7 / 04 §4.5 autostart: the same entry DB-23's installer writes.
AUTOSTART_FILE_NAME = "org.biflok.DesktopBee.desktop"
AUTOSTART_MODE = 0o644

#: 05 §5.4: retention is applied at startup (the store does it) and once a day.
RETENTION_CHECK_MS = 24 * 60 * 60 * 1000

#: How long the settings window's "Test connection" waits for Biflok's welcome.
CONNECT_TEST_TIMEOUT_SECONDS = 15.0


def autostart_path() -> Path:
    """`~/.config/autostart/org.biflok.DesktopBee.desktop` (04 §4.5 autostart, 04 §4.7)."""
    return config_home() / "autostart" / AUTOSTART_FILE_NAME


def sync_autostart(enabled: bool, *, path: Path | None = None) -> Path | None:
    """Write or remove the autostart entry, returning the file it handled (or None).

    The settings window's **autostart** checkbox is stored in `config.toml`; this makes it real.
    The entry runs this interpreter with `-m biflok_desktop_bee`, which is what the venv
    `install.sh` creates, and DB-23 owns replacing it with the packaged launcher.
    """
    target = autostart_path() if path is None else Path(path)
    if not enabled:
        try:
            target.unlink()
        except FileNotFoundError:
            return None
        except OSError as error:
            log.warning("the autostart entry could not be removed (%s)", type(error).__name__)
            return None
        log.info("removed the autostart entry")
        return target
    entry = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Desktop Bee\n"
        "Comment=Biflok's desktop companion\n"
        f"Exec={sys.executable} -m biflok_desktop_bee\n"
        "X-KDE-autostart-after=panel\n"
        "Terminal=false\n"
    )
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_text(entry, encoding="utf-8")
        target.chmod(AUTOSTART_MODE)
    except OSError as error:
        log.warning("the autostart entry could not be written (%s)", type(error).__name__)
        return None
    log.info("wrote the autostart entry")
    return target


def purge_notes(wiring: Wiring) -> None:
    """05 §5.4's retention run — the store's own `purge_if_due`, never a second rule."""
    if wiring.store is None:
        return
    try:
        wiring.store.purge_if_due(wiring.config.retention_days)
    except NotesError as error:
        log.warning("the retention purge failed (%s)", type(error).__name__)


async def test_connection(
    url: str, token: str | None = None, *, timeout: float = CONNECT_TEST_TIMEOUT_SECONDS
) -> tuple[bool, str]:
    """Open one `/v1/desktop` session with these settings and close it (04 §4.5).

    The URL is checked by `client.desktop_url` and the token by `secrets.validate_token`, both
    inside `BiflokClient`, so "Test connection" answers with exactly the rules a real session
    would apply. The returned sentence is shown in the settings window; no token, and no URL
    with a secret in it, is ever part of it (06 §6.5).
    """
    try:
        target = desktop_url(url)
    except BiflokError as error:
        return False, str(error)
    if not token:
        try:
            token = get_token()
        except SecretError as error:
            return False, str(error)
    if not token:
        return False, "No token yet: paste one above and press Save, then test again."
    try:
        client = BiflokClient(target, token)
    except BiflokError as error:
        return False, str(error)
    welcome = None
    try:
        async with asyncio.timeout(timeout):
            welcome = await client.connect()
    except TimeoutError:
        return False, f"Biflok did not answer within {timeout:g} s."
    except BiflokError as error:
        return False, f"Biflok refused the session: {error}"
    except OSError as error:
        return False, f"The connection failed ({type(error).__name__})."
    finally:
        with contextlib.suppress(Exception):
            await client.close()
    if welcome is None:
        return False, "Biflok did not answer."
    log.info("the connection test succeeded")
    return True, f"Connected: bee {welcome.bee.name}, session {welcome.session}."


async def reselect_monitor(wiring: Wiring) -> tuple[bool, str]:
    """"Choose monitor": end the portal session and start it again (04 §4.5, 04 §4.2.1).

    Starting again is what re-opens the desktop's screen-sharing selection dialog, so the user
    picks the monitor (or window) here rather than by restarting the app — it is also how a
    cancelled consent dialog is retried. The start goes through the same guard as the first one
    (`start_platform`), so a portal whose fd step never answers cannot wedge the settings window.
    """
    platform = wiring.platform
    if platform is None:
        return False, "There is no live screen session in this run; start Desktop Bee normally."
    try:
        await platform.stop()
    except Exception as error:  # noqa: BLE001 - a portal failure is a message, not a crash
        log.warning("ending the old screen session failed (%s)", type(error).__name__)
    outcome = await start_platform(platform)
    if outcome.refused:
        log.warning("the screen-sharing consent was refused again")
        show_error(wiring, CONSENT_REFUSED_TEXT)
        return False, CONSENT_CANCELLED_MESSAGE
    if outcome.failure is not None:
        log.warning("the monitor selection failed (%s)", type(outcome.failure).__name__)
        return False, f"The screen-sharing dialog failed ({type(outcome.failure).__name__})."
    info = outcome.info
    if info is not None:
        _apply_stream_mapping(wiring, info)
        log.info(
            "the monitor was selected again: screen %sx%s", info.screen_width, info.screen_height
        )
    if outcome.capture_error is not None:
        log.warning("capture did not start: %s", outcome.capture_error)
        show_error(wiring, CAPTURE_MISSING_TEXT.format(reason=outcome.capture_error))
        if info is None:
            return False, "The screen was chosen, but its picture did not start."
        return True, (
            f"Screen {info.screen_width}×{info.screen_height} selected, but its picture did not "
            "start (DB-05: the portal's fd step hangs)."
        )
    if info is None:
        return False, "The screen-sharing dialog answered nothing."
    return True, f"Screen {info.screen_width}×{info.screen_height} selected."



#: Waits before each try to get the screen back after the portal ended the session; the last
#: one repeats. The first try comes quickly because the usual cause (the screen was locked or a
#: monitor came and went) is over by the time anyone looks.
PORTAL_RESTART_DELAYS: tuple[float, ...] = (5.0, 15.0, 60.0, 300.0)
CONSENT_CANCELLED_MESSAGE = "The screen-sharing dialog was cancelled."


def watch_portal_session(
    wiring: Wiring, *, delays: tuple[float, ...] = PORTAL_RESTART_DELAYS
) -> None:
    """Start the screen session again whenever the portal ends it.

    KDE ends the portal session on its own, for example around a screen lock. Until something
    starts it again there is no capture, so the overlay, the observer and the phone keep the
    last frame for ever. The restart reuses the saved restore token, so it asks nothing when
    the token is still good, and it stops when the consent dialog it may show is cancelled.
    """
    platform = wiring.platform
    closed = getattr(platform, "session_closed", None)
    if platform is None or closed is None:
        return
    running: list[asyncio.Task[None]] = []

    def on_closed(_value: None) -> None:
        if running and not running[0].done():
            return
        task = asyncio.ensure_future(_restart_portal(wiring, delays))
        running[:] = [task]
        wiring.tasks.add(task)
        task.add_done_callback(wiring.tasks.discard)

    closed.connect(on_closed)


async def _restart_portal(wiring: Wiring, delays: tuple[float, ...]) -> None:
    attempt = 0
    while True:
        await asyncio.sleep(delays[min(attempt, len(delays) - 1)])
        attempt += 1
        log.info("starting the screen session again after the portal ended it (try %d)", attempt)
        ok, message = await reselect_monitor(wiring)
        if ok:
            log.info("the screen session is back: %s", message)
            return
        if message == CONSENT_CANCELLED_MESSAGE:
            log.warning("the screen session stays off: the consent dialog was cancelled")
            return
        log.warning("the screen session did not come back (%s); trying again", message)

def _apply_settings(wiring: Wiring, config: Config) -> None:
    """Do what a saved settings window asks of the running app (04 §4.5, 05 §5.4).

    The observe interval and the retention take effect now; a new URL or token needs a restart
    because the Biflok client was built with the settings of this launch (`create_client`).
    """
    previous = wiring.config
    wiring.config = config
    safety = getattr(wiring.controller, "_safety", None)
    if safety is not None and hasattr(safety, "confirm_actions"):
        safety.confirm_actions = bool(config.confirm_actions)
    set_debug_frames = getattr(wiring.controller, "set_debug_frames", None)
    if callable(set_debug_frames):
        set_debug_frames(bool(config.debug_save_frames))
    set_remote = getattr(wiring.controller, "set_remote", None)
    if callable(set_remote):
        set_remote(bool(config.remote_allowed), bool(config.remote_may_drive))
    if wiring.observer is not None:
        wiring.observer.observe_min_seconds = int(config.observe_interval_seconds)
        wiring.observer.debug_frames = bool(config.debug_save_frames)
    if wiring.notes_window is not None:
        wiring.notes_window.retention_days = int(config.retention_days)
    if wiring.store is not None and config.retention_days != previous.retention_days:
        try:
            removed = wiring.store.purge(config.retention_days)
        except NotesError as error:
            log.warning("the retention purge failed (%s)", type(error).__name__)
        else:
            log.info(
                "retention is now %s days (%s notes, %s sessions removed)",
                config.retention_days,
                removed.notes,
                removed.sessions,
            )
    if config.autostart != previous.autostart:
        sync_autostart(config.autostart)
    if config.biflok_url != previous.biflok_url:
        log.info("the Biflok URL changed; it is used from the next start")
    if config.device_name != previous.device_name and wiring.client is not None:
        wiring.client.device_name = device_label(config)
        log.info("the device name changed; Biflok sees it from the next connection")
    configure_capture(wiring.platform, config)
    if config.frame_max_width != previous.frame_max_width:
        log.info("the frame size changed; it is used from the next start")


def configure_capture(platform: Platform | None, config: Config) -> None:
    """Hand Settings › screen capture to the live platform and its capture seam.

    The rate applies at once; the frame size is read when the platform starts, because the
    pipeline's caps and the frame → stream mapping are fixed for a running stream.
    """
    if platform is None:
        return
    if hasattr(platform, "frame_max_width"):
        platform.frame_max_width = int(config.frame_max_width)
    capture = getattr(platform, "_capture", None)
    configure = getattr(capture, "configure", None)
    if callable(configure):
        configure(fps=float(config.capture_fps), frame_max_width=int(config.frame_max_width))


def _pause_notes(wiring: Wiring, minutes: float | None) -> None:
    """The notes window's "Pause notes": 15 min, 1 hour, or until resumed (05 §5.4).

    Everything goes through the controller, which already stops the observer and refuses
    actions while paused (06 §6.2 item 1): `pause(0)` is "until the user resumes".
    """
    wiring.controller.pause(0 if minutes is None else float(minutes))


def _publish_pause(wiring: Wiring) -> None:
    """Show the controller's pause state in the notes window, if it is open."""
    window = wiring.notes_window
    if window is not None:
        window.set_paused(wiring.controller.state.notes_paused)


def connect_windows(wiring: Wiring, *, tokens: TokenStore | None = None) -> Wiring:
    """Give the tray's **Notes…** and **Settings…** items the two windows of DB-21.

    The controller connects those two items to placeholders that tell the user the windows are
    coming (`SessionController.open_notes`/`open_settings`); this replaces each placeholder with
    the real window and keeps the window on the `Wiring`, so the app owns it and closing it does
    not end anything. Both windows are built on first use: starting Desktop Bee must not read the
    keyring or touch the note store for a window the user may never open.
    """
    tray = wiring.tray
    if tray is None or wiring.windows_connected:
        return wiring
    wiring.windows_connected = True
    secret_store = token_store() if tokens is None else tokens

    def open_notes() -> None:
        if wiring.store is None:
            wiring.overlay.notice("There is no note store in this run, so there are no notes.")
            return
        window = wiring.notes_window
        if window is None:
            window = NotesWindow(
                wiring.store,
                retention_days=wiring.config.retention_days,
                on_pause=lambda minutes: _pause_notes(wiring, minutes),
                on_resume=wiring.controller.resume,
            )
            wiring.notes_window = window
        _publish_pause(wiring)
        window.show_window()

    async def run_connection_test(window: SettingsWindow) -> None:
        ok, message = await test_connection(window.url_text(), window.pending_token())
        window.show_connection_result(ok, message)

    async def run_monitor_selection(window: SettingsWindow) -> None:
        ok, message = await reselect_monitor(wiring)
        window.show_monitor_result(ok, message)

    def open_settings() -> None:
        window = wiring.settings_window
        if window is None:
            window = SettingsWindow(config_path(), tokens=secret_store)
            window.connection_test_requested.connect(
                lambda: _spawn(wiring.tasks, run_connection_test(window), "test connection")
            )
            window.monitor_reselect_requested.connect(
                lambda: _spawn(wiring.tasks, run_monitor_selection(window), "choose monitor")
            )
            window.saved.connect(lambda config: _apply_settings(wiring, config))
            wiring.settings_window = window
        window.show_window()

    _replace_slot(tray.notes_requested, wiring.controller.open_notes, open_notes)
    _replace_slot(tray.settings_requested, wiring.controller.open_settings, open_settings)
    # The tray's own "Pause 15 min" must show in an open notes window too (04 §4.5).
    with contextlib.suppress(Exception):
        tray.pause_requested.connect(lambda: _publish_pause(wiring))
        tray.watch_requested.connect(lambda: _publish_pause(wiring))
    return wiring


def _replace_slot(signal: Any, placeholder: Any, replacement: Any) -> None:
    """Connect `replacement` to `signal` instead of `placeholder`.

    The placeholder is the controller's "this lands in DB-21" notice; once the window exists it
    would be a lie shown in the overlay, so it is disconnected first. Both callables are plain
    Python functions, which is what PySide6's `disconnect(callable)` takes.
    """
    try:
        signal.disconnect(placeholder)
    except (RuntimeError, TypeError):  # not connected: nothing to take over
        log.debug("the tray signal had no placeholder to replace")
    signal.connect(replacement)


def build_wiring(
    *,
    platform: Platform | None,
    config: Config,
    client: Any = UNSET,
    store: Any = UNSET,
    overlay: Overlay | None = None,
    tray: Any = UNSET,
    observer: Observer | None = None,
    use_notes: bool = True,
) -> Wiring:
    """Build the controller and its widgets, and connect them.

    Everything is injectable so a test can build the very same wiring over a fake server and the
    fake platform; `UNSET` means "build it from `config`".
    """
    overlay = Overlay() if overlay is None else overlay
    resolved_store = create_notes_store(config) if store is UNSET else store
    resolved_client = create_client(config) if client is UNSET else client
    resolved_tray = create_tray() if tray is UNSET else tray
    if observer is None:
        observer = create_observer(
            platform=platform, store=resolved_store, client=resolved_client, config=config
        )
    tasks: set[asyncio.Task[Any]] = set()
    controller = SessionController(
        platform=platform,
        client=resolved_client,
        client_factory=(lambda: create_client(config)) if resolved_client is not None else None,
        store=resolved_store,
        observer=observer,
        confirmer=overlay.confirm_card,
        asker=overlay.ask_card,
        config=config,
        view=overlay,
        tray=resolved_tray,
        use_notes=use_notes,
    )
    controller.bind_view(overlay)
    if resolved_tray is not None:
        controller.bind_tray(resolved_tray)
    connect_overlay(overlay, controller, tasks)
    return Wiring(
        platform=platform,
        config=config,
        overlay=overlay,
        controller=controller,
        tray=resolved_tray,
        store=resolved_store,
        client=resolved_client,
        observer=observer,
        tasks=tasks,
    )


def _load_config() -> Config:
    """The user's config, or the defaults when it cannot be read (already reported by `main`)."""
    try:
        return load_config()
    except ConfigError as error:
        log.warning("using the default settings: %s", error)
        return Config()


def _apply_stream_mapping(wiring: Wiring, info: StartInfo) -> None:
    """Give the input controller the frame → stream mapping of this session (04 §4.2.3)."""
    controller = wiring.controller.input
    if controller is None:
        return
    try:
        controller.mapping = StreamMapping.from_start_info(info)
    except (ValueError, TypeError) as error:
        log.warning("no stream mapping for this session (%s)", type(error).__name__)


# -- The app --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunFactories:
    """The pieces of the outside world `run()` builds, so a test can hand it fakes (04 §4.1).

    Each field is a callable the run calls at the moment it needs that object; `DEFAULT_FACTORIES`
    is the real thing, and a test replaces one field (or all of them) with `dataclasses.replace`.
    `--fake-platform` uses none of them: it builds the fake platform and no portal, KWin script,
    shortcut session or microphone is ever touched.
    """

    platform: Callable[[], Platform] = create_platform
    platform_start: Callable[[Platform], Awaitable[PlatformStart]] = start_platform
    kwin: Callable[..., KwinHelper | None] = create_kwin_helper
    shortcuts: Callable[[Platform], GlobalShortcuts | None] = create_shortcuts
    voice: Callable[[Config], VoiceStack | None] = create_voice
    history: Callable[[Config], HistoryReader | None] = create_history
    screen_lock: Callable[[SessionController], ScreenLockWatch | None] = create_screen_lock


#: What a real run builds; a test passes its own `RunFactories` to `run()`.
DEFAULT_FACTORIES = RunFactories()


def run(args: Namespace, *, factories: RunFactories = DEFAULT_FACTORIES) -> int:
    """Run the app until it quits and return the process exit code.

    `args.fake_platform` selects the synthetic platform; without it the live stack of DB-23 is
    built (`create_platform`, the KWin helper, `GlobalShortcuts` and the voice stack).
    `args.exit_after` (seconds) quits by timer so a startup smoke test needs no human.
    """
    app = create_application()
    # The app, not Qt, owns the shutdown: closing the last window, the exit timer and SIGINT all
    # ask for a clean stop, so the platform is closed before the Qt loop ends.
    app.setQuitOnLastWindowClosed(False)
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    config = _load_config()
    platform: Platform | None = FakePlatform() if args.fake_platform else factories.platform()
    if not args.fake_platform:
        configure_capture(platform, config)
    wiring = build_wiring(platform=platform, config=config)
    # The tray's Notes… and Settings… open DB-21's windows (05 §5.4, 04 §4.5).
    connect_windows(wiring)
    overlay = wiring.overlay
    tray = wiring.tray
    controller = wiring.controller
    # The KWin helper keeps the overlay above everything and reports the focused window and the
    # overlay's rectangle (04 §4.2.4). It is started once the overlay is on screen, because the
    # script also acts on windows that already exist, and it needs the overlay, which needs the
    # platform — so it is built here and attached to the platform it answers for.
    # `--fake-platform` never touches KWin, the session bus, the shortcuts portal or the microphone.
    kwin: KwinHelper | None = None
    if not args.fake_platform:
        kwin = factories.kwin(
            mapping=lambda: FrameMapping.from_platform(platform),
            on_fallback=lambda _reason: set_qt_keep_above(overlay, True),
        )
        attach_kwin(platform, kwin)
        # 04 §4.2.5: the portal's Activated/Deactivated signals land on the platform, from where
        # the controller's `bind_hotkeys` (overlay/ask/watch/stop) and `connect_voice` (`talk`,
        # STOP's audio half) hear them.
        wiring.hotkeys = factories.shortcuts(platform) if platform is not None else None
        # 04 §4.6: push-to-talk behind the mic button and the `talk` shortcut.
        wiring.voice = factories.voice(config)
        connect_voice(wiring)
        # The overlay shows what Home Assistant heard from this person by voice, too.
        wiring.history = factories.history(config)
        connect_history(wiring)
        # 06 §6.2 item 1: a locked screen refuses every action and stops the notes. Subscribing is
        # best-effort — `start()` logs the one line and the app carries on when there is no
        # screensaver on this bus, which is why nothing here raises.
        wiring.screen_lock = factories.screen_lock(controller)
        if wiring.screen_lock is not None:
            wiring.screen_lock.start()
        log.info(
            "live stack ready: platform %s, voice %s, screen lock %s",
            type(platform).__name__,
            "ready" if wiring.voice is not None else "unavailable",
            "watched" if wiring.screen_lock is not None and wiring.screen_lock.subscribed
            else "unavailable",
        )
    exit_code = 0
    shutting_down = False
    #: Set when the app itself has a failure to keep showing (a refused consent dialog, a portal
    #: that never handed over its stream). It survives `controller.start()`, which pushes a state
    #: of its own, so the tray keeps its error icon until something real changes.
    platform_error: str | None = None
    startup: asyncio.Task[Any] | None = None

    async def shutdown() -> None:
        nonlocal startup
        if startup is not None and not startup.done():
            startup.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await startup
        startup = None
        try:
            await controller.close()
        except Exception as error:  # noqa: BLE001 - quitting must reach `app.quit()`
            log.warning("closing the session failed (%s)", type(error).__name__)
        if wiring.hotkeys is not None:
            try:
                await wiring.hotkeys.stop()
            except Exception as error:  # noqa: BLE001 - as above
                log.warning("stopping the shortcuts failed (%s)", type(error).__name__)
        close_voice(wiring.voice)
        if wiring.screen_lock is not None:
            wiring.screen_lock.stop()
        if kwin is not None:
            kwin.stop()
        if platform is not None:
            try:
                await platform.stop()
            except Exception as error:  # noqa: BLE001 - as above
                log.warning("stopping the platform failed (%s)", type(error).__name__)
            log.info("platform stopped")
        if wiring.store is not None:
            wiring.store.close()
        if tray is not None:
            tray.hide()
        overlay.close()
        app.quit()

    def request_quit() -> None:
        nonlocal shutting_down
        if shutting_down:
            return
        shutting_down = True
        loop.create_task(shutdown())

    controller.on_quit = request_quit

    async def start() -> None:
        nonlocal exit_code, platform_error
        if platform is not None:
            outcome = await factories.platform_start(platform)
            if outcome.failure is not None:
                if outcome.refused:
                    # 06 §6.6: the user said no. That is an answer, not a crash — the app stays
                    # up so they can pick a monitor in Settings… or quit from the tray.
                    platform_error = CONSENT_REFUSED_TEXT
                    log.warning(
                        "the screen-sharing consent was refused (%s); "
                        "running without the screen until Choose monitor… is pressed",
                        type(outcome.failure).__name__,
                    )
                    show_error(wiring, platform_error)
                elif isinstance(outcome.failure, CaptureStartError):
                    platform_error = CAPTURE_MISSING_TEXT.format(reason=outcome.failure)
                    log.warning("capture did not start: %s", outcome.failure)
                    show_error(wiring, platform_error)
                else:
                    log.error(
                        "platform failed to start (%s)",
                        type(outcome.failure).__name__,
                        exc_info=outcome.failure,
                    )
                    exit_code = 1
                    request_quit()
                    return
            if outcome.capture_error is not None:
                # DB-05: the portal's fd step never answers with jeepney. Say so plainly and keep
                # the app usable — asking a question needs no frames, only watching does.
                platform_error = CAPTURE_MISSING_TEXT.format(reason=outcome.capture_error)
                log.warning("capture did not start: %s", outcome.capture_error)
                show_error(wiring, platform_error)
            info = outcome.info
            if outcome.failure is None:
                watch_portal_session(wiring)
            if info is not None:
                _apply_stream_mapping(wiring, info)
                log.info(
                    "platform %s started: screen %sx%s",
                    info.platform,
                    info.screen_width,
                    info.screen_height,
                )
        overlay.show()
        log.info("overlay shown")
        if kwin is not None and kwin.start():
            # The script is keeping the overlay above every other window now, so Qt's own hint
            # goes away (04 §4.2.4: it is the fallback, not a second mechanism).
            set_qt_keep_above(overlay, False)
        try:
            await controller.start()
        except Exception as error:  # noqa: BLE001 - a controller bug must not silence the app
            log.warning("starting the session failed (%s)", type(error).__name__)
            if not shutting_down:
                exit_code = 1
                request_quit()
                return
        if wiring.hotkeys is not None:
            # After `controller.start()`: it binds the platform's hotkey signals first, so nothing
            # the portal sends in the meantime is lost. `GlobalShortcuts.start()` answers False
            # (and warns once) where the portal has no GlobalShortcuts: the tray menu is the way in.
            try:
                await wiring.hotkeys.start()
            except Exception as error:  # noqa: BLE001 - a shortcut bug must not stop the app
                log.warning(
                    "the global shortcuts could not start (%s); the tray menu is the way in",
                    type(error).__name__,
                )
        if platform_error is not None and not shutting_down:
            # `controller.start()` pushes a state of its own; the app's failure is still true.
            push_error_state(wiring, platform_error)

    # Ctrl-C from a terminal asks for the same clean stop.
    signal.signal(signal.SIGINT, lambda *_: request_quit())
    app.lastWindowClosed.connect(request_quit)
    keepalive = QTimer()
    keepalive.timeout.connect(lambda: None)
    keepalive.start(250)
    # 05 §5.4: retention runs at startup (the store's own constructor) and once a day.
    retention = QTimer()
    retention.timeout.connect(lambda: purge_notes(wiring))
    retention.start(RETENTION_CHECK_MS)

    try:
        with loop:
            startup = loop.create_task(start())
            if args.exit_after is not None:
                QTimer.singleShot(int(round(max(0.0, args.exit_after) * 1000)), request_quit)
                log.info("quitting after %ss", args.exit_after)
            loop.run_forever()
    finally:
        keepalive.stop()
        retention.stop()
        if kwin is not None:
            kwin.stop()
        overlay.close()
    log.info("exited cleanly (code %s)", exit_code)
    return exit_code


__all__ = [
    "APP_ID",
    "AUTOSTART_FILE_NAME",
    "CAPTURE_MISSING_TEXT",
    "CAPTURE_POLL_SECONDS",
    "CAPTURE_START_TIMEOUT_SECONDS",
    "CONNECT_TEST_TIMEOUT_SECONDS",
    "CONSENT_REFUSED_TEXT",
    "DEFAULT_FACTORIES",
    "SCREENSAVER_INTERFACE",
    "SCREENSAVER_PATH",
    "SCREENSAVER_SERVICE",
    "SCREENSAVER_SIGNAL",
    "SCREEN_LOCK_UNAVAILABLE_TEXT",
    "OverlayPlaceholder",
    "RETENTION_CHECK_MS",
    "UNSET",
    "CaptureStartError",
    "KdeWaylandWithKWin",
    "LiveCapture",
    "PlatformStart",
    "RunFactories",
    "ScreenLockWatch",
    "VoiceStack",
    "Wiring",
    "attach_kwin",
    "autostart_path",
    "build_wiring",
    "close_voice",
    "connect_overlay",
    "connect_voice",
    "connect_windows",
    "create_application",
    "create_client",
    "create_kwin_helper",
    "create_notes_store",
    "create_observer",
    "create_platform",
    "create_playback",
    "create_screen_lock",
    "create_screensaver_interface",
    "create_shortcuts",
    "create_tray",
    "create_history",
    "create_voice",
    "push_error_state",
    "purge_notes",
    "reselect_monitor",
    "run",
    "set_qt_keep_above",
    "setup_logging",
    "show_error",
    "start_platform",
    "stop_voice",
    "sync_autostart",
    "test_connection",
]
