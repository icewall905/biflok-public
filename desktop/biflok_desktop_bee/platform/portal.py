"""The xdg-desktop-portal client: one combined RemoteDesktop + ScreenCast session (04 §4.2.1).

One consent dialog gives us the PipeWire stream *and* pointer/keyboard injection, restorable
with `persist_mode=2`. The flow, in order:

0. `org.freedesktop.host.portal.Registry.Register(app_id, {})` when that interface exists, so
   host-app portals know who we are.
1. `RemoteDesktop.CreateSession(options)` → session handle (synchronous: no `Response` signal).
2. `RemoteDesktop.SelectDevices(session, {types: KEYBOARD|POINTER, persist_mode: 2,
   restore_token: <saved>})` → consent dialog → `Response`.
3. `ScreenCast.SelectSources(session, {types: MONITOR, multiple: false,
   cursor_mode: EMBEDDED})` → `Response`.
4. `RemoteDesktop.Start(session, "", options)` → `Response` whose results hold
   `streams = [(node_id, {size, position})]` and a fresh `restore_token`.
5. `ScreenCast.OpenPipeWireRemote(session, {})` → PipeWire fd.
6. Input: `NotifyPointerMotionAbsolute`, `NotifyPointerButton` (evdev codes),
   `NotifyPointerAxisDiscrete`, `NotifyKeyboardKeysym`.
7. `Session.Closed` → `PortalSession.closed` fires, so the app can offer "Reconnect".

**The seam for DB-12 (capture):** `PortalSession.open_pipewire_remote()` returns the raw
PipeWire file descriptor and `PortalSession.stream` is the `StreamGeometry` that goes with it
(`node_id`, `width`, `height`, `position`). Those two values are everything the capture
pipeline needs; the descriptor is the caller's afterwards and must be closed exactly once.

**The D-Bus seam (`PortalTransport`):** every bus call and signal subscription goes through a
small interface — `call()`, `subscribe()`, `close()` — implemented for real by
`JeepneyTransport` and by a fake in the tests, so no test ever needs a session bus or a
consent dialog.

Data handling (06 §6.5): the restore token is a secret. It is written to the data directory
with mode 600, and it is never logged, never printed and never part of an exception message.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import queue
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable

from jeepney import HeaderFields, Message
from jeepney.bus_messages import MatchRule
from jeepney.io.asyncio import open_dbus_router
from jeepney.wrappers import DBusAddress, DBusErrorResponse, new_method_call, unwrap_msg

from ..config import data_path
from .base import Signal

log = logging.getLogger(__name__)

#: The app id is the `.desktop` file name, the Wayland app_id and the portal scope (04).
#: It must equal `biflok_desktop_bee.app.APP_ID`, which is asserted in the tests; it lives here
#: too because the platform layer must not import the Qt bootstrap.
DEFAULT_APP_ID = "org.biflok.DesktopBee"

PORTAL_BUS_NAME = "org.freedesktop.portal.Desktop"
PORTAL_OBJECT_PATH = "/org/freedesktop/portal/desktop"

IFACE_REGISTRY = "org.freedesktop.host.portal.Registry"
IFACE_REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
IFACE_SCREEN_CAST = "org.freedesktop.portal.ScreenCast"
IFACE_REQUEST = "org.freedesktop.portal.Request"
IFACE_SESSION = "org.freedesktop.portal.Session"
IFACE_PROPERTIES = "org.freedesktop.DBus.Properties"
IFACE_INTROSPECTABLE = "org.freedesktop.DBus.Introspectable"

#: `RemoteDesktop.SelectDevices(types)` bits, from the org.freedesktop.portal.RemoteDesktop spec.
DEVICE_KEYBOARD = 1
DEVICE_POINTER = 2
DEVICE_TOUCHSCREEN = 4

#: `ScreenCast.SelectSources(types)` bits.
SOURCE_MONITOR = 1
SOURCE_WINDOW = 2
SOURCE_VIRTUAL = 4

#: `ScreenCast.SelectSources(cursor_mode)` values (an enum, 0, 1, 2).
CURSOR_HIDDEN = 0
CURSOR_EMBEDDED = 1
CURSOR_METADATA = 2

#: `AvailableCursorModes` property bits (a bitmask, 1, 2, 4 — not the enum above).
CURSOR_MODES_HIDDEN = 1
CURSOR_MODES_EMBEDDED = 2
CURSOR_MODES_METADATA = 4
CURSOR_MODES_NAMES = (
    (CURSOR_MODES_HIDDEN, "hidden"),
    (CURSOR_MODES_EMBEDDED, "embedded"),
    (CURSOR_MODES_METADATA, "metadata"),
)

#: `persist_mode` values: keep the permission across restarts and hand back a restore token.
PERSIST_NEVER = 0
PERSIST_TRANSIENT = 1
PERSIST_PERSISTENT = 2

#: `NotifyPointerAxisDiscrete(axis)` values.
AXIS_VERTICAL = 0
AXIS_HORIZONTAL = 1

#: Linux evdev button codes (04 §4.2.1); `Platform.pointer_button` speaks names, the portal
#: speaks these.
BTN_LEFT = 0x110
BTN_MIDDLE = 0x112
BTN_RIGHT = 0x111
BUTTON_CODES: dict[str, int] = {"left": BTN_LEFT, "middle": BTN_MIDDLE, "right": BTN_RIGHT}

#: `org.freedesktop.portal.Request.Response` codes.
RESPONSE_SUCCESS = 0
RESPONSE_CANCELLED = 1
RESPONSE_ENDED = 2
RESPONSE_NAMES = {
    RESPONSE_SUCCESS: "success",
    RESPONSE_CANCELLED: "cancelled",
    RESPONSE_ENDED: "ended",
}

#: How long to wait for one portal answer, in seconds. Consent dialogs are clicked by a human,
#: so this is generous; tests pass a small value.
REQUEST_TIMEOUT = 300.0

#: Name of the restore-token file inside the data directory (mode 600).
RESTORE_TOKEN_FILE_NAME = "portal-restore-token"

#: D-Bus signatures of every portal method this client calls. `a{sv}` marks the options dict,
#: which `PortalSession.call` fills in from its `options=` keyword; every other slot is a
#: positional argument. Checked against the live introspection of this machine's
#: `org.freedesktop.portal.Desktop` (xdg-desktop-portal with ScreenCast 5, RemoteDesktop 2):
#: `SelectDevices` there takes `(oa{sv})` — the device bitmask travels *inside* options as
#: `types`, the pre-v2 extra `u` argument is gone.
_SIGNATURES: dict[tuple[str, str], str] = {
    (IFACE_REGISTRY, "Register"): "sa{sv}",
    (IFACE_REMOTE_DESKTOP, "CreateSession"): "a{sv}",
    (IFACE_REMOTE_DESKTOP, "SelectDevices"): "oa{sv}",
    (IFACE_REMOTE_DESKTOP, "Start"): "osa{sv}",
    (IFACE_REMOTE_DESKTOP, "NotifyPointerMotionAbsolute"): "oa{sv}udd",
    (IFACE_REMOTE_DESKTOP, "NotifyPointerButton"): "oa{sv}iu",
    (IFACE_REMOTE_DESKTOP, "NotifyPointerAxisDiscrete"): "oa{sv}ui",
    (IFACE_REMOTE_DESKTOP, "NotifyKeyboardKeysym"): "oa{sv}iu",
    (IFACE_SCREEN_CAST, "CreateSession"): "a{sv}",
    (IFACE_SCREEN_CAST, "SelectSources"): "oa{sv}",
    (IFACE_SCREEN_CAST, "Start"): "osa{sv}",
    (IFACE_SCREEN_CAST, "OpenPipeWireRemote"): "oa{sv}",
    (IFACE_SESSION, "Close"): "",
    (IFACE_REQUEST, "Close"): "",
}

#: Methods that answer with a `Request` handle plus a later `Response` signal.
_REQUEST_METHODS = frozenset(
    {
        # CreateSession answers with a Request too: the session handle itself arrives in the
        # Response's results (``session_handle``), not in the method reply.
        (IFACE_REMOTE_DESKTOP, "CreateSession"),
        (IFACE_SCREEN_CAST, "CreateSession"),
        (IFACE_REMOTE_DESKTOP, "SelectDevices"),
        (IFACE_REMOTE_DESKTOP, "Start"),
        (IFACE_SCREEN_CAST, "SelectSources"),
        (IFACE_SCREEN_CAST, "Start"),
    }
)

OPTIONS_SIGNATURE = "a{sv}"


def _variant(value: Any) -> Any:
    """A results value, unwrapped from its D-Bus variant tuple when it still carries one."""
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
        return value[1]
    return value


class PortalError(RuntimeError):
    """Base class for everything that goes wrong on the portal side."""


class PortalUnavailable(PortalError):
    """The session bus or the portal service is not there at all."""


class PortalCallError(PortalError):
    """A D-Bus method call came back as an error reply."""

    def __init__(self, name: str, message: str = "") -> None:
        detail = f"{name}: {message}" if message else name
        super().__init__(detail)
        self.name = name
        self.message = message


class PortalResponseError(PortalError):
    """A Request/Response exchange came back with a non-zero response code."""

    def __init__(self, method: str, code: int, results: Mapping[str, Any] | None = None) -> None:
        reason = RESPONSE_NAMES.get(code, "unknown")
        super().__init__(f"{method}: the portal answered {code} ({reason})")
        self.method = method
        self.code = code
        self.results = dict(results or {})


# -- Restore token -----------------------------------------------------------------------


def restore_token_path() -> Path:
    """Where the restore token lives: the data directory, `portal-restore-token`."""
    return data_path(RESTORE_TOKEN_FILE_NAME)


def read_restore_token(path: Path | None = None) -> str | None:
    """The saved restore token, or None. A missing or unreadable file is not an error."""
    target = restore_token_path() if path is None else Path(path)
    try:
        token = target.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as error:
        log.warning("cannot read the portal restore token: %s", error)
        return None
    return token or None


def write_restore_token(token: str, path: Path | None = None) -> Path:
    """Save the restore token with mode 600 and return the path.

    The directory is created private (0700) when needed; an existing file is tightened to 600
    even if it was wider, because the token is a permission to capture the screen and inject
    input (06 §6.5).
    """
    target = restore_token_path() if path is None else Path(path)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, token.encode("utf-8"))
    finally:
        os.close(descriptor)
    os.chmod(target, 0o600)
    return target


def delete_restore_token(path: Path | None = None) -> bool:
    """Forget the restore token. True when a file was there and is now gone."""
    target = restore_token_path() if path is None else Path(path)
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise PortalError(f"cannot delete {target}: {error}") from error
    return True


# -- Values ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StreamGeometry:
    """One portal screen-cast stream, as DB-12 needs it next to the PipeWire fd.

    `width`/`height` are the stream's pixels as the portal reports them — for a MONITOR source
    that is the output's logical size, which is also what absolute pointer coordinates are
    relative to before the compositor applies the output scale (04 §4.2.3). `position` is the
    stream's origin in the monitor layout.
    """

    node_id: int
    width: int
    height: int
    position: tuple[int, int] = (0, 0)


@dataclass(frozen=True, slots=True)
class SignalEvent:
    """One D-Bus signal, as a `PortalTransport` delivers it."""

    path: str
    interface: str
    member: str
    body: tuple[Any, ...] = ()
    sender: str | None = None


class Subscription:
    """A live signal subscription: `next()` awaits the next match, `close()` stops it.

    The real transport wraps jeepney's queue, the fake transport hands out
    `QueueSubscription`s that a test fills with `push()`.
    """

    description = "subscription"

    async def next(self) -> SignalEvent:  # pragma: no cover - overridden
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def __enter__(self) -> Subscription:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False


class QueueSubscription(Subscription):
    """A subscription fed by hand: the fake transport and the tests push `SignalEvent`s."""

    def __init__(self, description: str = "queue") -> None:
        self.description = description
        self.queue: asyncio.Queue[SignalEvent] = asyncio.Queue()
        self.closed = False

    async def next(self) -> SignalEvent:
        return await self.queue.get()

    def push(self, event: SignalEvent) -> None:
        """Deliver one signal (dropped after `close`)."""
        if not self.closed:
            self.queue.put_nowait(event)

    def close(self) -> None:
        self.closed = True

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"QueueSubscription({self.description!r}, pending={self.queue.qsize()})"


def button_code(button: str) -> int:
    """The evdev code for a `Platform.pointer_button` name; ValueError for anything else."""
    try:
        return BUTTON_CODES[button]
    except KeyError:
        raise ValueError(
            f"button must be one of {tuple(BUTTON_CODES)}, not {button!r}"
        ) from None


def new_handle_token(prefix: str = "biflok") -> str:
    """A fresh `handle_token`: letters and digits only, as the portal's object paths require."""
    return f"{prefix}{secrets.token_hex(6)}"


