"""The GlobalShortcuts portal session without a bus (04 §4.2.5, DB-15).

Nothing here opens a session bus or a consent dialog. `FakeTransport` implements the
`PortalTransport` seam from `platform/portal.py` and plays the compositor's side of
GlobalShortcuts: it records every call, answers the three methods with the shapes the portal
documents, and pushes `Activated` / `Deactivated` / `ShortcutsChanged` signals on demand. The
sink is the real `FakePlatform`, so what these tests assert is exactly what the app will see.

The live half of the ticket — the five shortcuts showing up in System Settings › Shortcuts
under "Desktop Bee" — needs a consent dialog and a human, so it is not covered here.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import pytest
from jeepney import HeaderFields, Parser
from jeepney.wrappers import DBusAddress, new_method_call

from biflok_desktop_bee import hotkeys as hotkeys_module
from biflok_desktop_bee.hotkeys import (
    SHORTCUTS,
    SIGNATURE_BIND_SHORTCUTS,
    SIGNATURE_LIST_SHORTCUTS,
    GlobalShortcuts,
    HotkeySink,
    Shortcut,
    parse_shortcuts,
    shortcut_payload,
)
from biflok_desktop_bee.platform.base import HOTKEYS
from biflok_desktop_bee.platform.fake import FakePlatform
from biflok_desktop_bee.platform.kde_wayland import KdeWaylandPlatform
from biflok_desktop_bee.platform.portal import (
    IFACE_PROPERTIES,
    IFACE_REQUEST,
    IFACE_SESSION,
    PORTAL_BUS_NAME,
    PORTAL_OBJECT_PATH,
    PortalCallError,
    PortalError,
    PortalUnavailable,
    QueueSubscription,
    SignalEvent,
)

IFACE_GLOBAL_SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
SESSION_HANDLE = "/org/freedesktop/portal/desktop/session/1_4242/biflokshortcuts1"

WAIT_TIMEOUT = 1.0


@dataclass(frozen=True)
class RecordedCall:
    """One D-Bus method call, as the fake transport received it."""

    path: str
    interface: str
    method: str
    signature: str | None
    body: tuple

    def __repr__(self) -> str:  # pragma: no cover - test failure aid
        return f"Call({self.interface}.{self.method}, {self.signature}, {self.body})"


class BreakableSubscription(QueueSubscription):
    """A subscription whose `next()` fails once `failure` is set, like a dropped bus."""

    def __init__(self, description: str = "queue") -> None:
        super().__init__(description)
        self.failure: Exception | None = None

    async def next(self) -> SignalEvent:
        if self.failure is not None:
            raise self.failure
        return await super().next()


class FakeTransport:
    """A `PortalTransport` that plays GlobalShortcuts and records what it was asked."""

    unique_name = ":1.4242"

    def __init__(self, *, version: int | None = 2) -> None:
        self.calls: list[RecordedCall] = []
        self.subscriptions: list[tuple[dict[str, str | None], BreakableSubscription]] = []
        self.closed = False
        self.version = version
        #: What ListShortcuts answers with; BindShortcuts sets it to what it was offered.
        self.bound: list[tuple[str, list]] | None = None
        self.response_code = 0
        self.silent = False
        self.failures: dict[tuple[str, str], PortalError] = {}
        self.request_counter = 0

    # -- PortalTransport ---------------------------------------------------------------

    async def call(
        self,
        path: str,
        interface: str,
        method: str,
        signature: str | None = None,
        body: tuple = (),
    ) -> tuple:
        self.calls.append(RecordedCall(path, interface, method, signature, body))
        failure = self.failures.get((interface, method))
        if failure is not None:
            raise failure
        if interface == IFACE_PROPERTIES:
            return self.property_reply(*body)
        if interface == IFACE_GLOBAL_SHORTCUTS:
            return self.global_shortcuts(method, body)
        if interface == IFACE_SESSION:
            return ()
        raise AssertionError(f"unexpected call {interface}.{method}")

    async def subscribe(
        self,
        *,
        interface: str | None = None,
        member: str | None = None,
        path: str | None = None,
        sender: str | None = None,
    ) -> BreakableSubscription:
        rule = {"interface": interface, "member": member, "path": path, "sender": sender}
        subscription = BreakableSubscription(f"{interface}.{member}")
        self.subscriptions.append((rule, subscription))
        return subscription

    async def close(self) -> None:
        self.closed = True

    # -- Script ------------------------------------------------------------------------

    def property_reply(self, interface: str, name: str) -> tuple:
        if interface == IFACE_GLOBAL_SHORTCUTS and name == "version" and self.version:
            return (("u", self.version),)
        raise PortalCallError("org.freedesktop.DBus.Error.UnknownInterface", interface)

    def global_shortcuts(self, method: str, body: tuple) -> tuple:
        if method == "CreateSession":
            # Live shape (16 Dec 2026): a request path; the session comes in the Response.
            return self.request_reply(method, {"session_handle": ("s", SESSION_HANDLE)}, code=0)
        if method == "BindShortcuts":
            self.bound = body[1]
            return self.request_reply(
                method, {"shortcuts": ("a(sa(sa{sv}))", self.bound)}
            )
        if method == "ListShortcuts":
            return self.request_reply(
                method, {"shortcuts": ("a(sa(sa{sv}))", self.bound or [])}
            )
        raise AssertionError(f"unexpected GlobalShortcuts.{method}")

    def request_reply(self, method: str, results: dict, code: int | None = None) -> tuple:
        self.request_counter += 1
        handle = f"/org/freedesktop/portal/desktop/request/1_4242/{method.lower()}1"
        if not self.silent:
            self.emit(
                SignalEvent(
                    path=handle,
                    interface=IFACE_REQUEST,
                    member="Response",
                    body=(self.response_code if code is None else code, results),
                )
            )
        return (handle,)

    # -- Signals -----------------------------------------------------------------------

    def emit(self, event: SignalEvent) -> None:
        for rule, subscription in self.subscriptions:
            if rule["interface"] not in (None, event.interface):
                continue
            if rule["member"] not in (None, event.member):
                continue
            if rule["path"] not in (None, event.path):
                continue
            subscription.push(event)

    def activate(self, shortcut_id: str, *, timestamp: int = 7) -> None:
        self.emit(
            SignalEvent(
                path=PORTAL_OBJECT_PATH,
                interface=IFACE_GLOBAL_SHORTCUTS,
                member="Activated",
                body=(SESSION_HANDLE, shortcut_id, timestamp, {}),
            )
        )

    def deactivate(self, shortcut_id: str, *, timestamp: int = 9) -> None:
        self.emit(
            SignalEvent(
                path=PORTAL_OBJECT_PATH,
                interface=IFACE_GLOBAL_SHORTCUTS,
                member="Deactivated",
                body=(SESSION_HANDLE, shortcut_id, timestamp, {}),
            )
        )

    def shortcuts_changed(self, entries: list[tuple[str, list]]) -> None:
        self.emit(
            SignalEvent(
                path=PORTAL_OBJECT_PATH,
                interface=IFACE_GLOBAL_SHORTCUTS,
                member="ShortcutsChanged",
                body=(SESSION_HANDLE, entries),
            )
        )

    def break_shortcuts_subscription(self) -> None:
        """Fail the shortcuts subscription's next `next()`, as a bus that went away would."""
        for rule, subscription in self.subscriptions:
            if rule["interface"] != IFACE_GLOBAL_SHORTCUTS:
                continue
            subscription.failure = PortalError("the session bus went away")
            subscription.push(
                SignalEvent(
                    path=PORTAL_OBJECT_PATH,
                    interface=IFACE_GLOBAL_SHORTCUTS,
                    member="Activated",
                    body=(SESSION_HANDLE, "dance", 11, {}),
                )
            )

    # -- Convenience for assertions ----------------------------------------------------

    def methods(self) -> list[str]:
        return [f"{call.interface}.{call.method}" for call in self.calls]

    def count(self, interface: str, method: str) -> int:
        return sum(
            1 for call in self.calls if call.interface == interface and call.method == method
        )

    def last(self, interface: str, method: str) -> RecordedCall:
        for call in reversed(self.calls):
            if call.interface == interface and call.method == method:
                return call
        raise AssertionError(f"no call to {interface}.{method} in {self.methods()}")


