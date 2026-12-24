"""KWin helper: keep the overlay above everything and report what it covers (04 §4.2.4).

KWin has no protocol of its own for this, so the helper uses the compositor's scripting service:
a tiny KWin 6 script (`kwin/desktop-bee-helper.js`) marks the overlay keep-above,
skip-taskbar, skip-switcher and on-all-desktops, calls `OverlayGeometry` whenever its frame
geometry changes and `ActiveWindow` whenever the focus changes; this module loads, runs and
unloads that script over `org.kde.KWin /Scripting` and receives both calls on its own D-Bus
service `org.biflok.DesktopBee` (`/Helper`).

The two things the rest of the app needs are `active_window()` — the app class and caption the
privacy blocklist matches (06 §6.3) — and `overlay_rect()` — the rectangle frames are masked
with and clicks are refused in (01 "Coordinate model"). Both have the same names and shapes as
on the `Platform` protocol, so the KDE Wayland platform can delegate to them:

    platform.active_window = self._kwin.active_window …

Geometry: KWin reports window rectangles in the compositor's logical pixels, and the portal
reports the stream in those same pixels — `map_frame_to_stream()`'s scale factor is only about
pointer coordinates, where the portal may want physical ones (04 §4.2.3). `FrameMapping` is
therefore the inverse of that mapping's normalisation, finished by the shared
`letterbox_point()`; `test_kwin_helper.py` pins it as the exact inverse of
`map_frame_to_stream()`, so the two directions cannot drift apart.

Fallback (04 §4.2.4): when KWin scripting is not available the helper warns once, calls its
`on_fallback` hook (the app then relies on Qt's `WindowStaysOnTopHint`, which Wayland may
ignore), masks nothing and — because it keeps the last rectangle the script reported — still
refuses clicks on the overlay (`refuses_click()`).

Logging (06 §6.5): geometry numbers, sizes and output names are facts and may be INFO; a caption
is window text and can hold anything the user was reading, so captions and titles are DEBUG only.

This module deliberately imports no Qt at module level: `QtKWinScripting` and `QtSessionBus`
import what they need inside themselves, and `helper_object_class()` builds the D-Bus object on
demand, so the geometry conversion and the script life cycle are testable without a display.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Protocol, Sequence, runtime_checkable

from ..config import data_path
from .base import Rect, WindowInfo
from .kde_wayland import letterbox_point

if TYPE_CHECKING:  # pragma: no cover - types only, so importing this module needs no Qt
    from PySide6.QtDBus import QDBusConnection, QDBusMessage

    from .portal import StreamGeometry

log = logging.getLogger(__name__)

#: Our own D-Bus name, object and interface; the script calls these (04 §4.2.4).
DBUS_SERVICE = "org.biflok.DesktopBee"
DBUS_PATH = "/Helper"
DBUS_INTERFACE = "org.biflok.DesktopBee.Helper"

#: KWin's scripting service: `loadScript(path, name)` returns an id, `start` runs it.
KWIN_SERVICE = "org.kde.KWin"
KWIN_SCRIPTING_PATH = "/Scripting"
KWIN_SCRIPTING_INTERFACE = "org.kde.kwin.Scripting"

#: The plugin name the script is loaded under; `unloadScript` takes the same name.
SCRIPT_NAME = "biflok-desktop-bee"

#: Where the script lives in the package, and the file name it is written to in the data dir.
SCRIPT_DIR_NAME = "kwin"
SCRIPT_FILE_NAME = "desktop-bee-helper.js"

#: How the script recognises our overlay window (04 §4.2.4). The JS has the same two values and
#: `test_kwin_helper.py` pins them together, so the two sides cannot drift apart silently.
OVERLAY_RESOURCE_CLASS = "org.biflok.desktopbee"
OVERLAY_CAPTION_PREFIX = "Desktop Bee"

#: D-Bus errors that mean "there is no such service / object / method", i.e. KWin scripting is
#: simply not there rather than misbehaving.
UNAVAILABLE_ERRORS = frozenset(
    {
        "org.freedesktop.DBus.Error.Disconnected",
        "org.freedesktop.DBus.Error.NameHasNoOwner",
        "org.freedesktop.DBus.Error.ServiceUnknown",
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.UnknownObject",
    }
)


class KWinError(RuntimeError):
    """Something the helper asked KWin for did not work."""


class KWinUnavailable(KWinError):
    """KWin has no scripting service: no KWin, no session bus, or scripting switched off."""


class KWinCallFailed(KWinError):
    """KWin answered, but with an error."""


# -- Values ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OverlayGeometry:
    """One `OverlayGeometry` call: the overlay's frame geometry in compositor pixels."""

    x: int
    y: int
    w: int
    h: int
    output: str = ""