# -- The D-Bus seam ----------------------------------------------------------------------


@runtime_checkable
class PortalTransport(Protocol):
    """Everything this module needs from the session bus (04 §4.2.1).

    `JeepneyTransport` implements it for real; tests implement it with a recorder, so the
    Request/Response wrapper, the session sequence and the input calls can all be verified
    without a bus and without a consent dialog.
    """

    unique_name: str | None

    async def call(
        self,
        path: str,
        interface: str,
        method: str,
        signature: str | None = None,
        body: tuple[Any, ...] = (),
    ) -> tuple[Any, ...]:
        """Call one method and return its reply body; a D-Bus error raises `PortalCallError`."""
        ...

    async def subscribe(
        self,
        *,
        interface: str | None = None,
        member: str | None = None,
        path: str | None = None,
        sender: str | None = None,
    ) -> Subscription:
        """Start receiving the signals matching this rule, ideally before the call that causes
        them."""
        ...

    async def close(self) -> None:
        """Drop every subscription and the connection."""
        ...


class JeepneyTransport:
    """`PortalTransport` over the real session bus.

    Nothing here connects to anything until `open()` is awaited, and no method is called
    automatically, so the message layer can be exercised with a fake router in the tests.
    """

    def __init__(self, router: Any, *, closer: Any = None) -> None:
        self._router = router
        self._closer = closer
        self._subscriptions: list[Subscription] = []

    @classmethod
    async def open(cls, bus: str = "SESSION") -> JeepneyTransport:
        """Connect and authenticate; `PortalUnavailable` when there is no bus to talk to."""
        manager = open_dbus_router(bus)
        try:
            router = await manager.__aenter__()
        except Exception as error:  # noqa: BLE001 - any connection failure is "no portal"
            raise PortalUnavailable(
                f"cannot open the {bus} bus ({error.__class__.__name__}: {error})"
            ) from error
        return cls(router, closer=lambda: manager.__aexit__(None, None, None))

    @property
    def unique_name(self) -> str | None:
        return getattr(self._router, "unique_name", None)

    async def call(
        self,
        path: str,
        interface: str,
        method: str,
        signature: str | None = None,
        body: tuple[Any, ...] = (),
    ) -> tuple[Any, ...]:
        address = DBusAddress(path, bus_name=PORTAL_BUS_NAME, interface=interface)
        message = new_method_call(address, method, signature, body)
        try:
            reply = await self._router.send_and_get_reply(message)
            return tuple(unwrap_msg(reply))
        except DBusErrorResponse as error:
            raise PortalCallError(error.name or "unknown", str(error)) from error

    async def subscribe(
        self,
        *,
        interface: str | None = None,
        member: str | None = None,
        path: str | None = None,
        sender: str | None = None,
    ) -> Subscription:
        rule = MatchRule(
            type="signal", interface=interface, member=member, path=path, sender=sender
        )
        subscription = _JeepneySubscription(self._router.filter(rule))
        self._subscriptions.append(subscription)
        return subscription

    async def close(self) -> None:
        for subscription in list(self._subscriptions):
            subscription.close()
        self._subscriptions.clear()
        closer, self._closer = self._closer, None
        if closer is not None:
            with contextlib.suppress(Exception):
                await closer()