class OpenTransport(FakeTransport):
    """A transport that also pretends `JeepneyTransport.open()` built it."""

    opened: list[OpenTransport] = []

    @classmethod
    async def open(cls, bus: str = "SESSION") -> OpenTransport:
        transport = cls()
        OpenTransport.opened.append(transport)
        return transport


class NoBusTransport:
    """`JeepneyTransport` on a machine with no session bus."""

    @classmethod
    async def open(cls, bus: str = "SESSION") -> NoBusTransport:
        raise PortalUnavailable(f"cannot open the {bus} bus (no such file or directory)")


# -- Helpers -----------------------------------------------------------------------------


async def wait_for(predicate, *, timeout: float = WAIT_TIMEOUT) -> None:
    """Spin the event loop until `predicate()` is true; the listener task needs a turn."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError(f"condition was still false after {timeout}s")
        await asyncio.sleep(0.005)


def warnings_from(caplog) -> list[logging.LogRecord]:
    """The warnings this module logged (other loggers keep their own records)."""
    return [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name == "biflok_desktop_bee.hotkeys"
    ]


async def started(
    *, transport: FakeTransport | None = None, platform: FakePlatform | None = None
) -> tuple[GlobalShortcuts, FakePlatform, FakeTransport]:
    """A started `GlobalShortcuts` over a fake transport and a fake platform."""
    platform = platform or FakePlatform()
    transport = transport or FakeTransport()
    shortcuts = GlobalShortcuts(platform, transport=transport, request_timeout=1)
    assert await shortcuts.start() is True
    return shortcuts, platform, transport


# -- The table the plan fixes (04 §4.2.5) -------------------------------------------------


def test_the_shortcut_table_matches_the_plan_and_the_platform_ids():
    assert [shortcut.id for shortcut in SHORTCUTS] == [
        "overlay",
        "ask",
        "talk",
        "watch",
        "stop",
    ]
    assert {shortcut.id for shortcut in SHORTCUTS} == set(HOTKEYS)
    assert {shortcut.id: shortcut.trigger for shortcut in SHORTCUTS} == {
        "overlay": "LOGO+SHIFT+b",
        "ask": "LOGO+SHIFT+a",
        "talk": "LOGO+SHIFT+space",
        "watch": "LOGO+SHIFT+w",
        "stop": "LOGO+SHIFT+Escape",
    }


def test_both_platforms_are_hotkey_sinks():
    """The real platform is wired the same way as the fake, so `app.py` needs no special case."""
    assert isinstance(FakePlatform(), HotkeySink)
    assert isinstance(KdeWaylandPlatform(), HotkeySink)


def test_the_payload_is_the_dbus_struct_the_portal_declares():
    """`a(sa{sv})` with `description` and `preferred_trigger`, as this machine's portal wants."""
    assert shortcut_payload() == [
        (
            "overlay",
            {
                "description": ("s", "Show or hide the overlay"),
                "preferred_trigger": ("s", "LOGO+SHIFT+b"),
            },
        ),
        (
            "ask",
            {
                "description": ("s", "Show the overlay focused on the input box"),
                "preferred_trigger": ("s", "LOGO+SHIFT+a"),
            },
        ),
        (
            "talk",
            {
                "description": ("s", "Push to talk (hold: press records, release sends)"),
                "preferred_trigger": ("s", "LOGO+SHIFT+space"),
            },
        ),
        (
            "watch",
            {
                "description": ("s", "Start or stop watching the screen"),
                "preferred_trigger": ("s", "LOGO+SHIFT+w"),
            },
        ),
        (
            "stop",
            {
                "description": ("s", "STOP: cancel the turn and release keys and buttons"),
                "preferred_trigger": ("s", "LOGO+SHIFT+Escape"),
            },
        ),
    ]
    # A shortcut with no default trigger is offered without one, so the user picks it.
    assert shortcut_payload([Shortcut("overlay", "", "no trigger")]) == [
        ("overlay", {"description": ("s", "no trigger")})
    ]