@runtime_checkable
class StreamSource(Protocol):
    """What the helper needs from the platform: the live stream and the frame's letterbox.

    `KdeWaylandPlatform` has exactly these two properties; both are None until `start()` has a
    stream, which is why the overlay rectangle is unknown that long (04 §4.2.4).
    """

    @property
    def stream(self) -> StreamGeometry | None:
        """The portal's stream geometry, or None while there is none."""
        ...

    @property
    def letterbox(self) -> Rect | None:
        """The letterbox of the current stream inside the 1280×720 frame, or None."""
        ...


@dataclass(frozen=True, slots=True)
class FrameMapping:
    """How the streamed screen sits inside the 1280×720 frame (01 "Coordinate model").

    KWin reports window geometry in the compositor's logical pixels and the portal reports the
    stream in those same pixels, so the conversion is the inverse of `map_frame_to_stream()`'s
    normalisation, finished by the shared `letterbox_point()`:

        u = x / screen_width      frame = letterbox_point(letterbox, u, v)

    The pointer scale factor does not enter here: `map_frame_to_stream()` multiplies the result
    by it only because `NotifyPointerMotionAbsolute` may want physical pixels (04 §4.2.3).
    """

    letterbox: Rect
    screen_width: float
    screen_height: float

    def __post_init__(self) -> None:
        if self.screen_width <= 0 or self.screen_height <= 0:
            raise ValueError(
                f"screen size must be positive, not {self.screen_width}x{self.screen_height}"
            )
        if self.letterbox.w <= 0 or self.letterbox.h <= 0:
            raise ValueError(
                f"letterbox must have a positive size, not {self.letterbox.w}x{self.letterbox.h}"
            )

    def frame_point(self, x: float, y: float) -> tuple[float, float]:
        """One point in compositor pixels → frame pixels (outside the frame is not clamped)."""
        return letterbox_point(self.letterbox, x / self.screen_width, y / self.screen_height)

    def frame_rect(self, geometry: OverlayGeometry) -> Rect | None:
        """A rectangle in compositor pixels → frame pixels, clipped to the visible screen.

        None when no part of it is on the streamed screen: an overlay on another output, or one
        dragged entirely into a letterbox bar, is not in the frame and must mask nothing.
        """
        left, top = self.frame_point(geometry.x, geometry.y)
        right, bottom = self.frame_point(geometry.x + geometry.w, geometry.y + geometry.h)
        box = self.letterbox
        x0 = max(left, box.x)
        y0 = max(top, box.y)
        x1 = min(right, box.x + box.w)
        y1 = min(bottom, box.y + box.h)
        if x1 <= x0 or y1 <= y0:
            return None
        return Rect(x=x0, y=y0, w=x1 - x0, h=y1 - y0)

    @classmethod
    def from_stream(cls, stream: StreamGeometry, letterbox: Rect) -> FrameMapping:
        """The mapping of one portal stream: its size, and the letterbox it was fitted into."""
        return cls(
            letterbox=letterbox,
            screen_width=float(stream.width),
            screen_height=float(stream.height),
        )

    @classmethod
    def from_platform(cls, platform: StreamSource | None) -> FrameMapping | None:
        """Read the live facts off the platform, or None while it has no stream yet."""
        if platform is None:
            return None
        stream = platform.stream
        letterbox = platform.letterbox
        if stream is None or letterbox is None:
            return None
        return cls.from_stream(stream, letterbox)


# -- The script file ------------------------------------------------------------------------


def script_target() -> Path:
    """Where the script is written before KWin loads it: the data directory (04 §4.2.4)."""
    return data_path(SCRIPT_FILE_NAME)


def script_source() -> str:
    """The packaged script: `biflok_desktop_bee/platform/kwin/desktop-bee-helper.js`."""
    return (Path(__file__).resolve().parent / SCRIPT_DIR_NAME / SCRIPT_FILE_NAME).read_text(
        encoding="utf-8"
    )


#: The one-shot script that gives the keyboard back to the window under the overlay.
REFOCUS_SCRIPT_NAME = "biflok-desktop-bee-refocus"
REFOCUS_FILE_NAME = "desktop-bee-refocus.js"
REFOCUS_SCRIPT = """// Desktop Bee: activate the topmost ordinary window that is not the overlay (one shot).
(function () {
    var order = workspace.stackingOrder || [];
    for (var index = order.length - 1; index >= 0; index = index - 1) {
        var window = order[index];
        if (!window || !window.normalWindow || window.minimized || window.deleted) {
            continue;
        }
        if (String(window.resourceClass || "").toLowerCase() === "org.biflok.desktopbee") {
            continue;
        }
        if (window.isOnCurrentDesktop === false) {
            continue;
        }
        workspace.activeWindow = window;
        return;
    }
})();
"""