class _JeepneySubscription(Subscription):
    """A jeepney filter handle, presented as a `Subscription` of `SignalEvent`s."""

    description = "jeepney"

    def __init__(self, handle: Any) -> None:
        self._handle = handle

    async def next(self) -> SignalEvent:
        return signal_event(await self._handle.queue.get())

    def close(self) -> None:
        with contextlib.suppress(KeyError):
            self._handle.close()


class FdJeepneyTransport:
    """`PortalTransport` over the session bus **with Unix fd passing**.

    jeepney's asyncio router cannot receive file descriptors, which `OpenPipeWireRemote` answers
    with; its threading router can (`enable_fds=True`). This transport drives that router from
    asyncio through worker threads, so the whole portal session — create, select, start, the
    PipeWire fd and the input calls — stays on one connection, as the portal requires.
    """

    def __init__(self, router: Any, *, closer: Any = None) -> None:
        self._router = router
        self._closer = closer
        self._subscriptions: list[_ThreadedSubscription] = []

    @classmethod
    async def open(cls, bus: str = "SESSION") -> FdJeepneyTransport:
        """Connect with fd passing on; `PortalUnavailable` when there is no bus to talk to."""
        from jeepney.io.threading import open_dbus_router as open_threaded_router

        def connect() -> tuple[Any, Any]:
            manager = open_threaded_router(bus, enable_fds=True)
            return manager, manager.__enter__()

        try:
            manager, router = await asyncio.to_thread(connect)
        except Exception as error:  # noqa: BLE001 - any connection failure is "no portal"
            raise PortalUnavailable(
                f"cannot open the {bus} bus ({error.__class__.__name__}: {error})"
            ) from error

        async def closer() -> None:
            await asyncio.to_thread(manager.__exit__, None, None, None)

        return cls(router, closer=closer)

    @property
    def unique_name(self) -> str | None:
        return getattr(self._router, "unique_name", None)

    async def call(
        self,
        path: str,
        interface: str,
        method: str,
        signature: str | None = None,
        body: tuple[Any, ...] = (),
    ) -> tuple[Any, ...]:
        address = DBusAddress(path, bus_name=PORTAL_BUS_NAME, interface=interface)
        message = new_method_call(address, method, signature, body)
        try:
            reply = await asyncio.to_thread(self._router.send_and_get_reply, message)
            return tuple(unwrap_msg(reply))
        except DBusErrorResponse as error:
            raise PortalCallError(error.name or "unknown", str(error)) from error

    async def subscribe(
        self,
        *,
        interface: str | None = None,
        member: str | None = None,
        path: str | None = None,
        sender: str | None = None,
    ) -> Subscription:
        rule = MatchRule(
            type="signal", interface=interface, member=member, path=path, sender=sender
        )
        subscription = _ThreadedSubscription(self._router.filter(rule, queue=queue.Queue()))
        self._subscriptions.append(subscription)
        return subscription

    async def close(self) -> None:
        for subscription in list(self._subscriptions):
            subscription.close()
        self._subscriptions.clear()
        closer, self._closer = self._closer, None
        if closer is not None:
            with contextlib.suppress(Exception):
                await closer()