def test_the_bind_call_marshals_into_the_signature_the_portal_declares():
    """A wrong shape fails here, before the bus: jeepney marshals exactly this signature."""
    address = DBusAddress(
        PORTAL_OBJECT_PATH, bus_name=PORTAL_BUS_NAME, interface=IFACE_GLOBAL_SHORTCUTS
    )
    message = new_method_call(
        address,
        "BindShortcuts",
        SIGNATURE_BIND_SHORTCUTS,
        (SESSION_HANDLE, shortcut_payload(), "", {"handle_token": ("s", "biflokabc123")}),
    )

    (parsed,) = Parser().feed(message.serialise(serial=1))

    assert parsed.header.fields[HeaderFields.signature] == SIGNATURE_BIND_SHORTCUTS
    assert parsed.body == (
        SESSION_HANDLE,
        shortcut_payload(),
        "",
        {"handle_token": ("s", "biflokabc123")},
    )


def test_parse_shortcuts_reads_the_portal_shape_and_tolerates_a_bare_string():
    entries = [
        ("overlay", {"description": ("s", "overlay"), "preferred_trigger": ("s", "LOGO+SHIFT+b")}),
        ("ask", {"preferred_trigger": "Ctrl+Alt+7"}),
        ("talk", {"description": ("s", "talk")}),
        ("watch", "Meta+W"),
        ("stop", {}),
        ("nonsense",),
    ]

    assert parse_shortcuts(entries) == {
        "overlay": ("LOGO+SHIFT+b",),
        "ask": ("Ctrl+Alt+7",),
        "talk": (),
        "watch": ("Meta+W",),
        "stop": (),
    }
    assert parse_shortcuts(None) == {}


