"""Global shortcuts through the xdg-desktop-portal GlobalShortcuts interface (04 §4.2.5).

DB-15 owns the five shortcuts the plan settles:

=======  =====================  ========================================================
id       default trigger        action
=======  =====================  ========================================================
overlay  ``LOGO+SHIFT+b``       show/hide the overlay
ask      ``LOGO+SHIFT+a``       show the overlay focused on the input box
talk     ``LOGO+SHIFT+space``   push-to-talk: Activated records, Deactivated sends
watch    ``LOGO+SHIFT+w``       start/stop watching
stop     ``LOGO+SHIFT+Escape``  **STOP**: cancel the turn, release keys/buttons, pause input
=======  =====================  ========================================================

The compositor owns the bindings. `BindShortcuts` offers the defaults above, the user may
rebind any of them in System Settings › Shortcuts, and only the compositor knows what is bound
now — so `ListShortcuts` reads the truth back (`ShortcutsChanged` keeps it current) and the
Settings window can show the real triggers instead of the defaults.

Everything the rest of the app sees arrives on the platform's two signals
(`platform/base.py`): `hotkey_activated` and `hotkey_deactivated`. `talk` gets both, which is
what push-to-talk needs (04 §4.2.5, §4.6); an overlay tap gets only the press, which is
harmless because the app toggles on activation.

A desktop without the portal or without the interface is a supported configuration
(04 §4.2.5): `start()` then returns False, logs exactly one warning and the app runs in
tray-menu-only mode, where every action is still reachable from the tray menu. Nothing raises.

The bus side is `platform/portal.py`'s seam, never a second D-Bus client: `PortalTransport`'s
`call()` and `subscribe()` (a real `JeepneyTransport` on the session bus) plus the same helpers
that unwrap `a{sv}` variants. `PortalSession.request` is the original Request/Response wrapper;
it only serves the interfaces its module-level signature table knows, so `portal_request()`
below repeats that one sequence for GlobalShortcuts and adds nothing else. If `portal.py` ever
grows an additive way to register another interface, delete that function and call
`PortalSession.request` instead.

Data handling (06 §6.5): nothing here sees screen content, typed text, note text or tokens. The
log carries session object paths, the app id and trigger strings, which are the only things this
module knows.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .platform.base import HOTKEYS, Signal
from .platform.portal import (
    DEFAULT_APP_ID,
    IFACE_PROPERTIES,
    IFACE_REQUEST,
    IFACE_SESSION,
    PORTAL_OBJECT_PATH,
    REQUEST_TIMEOUT,
    RESPONSE_ENDED,
    RESPONSE_SUCCESS,
    JeepneyTransport,
    PortalError,
    PortalResponseError,
    PortalTransport,
    SignalEvent,
    Subscription,
    new_handle_token,
    variant_dict,
    variant_value,
)

log = logging.getLogger(__name__)

#: The portal interface this module speaks (04 §4.2.5). This machine has GlobalShortcuts v2.
IFACE_GLOBAL_SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"

#: D-Bus signatures of the three methods, taken from this machine's portal rather than from
#: memory. Read-only introspection of `org.freedesktop.portal.Desktop` on the session bus
#: (xdg-desktop-portal 1.21.1 with xdg-desktop-portal-kde 6.6.7, GlobalShortcuts version 2)
#: reports ``CreateSession(a{sv}) -> o``, ``BindShortcuts(o a(sa{sv}) s a{sv}) -> o`` and
#: ``ListShortcuts(o a{sv}) -> o``, and the per-shortcut vardicts carry ``description`` and
#: ``preferred_trigger``. `portal.py`'s table holds the RemoteDesktop/ScreenCast client's
#: methods only, so the GlobalShortcuts ones live here (signatures and nothing else).
SIGNATURE_CREATE_SESSION = "a{sv}"
SIGNATURE_BIND_SHORTCUTS = "oa(sa{sv})sa{sv}"
SIGNATURE_LIST_SHORTCUTS = "oa{sv}"

#: Lowest GlobalShortcuts version this module accepts. Version 1 has CreateSession,
#: BindShortcuts and the Activated/Deactivated signals, which is everything the shortcuts
#: themselves need; version 2 adds ListShortcuts and ShortcutsChanged, which the settings view
#: uses to read a rebind back. This machine reports 2 (desktop-bee-plan/PROGRESS.md), so the
#: version check only rejects a desktop without the interface at all.
MINIMUM_VERSION = 1


@dataclass(frozen=True, slots=True)
class Shortcut:
    """One global shortcut: the portal id, its default trigger and what it does."""

    id: str
    trigger: str
    label: str


#: The five shortcuts from 04 §4.2.5, in the plan's table order. The ids are `HOTKEYS` in
#: `platform/base.py`; `test_hotkeys.py` pins both. Triggers use the XDG shortcuts syntax the
#: portal parses (`LOGO+SHIFT+b`): the portal does not know a `Meta` modifier, logs
#: `Unknown modifier "Meta"` and drops it, so `Meta+Shift+B` used to bind as plain Shift+B.
SHORTCUTS: tuple[Shortcut, ...] = (
    Shortcut("overlay", "LOGO+SHIFT+b", "Show or hide the overlay"),
    Shortcut("ask", "LOGO+SHIFT+a", "Show the overlay focused on the input box"),
    Shortcut("talk", "LOGO+SHIFT+space", "Push to talk (hold: press records, release sends)"),
    Shortcut("watch", "LOGO+SHIFT+w", "Start or stop watching the screen"),
    Shortcut("stop", "LOGO+SHIFT+Escape", "STOP: cancel the turn and release keys and buttons"),
)


@runtime_checkable
class HotkeySink(Protocol):
    """Whatever receives the decoded shortcuts: the platform's two `Signal`s (04 §4.2).

    `FakePlatform` and `KdeWaylandPlatform` both match it, so the app wires shortcuts the same
    way on either and every test can use the fake.
    """

    hotkey_activated: Signal[str]
    hotkey_deactivated: Signal[str]


#: Keys the portal uses inside one shortcut's vardict: what the shortcut does, and the trigger
#: the user should get by default. The bind and list answers put the trigger that is bound now
#: in `preferred_trigger` as well; the other two names are accepted in case a portal spells it
#: differently, because this parses a reply from another process.
TRIGGER_KEYS = ("preferred_trigger", "trigger_description", "trigger")


def shortcut_payload(
    shortcuts: Sequence[Shortcut] = SHORTCUTS,
) -> list[tuple[str, dict[str, Any]]]:
    """The `a(sa{sv})` argument of `BindShortcuts` for these shortcuts.

    Each entry is `(id, {"description": ..., "preferred_trigger": ...})` — the shape this
    machine's portal declares. The trigger is a *preference*: the compositor offers it in its
    bind dialog and the user can change it later in System Settings › Shortcuts (04 §4.2.5).
    A shortcut with an empty trigger string is sent without `preferred_trigger`, so the user
    has to pick one.
    """
    payload: list[tuple[str, dict[str, Any]]] = []
    for shortcut in shortcuts:
        properties: dict[str, Any] = {"description": ("s", shortcut.label)}
        if shortcut.trigger:
            properties["preferred_trigger"] = ("s", shortcut.trigger)
        payload.append((shortcut.id, properties))
    return payload


def parse_shortcuts(entries: Any) -> dict[str, tuple[str, ...]]:
    """The `a(sa{sv})` the portal answers with → shortcut id → its trigger descriptions.

    An empty tuple means the compositor has no trigger for that id (the user cleared it, or its
    bind dialog was skipped), which the UI shows as "unassigned". Malformed entries are skipped
    rather than raising: this parses a reply from another process.
    """
    parsed: dict[str, tuple[str, ...]] = {}
    for entry in entries or ():
        try:
            shortcut_id, properties = entry
        except (TypeError, ValueError):
            continue
        if not isinstance(shortcut_id, str):
            continue
        text = _trigger_text(properties)
        parsed[shortcut_id] = (text,) if text else ()
    return parsed


def _trigger_text(properties: Any) -> str:
    """One shortcut's bound trigger: the vardict the portal sends, or a bare string in a fake."""
    if isinstance(properties, str):
        return properties
    if not isinstance(properties, Mapping):
        return ""
    for key in TRIGGER_KEYS:
        value = variant_value(properties, key)
        if isinstance(value, str) and value:
            return value
    return ""