class _ThreadedSubscription(Subscription):
    """A threading-router filter handle, read from asyncio through a worker thread."""

    description = "jeepney-threading"
    _CLOSED = object()

    def __init__(self, handle: Any) -> None:
        self._handle = handle

    async def next(self) -> SignalEvent:
        item = await asyncio.to_thread(self._handle.queue.get)
        if item is self._CLOSED:
            raise PortalError("the signal subscription was closed")
        return signal_event(item)

    def close(self) -> None:
        with contextlib.suppress(KeyError):
            self._handle.close()
        self._handle.queue.put_nowait(self._CLOSED)


def signal_event(message: Message) -> SignalEvent:
    """Turn one jeepney signal message into a `SignalEvent` (header fields and body only)."""
    fields = message.header.fields
    return SignalEvent(
        path=fields.get(HeaderFields.path, ""),
        interface=fields.get(HeaderFields.interface, ""),
        member=fields.get(HeaderFields.member, ""),
        body=tuple(message.body),
        sender=fields.get(HeaderFields.sender),
    )


# -- The combined session ----------------------------------------------------------------


class PortalSession:
    """One combined RemoteDesktop + ScreenCast session (04 §4.2.1).

    Open it with `await PortalSession.open(...)`; it then holds the session handle, the stream
    geometry, the cursor mode it asked for and the new restore token. Use it as an async
    context manager, or `await close()` yourself.
    """

    def __init__(self, transport: PortalTransport, *, app_id: str = DEFAULT_APP_ID) -> None:
        self._transport = transport
        self.app_id = app_id
        self.session_handle: str | None = None
        self.stream: StreamGeometry | None = None
        self.restore_token: str | None = None
        self.cursor_mode: int | None = None
        self.versions: dict[str, int] = {}
        self.registered_with_host = False
        #: Fires when the compositor ends the session (screen lock, the user stops sharing).
        self.closed: Signal[None] = Signal("portal_session_closed")
        self._watcher: asyncio.Task[None] | None = None

    # -- Opening -----------------------------------------------------------------------

    @classmethod
    async def open(
        cls,
        *,
        transport: PortalTransport,
        app_id: str = DEFAULT_APP_ID,
        restore_token: str | None = None,
        cursor_mode: int | None = None,
        device_types: int = DEVICE_KEYBOARD | DEVICE_POINTER,
        persist_mode: int = PERSIST_PERSISTENT,
        timeout: float | None = REQUEST_TIMEOUT,
    ) -> PortalSession:
        """Register, create the session, select devices and sources, start and read the stream.

        `cursor_mode` is explicit when given; otherwise EMBEDDED is requested when the portal
        reports it as available (the model has to see the pointer, 06 §6.1).
        """
        session = cls(transport, app_id=app_id)
        await session._open(
            restore_token=restore_token,
            cursor_mode=cursor_mode,
            device_types=device_types,
            persist_mode=persist_mode,
            timeout=timeout,
        )
        return session

    async def _open(
        self,
        *,
        restore_token: str | None,
        cursor_mode: int | None,
        device_types: int,
        persist_mode: int,
        timeout: float | None,
    ) -> None:
        xml = await self._introspect()
        if IFACE_REGISTRY in xml:
            try:
                await self._transport.call(
                    PORTAL_OBJECT_PATH, IFACE_REGISTRY, "Register", "sa{sv}", (self.app_id, {})
                )
            except PortalCallError as error:
                # xdg-desktop-portal resolves the app id through the installed .desktop file,
                # which packaging adds later (DB-23); until then this call fails with
                # "app info not found". The session itself works either way, so keep going.
                log.warning("could not register with the host portal registry: %s", error)
            else:
                self.registered_with_host = True
                log.info("registered with the host portal registry as %s", self.app_id)
        else:
            log.info("no host portal registry; the .desktop launch names our scope instead")

        for interface in (IFACE_REMOTE_DESKTOP, IFACE_SCREEN_CAST):
            version = await self.interface_version(interface)
            if version is None:
                raise PortalUnavailable(f"{interface} is not available on this desktop")
            self.versions[interface] = version
        log.info(
            "portal versions: RemoteDesktop %s, ScreenCast %s",
            self.versions[IFACE_REMOTE_DESKTOP],
            self.versions[IFACE_SCREEN_CAST],
        )

        created = await self.request(
            IFACE_REMOTE_DESKTOP,
            "CreateSession",
            options={
                "session_handle_token": ("s", new_handle_token("bifloksession")),
                "handle_token": ("s", new_handle_token("biflokcreate")),
            },
            timeout=timeout,
        )
        self.session_handle = _variant(created.get("session_handle"))
        if not self.session_handle:
            raise PortalError("the portal returned no session handle")
        log.info("portal session %s", self.session_handle)

        device_options: dict[str, Any] = {
            "types": ("u", device_types),
            "persist_mode": ("u", persist_mode),
        }
        if restore_token:
            device_options["restore_token"] = ("s", restore_token)
        await self.request(
            IFACE_REMOTE_DESKTOP,
            "SelectDevices",
            self.session_handle,
            options=device_options,
            timeout=timeout,
        )

        mode = cursor_mode if cursor_mode is not None else await self._default_cursor_mode()
        self.cursor_mode = mode
        # 04 §4.2.1 puts persist_mode/restore_token on SelectDevices only; the ScreenCast spec
        # also allows them here. If the live DB-05 spike shows a second launch re-prompting even
        # with a saved token, the next thing to try is sending the same two options to
        # SelectSources (they are ignored by portals that do not know them).
        source_options: dict[str, Any] = {
            "types": ("u", SOURCE_MONITOR),
            "multiple": ("b", False),
        }
        if mode is not None:
            source_options["cursor_mode"] = ("u", mode)
        await self.request(
            IFACE_SCREEN_CAST,
            "SelectSources",
            self.session_handle,
            options=source_options,
            timeout=timeout,
        )

        # RemoteDesktop.Start starts the screen cast of the same session, and answers with the
        # same results (streams, persist_mode, restore_token).
        results = await self.request(
            IFACE_REMOTE_DESKTOP, "Start", self.session_handle, "", timeout=timeout
        )
        self.stream = stream_from_results(results)
        token = variant_value(results, "restore_token")
        self.restore_token = token if isinstance(token, str) and token else None
        log.info(
            "portal stream: node %s, %sx%s at %s, cursor mode %s",
            self.stream.node_id,
            self.stream.width,
            self.stream.height,
            self.stream.position,
            mode,
        )
        self._watch_closed()

    # -- The Request/Response wrapper (the one place this dance exists) -----------------

    async def request(
        self,
        iface: str,
        method: str,
        *args: Any,
        options: Mapping[str, Any] | None = None,
        timeout: float | None = REQUEST_TIMEOUT,
    ) -> dict[str, Any]:
        """Call a Request/Response portal method once and return its results dict.

        Every portal method that shows UI returns a `Request` object path and sends the outcome
        later as `org.freedesktop.portal.Request.Response(u response, a{sv} results)`. This
        wrapper subscribes *before* the call, adds a fresh `handle_token`, waits for the
        Response that belongs to our handle and hands back the results. A non-zero response
        code (the user cancelled, the session ended) raises `PortalResponseError`; a silent
        portal raises `PortalError` after `timeout` seconds.
        """
        if (iface, method) not in _REQUEST_METHODS:
            raise PortalError(f"{iface}.{method} does not use the Request/Response pattern")
        call_options: dict[str, Any] = {"handle_token": ("s", new_handle_token())}
        call_options.update(options or {})
        signature, body = _build_call(iface, method, args, call_options)
        subscription = await self._transport.subscribe(interface=IFACE_REQUEST, member="Response")
        try:
            async with asyncio.timeout(timeout):
                reply = await self._transport.call(
                    PORTAL_OBJECT_PATH, iface, method, signature, body
                )
                handle = reply[0] if reply else None
                while True:
                    event = await subscription.next()
                    if handle is not None and event.path != handle:
                        log.debug("ignoring a Response for another request (%s)", event.path)
                        continue
                    code = int(event.body[0]) if event.body else RESPONSE_ENDED
                    results = variant_dict(event.body[1]) if len(event.body) > 1 else {}
                    if code == RESPONSE_SUCCESS:
                        return results
                    raise PortalResponseError(method, code, results)
        except TimeoutError as error:
            raise PortalError(
                f"{method}: the portal answered nothing within {timeout} seconds"
            ) from error
        finally:
            subscription.close()

    async def call(
        self,
        iface: str,
        method: str,
        *args: Any,
        options: Mapping[str, Any] | None = None,
        path: str = PORTAL_OBJECT_PATH,
    ) -> tuple[Any, ...]:
        """Call one plain portal method (no Request/Response pattern) and return its body."""
        signature, body = _build_call(iface, method, args, dict(options or {}))
        return await self._transport.call(path, iface, method, signature, body)

    # -- Interface information ---------------------------------------------------------

    async def _introspect(self) -> str:
        try:
            body = await self._transport.call(
                PORTAL_OBJECT_PATH, IFACE_INTROSPECTABLE, "Introspect"
            )
        except PortalCallError as error:
            raise PortalUnavailable(f"no xdg-desktop-portal on this session: {error}") from error
        return str(body[0]) if body else ""

    async def interface_property(self, interface: str, name: str) -> Any:
        """One property of a portal interface, unwrapped; None when it does not exist."""
        try:
            body = await self._transport.call(
                PORTAL_OBJECT_PATH, IFACE_PROPERTIES, "Get", "ss", (interface, name)
            )
        except PortalCallError:
            return None
        if not body:
            return None
        value = body[0]
        if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
            return value[1]
        return value

    async def interface_version(self, interface: str) -> int | None:
        """The interface's `version` property, or None."""
        value = await self.interface_property(interface, "version")
        return int(value) if isinstance(value, int) else None

    async def available_cursor_modes(self) -> int | None:
        """Bitmask of the cursor modes the portal supports (hidden|embedded|metadata)."""
        value = await self.interface_property(IFACE_SCREEN_CAST, "AvailableCursorModes")
        return int(value) if isinstance(value, int) else None

    async def _default_cursor_mode(self) -> int | None:
        """EMBEDDED when the compositor can draw the pointer into the stream, else nothing.

        Embedded is what the model needs (06 §6.1): with METADATA the pointer is *removed* from
        the frames and only reported out of band, which a v1 capture pipeline cannot read, so
        asking for METADATA would be worse than leaving the option out.
        """
        modes = await self.available_cursor_modes()
        if modes is not None:
            return CURSOR_EMBEDDED if modes & CURSOR_MODES_EMBEDDED else None
        version = self.versions.get(IFACE_SCREEN_CAST, 0)
        return CURSOR_EMBEDDED if version >= 2 else None

    # -- Capture -----------------------------------------------------------------------

    async def open_pipewire_remote(self, *, timeout: float | None = 3.0) -> int:
        """The DB-12 seam: a PipeWire fd for `self.stream`; the caller owns the descriptor.

        `OpenPipeWireRemote` answers with a Unix file descriptor carried as `SCM_RIGHTS`
        ancillary data, so the session must run on a transport that passes fds
        (`FdJeepneyTransport`); jeepney's asyncio router does not, and a second connection is
        refused (`AccessDenied: Invalid session`) because the session belongs to the bus name
        that created it. On a transport without fd passing the call never completes; it gets
        `timeout` seconds and then fails with a message saying why.
        """
        handle = self._require_session()
        try:
            async with asyncio.timeout(timeout):
                body = await self.call(IFACE_SCREEN_CAST, "OpenPipeWireRemote", handle)
        except TimeoutError:
            raise PortalError(
                "OpenPipeWireRemote did not answer: the D-Bus transport cannot receive the "
                "PipeWire file descriptor. Capture needs FdJeepneyTransport."
            ) from None
        descriptor = body[0] if body else None
        if descriptor is None:
            raise PortalError("the portal returned no PipeWire file descriptor")
        raw = descriptor.to_raw_fd() if hasattr(descriptor, "to_raw_fd") else descriptor
        return int(raw)

    # -- Input (04 §4.2.1) -------------------------------------------------------------

    async def notify_pointer_motion_absolute(
        self, x: float, y: float, *, node_id: int | None = None
    ) -> None:
        """Move the pointer to a stream coordinate (see the note on units in 04 §4.2.3)."""
        stream_node = node_id if node_id is not None else self._require_stream().node_id
        await self.call(
            IFACE_REMOTE_DESKTOP,
            "NotifyPointerMotionAbsolute",
            self._require_session(),
            int(stream_node),
            float(x),
            float(y),
        )

    async def notify_pointer_button(self, button: int, pressed: bool) -> None:
        """Press or release a pointer button by evdev code (`BUTTON_CODES`)."""
        await self.call(
            IFACE_REMOTE_DESKTOP,
            "NotifyPointerButton",
            self._require_session(),
            int(button),
            1 if pressed else 0,
        )

    async def notify_pointer_axis_discrete(self, axis: int, steps: int) -> None:
        """Turn the wheel: `axis` 0 is vertical (positive is down), 1 is horizontal."""
        await self.call(
            IFACE_REMOTE_DESKTOP,
            "NotifyPointerAxisDiscrete",
            self._require_session(),
            int(axis),
            int(steps),
        )

    async def notify_keyboard_keysym(self, keysym: int, pressed: bool) -> None:
        """Press or release a key by X11 keysym (04 §4.2.2)."""
        await self.call(
            IFACE_REMOTE_DESKTOP,
            "NotifyKeyboardKeysym",
            self._require_session(),
            int(keysym),
            1 if pressed else 0,
        )

    # -- Closing -----------------------------------------------------------------------

    async def close(self) -> None:
        """Close the portal session (which also ends the screen cast) and stop watching it."""
        watcher, self._watcher = self._watcher, None
        if watcher is not None:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
        handle, self.session_handle = self.session_handle, None
        self.stream = None
        if handle is None:
            return
        try:
            await self.call(IFACE_SESSION, "Close", path=handle)
        except PortalError as error:
            log.debug("closing the portal session failed: %s", error)

    async def __aenter__(self) -> PortalSession:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        await self.close()
        return False

    def _watch_closed(self) -> None:
        if self.session_handle is None:
            return
        self._watcher = asyncio.create_task(self._watch_session_closed(self.session_handle))

    async def _watch_session_closed(self, handle: str) -> None:
        try:
            subscription = await self._transport.subscribe(
                interface=IFACE_SESSION, member="Closed", path=handle
            )
        except PortalError as error:
            log.debug("cannot watch the portal session for closing: %s", error)
            return
        try:
            await subscription.next()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the bus may go away under us
            log.debug("stopped watching the portal session: %s", error)
            return
        finally:
            subscription.close()
        log.warning("the portal closed the session; capture and input are gone")
        self.stream = None
        self.closed.emit(None)

    def _require_session(self) -> str:
        if self.session_handle is None:
            raise PortalError("the portal session is not open")
        return self.session_handle

    def _require_stream(self) -> StreamGeometry:
        if self.stream is None:
            raise PortalError("the portal returned no screen-cast stream")
        return self.stream