def test_an_unknown_shortcut_id_is_refused_at_construction():
    with pytest.raises(ValueError, match="shortcut id must be one of"):
        GlobalShortcuts(FakePlatform(), shortcuts=[Shortcut("dance", "Meta+D", "dance")])


# -- Binding -----------------------------------------------------------------------------


async def test_start_binds_the_five_defaults_and_reads_them_back():
    shortcuts, _platform, transport = await started()

    bind = transport.last(IFACE_GLOBAL_SHORTCUTS, "BindShortcuts")
    assert bind.path == PORTAL_OBJECT_PATH
    assert bind.signature == SIGNATURE_BIND_SHORTCUTS
    session, payload, parent_window, options = bind.body
    assert session == SESSION_HANDLE
    assert parent_window == ""
    assert set(options) == {"handle_token"}
    assert payload == shortcut_payload()

    created = transport.last(IFACE_GLOBAL_SHORTCUTS, "CreateSession")
    assert created.signature == "a{sv}"
    token = created.body[0]["session_handle_token"]
    assert token[0] == "s" and token[1]

    assert transport.methods() == [
        f"{IFACE_PROPERTIES}.Get",
        f"{IFACE_GLOBAL_SHORTCUTS}.CreateSession",
        f"{IFACE_GLOBAL_SHORTCUTS}.BindShortcuts",
    ]
    # The bind answer is the trigger truth, not the request.
    assert shortcuts.triggers == {
        "overlay": ("LOGO+SHIFT+b",),
        "ask": ("LOGO+SHIFT+a",),
        "talk": ("LOGO+SHIFT+space",),
        "watch": ("LOGO+SHIFT+w",),
        "stop": ("LOGO+SHIFT+Escape",),
    }
    assert shortcuts.trigger_text("talk") == "LOGO+SHIFT+space"
    assert shortcuts.describe() == (
        "overlay=LOGO+SHIFT+b, ask=LOGO+SHIFT+a, talk=LOGO+SHIFT+space, "
        "watch=LOGO+SHIFT+w, stop=LOGO+SHIFT+Escape"
    )
    assert shortcuts.available is True
    assert shortcuts.tray_menu_only is False
    assert shortcuts.session_handle == SESSION_HANDLE

    await shortcuts.stop()


async def test_a_second_start_does_nothing():
    shortcuts, _platform, transport = await started()

    assert await shortcuts.start() is True

    assert transport.count(IFACE_GLOBAL_SHORTCUTS, "CreateSession") == 1
    assert transport.count(IFACE_GLOBAL_SHORTCUTS, "BindShortcuts") == 1
    await shortcuts.stop()


async def test_the_listener_subscribes_on_the_portal_path():
    """The portal emits shortcut signals from its own object path, with the session in body[0].

    Listening on the session's path (as the first build did) dropped every shortcut live.
    """
    shortcuts, _platform, transport = await started()

    rules = [rule for rule, _subscription in transport.subscriptions]
    assert {
        "interface": IFACE_GLOBAL_SHORTCUTS,
        "member": None,
        "path": PORTAL_OBJECT_PATH,
        "sender": None,
    } in rules
    # One Request/Response subscription each for CreateSession and BindShortcuts, closed again
    # once they answered, and exactly one listener subscription: no leak per call.
    response_subscriptions = [
        subscription
        for rule, subscription in transport.subscriptions
        if rule["interface"] == IFACE_REQUEST
    ]
    assert [subscription.closed for subscription in response_subscriptions] == [True, True]

    await shortcuts.stop()


# -- Signals reach the platform ---------------------------------------------------------


async def test_activated_is_emitted_on_the_platform_hotkey_signal():
    shortcuts, platform, transport = await started()
    activated: list[str] = []
    deactivated: list[str] = []
    platform.hotkey_activated.connect(activated.append)
    platform.hotkey_deactivated.connect(deactivated.append)

    transport.activate("overlay")
    await wait_for(lambda: activated == ["overlay"])

    assert deactivated == []
    await shortcuts.stop()