async def portal_request(
    transport: PortalTransport,
    interface: str,
    method: str,
    signature: str,
    args: tuple[Any, ...],
    *,
    options: Mapping[str, Any] | None = None,
    timeout: float | None = REQUEST_TIMEOUT,
) -> dict[str, Any]:
    """Call one Request/Response portal method and return its results dict.

    The same six steps as `portal.PortalSession.request`: subscribe to
    `org.freedesktop.portal.Request.Response` *before* the call, add a fresh `handle_token`,
    keep the `Response` whose object path is our request handle, return the results of a
    successful one, raise `PortalResponseError` for a non-zero code (the user cancelled, the
    session ended) and `PortalError` when nothing arrives within `timeout`.

    It exists because `PortalSession.request` refuses any interface outside its module-level
    table, and DB-15 must not edit `portal.py`. `args` are the method's positional arguments
    before the options dict, which is always last for the methods used here.
    """
    call_options: dict[str, Any] = {"handle_token": ("s", new_handle_token())}
    call_options.update(options or {})
    subscription = await transport.subscribe(interface=IFACE_REQUEST, member="Response")
    try:
        async with asyncio.timeout(timeout):
            reply = await transport.call(
                PORTAL_OBJECT_PATH, interface, method, signature, tuple(args) + (call_options,)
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


class GlobalShortcuts:
    """The GlobalShortcuts portal session behind the five shortcuts (04 §4.2.5).

    `platform` receives the decoded shortcut ids on its `hotkey_activated` /
    `hotkey_deactivated` signals. Pass `transport=` to reuse an existing bus connection (the
    tests do); otherwise `start()` opens one and `stop()` closes it again.

    Typical use, from the Qt app::

        shortcuts = GlobalShortcuts(platform)
        if not await shortcuts.start():
            ...  # tray-menu-only mode; `fallback_reason` says why
        await shortcuts.stop()

    A second `start()` while it is running changes nothing and returns the current answer, so
    the app can call it from more than one place; `stop()` closes everything it holds and the
    object can be started again afterwards (which is how a retry works).
    """

    def __init__(
        self,
        platform: HotkeySink,
        *,
        transport: PortalTransport | None = None,
        app_id: str = DEFAULT_APP_ID,
        shortcuts: Sequence[Shortcut] = SHORTCUTS,
        request_timeout: float | None = REQUEST_TIMEOUT,
        parent_window: str = "",
    ) -> None:
        for shortcut in shortcuts:
            if shortcut.id not in HOTKEYS:
                raise ValueError(f"shortcut id must be one of {HOTKEYS}, not {shortcut.id!r}")
        self._platform = platform
        self._transport = transport
        self._transport_is_ours = False
        #: The app id the portal scopes the shortcuts to; packaging's `.desktop` file names it
        #: (DB-23) and `platform/portal.py` registers it with the host portal (DB-05).
        self.app_id = app_id
        self.shortcuts: tuple[Shortcut, ...] = tuple(shortcuts)
        self.request_timeout = request_timeout
        self.parent_window = parent_window
        self._ids = frozenset(shortcut.id for shortcut in self.shortcuts)
        #: The D-Bus object path of the shortcuts session, while one is open.
        self.session_handle: str | None = None
        #: The triggers the compositor reports, id → descriptions; empty when unassigned.
        self.triggers: dict[str, tuple[str, ...]] = {}
        #: True while the compositor is bound and its signals are being decoded.
        self.available = False
        #: Why the shortcuts are unavailable, in one phrase the UI can show; None while fine.
        self.fallback_reason: str | None = None
        self._subscription: Subscription | None = None
        self._listener: asyncio.Task[None] | None = None
        self._started = False
        self._warned = False

    # -- State -------------------------------------------------------------------------

    @property
    def tray_menu_only(self) -> bool:
        """True once the portal was unavailable: the tray menu is the only way in (04 §4.2.5)."""
        return self.fallback_reason is not None

    def trigger_text(self, shortcut_id: str) -> str:
        """The trigger(s) bound to one shortcut now, or ``unassigned``."""
        return " / ".join(self.triggers.get(shortcut_id, ())) or "unassigned"

    def describe(self) -> str:
        """The five shortcuts with their current triggers, one line (tray tooltip, log)."""
        return ", ".join(
            f"{shortcut.id}={self.trigger_text(shortcut.id)}" for shortcut in self.shortcuts
        )

    # -- Lifecycle ---------------------------------------------------------------------

    async def start(self) -> bool:
        """Create the session, bind the five shortcuts and start decoding the signals.

        Returns True when the compositor took the shortcuts, False when Desktop Bee has to run
        in tray-menu-only mode. A missing bus, portal or interface is that fallback, not an
        error: exactly one warning is logged, `fallback_reason` says what was missing, and
        `available` stays False (04 §4.2.5).
        """
        if self._started:
            return self.available
        self._started = True
        try:
            await self._connect()
            await self.create_session()
            await self.bind_shortcuts()
            await self._listen()
        except PortalError as error:
            await self._release()
            self._fall_back(str(error))
            return False
        except Exception:
            # A bug on our side must not leak the bus connection we opened.
            await self._release()
            raise
        self.available = True
        self.fallback_reason = None
        log.info("global shortcuts ready for %s: %s", self.app_id, self.describe())
        return True

    async def stop(self) -> None:
        """Close the shortcuts session and the bus connection this object opened.

        Safe to call twice, before `start()` and after a failed start: it only gives back what
        is actually held. The injected transport, if any, stays open — its owner closes it.
        """
        await self._release()
        self.available = False
        self._started = False
        self._warned = False

    async def __aenter__(self) -> GlobalShortcuts:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        await self.stop()
        return False

    # -- The portal calls (04 §4.2.5) ---------------------------------------------------

    async def create_session(self) -> str:
        """`GlobalShortcuts.CreateSession` → the session handle.

        Like `RemoteDesktop.CreateSession`, this is a Request/Response call: the method reply is
        a `/request/…` path, and the session handle arrives in the `Response` results under
        `session_handle` (proven live on 16 December 2026 — using the request path as the
        session made every later call fail with `AccessDenied: Invalid session`).
        """
        results = await portal_request(
            self._require_transport(),
            IFACE_GLOBAL_SHORTCUTS,
            "CreateSession",
            SIGNATURE_CREATE_SESSION,
            (),
            options={"session_handle_token": ("s", new_handle_token("biflokshortcuts"))},
            timeout=self.request_timeout,
        )
        handle = variant_value(results, "session_handle")
        if not isinstance(handle, str) or not handle:
            raise PortalError("the portal returned no session handle for the global shortcuts")
        self.session_handle = handle
        log.info("global shortcuts session %s", handle)
        return handle

    async def bind_shortcuts(
        self, shortcuts: Sequence[Shortcut] | None = None
    ) -> dict[str, tuple[str, ...]]:
        """`BindShortcuts(session, shortcuts, "", {})`: offer the triggers, read the answer back.

        The compositor shows its bind dialog (once; a re-bind for the same app does not ask
        again), then answers with the shortcuts it bound — the defaults for a fresh install,
        the user's triggers when it already had a binding. That answer is stored in
        `self.triggers`.
        """
        payload = shortcut_payload(self.shortcuts if shortcuts is None else shortcuts)
        results = await portal_request(
            self._require_transport(),
            IFACE_GLOBAL_SHORTCUTS,
            "BindShortcuts",
            SIGNATURE_BIND_SHORTCUTS,
            (self._require_session(), payload, self.parent_window),
            options={},
            timeout=self.request_timeout,
        )
        self.triggers = parse_shortcuts(variant_value(results, "shortcuts"))
        return self.triggers

    async def list_shortcuts(self) -> dict[str, tuple[str, ...]]:
        """`ListShortcuts`: what the compositor has bound now, after any rebind (04 §4.2.5).

        The Settings window calls this to show the current triggers instead of the defaults;
        the answer also refreshes `self.triggers` for the tray tooltip. `ListShortcuts` arrived
        with GlobalShortcuts v2, so a v1 portal raises `PortalCallError` here — the triggers
        from the bind answer are still in `self.triggers` then.
        """
        results = await portal_request(
            self._require_transport(),
            IFACE_GLOBAL_SHORTCUTS,
            "ListShortcuts",
            SIGNATURE_LIST_SHORTCUTS,
            (self._require_session(),),
            options={},
            timeout=self.request_timeout,
        )
        self.triggers = parse_shortcuts(variant_value(results, "shortcuts"))
        return self.triggers

    # -- Internals ---------------------------------------------------------------------

    async def _connect(self) -> None:
        """Open our own bus connection when we have none, and check the interface is there."""
        if self._transport is None:
            self._transport = await JeepneyTransport.open("SESSION")
            self._transport_is_ours = True
        version = await self.interface_version()
        if version is None:
            raise PortalError(
                f"this desktop does not offer {IFACE_GLOBAL_SHORTCUTS}"
                " (no GlobalShortcuts portal interface)"
            )
        if version < MINIMUM_VERSION:
            raise PortalError(
                f"{IFACE_GLOBAL_SHORTCUTS} version {version} is too old"
                f" (need {MINIMUM_VERSION} or newer)"
            )
        log.info("%s version %s", IFACE_GLOBAL_SHORTCUTS, version)

    async def interface_version(self) -> int | None:
        """The GlobalShortcuts `version` property, or None when the interface is missing."""
        try:
            body = await self._require_transport().call(
                PORTAL_OBJECT_PATH,
                IFACE_PROPERTIES,
                "Get",
                "ss",
                (IFACE_GLOBAL_SHORTCUTS, "version"),
            )
        except PortalError:
            return None
        if not body:
            return None
        # The reply is one variant; `variant_value` is the shared unwrapper for that shape.
        value = variant_value({"version": body[0]}, "version")
        return int(value) if isinstance(value, int) else None

    async def _listen(self) -> None:
        """Subscribe to Activated/Deactivated/ShortcutsChanged and start decoding them."""
        transport = self._require_transport()
        self._require_session()
        # The portal emits Activated/Deactivated/ShortcutsChanged from its own object path, with
        # the session handle as the first argument, not from the session's path. Listening on the
        # session path dropped every shortcut; `_handle_event` filters on `body[0]` instead.
        self._subscription = await transport.subscribe(
            interface=IFACE_GLOBAL_SHORTCUTS, path=PORTAL_OBJECT_PATH
        )
        self._listener = asyncio.create_task(self._decode())

    async def _decode(self) -> None:
        """Decode portal signals until cancelled or until the bus goes away."""
        subscription = self._subscription
        if subscription is None:  # pragma: no cover - only reachable through misuse
            return
        try:
            while True:
                self._handle_event(await subscription.next())
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the bus may go away under us
            self.available = False
            self.fallback_reason = f"the shortcuts listener stopped ({error})"
            log.warning(
                "global shortcuts stopped arriving (%s); the tray menu still works", error
            )

    def _handle_event(self, event: SignalEvent) -> None:
        """One portal signal → the platform's hooks, or a refreshed trigger table."""
        if not event.body or event.body[0] != self.session_handle:
            log.debug("ignoring %s for another session", event.member)
            return
        if event.member in ("Activated", "Deactivated"):
            shortcut_id = event.body[1] if len(event.body) > 1 else ""
            if shortcut_id not in self._ids:
                log.debug("ignoring %s for an unknown shortcut id %r", event.member, shortcut_id)
                return
            # Press and release both go through, in arrival order: `talk` needs the pair.
            if event.member == "Activated":
                self._platform.hotkey_activated.emit(shortcut_id)
            else:
                self._platform.hotkey_deactivated.emit(shortcut_id)
        elif event.member == "ShortcutsChanged":
            entries = event.body[1] if len(event.body) > 1 else ()
            self.triggers = parse_shortcuts(entries)
            log.info("the compositor rebound the shortcuts: %s", self.describe())

    async def _release(self) -> None:
        """Stop the listener, drop the subscription, close the session and our transport."""
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await listener
        subscription, self._subscription = self._subscription, None
        if subscription is not None:
            subscription.close()
        await self._close_session()
        if self._transport_is_ours and self._transport is not None:
            transport, self._transport = self._transport, None
            self._transport_is_ours = False
            await transport.close()

    async def _close_session(self) -> None:
        """`org.freedesktop.portal.Session.Close` on our handle, tolerating a dead bus."""
        handle, self.session_handle = self.session_handle, None
        self.triggers = {}
        if handle is None or self._transport is None:
            return
        try:
            await self._transport.call(handle, IFACE_SESSION, "Close", "", ())
        except PortalError as error:
            log.debug("closing the global shortcuts session failed: %s", error)

    def _fall_back(self, reason: str) -> None:
        """Enter tray-menu-only mode; one warning until `stop()` re-arms this object.

        Never raises: a desktop without the portal is a supported configuration (04 §4.2.5).
        """
        self.available = False
        self.fallback_reason = reason
        if self._warned:
            return
        self._warned = True
        log.warning(
            "global shortcuts are unavailable (%s): Desktop Bee runs in tray-menu-only mode;"
            " overlay, ask, talk, watch and stop stay reachable from the tray menu",
            reason,
        )

    def _require_transport(self) -> PortalTransport:
        if self._transport is None:
            raise PortalError("the global shortcuts have no bus connection")
        return self._transport

    def _require_session(self) -> str:
        if self.session_handle is None:
            raise PortalError("the global shortcuts session is not open")
        return self.session_handle


__all__ = [
    "IFACE_GLOBAL_SHORTCUTS",
    "MINIMUM_VERSION",
    "SHORTCUTS",
    "SIGNATURE_BIND_SHORTCUTS",
    "SIGNATURE_CREATE_SESSION",
    "SIGNATURE_LIST_SHORTCUTS",
    "TRIGGER_KEYS",
    "GlobalShortcuts",
    "HotkeySink",
    "Shortcut",
    "parse_shortcuts",
    "portal_request",
    "shortcut_payload",
]