# -- Helpers -----------------------------------------------------------------------------


def _build_call(
    iface: str, method: str, args: tuple[Any, ...], options: Mapping[str, Any]
) -> tuple[str, tuple[Any, ...]]:
    """Compose the D-Bus signature and body: positional args plus the options dict."""
    try:
        signature = _SIGNATURES[(iface, method)]
    except KeyError:
        raise PortalError(f"no D-Bus signature known for {iface}.{method}") from None
    tokens = signature_tokens(signature)
    slot = tokens.index(OPTIONS_SIGNATURE) if OPTIONS_SIGNATURE in tokens else None
    expected = len(tokens) - (1 if slot is not None else 0)
    if len(args) != expected:
        raise PortalError(f"{iface}.{method} takes {expected} arguments, got {len(args)}")
    if slot is None:
        if options:
            raise PortalError(f"{iface}.{method} takes no options")
        return signature, tuple(args)
    body = tuple(args[:slot]) + (dict(options),) + tuple(args[slot:])
    return signature, body


def signature_tokens(signature: str) -> list[str]:
    """Split a D-Bus signature into one token per argument (`a{sv}`, `(ii)`, `u`, ...)."""
    tokens: list[str] = []
    position = 0
    while position < len(signature):
        start = position
        character = signature[position]
        position += 1
        if character == "a":
            if position < len(signature) and signature[position] == "{":
                position = signature.index("}", position) + 1
            elif position < len(signature) and signature[position] == "(":
                position = signature.index(")", position) + 1
            else:
                position += 1
        elif character == "(":
            position = signature.index(")", position) + 1
        tokens.append(signature[start:position])
    return tokens


