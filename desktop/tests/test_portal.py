"""The xdg-desktop-portal client, without a bus: the Request/Response wrapper, the combined
session sequence, the restore token file and the `--reset-portal` command (04 §4.2.1).

Nothing here opens a portal session or touches the session bus. `FakeTransport` implements the
`PortalTransport` seam and records every call, so the wrapper and the whole session sequence can
be verified offline; `FakeRouter` stands in for jeepney's router to check that the real
transport builds the D-Bus messages the portal expects.
"""

from __future__ import annotations

import asyncio
import stat

import pytest
from jeepney import HeaderFields, Message, MessageType
from jeepney.wrappers import DBusAddress, new_error, new_method_return, new_signal

from biflok_desktop_bee.__main__ import main
from biflok_desktop_bee.platform import portal
from biflok_desktop_bee.platform.base import BUTTONS
from biflok_desktop_bee.platform.portal import (
    BUTTON_CODES,
    IFACE_INTROSPECTABLE,
    IFACE_PROPERTIES,
    IFACE_REGISTRY,
    IFACE_REMOTE_DESKTOP,
    IFACE_REQUEST,
    IFACE_SCREEN_CAST,
    IFACE_SESSION,
    PORTAL_OBJECT_PATH,
    PortalCallError,
    PortalError,
    PortalResponseError,
    PortalSession,
    PortalTransport,
    PortalUnavailable,
    QueueSubscription,
    SignalEvent,
    StreamGeometry,
    button_code,
    delete_restore_token,
    read_restore_token,
    restore_token_path,
    signature_tokens,
    stream_from_results,
    variant_value,
    write_restore_token,
)

SESSION_HANDLE = "/org/freedesktop/portal/desktop/session/1_4242/bifloksession1"
STREAM_NODE = 42
STREAM_RESULTS = {
    "streams": ("a(ua{sv})", [(STREAM_NODE, {"size": ("(ii)", (1920, 1080)), "position": ("(ii)", (0, 0))})]),
    "persist_mode": ("u", 2),
    "restore_token": ("s", "portal-restore-token"),
}


class RecordedCall:
    """One D-Bus method call, as the fake transport received it."""

    __slots__ = ("body", "interface", "method", "path", "signature")

    def __init__(self, path: str, interface: str, method: str, signature: str | None, body: tuple):
        self.path = path
        self.interface = interface
        self.method = method
        self.signature = signature
        self.body = body

    def __repr__(self) -> str:  # pragma: no cover - test failure aid
        return f"Call({self.interface}.{self.method}, {self.signature}, {self.body})"