async def test_talk_gives_the_platform_a_press_and_a_release_in_order():
    shortcuts, platform, transport = await started()
    events: list[tuple[str, str]] = []
    platform.hotkey_activated.connect(lambda name: events.append(("press", name)))
    platform.hotkey_deactivated.connect(lambda name: events.append(("release", name)))

    transport.activate("talk")
    transport.deactivate("talk", timestamp=12)
    await wait_for(lambda: len(events) == 2)

    assert events == [("press", "talk"), ("release", "talk")]
    await shortcuts.stop()


async def test_an_unknown_shortcut_id_is_ignored():
    shortcuts, platform, transport = await started()
    activated: list[str] = []
    platform.hotkey_activated.connect(activated.append)

    transport.activate("dance")
    transport.activate("stop")
    await wait_for(lambda: activated == ["stop"])

    assert activated == ["stop"]
    await shortcuts.stop()


async def test_a_signal_for_another_session_is_ignored():
    shortcuts, platform, transport = await started()
    activated: list[str] = []
    platform.hotkey_activated.connect(activated.append)

    transport.emit(
        SignalEvent(
            path=PORTAL_OBJECT_PATH,
            interface=IFACE_GLOBAL_SHORTCUTS,
            member="Activated",
            body=("/org/freedesktop/portal/desktop/session/1_99/other", "overlay", 5, {}),
        )
    )
    transport.activate("stop")
    await wait_for(lambda: activated == ["stop"])

    assert activated == ["stop"]
    await shortcuts.stop()


def test_default_triggers_use_the_portal_syntax():
    """`Meta` is not a modifier the portal knows; it logged Unknown modifier and dropped it."""
    for shortcut in SHORTCUTS:
        assert "Meta" not in shortcut.trigger
        assert shortcut.trigger.startswith("LOGO+SHIFT+")


# -- Rebinding ---------------------------------------------------------------------------


async def test_list_shortcuts_reads_a_user_rebound_trigger_back():
    shortcuts, _platform, transport = await started()
    transport.bound = [
        ("overlay", {"description": ("s", "overlay"), "preferred_trigger": ("s", "Ctrl+Shift+O")}),
        ("ask", {"description": ("s", "ask"), "preferred_trigger": ("s", "LOGO+SHIFT+a")}),
        ("talk", {"description": ("s", "talk"), "preferred_trigger": ("s", "LOGO+SHIFT+space")}),
        ("watch", {"description": ("s", "watch")}),
        ("stop", {"description": ("s", "stop"), "preferred_trigger": ("s", "LOGO+SHIFT+Escape")}),
    ]

    triggers = await shortcuts.list_shortcuts()

    call = transport.last(IFACE_GLOBAL_SHORTCUTS, "ListShortcuts")
    assert call.signature == SIGNATURE_LIST_SHORTCUTS
    assert call.body[0] == SESSION_HANDLE
    assert triggers["overlay"] == ("Ctrl+Shift+O",)
    assert shortcuts.trigger_text("overlay") == "Ctrl+Shift+O"
    assert shortcuts.trigger_text("watch") == "unassigned"
    assert shortcuts.triggers == triggers
    await shortcuts.stop()


async def test_shortcuts_changed_keeps_the_trigger_table_current():
    shortcuts, _platform, transport = await started()

    transport.shortcuts_changed(
        [("overlay", {"preferred_trigger": ("s", "Ctrl+Alt+B")}), ("talk", {})]
    )
    await wait_for(lambda: shortcuts.triggers.get("overlay") == ("Ctrl+Alt+B",))

    assert shortcuts.trigger_text("talk") == "unassigned"

    await shortcuts.stop()


async def test_a_dropped_bus_stops_the_listener_without_crashing(caplog):
    shortcuts, platform, transport = await started()
    activated: list[str] = []
    platform.hotkey_activated.connect(activated.append)

    transport.activate("overlay")
    await wait_for(lambda: activated == ["overlay"])

    with caplog.at_level(logging.WARNING, logger="biflok_desktop_bee.hotkeys"):
        transport.break_shortcuts_subscription()
        await wait_for(lambda: shortcuts.available is False)

    assert shortcuts.tray_menu_only is True
    assert "listener stopped" in (shortcuts.fallback_reason or "")
    assert [record.getMessage() for record in warnings_from(caplog)] == [
        "global shortcuts stopped arriving (the session bus went away);"
        " the tray menu still works"
    ]
    assert activated == ["overlay"]
    await shortcuts.stop()