def variant_value(mapping: Mapping[str, Any] | None, key: str) -> Any:
    """Unwrap one entry of a D-Bus `a{sv}` dict.

    jeepney parses a variant as its `(signature, value)` pair and tests may hand in the bare
    value, so both shapes are accepted.
    """
    if not mapping or key not in mapping:
        return None
    value = mapping[key]
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
        return value[1]
    return value


def variant_dict(body: Any) -> dict[str, Any]:
    """A `a{sv}` argument as a plain dict (also when it arrives unwrapped)."""
    if isinstance(body, Mapping):
        return dict(body)
    return {}


def stream_from_results(results: Mapping[str, Any]) -> StreamGeometry:
    """Read the first stream out of `RemoteDesktop.Start`'s results (04 §4.2.1 step 3)."""
    streams = variant_value(results, "streams") or []
    if not streams:
        raise PortalError("the portal returned no screen-cast stream")
    node_id, properties = streams[0]
    size = variant_value(properties, "size")
    if not size or len(size) != 2:
        raise PortalError("the screen-cast stream has no size; coordinates cannot be mapped")
    position = variant_value(properties, "position") or (0, 0)
    return StreamGeometry(
        node_id=int(node_id),
        width=int(size[0]),
        height=int(size[1]),
        position=(int(position[0]), int(position[1])),
    )