class FakeTransport:
    """A `PortalTransport` that answers from a script and records what it was asked."""

    unique_name = ":1.4242"

    def __init__(self) -> None:
        self.calls: list[RecordedCall] = []
        self.subscriptions: list[tuple[dict[str, str | None], QueueSubscription]] = []
        self.closed = False
        self.host_registry = True
        self.versions = {IFACE_REMOTE_DESKTOP: 2, IFACE_SCREEN_CAST: 5}
        self.cursor_modes: int | None = 7
        self.stream_results = dict(STREAM_RESULTS)
        self.silent = False
        self.noise = False
        self.response_code = 0
        self.failures: dict[tuple[str, str], PortalCallError] = {}
        self.pipewire_fd = 42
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
        if interface == IFACE_INTROSPECTABLE:
            return (self.introspection_xml(),)
        if interface == IFACE_PROPERTIES:
            return self.property_reply(*body)
        if interface == IFACE_REGISTRY:
            return ()
        if interface == IFACE_SESSION:
            return ()
        if interface == IFACE_REMOTE_DESKTOP:
            return self.remote_desktop(method)
        if interface == IFACE_SCREEN_CAST:
            return self.screen_cast(method)
        raise AssertionError(f"unexpected call {interface}.{method}")

    async def subscribe(
        self,
        *,
        interface: str | None = None,
        member: str | None = None,
        path: str | None = None,
        sender: str | None = None,
    ) -> QueueSubscription:
        rule = {"interface": interface, "member": member, "path": path, "sender": sender}
        subscription = QueueSubscription(f"{interface}.{member}")
        self.subscriptions.append((rule, subscription))
        return subscription

    async def close(self) -> None:
        self.closed = True

    # -- Script ------------------------------------------------------------------------

    def introspection_xml(self) -> str:
        interfaces = [IFACE_REMOTE_DESKTOP, IFACE_SCREEN_CAST]
        if self.host_registry:
            interfaces.append(IFACE_REGISTRY)
        return "<node>" + "".join(f'<interface name="{name}"/>' for name in interfaces) + "</node>"

    def property_reply(self, interface: str, name: str) -> tuple:
        if name == "version":
            version = self.versions.get(interface)
            if version is None:
                raise PortalCallError("org.freedesktop.DBus.Error.UnknownProperty", name)
            return (("u", version),)
        if name == "AvailableCursorModes":
            if self.cursor_modes is None:
                raise PortalCallError("org.freedesktop.DBus.Error.UnknownProperty", name)
            return (("u", self.cursor_modes),)
        raise PortalCallError("org.freedesktop.DBus.Error.UnknownProperty", name)

    def remote_desktop(self, method: str) -> tuple:
        if method == "CreateSession":
            # The portal answers CreateSession with a Request too; the session handle rides
            # in the Response results, exactly as the live portal does.
            return self.request_reply(method, {"session_handle": ("o", SESSION_HANDLE)})
        if method in {"SelectDevices", "Start"}:
            results = self.stream_results if method == "Start" else {}
            return self.request_reply(method, results)
        if method.startswith("Notify"):
            return ()
        raise AssertionError(f"unexpected RemoteDesktop.{method}")

    def screen_cast(self, method: str) -> tuple:
        if method == "SelectSources":
            return self.request_reply(method, {})
        if method == "OpenPipeWireRemote":
            return (self.pipewire_fd,)
        if method == "Start":
            return self.request_reply(method, self.stream_results)
        raise AssertionError(f"unexpected ScreenCast.{method}")

    def request_reply(self, method: str, results: dict, code: int | None = None) -> tuple:
        self.request_counter += 1
        handle = f"/org/freedesktop/portal/desktop/request/1_4242/{method.lower()}{self.request_counter}"
        if self.noise:
            self.emit(
                SignalEvent(
                    path="/org/freedesktop/portal/desktop/request/1_4242/someoneelse",
                    interface=IFACE_REQUEST,
                    member="Response",
                    body=(0, {"foreign": ("b", True)}),
                )
            )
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

    # -- Signals ----------------------------------------------------------------------

    def emit(self, event: SignalEvent) -> None:
        for rule, subscription in self.subscriptions:
            if rule["interface"] not in (None, event.interface):
                continue
            if rule["member"] not in (None, event.member):
                continue
            if rule["path"] not in (None, event.path):
                continue
            subscription.push(event)

    def emit_session_closed(self, handle: str = SESSION_HANDLE) -> None:
        self.emit(
            SignalEvent(path=handle, interface=IFACE_SESSION, member="Closed", body=())
        )

    # -- Convenience for assertions ----------------------------------------------------

    def methods(self) -> list[str]:
        return [f"{call.interface}.{call.method}" for call in self.calls]

    def last(self, interface: str, method: str) -> RecordedCall:
        for call in reversed(self.calls):
            if call.interface == interface and call.method == method:
                return call
        raise AssertionError(f"no call to {interface}.{method} in {self.methods()}")


# -- The transport seam ------------------------------------------------------------------


def test_the_fake_transport_implements_the_seam():
    assert isinstance(FakeTransport(), PortalTransport)


async def test_open_runs_the_whole_combined_session_sequence():
    fake = FakeTransport()

    session = await PortalSession.open(transport=fake, restore_token="old-token", timeout=1)

    assert fake.methods() == [
        "org.freedesktop.DBus.Introspectable.Introspect",
        f"{IFACE_REGISTRY}.Register",
        "org.freedesktop.DBus.Properties.Get",
        "org.freedesktop.DBus.Properties.Get",
        f"{IFACE_REMOTE_DESKTOP}.CreateSession",
        f"{IFACE_REMOTE_DESKTOP}.SelectDevices",
        "org.freedesktop.DBus.Properties.Get",  # AvailableCursorModes, before SelectSources
        f"{IFACE_SCREEN_CAST}.SelectSources",
        f"{IFACE_REMOTE_DESKTOP}.Start",
    ]
    assert session.registered_with_host is True
    assert session.versions == {IFACE_REMOTE_DESKTOP: 2, IFACE_SCREEN_CAST: 5}
    assert session.session_handle == SESSION_HANDLE
    assert session.stream == StreamGeometry(node_id=STREAM_NODE, width=1920, height=1080, position=(0, 0))
    assert session.restore_token == "portal-restore-token"
    await session.close()