#: The one-shot script that brings a program's window forward after `desktop.open`.
FORWARD_SCRIPT_NAME = "biflok-desktop-bee-forward"
FORWARD_FILE_NAME = "desktop-bee-forward.js"
#: A window narrower than this part of the screen is made larger when it is brought forward.
SMALL_WINDOW = 0.45
FORWARD_SCRIPT = """// Desktop Bee: show, move here and activate the newest window of one program (one shot).
(function () {
    var names = __NAMES__;
    function matches(window) {
        var wanted = [String(window.resourceClass || "").toLowerCase(),
                      String(window.resourceName || "").toLowerCase(),
                      String(window.desktopFileName || "").toLowerCase()];
        for (var index = 0; index < wanted.length; index = index + 1) {
            if (wanted[index] && names.indexOf(wanted[index]) >= 0) {
                return true;
            }
        }
        return false;
    }
    // A narrow window cuts its labels off, and what lies under the overlay is masked out of the
    // pictures. Such a window gets the wider free side of the screen, where STOP stays in reach.
    // A maximized window is left alone.
    function enlarge(window) {
        if (!window.maximizable || !window.resizeable || window.fullScreen || window.transient) {
            return;
        }
        var area = workspace.clientArea(KWin.MaximizeArea, window);
        var rect = window.frameGeometry;
        if (rect.width >= area.width && rect.height >= area.height) {
            return;
        }
        var covered = false;
        var left = area.x;
        var right = area.x + area.width;
        for (var index = 0; index < order.length; index = index + 1) {
            var other = order[index];
            if (!other || other.minimized || other.deleted
                || String(other.resourceClass || "").toLowerCase() !== "org.biflok.desktopbee") {
                continue;
            }
            var bee = other.frameGeometry;
            if (bee.x < rect.x + rect.width && bee.x + bee.width > rect.x
                && bee.y < rect.y + rect.height && bee.y + bee.height > rect.y) {
                covered = true;
            }
            if (bee.x >= right || bee.x + bee.width <= left) {
                continue;
            }
            if (bee.x - left >= right - (bee.x + bee.width)) {
                right = bee.x;
            } else {
                left = bee.x + bee.width;
            }
        }
        var small = rect.width < area.width * __SMALL__;
        if ((small && right - left > rect.width)
            || (covered && right - left >= area.width * __SMALL__)) {
            window.frameGeometry = { x: left, y: area.y, width: right - left, height: area.height };
        }
    }
    var order = workspace.stackingOrder || [];
    for (var index = order.length - 1; index >= 0; index = index - 1) {
        var window = order[index];
        if (!window || !window.normalWindow || window.deleted || !matches(window)) {
            continue;
        }
        if (window.minimized) {
            window.minimized = false;
        }
        if (!window.onAllDesktops && workspace.currentDesktop) {
            window.desktops = [workspace.currentDesktop];
        }
        workspace.activeWindow = window;
        enlarge(window);
        return;
    }
})();
"""


def forward_script(names: Sequence[str]) -> str:
    """The forward script for these window names (lower case, JSON-quoted: no injection)."""
    cleaned = sorted({str(name).strip().lower() for name in names if str(name).strip()})
    return FORWARD_SCRIPT.replace("__SMALL__", str(SMALL_WINDOW)).replace(
        "__NAMES__", json.dumps(cleaned)
    )


#: Where the overlay's last top-left corner (compositor pixels) is kept between starts.
POSITION_FILE_NAME = "overlay-position.json"

#: How often a drag may rewrite the position file; `stop()` always writes the last one.
POSITION_SAVE_INTERVAL_SECONDS = 2.0


def position_path() -> Path:
    return data_path(POSITION_FILE_NAME)