__all__ = [
    "AXIS_HORIZONTAL",
    "AXIS_VERTICAL",
    "BUTTON_CODES",
    "BTN_LEFT",
    "BTN_MIDDLE",
    "BTN_RIGHT",
    "CURSOR_EMBEDDED",
    "CURSOR_HIDDEN",
    "CURSOR_METADATA",
    "CURSOR_MODES_EMBEDDED",
    "CURSOR_MODES_HIDDEN",
    "CURSOR_MODES_METADATA",
    "CURSOR_MODES_NAMES",
    "DEFAULT_APP_ID",
    "DEVICE_KEYBOARD",
    "DEVICE_POINTER",
    "DEVICE_TOUCHSCREEN",
    "IFACE_REGISTRY",
    "IFACE_REMOTE_DESKTOP",
    "IFACE_REQUEST",
    "IFACE_SCREEN_CAST",
    "IFACE_SESSION",
    "JeepneyTransport",
    "PERSIST_NEVER",
    "PERSIST_PERSISTENT",
    "PERSIST_TRANSIENT",
    "PORTAL_BUS_NAME",
    "PORTAL_OBJECT_PATH",
    "PortalCallError",
    "PortalError",
    "PortalResponseError",
    "PortalSession",
    "PortalTransport",
    "PortalUnavailable",
    "QueueSubscription",
    "REQUEST_TIMEOUT",
    "RESPONSE_CANCELLED",
    "RESPONSE_ENDED",
    "RESPONSE_NAMES",
    "RESPONSE_SUCCESS",
    "RESTORE_TOKEN_FILE_NAME",
    "SOURCE_MONITOR",
    "SOURCE_VIRTUAL",
    "SOURCE_WINDOW",
    "SignalEvent",
    "StreamGeometry",
    "Subscription",
    "button_code",
    "delete_restore_token",
    "new_handle_token",
    "read_restore_token",
    "restore_token_path",
    "signal_event",
    "signature_tokens",
    "stream_from_results",
    "variant_dict",
    "variant_value",
    "write_restore_token",
]