async def test_select_devices_carries_the_device_mask_and_restore_token_in_options():
    fake = FakeTransport()

    session = await PortalSession.open(transport=fake, restore_token="old-token", timeout=1)

    call = fake.last(IFACE_REMOTE_DESKTOP, "SelectDevices")
    assert call.path == PORTAL_OBJECT_PATH
    assert call.signature == "oa{sv}"
    assert call.body[0] == SESSION_HANDLE
    options = call.body[1]
    assert options["types"] == ("u", portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER)
    assert options["persist_mode"] == ("u", portal.PERSIST_PERSISTENT)
    assert options["restore_token"] == ("s", "old-token")
    assert options["handle_token"][0] == "s"
    assert options["handle_token"][1].startswith("biflok")
    await session.close()


async def test_select_sources_asks_for_one_monitor_with_an_embedded_cursor():
    fake = FakeTransport()

    session = await PortalSession.open(transport=fake, timeout=1)

    options = fake.last(IFACE_SCREEN_CAST, "SelectSources").body[1]
    assert options["types"] == ("u", portal.SOURCE_MONITOR)
    assert options["multiple"] == ("b", False)
    assert options["cursor_mode"] == ("u", portal.CURSOR_EMBEDDED)
    assert session.cursor_mode == portal.CURSOR_EMBEDDED
    # No saved token: the option must not be sent at all.
    assert "restore_token" not in fake.last(IFACE_REMOTE_DESKTOP, "SelectDevices").body[1]
    await session.close()


async def test_cursor_mode_is_left_out_when_the_portal_only_offers_hidden():
    fake = FakeTransport()
    fake.cursor_modes = 1

    session = await PortalSession.open(transport=fake, timeout=1)

    options = fake.last(IFACE_SCREEN_CAST, "SelectSources").body[1]
    assert "cursor_mode" not in options
    assert session.cursor_mode is None
    await session.close()


async def test_cursor_mode_falls_back_to_the_version_when_the_property_is_missing():
    fake = FakeTransport()
    fake.cursor_modes = None

    session = await PortalSession.open(transport=fake, timeout=1)

    assert session.cursor_mode == portal.CURSOR_EMBEDDED
    await session.close()


async def test_an_explicit_cursor_mode_wins():
    fake = FakeTransport()

    session = await PortalSession.open(transport=fake, cursor_mode=portal.CURSOR_METADATA, timeout=1)

    assert session.cursor_mode == portal.CURSOR_METADATA
    assert fake.last(IFACE_SCREEN_CAST, "SelectSources").body[1]["cursor_mode"] == ("u", 2)
    await session.close()


async def test_the_host_registry_is_skipped_when_the_interface_is_absent():
    fake = FakeTransport()
    fake.host_registry = False

    session = await PortalSession.open(transport=fake, timeout=1)

    assert session.registered_with_host is False
    assert f"{IFACE_REGISTRY}.Register" not in fake.methods()
    await session.close()


async def test_a_failing_host_registration_does_not_stop_the_session():
    # On a machine where our .desktop file is not installed yet, xdg-desktop-portal answers
    # Registry.Register with "app info not found"; the session must still open (DB-23 packages
    # the .desktop file).
    fake = FakeTransport()
    fake.failures[(IFACE_REGISTRY, "Register")] = PortalCallError(
        "org.freedesktop.portal.Error.Failed", "Could not register app ID: App info not found"
    )

    session = await PortalSession.open(transport=fake, timeout=1)

    assert session.registered_with_host is False
    assert session.session_handle == SESSION_HANDLE
    assert session.stream is not None
    await session.close()


async def test_a_portal_without_remote_desktop_is_reported_as_unavailable():
    fake = FakeTransport()
    fake.versions = {IFACE_SCREEN_CAST: 5}

    with pytest.raises(PortalUnavailable, match="RemoteDesktop"):
        await PortalSession.open(transport=fake, timeout=1)


# -- The Request/Response wrapper --------------------------------------------------------