def load_position(path: Path | None = None) -> tuple[int, int] | None:
    """The saved overlay position, or None when there is none or it is unreadable."""
    try:
        data = json.loads((position_path() if path is None else path).read_text("utf-8"))
        return int(data["x"]), int(data["y"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_position(x: int, y: int, path: Path | None = None) -> None:
    """Keep the overlay's top-left corner for the next start (a fact, not a secret)."""
    destination = position_path() if path is None else path
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination.write_text(json.dumps({"x": int(x), "y": int(y)}), "utf-8")


def script_with_position(source: str, position: tuple[int, int] | None) -> str:
    """Prefix the script with the saved position the overlay should be put back at."""
    if position is None:
        return source
    x, y = position
    return f"var DESKTOP_BEE_SAVED_POSITION = {{ x: {int(x)}, y: {int(y)} }};\n" + source


def write_script(target: Path | None = None, *, source: str | None = None) -> Path:
    """Write the script to `target` (default: the data directory) with mode 600.

    KWin's `loadScript` takes a file path, so the script has to exist on disk; rewriting it on
    every start keeps an upgraded app from loading the previous version's copy. KWin needs to
    read the file, so it is the user's own file in their private data directory, not world
    readable.
    """
    destination = script_target() if target is None else Path(target)
    text = script_source() if source is None else source
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, text.encode("utf-8"))
    finally:
        os.close(descriptor)
    os.chmod(destination, 0o600)
    return destination


# -- The seams: KWin's scripting service and our own D-Bus object ---------------------------


@runtime_checkable
class ScriptingProxy(Protocol):
    """`org.kde.kwin.Scripting` as the helper uses it (04 §4.2.4)."""

    def load_script(self, path: str, plugin_name: str) -> int:
        """Load a script file under `plugin_name` and return KWin's script id."""
        ...

    def unload_script(self, plugin_name: str) -> bool:
        """Unload a loaded script; False when nothing was loaded under that name."""
        ...

    def run_script(self, script_id: int) -> None:
        """Run the script just loaded as `script_id`."""
        ...


@runtime_checkable
class HelperBus(Protocol):
    """Publishing the D-Bus name and the object the script calls (04 §4.2.4)."""

    def register(self, handler: KwinHelper) -> bool:
        """Take `DBUS_SERVICE` and export `DBUS_PATH`, sending its calls to `handler`."""
        ...

    def unregister(self) -> None:
        """Give the name and the object back."""
        ...


class QtKWinScripting:
    """`org.kde.KWin /Scripting` over QtDBus: load, run and unload the script (04 §4.2.4).

    Qt is imported inside the methods so this module imports (and its geometry conversion is
    testable) without QtDBus being loadable.
    """

    def __init__(self, connection: object | None = None, *, service: str = KWIN_SERVICE) -> None:
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        self._connection = QDBusConnection.sessionBus() if connection is None else connection
        self._service = service
        self._scripting = QDBusInterface(
            service, KWIN_SCRIPTING_PATH, KWIN_SCRIPTING_INTERFACE, self._connection
        )

    # -- ScriptingProxy ---------------------------------------------------------------

    def load_script(self, path: str, plugin_name: str) -> int:
        arguments = self._call(self._scripting, "loadScript", path, plugin_name)
        if not arguments:
            raise KWinCallFailed("loadScript returned no script id")
        return int(arguments[0])

    def unload_script(self, plugin_name: str) -> bool:
        arguments = self._call(self._scripting, "unloadScript", plugin_name)
        return bool(arguments[0]) if arguments else False

    def run_script(self, script_id: int) -> None:
        # Not `Script<id>.run()`: KWin's id is the number of loaded scripts, so after an unload
        # it hands out one that is taken, and that object is the other script. `start` runs
        # whatever is loaded and not running yet.
        self._call(self._scripting, "start")

    # -- Internals --------------------------------------------------------------------

    def _call(self, interface: object, member: str, *arguments: object) -> list[object]:
        from PySide6.QtDBus import QDBusMessage

        if not self._connection.isConnected():
            raise KWinUnavailable("there is no session bus")
        if not interface.isValid():
            raise KWinUnavailable(
                f"{self._service} {KWIN_SCRIPTING_PATH} is not on the session bus "
                "(no KWin, or KWin scripting is switched off)"
            )
        message = interface.call(member, *arguments)
        if message.type() != QDBusMessage.MessageType.ErrorMessage:
            return list(message.arguments())
        name = message.errorName()
        text = message.errorMessage()
        if name in UNAVAILABLE_ERRORS:
            raise KWinUnavailable(f"{member}: {name}: {text}")
        raise KWinCallFailed(f"{member}: {name}: {text}")


class QtSessionBus:
    """The session bus: our D-Bus name and the `/Helper` object (04 §4.2.4).

    The object is a `QDBusVirtualObject`, not an exported `QObject`: PySide6 exports a Python
    `QObject`'s slots under `local.py.<module>.<Class>`, and the script has to address a
    known interface name, so the virtual object answers `DBUS_INTERFACE` itself and hands every
    method call to `KwinHelper.handle_call()`. The same trick accepts whatever D-Bus types KWin
    sends for the arguments (`callDBus` marshals JS numbers as doubles).
    """

    def __init__(
        self,
        connection: object | None = None,
        *,
        service: str = DBUS_SERVICE,
        path: str = DBUS_PATH,
        interface: str = DBUS_INTERFACE,
    ) -> None:
        from PySide6.QtDBus import QDBusConnection

        self._connection = QDBusConnection.sessionBus() if connection is None else connection
        self._service = service
        self._path = path
        self._interface = interface
        self._object: object | None = None

    def register(self, handler: KwinHelper) -> bool:
        from PySide6.QtDBus import QDBusConnection

        if not self._connection.isConnected():
            log.warning("there is no session bus, so the KWin script has nowhere to report")
            return False
        # Hold the reference: a Python-virtual object that gets garbage-collected takes the
        # object path with it.
        self._object = helper_object_class()(handler, self._interface)
        registered = self._connection.registerVirtualObject(
            self._path, self._object, QDBusConnection.VirtualObjectRegisterOption.SingleNode
        )
        if not registered:
            self._object = None
            log.warning("the D-Bus object %s could not be exported", self._path)
            return False
        if not self._connection.registerService(self._service):
            self._connection.unregisterObject(self._path)
            self._object = None
            log.warning(
                "the D-Bus name %s is already taken (another Desktop Bee still running?)",
                self._service,
            )
            return False
        return True

    def unregister(self) -> None:
        try:
            self._connection.unregisterService(self._service)
            self._connection.unregisterObject(self._path)
        finally:
            self._object = None


def helper_object_class():
    """The `/Helper` D-Bus object, built on demand (importing this module stays Qt-free)."""
    from PySide6.QtDBus import QDBusVirtualObject

    class HelperObject(QDBusVirtualObject):
        """One D-Bus method call in, one `KwinHelper.handle_call()` out."""

        def __init__(self, handler: KwinHelper, interface: str = DBUS_INTERFACE) -> None:
            super().__init__()
            self._handler = handler
            self._interface = interface

        def introspect(self, path: str = DBUS_PATH) -> str:  # Qt's virtual name
            return node_xml(path, self._interface)

        def handleMessage(  # Qt's virtual name
            self, message: QDBusMessage, connection: QDBusConnection | None
        ) -> bool:
            if message.interface() == "org.freedesktop.DBus.Introspectable":
                reply = message.createReply(self.introspect(message.path()))
            elif self._handler.handle_call(message.member(), message.arguments()):
                reply = message.createReply()
            else:
                reply = message.createErrorReply(
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    f"{self._interface} has no method {message.member()}",
                )
            if connection is not None:
                connection.send(reply)
            return True

    return HelperObject


def interface_xml(interface: str = DBUS_INTERFACE) -> str:
    """The `/Helper` interface as D-Bus introspection XML (04 §4.2.4)."""
    return (
        f'<interface name="{interface}">'
        '<method name="ActiveWindow">'
        '<arg name="caption" type="s" direction="in"/>'
        '<arg name="resourceClass" type="s" direction="in"/>'
        '<arg name="pid" type="i" direction="in"/>'
        "</method>"
        '<method name="ActiveGeometry">'
        '<arg name="x" type="i" direction="in"/>'
        '<arg name="y" type="i" direction="in"/>'
        '<arg name="w" type="i" direction="in"/>'
        '<arg name="h" type="i" direction="in"/>'
        "</method>"
        '<method name="OverlayGeometry">'
        '<arg name="x" type="i" direction="in"/>'
        '<arg name="y" type="i" direction="in"/>'
        '<arg name="w" type="i" direction="in"/>'
        '<arg name="h" type="i" direction="in"/>'
        '<arg name="output" type="s" direction="in"/>'
        "</method>"
        "</interface>"
    )


def node_xml(path: str = DBUS_PATH, interface: str = DBUS_INTERFACE) -> str:
    """What an `Introspect` call answers: the object, wrapping its interface.

    `QDBusVirtualObject` hands the introspection call to `handleMessage()` without wrapping the
    answer, so this has to be a complete `<node>` element (`busctl introspect` and `gdbus
    introspect` reject a bare `<interface>`).
    """
    return f'<node name="{path}">{interface_xml(interface)}</node>'


# -- The helper -----------------------------------------------------------------------------


class KwinHelper:
    """The KWin side of the overlay: D-Bus service, script lifetime, window and geometry facts.

    `start()` publishes `org.biflok.DesktopBee`, writes the script into the data directory,
    unloads a stale copy from a previous run, loads the fresh one and runs it. When KWin has no
    scripting it returns False after asking for the 04 §4.2.4 fallback exactly once; `stop()`
    unloads the script and gives the name back. Neither call raises for a missing KWin: a
    desktop without scripting must leave the app running, not crashed.

    `mapping` is a callable returning the `FrameMapping` of the live portal stream (the app
    passes `lambda: FrameMapping.from_platform(platform)`); while it returns None the overlay
    rectangle is unknown, which is the honest answer before the stream exists.

    `target`, `source`, `scripting` and `bus` exist so tests can run the whole life cycle with
    a temporary file and a fake KWin; the app uses the defaults.
    """

    def __init__(
        self,
        *,
        scripting: ScriptingProxy | None = None,
        bus: HelperBus | None = None,
        mapping: Callable[[], FrameMapping | None] | None = None,
        target: Path | None = None,
        source: str | None = None,
        on_fallback: Callable[[str], None] | None = None,
        position_file: Path | None = None,
    ) -> None:
        self._position_file = position_file
        self._refocus_loaded = False
        self._forward_loaded = False
        self._position: tuple[int, int] | None = None
        self._position_saved: tuple[int, int] | None = None
        self._position_saved_at = 0.0
        self._scripting = scripting
        self._bus = bus
        self._mapping = mapping
        self._target = target
        self._source = source
        self._on_fallback = on_fallback
        self._geometry: OverlayGeometry | None = None
        self._geometry_logged = False
        self._active: OverlayGeometry | None = None
        self._window: WindowInfo | None = None
        self._script_id: int | None = None
        self._started = False
        self._scripting_active = False
        self._fallback_reason: str | None = None
        self._warned = False

    # -- Life cycle -------------------------------------------------------------------

    def start(self) -> bool:
        """Publish the service, load and run the script; False when KWin cannot run it.

        Calling it twice is harmless: the second call reports the first call's answer.
        """
        if self._started:
            return self._scripting_active
        self._started = True
        try:
            if self._bus is None:
                self._bus = QtSessionBus()
            if not self._bus.register(self):
                return self._fall_back("the D-Bus service could not be registered")
            if self._scripting is None:
                self._scripting = QtKWinScripting()
            source = self._source
            if source is None:
                source = script_with_position(script_source(), load_position(self._position_file))
            target = write_script(self._target, source=source)
            # A previous run may have been killed before unloading its scripts (04 §4.2.4).
            for name in (SCRIPT_NAME, REFOCUS_SCRIPT_NAME, FORWARD_SCRIPT_NAME):
                try:
                    self._scripting.unload_script(name)
                except KWinCallFailed as error:
                    log.debug("nothing stale to unload: %s", error)
            script_id = self._scripting.load_script(str(target), SCRIPT_NAME)
            self._scripting.run_script(script_id)
        except KWinUnavailable as error:
            return self._fall_back(str(error))
        except (OSError, KWinError) as error:
            log.warning("the KWin helper script could not be loaded: %s", error)
            return self._fall_back(str(error))
        except Exception as error:  # noqa: BLE001 - a hint must never take the app down
            log.exception("unexpected failure while loading the KWin helper script")
            return self._fall_back(str(error))
        self._script_id = script_id
        self._scripting_active = True
        log.info(
            "KWin helper loaded %s as %r (script id %s); service %s, object %s",
            target,
            SCRIPT_NAME,
            script_id,
            DBUS_SERVICE,
            DBUS_PATH,
        )
        return True

    def refocus_target(self) -> bool:
        """Give the keyboard back to the window under the overlay (a drive turn's target).

        A Wayland client cannot activate another app's window; KWin can, so a one-shot script
        does it. False when KWin scripting is not in charge or the script could not run.
        """
        scripting = self._scripting
        if not self._scripting_active or scripting is None:
            return False
        try:
            target = write_script(
                (self._target.parent if self._target is not None else script_target().parent)
                / REFOCUS_FILE_NAME,
                source=REFOCUS_SCRIPT,
            )
            try:
                scripting.unload_script(REFOCUS_SCRIPT_NAME)
            except KWinCallFailed:
                pass
            scripting.run_script(scripting.load_script(str(target), REFOCUS_SCRIPT_NAME))
            self._refocus_loaded = True
        except Exception as error:  # noqa: BLE001 - a missed refocus must not fail a turn
            log.info("could not hand the keyboard back to the target window: %s", error)
            return False
        log.info("handed the keyboard back to the window under the overlay")
        return True

    def bring_forward(self, names: Sequence[str]) -> bool:
        """Un-minimise, move to this desktop and activate a window of the program `names` name.

        Starting a program that already runs often only pokes the running copy, and KWin's
        focus-stealing prevention keeps its window where it was (minimised, or on another
        desktop). False when KWin scripting is not in charge or the script could not run.
        """
        scripting = self._scripting
        if not self._scripting_active or scripting is None or not names:
            return False
        try:
            target = write_script(
                (self._target.parent if self._target is not None else script_target().parent)
                / FORWARD_FILE_NAME,
                source=forward_script(names),
            )
            try:
                scripting.unload_script(FORWARD_SCRIPT_NAME)
            except KWinCallFailed:
                pass
            scripting.run_script(scripting.load_script(str(target), FORWARD_SCRIPT_NAME))
            self._forward_loaded = True
        except Exception as error:  # noqa: BLE001 - a missed raise must not fail a turn
            log.info("could not bring the program's window forward: %s", error)
            return False
        log.info("asked KWin to bring forward a window of %s", ", ".join(names))
        return True

    def ActiveGeometry(self, x: int, y: int, w: int, h: int) -> None:  # D-Bus slot
        """`ActiveGeometry`: where the focused window is now (compositor pixels)."""
        self._active = OverlayGeometry(int(x), int(y), int(w), int(h), "")

    def active_area(self) -> Rect | None:
        """The focused window in frame pixels, or None while KWin has not said where it is.

        The overlay has none: it is masked out of the frames, so nothing in it ever changes.
        """
        mapping = self._mapping() if self._mapping is not None else None
        if self._active is None or mapping is None:
            return None
        if self._window is None or self._window.app.lower() == OVERLAY_RESOURCE_CLASS:
            return None
        return mapping.frame_rect(self._active)

    def _remember_position(self, geometry: OverlayGeometry) -> None:
        """Keep where the overlay is, so the next start puts it back (throttled while dragging)."""
        self._position = (geometry.x, geometry.y)
        if time.monotonic() - self._position_saved_at >= POSITION_SAVE_INTERVAL_SECONDS:
            self._flush_position()

    def _flush_position(self) -> None:
        if self._position is None or self._position == self._position_saved:
            return
        try:
            save_position(*self._position, path=self._position_file)
        except OSError as error:
            log.debug("cannot save the overlay position: %s", error)
            return
        self._position_saved = self._position
        self._position_saved_at = time.monotonic()

    def stop(self) -> None:
        """Unload the script and give the D-Bus name back; safe to call twice."""
        self._flush_position()
        if not self._started:
            return
        self._started = False
        scripting, self._scripting = self._scripting, None
        script_id, self._script_id = self._script_id, None
        self._scripting_active = False
        try:
            if scripting is not None and script_id is not None:
                scripting.unload_script(SCRIPT_NAME)
                if self._refocus_loaded:
                    self._refocus_loaded = False
                    scripting.unload_script(REFOCUS_SCRIPT_NAME)
                if self._forward_loaded:
                    self._forward_loaded = False
                    scripting.unload_script(FORWARD_SCRIPT_NAME)
                log.info("KWin helper script %r unloaded", SCRIPT_NAME)
        except KWinUnavailable as error:
            log.info("KWin went away before its script could be unloaded: %s", error)
        except Exception:  # noqa: BLE001 - shutdown has to finish
            log.exception("unloading the KWin helper script failed")
        finally:
            bus, self._bus = self._bus, None
            if bus is not None:
                bus.unregister()

    @property
    def scripting_active(self) -> bool:
        """True while KWin is running our script, i.e. while the KWin path is in charge."""
        return self._scripting_active

    @property
    def fallback_reason(self) -> str | None:
        """Why the helper fell back, or None while the KWin path works (04 §4.2.4)."""
        return self._fallback_reason

    # -- What the app reads ------------------------------------------------------------

    def active_window(self) -> WindowInfo | None:
        """The window KWin last reported as focused, or None while nothing was reported.

        `WindowInfo.app` is the window's resource class, which is what the privacy blocklist
        matches on (06 §6.3); `title` is the caption (DEBUG-only in logs).
        """
        return self._window

    def overlay_rect(self) -> Rect | None:
        """The overlay's rectangle in 1280×720 frame pixels, or None while unknown.

        The last rectangle the script reported stays in force after the script goes away, so
        clicks on a stuck overlay are still refused (04 §4.2.4's fallback).
        """
        geometry = self._geometry
        if geometry is None or self._mapping is None:
            return None
        mapping = self._mapping()
        if mapping is None:
            return None
        return mapping.frame_rect(geometry)

    def refuses_click(self, x: float, y: float) -> bool:
        """True when a frame point lands on the overlay's rectangle (01 "Coordinate model").

        The model is never allowed to click the overlay itself: that would click our own UI.
        """
        rect = self.overlay_rect()
        return rect is not None and rect.contains(x, y)

    # -- The two D-Bus slots (04 §4.2.4) -----------------------------------------------

    def ActiveWindow(self, caption: str, resource_class: str, pid: int = 0) -> None:  # D-Bus slot
        """`ActiveWindow`: the focused window changed.

        The caption is window text and can hold anything the user was reading, so it is DEBUG
        only (06 §6.5); the class name and pid are not, but they travel with it.
        """
        self._window = WindowInfo(
            app=str(resource_class), title=str(caption), pid=int(pid) or None
        )
        log.debug(
            "KWin active window: class=%r caption=%r pid=%r", resource_class, caption, pid
        )

    def OverlayGeometry(  # D-Bus slot
        self, x: int, y: int, w: int, h: int, output: str = ""
    ) -> None:
        """`OverlayGeometry`: the overlay moved or resized (compositor pixels, 04 §4.2.4)."""
        geometry = OverlayGeometry(int(x), int(y), int(w), int(h), str(output))
        self._geometry = geometry
        self._remember_position(geometry)
        rect = self.overlay_rect()
        if rect is None:
            log.debug(
                "overlay geometry %sx%s at (%s, %s) on %r: no part of it is in the frame yet",
                geometry.w,
                geometry.h,
                geometry.x,
                geometry.y,
                geometry.output or "?",
            )
        elif not self._geometry_logged:
            self._geometry_logged = True
            log.info(
                "overlay is %sx%s at (%s, %s) in frame pixels (output %r)",
                round(rect.w),
                round(rect.h),
                round(rect.x),
                round(rect.y),
                geometry.output or "?",
            )
        else:
            log.debug(
                "overlay geometry %sx%s at (%s, %s) on %r → %sx%s at (%s, %s) in frame pixels",
                geometry.w,
                geometry.h,
                geometry.x,
                geometry.y,
                geometry.output or "?",
                round(rect.w),
                round(rect.h),
                round(rect.x),
                round(rect.y),
            )

    def handle_call(self, member: str, arguments: Sequence[object]) -> bool:
        """Dispatch one D-Bus method call from the script; True when a slot took it."""
        values = list(arguments)
        if member == "ActiveWindow" and len(values) == 3:
            self.ActiveWindow(str(values[0]), str(values[1]), int(values[2]))
            return True
        if member == "ActiveGeometry" and len(values) == 4:
            self.ActiveGeometry(*(int(value) for value in values))
            return True
        if member == "OverlayGeometry" and len(values) == 5:
            self.OverlayGeometry(*(int(value) for value in values[:4]), str(values[4]))
            return True
        log.debug("ignoring the D-Bus call %r with %s arguments", member, len(values))
        return False

    # -- Internals --------------------------------------------------------------------

    def _fall_back(self, reason: str) -> bool:
        """Record why KWin is out and ask for the fallback once (04 §4.2.4)."""
        self._scripting_active = False
        self._script_id = None
        self._fallback_reason = reason
        if not self._warned:
            self._warned = True
            log.warning(
                "KWin scripting is unavailable (%s): the overlay falls back to Qt's keep-above "
                "hint, nothing is masked out of frames, and clicks on its last known rectangle "
                "are still refused",
                reason,
            )
            if self._on_fallback is not None:
                try:
                    self._on_fallback(reason)
                except Exception:  # noqa: BLE001 - a UI hook must not break the start
                    log.exception("the KWin fallback hook failed")
        return False


__all__ = [
    "DBUS_INTERFACE",
    "DBUS_PATH",
    "DBUS_SERVICE",
    "FrameMapping",
    "HelperBus",
    "KWIN_SERVICE",
    "KWIN_SCRIPTING_INTERFACE",
    "KWIN_SCRIPTING_PATH",
    "KWinCallFailed",
    "KWinError",
    "KWinUnavailable",
    "KwinHelper",
    "OVERLAY_CAPTION_PREFIX",
    "OVERLAY_RESOURCE_CLASS",
    "OverlayGeometry",
    "QtKWinScripting",
    "QtSessionBus",
    "SCRIPT_FILE_NAME",
    "SCRIPT_NAME",
    "ScriptingProxy",
    "StreamSource",
    "UNAVAILABLE_ERRORS",
    "helper_object_class",
    "interface_xml",
    "node_xml",
    "script_source",
    "script_target",
    "write_script",
]