# -- Fallback when the portal is missing (04 §4.2.5) -------------------------------------


async def test_a_missing_interface_falls_back_to_the_tray_menu_with_one_warning(caplog):
    platform = FakePlatform()
    transport = FakeTransport(version=None)
    shortcuts = GlobalShortcuts(platform, transport=transport, request_timeout=1)

    with caplog.at_level(logging.WARNING, logger="biflok_desktop_bee.hotkeys"):
        assert await shortcuts.start() is False
        assert await shortcuts.start() is False

    assert shortcuts.available is False
    assert shortcuts.tray_menu_only is True
    assert "GlobalShortcuts" in (shortcuts.fallback_reason or "")
    assert transport.methods() == [f"{IFACE_PROPERTIES}.Get"]
    messages = [record.getMessage() for record in warnings_from(caplog)]
    assert len(messages) == 1
    assert "tray-menu-only mode" in messages[0]

    await shortcuts.stop()


async def test_no_session_bus_falls_back_without_raising(monkeypatch, caplog):
    monkeypatch.setattr(hotkeys_module, "JeepneyTransport", NoBusTransport)
    platform = FakePlatform()
    shortcuts = GlobalShortcuts(platform, request_timeout=1)

    with caplog.at_level(logging.WARNING, logger="biflok_desktop_bee.hotkeys"):
        assert await shortcuts.start() is False

    assert shortcuts.available is False
    assert shortcuts.tray_menu_only is True
    assert "cannot open the SESSION bus" in (shortcuts.fallback_reason or "")
    assert len(warnings_from(caplog)) == 1

    await shortcuts.stop()


async def test_a_cancelled_bind_dialog_falls_back_to_the_tray_menu(caplog):
    transport = FakeTransport()
    transport.response_code = 1  # org.freedesktop.portal.Response.CANCELLED
    shortcuts = GlobalShortcuts(FakePlatform(), transport=transport, request_timeout=1)

    with caplog.at_level(logging.WARNING, logger="biflok_desktop_bee.hotkeys"):
        assert await shortcuts.start() is False

    assert "cancelled" in (shortcuts.fallback_reason or "")
    assert len(warnings_from(caplog)) == 1
    # The session that was created is given back before the fallback.
    assert transport.last(IFACE_SESSION, "Close").path == SESSION_HANDLE
    assert shortcuts.session_handle is None

    await shortcuts.stop()


# -- Closing -----------------------------------------------------------------------------


async def test_stop_closes_the_portal_session_and_the_listener():
    shortcuts, _platform, transport = await started()

    await shortcuts.stop()

    close = transport.last(IFACE_SESSION, "Close")
    assert close.path == SESSION_HANDLE
    assert close.signature == ""
    assert close.body == ()
    assert shortcuts.session_handle is None
    assert shortcuts.triggers == {}
    assert shortcuts.available is False
    assert shortcuts.tray_menu_only is False
    # The caller's transport stays open: its owner closes it.
    assert transport.closed is False
    shortcuts_subscriptions = [
        subscription
        for rule, subscription in transport.subscriptions
        if rule["interface"] == IFACE_GLOBAL_SHORTCUTS
    ]
    assert [subscription.closed for subscription in shortcuts_subscriptions] == [True]

    # Stopping twice is a no-op, and a fresh start afterwards is possible again.
    await shortcuts.stop()
    assert transport.count(IFACE_SESSION, "Close") == 1


async def test_stop_closes_the_bus_connection_it_opened(monkeypatch):
    OpenTransport.opened = []
    monkeypatch.setattr(hotkeys_module, "JeepneyTransport", OpenTransport)
    shortcuts = GlobalShortcuts(FakePlatform(), request_timeout=1)

    assert await shortcuts.start() is True
    (transport,) = OpenTransport.opened
    assert transport.closed is False

    await shortcuts.stop()

    assert transport.closed is True
    assert transport.count(IFACE_SESSION, "Close") == 1


async def test_the_context_manager_starts_and_stops():
    transport = FakeTransport()
    platform = FakePlatform()

    async with GlobalShortcuts(platform, transport=transport, request_timeout=1) as shortcuts:
        assert shortcuts.available is True

    assert shortcuts.available is False
    assert transport.count(IFACE_SESSION, "Close") == 1