async def test_request_wrapper_returns_the_response_results():
    fake = FakeTransport()
    session = PortalSession(fake)

    results = await session.request(
        IFACE_REMOTE_DESKTOP, "Start", SESSION_HANDLE, "", timeout=1
    )

    assert results["streams"] == STREAM_RESULTS["streams"]
    call = fake.last(IFACE_REMOTE_DESKTOP, "Start")
    assert call.signature == "osa{sv}"
    assert call.body[0] == SESSION_HANDLE
    assert call.body[1] == ""
    assert call.body[2]["handle_token"][1].startswith("biflok")
    # The Response subscription is closed again, whatever happened.
    assert all(subscription.closed for _, subscription in fake.subscriptions)


async def test_request_wrapper_inserts_options_where_the_method_expects_them():
    fake = FakeTransport()
    session = PortalSession(fake)

    await session.request(
        IFACE_REMOTE_DESKTOP,
        "SelectDevices",
        SESSION_HANDLE,
        options={"types": ("u", 3)},
        timeout=1,
    )

    call = fake.last(IFACE_REMOTE_DESKTOP, "SelectDevices")
    # SelectDevices is (session, options) on this portal: options go second, not last.
    assert call.signature == "oa{sv}"
    assert call.body[0] == SESSION_HANDLE
    assert call.body[1]["types"] == ("u", 3)
    assert call.body[1]["handle_token"][0] == "s"


async def test_request_wrapper_ignores_responses_for_other_requests():
    fake = FakeTransport()
    fake.noise = True
    session = PortalSession(fake)

    results = await session.request(IFACE_SCREEN_CAST, "SelectSources", SESSION_HANDLE, timeout=1)

    assert results == {}
    assert "foreign" not in results


async def test_a_cancelled_response_raises_and_keeps_the_code():
    fake = FakeTransport()
    fake.response_code = portal.RESPONSE_CANCELLED
    session = PortalSession(fake)

    with pytest.raises(PortalResponseError) as caught:
        await session.request(IFACE_SCREEN_CAST, "SelectSources", SESSION_HANDLE, timeout=1)

    assert caught.value.code == portal.RESPONSE_CANCELLED
    assert "cancelled" in str(caught.value)
    assert all(subscription.closed for _, subscription in fake.subscriptions)


async def test_a_silent_portal_times_out_with_a_portal_error():
    fake = FakeTransport()
    fake.silent = True
    session = PortalSession(fake)

    with pytest.raises(PortalError) as caught:
        await session.request(IFACE_SCREEN_CAST, "SelectSources", SESSION_HANDLE, timeout=0.05)

    assert "answered nothing" in str(caught.value)
    assert all(subscription.closed for _, subscription in fake.subscriptions)


async def test_request_rejects_methods_that_do_not_use_the_request_pattern():
    session = PortalSession(FakeTransport())

    with pytest.raises(PortalError):
        await session.request(IFACE_SCREEN_CAST, "OpenPipeWireRemote", SESSION_HANDLE)


async def test_call_checks_the_argument_count():
    session = PortalSession(FakeTransport())

    with pytest.raises(PortalError):
        await session.call(IFACE_REMOTE_DESKTOP, "NotifyPointerButton", SESSION_HANDLE, 272)


def test_signature_tokens_splits_arrays_structs_and_variants():
    assert signature_tokens("oa{sv}udd") == ["o", "a{sv}", "u", "d", "d"]
    assert signature_tokens("") == []
    assert signature_tokens("a(ua{sv})") == ["a(ua{sv})"]
    assert signature_tokens("sa{sv}as") == ["s", "a{sv}", "as"]


def test_variant_value_accepts_both_the_wire_shape_and_a_bare_value():
    assert variant_value({"size": ("(ii)", (1920, 1080))}, "size") == (1920, 1080)
    assert variant_value({"size": (1920, 1080)}, "size") == (1920, 1080)
    assert variant_value({}, "size") is None
    assert variant_value(None, "size") is None


def test_a_stream_without_a_size_is_an_error():
    with pytest.raises(PortalError):
        stream_from_results({"streams": ("a(ua{sv})", [(7, {})])})
    with pytest.raises(PortalError):
        stream_from_results({})


# -- Input methods -----------------------------------------------------------------------


async def test_the_four_input_methods_use_the_documented_signatures():
    fake = FakeTransport()
    session = PortalSession(fake)
    session.session_handle = SESSION_HANDLE
    session.stream = StreamGeometry(node_id=STREAM_NODE, width=1920, height=1080)

    await session.notify_pointer_motion_absolute(1920.0, 1080.0)
    await session.notify_pointer_button(button_code("left"), True)
    await session.notify_pointer_axis_discrete(portal.AXIS_VERTICAL, 3)
    await session.notify_keyboard_keysym(0x100, False)

    motion = fake.last(IFACE_REMOTE_DESKTOP, "NotifyPointerMotionAbsolute")
    assert motion.signature == "oa{sv}udd"
    assert motion.body == (SESSION_HANDLE, {}, STREAM_NODE, 1920.0, 1080.0)

    button = fake.last(IFACE_REMOTE_DESKTOP, "NotifyPointerButton")
    assert button.signature == "oa{sv}iu"
    assert button.body == (SESSION_HANDLE, {}, 0x110, 1)

    axis = fake.last(IFACE_REMOTE_DESKTOP, "NotifyPointerAxisDiscrete")
    assert axis.signature == "oa{sv}ui"
    assert axis.body == (SESSION_HANDLE, {}, portal.AXIS_VERTICAL, 3)

    keysym = fake.last(IFACE_REMOTE_DESKTOP, "NotifyKeyboardKeysym")
    assert keysym.signature == "oa{sv}iu"
    assert keysym.body == (SESSION_HANDLE, {}, 0x100, 0)


async def test_input_before_a_session_is_a_portal_error():
    session = PortalSession(FakeTransport())

    with pytest.raises(PortalError):
        await session.notify_keyboard_keysym(0x61, True)


def test_evdev_button_codes_match_linuxt_input_h_and_the_platform_buttons():
    assert BUTTON_CODES == {"left": 0x110, "middle": 0x112, "right": 0x111}
    assert set(BUTTONS) == set(BUTTON_CODES)
    assert button_code("left") == 0x110
    assert button_code("middle") == 0x112
    assert button_code("right") == 0x111
    with pytest.raises(ValueError):
        button_code("back")


# -- Session lifecycle -------------------------------------------------------------------


async def test_open_pipewire_remote_returns_the_descriptor():
    fake = FakeTransport()
    session = await PortalSession.open(transport=fake, timeout=1)

    descriptor = await session.open_pipewire_remote()

    assert descriptor == fake.pipewire_fd
    call = fake.last(IFACE_SCREEN_CAST, "OpenPipeWireRemote")
    assert call.body == (SESSION_HANDLE, {})
    await session.close()


async def test_the_pipewire_descriptor_fails_loudly_instead_of_hanging():
    """On a transport without fd passing the call gives up and says so.

    jeepney's asyncio router never unwraps the fd reply (notes/DB-05-calibration.md): without
    the timeout the whole app would wait for a message that can never be unwrapped.
    """
    class StalledDescriptor(FakeTransport):
        """The live shape: the portal answers, but the reply waits for an fd nobody can read."""

        async def call(self, path, interface, method, signature=None, body=()):
            if method == "OpenPipeWireRemote":
                await asyncio.Event().wait()  # never completes, as jeepney never unwraps it
            return await super().call(path, interface, method, signature, body)

    fake = StalledDescriptor()
    session = PortalSession(fake)
    session.session_handle = SESSION_HANDLE
    session.stream = portal.StreamGeometry(node_id=STREAM_NODE, width=1920, height=1080)

    started = asyncio.get_running_loop().time()
    with pytest.raises(portal.PortalError) as failure:
        await session.open_pipewire_remote(timeout=0.2)
    assert asyncio.get_running_loop().time() - started < 2.0
    assert "cannot receive the PipeWire file descriptor" in str(failure.value)


async def test_the_session_closed_signal_fires_when_the_portal_ends_it():
    fake = FakeTransport()
    session = await PortalSession.open(transport=fake, timeout=1)
    seen: list[None] = []
    session.closed.connect(seen.append)

    await asyncio.sleep(0)  # let the Session.Closed watcher subscribe first
    fake.emit_session_closed()
    await asyncio.sleep(0)

    assert seen == [None]
    assert session.stream is None
    await session.close()


async def test_close_closes_the_portal_session_and_stops_the_watcher():
    fake = FakeTransport()
    session = await PortalSession.open(transport=fake, timeout=1)

    await session.close()

    call = fake.last(IFACE_SESSION, "Close")
    assert call.path == SESSION_HANDLE
    assert call.signature == ""
    assert session.session_handle is None
    assert session.stream is None
    assert all(subscription.closed for _, subscription in fake.subscriptions)


# -- The real transport's message layer, against a fake router ---------------------------


class FakeFilterHandle:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[Message] = asyncio.Queue()
        self.closed = False
        self.rule = None

    def close(self) -> None:
        self.closed = True


class FakeRouter:
    """Stands in for jeepney's `DBusRouter`: no socket, just recorded messages."""

    unique_name = ":1.4242"

    def __init__(self, replies: list[tuple[str | None, tuple] | str] | None = None) -> None:
        self.sent: list[Message] = []
        self.replies = list(replies or [])
        self.handles: list[FakeFilterHandle] = []

    async def send_and_get_reply(self, message: Message) -> Message:
        self.sent.append(message)
        reply = self.replies.pop(0) if self.replies else ("", ())
        if isinstance(reply, str):  # an error reply name
            return new_error(message, reply)
        signature, body = reply
        return new_method_return(message, signature, body)

    def filter(self, rule) -> FakeFilterHandle:
        handle = FakeFilterHandle()
        handle.rule = rule
        self.handles.append(handle)
        return handle


async def test_jeepney_transport_builds_the_method_call_the_portal_expects():
    router = FakeRouter([("o", (SESSION_HANDLE,))])
    transport = portal.JeepneyTransport(router)

    body = await transport.call(
        PORTAL_OBJECT_PATH,
        IFACE_REMOTE_DESKTOP,
        "CreateSession",
        "a{sv}",
        ({"session_handle_token": ("s", "bifloksession1")},),
    )

    assert body == (SESSION_HANDLE,)
    sent = router.sent[0]
    assert sent.header.message_type is MessageType.method_call
    fields = sent.header.fields
    assert fields[HeaderFields.path] == PORTAL_OBJECT_PATH
    assert fields[HeaderFields.interface] == IFACE_REMOTE_DESKTOP
    assert fields[HeaderFields.member] == "CreateSession"
    assert fields[HeaderFields.destination] == portal.PORTAL_BUS_NAME
    assert fields[HeaderFields.signature] == "a{sv}"
    assert sent.body == ({"session_handle_token": ("s", "bifloksession1")},)


async def test_an_error_reply_becomes_a_portal_call_error():
    router = FakeRouter(["org.freedesktop.portal.Error.Failed"])
    transport = portal.JeepneyTransport(router)

    with pytest.raises(PortalCallError) as caught:
        await transport.call(PORTAL_OBJECT_PATH, IFACE_SCREEN_CAST, "Start", "osa{sv}", ("s", "", {}))

    assert caught.value.name == "org.freedesktop.portal.Error.Failed"


async def test_jeepney_subscriptions_deliver_signal_events():
    router = FakeRouter()
    transport = portal.JeepneyTransport(router)

    subscription = await transport.subscribe(interface=IFACE_REQUEST, member="Response")
    router.handles[0].queue.put_nowait(
        new_signal(
            DBusAddress("/org/freedesktop/portal/desktop/request/1_4242/t", interface=IFACE_REQUEST),
            "Response",
            "ua{sv}",
            (0, {"token": ("s", "abc")}),
        )
    )
    event = await subscription.next()

    assert event.interface == IFACE_REQUEST
    assert event.member == "Response"
    assert event.path == "/org/freedesktop/portal/desktop/request/1_4242/t"
    assert event.body == (0, {"token": ("s", "abc")})
    rule = router.handles[0].rule
    assert rule.matches is not None  # a jeepney MatchRule, not a raw string
    subscription.close()
    assert router.handles[0].closed is True


async def test_jeepney_transport_reports_a_missing_bus_as_unavailable(monkeypatch, tmp_path):
    # A bus address that cannot be connected to: nothing is ever sent.
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/no-such-socket")

    with pytest.raises(PortalUnavailable):
        await portal.JeepneyTransport.open("SESSION")


# -- Restore token file ------------------------------------------------------------------


def test_the_restore_token_lives_in_the_data_directory():
    assert restore_token_path().name == portal.RESTORE_TOKEN_FILE_NAME
    assert restore_token_path().parent.name == "data"  # the conftest's temporary data dir


def test_the_restore_token_is_written_mode_600_and_read_back():
    path = write_restore_token("token-value")

    assert path == restore_token_path()
    assert restat_mode(path) == 0o600
    assert read_restore_token() == "token-value"


def test_writing_tightens_a_pre_existing_world_readable_file(tmp_path):
    target = tmp_path / "token"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)

    write_restore_token("new", target)

    assert restat_mode(target) == 0o600
    assert target.read_text(encoding="utf-8") == "new"


def test_reading_a_missing_or_empty_token_gives_none(tmp_path):
    assert read_restore_token(tmp_path / "nope") is None
    empty = tmp_path / "empty"
    empty.write_text("  \n", encoding="utf-8")
    assert read_restore_token(empty) is None


def test_deleting_reports_whether_a_token_was_there():
    write_restore_token("token-value")

    assert delete_restore_token() is True
    assert restore_token_path().exists() is False
    assert delete_restore_token() is False


def test_reset_portal_deletes_the_token_and_exits_zero(capsys):
    write_restore_token("token-value")

    assert main(["--reset-portal"]) == 0

    output = capsys.readouterr().out
    assert "removed the saved portal restore token" in output
    assert "token-value" not in output  # the token itself is never printed
    assert restore_token_path().exists() is False


def test_reset_portal_is_harmless_without_a_token(capsys):
    assert main(["--reset-portal"]) == 0

    assert "no saved portal restore token" in capsys.readouterr().out


def test_reset_portal_then_calibrate_runs_both(monkeypatch):
    from biflok_desktop_bee import __main__ as cli

    write_restore_token("token-value")
    monkeypatch.setattr(cli, "run_calibration", lambda args: 7)

    assert cli.main(["--reset-portal", "--calibrate"]) == 7
    assert restore_token_path().exists() is False


def test_the_app_id_matches_the_qt_bootstrap():
    # The portal scope name, the D-Bus name and the .desktop file must be the same string.
    app = pytest.importorskip("biflok_desktop_bee.app")

    assert portal.DEFAULT_APP_ID == app.APP_ID


def restat_mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# -- The fd-passing transport -------------------------------------------------------------


class FakeThreadedHandle:
    """A threading-router filter handle: a plain `queue.Queue`."""

    def __init__(self, queue_) -> None:
        self.queue = queue_
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeThreadedRouter:
    """Stands in for jeepney's threading `DBusRouter`: blocking calls, no socket."""

    unique_name = ":1.4243"

    def __init__(self, replies=None) -> None:
        self.sent: list[Message] = []
        self.replies = list(replies or [])
        self.handles: list[FakeThreadedHandle] = []

    def send_and_get_reply(self, message: Message) -> Message:
        self.sent.append(message)
        reply = self.replies.pop(0) if self.replies else ("", ())
        if isinstance(reply, str):
            return new_error(message, reply)
        signature, body = reply
        return new_method_return(message, signature, body)

    def filter(self, rule, *, queue=None):
        handle = FakeThreadedHandle(queue)
        self.handles.append(handle)
        return handle


async def test_fd_transport_calls_through_the_blocking_router():
    router = FakeThreadedRouter([("o", (SESSION_HANDLE,))])
    transport = portal.FdJeepneyTransport(router)

    body = await transport.call(PORTAL_OBJECT_PATH, IFACE_REMOTE_DESKTOP, "CreateSession",
                                "a{sv}", ({"session_handle_token": ("s", "t1")},))

    assert body == (SESSION_HANDLE,)
    assert router.sent[0].header.fields[HeaderFields.member] == "CreateSession"


async def test_fd_transport_maps_error_replies():
    transport = portal.FdJeepneyTransport(FakeThreadedRouter(["org.freedesktop.portal.Error.Failed"]))

    with pytest.raises(PortalCallError):
        await transport.call(PORTAL_OBJECT_PATH, IFACE_SCREEN_CAST, "Start", "osa{sv}", ("s", "", {}))


async def test_fd_transport_subscriptions_deliver_and_close():
    router = FakeThreadedRouter()
    transport = portal.FdJeepneyTransport(router)

    subscription = await transport.subscribe(interface=IFACE_REQUEST, member="Response")
    router.handles[0].queue.put_nowait(new_signal(
        DBusAddress("/org/freedesktop/portal/desktop/request/1_4243/t", interface=IFACE_REQUEST),
        "Response", "ua{sv}", (0, {})))
    event = await subscription.next()
    assert event.member == "Response"

    subscription.close()
    assert router.handles[0].closed is True
    with pytest.raises(portal.PortalError):
        await subscription.next()


async def test_fd_transport_reports_a_missing_bus_as_unavailable(monkeypatch, tmp_path):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/no-such-socket")

    with pytest.raises(PortalUnavailable):
        await portal.FdJeepneyTransport.open("SESSION")
