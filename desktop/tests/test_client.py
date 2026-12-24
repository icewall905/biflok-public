"""DB-16: `client.py` against an in-process `/v1/desktop` server, without a network peer.

Every test here runs a real `websockets` server on `127.0.0.1` (port 0, so no fixed port) and
drives a real :class:`BiflokClient` through it. The fake server parses what the client sends with
the same protocol models, so a message the real Biflok would refuse fails here too.

The one thing the fake server must not do is leak: it hands `websockets` a logger of its own with
`propagate` off, so the *server's* DEBUG lines about a received `Authorization` header stay out of
the captured log. Everything left in it was written by the client, which is what the log test is
about.

The last section covers the settings DB-16 adds to `config.py` (04 §4.5, 06 §6.5). They are the
connection's settings, and `tests/test_config.py` belongs to DB-01, so they are checked here.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
from collections.abc import Callable
from typing import Self

import pytest
from PIL import Image
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from biflok_desktop_bee import client as client_module
from biflok_desktop_bee import config as config_module
from biflok_desktop_bee import protocol
from biflok_desktop_bee.client import (
    BiflokClient,
    ConnectionFailedError,
    RequestTimeoutError,
    ServerError,
    SessionClosedError,
    TLSRequiredError,
    TurnBusyError,
)
from biflok_desktop_bee.config import (
    DEFAULT_CONFIRM_TYPE_CLASSES,
    DEFAULT_PRIVACY_TITLE_PATTERNS,
    DEFAULT_PRIVACY_WINDOW_CLASSES,
    VOICE_MAX_LENGTH,
    Config,
    ConfigError,
    load_config,
)
from biflok_desktop_bee.platform.base import Rect, StartInfo

#: A distinctive token, so a leak into a log line is unmistakable.
TOKEN = "rtn_DB16-not-a-real-token-0f4c1e"

SCRIPT = Callable[[ServerConnection, protocol.ClientMessage], object]


def frame_data_url(size: tuple[int, int] = (16, 9), colour: tuple[int, int, int] = (10, 20, 30)) -> str:
    """A small but valid JPEG data URL; the protocol checks the header and the byte size."""
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def welcome() -> dict:
    """The `welcome` 02-protocol.md shows."""
    return {
        "type": "welcome",
        "session": "3f6f1c2a-0000-4000-8000-000000000001",
        "bee": {"id": "desktop", "name": "Desktop"},
        "settings": {"max_steps": 25, "observe_min_seconds": 20, "confirm_tools": []},
    }


class FakeBiflok:
    """A `/v1/desktop` server for one test: it records what arrives and runs a scripted answer.

    `on_message` is called for every message the client sends, the `hello` included; it may send
    anything back with `connection.send(...)`, and a test that closes the socket there is how a
    session that ends at once is exercised (the backoff test). `greet=False` leaves the `hello`
    unanswered, for a handshake test.
    """

    def __init__(self, *, on_message: SCRIPT | None = None, greet: bool = True) -> None:
        self.on_message = on_message
        self.greet = greet
        self.received: list[protocol.ClientMessage] = []
        self.authorizations: list[str | None] = []
        self.connections = 0
        self.url = ""
        self._server: Server | None = None

    async def __aenter__(self) -> Self:
        self._logger = logging.getLogger(f"tests.fake-biflok.{id(self)}")
        self._logger.propagate = False
        self._server = await serve(
            self._handle,
            "127.0.0.1",
            0,
            ping_interval=None,
            max_size=protocol.MESSAGE_MAX_BYTES,
            logger=self._logger,
        )
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/v1/desktop"
        return self

    async def __aexit__(self, *_exception: object) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, connection: ServerConnection) -> None:
        self.connections += 1
        self.authorizations.append(connection.request.headers.get("Authorization"))
        greeted = False
        try:
            while True:
                message = protocol.parse_client_message(await connection.recv())
                if not greeted:
                    # 02: the first message on the socket is the hello, which is answered.
                    if not isinstance(message, protocol.Hello):
                        return
                    greeted = True
                    if self.greet:
                        await connection.send(json.dumps(welcome()))
                self.received.append(message)
                if self.on_message is not None:
                    result = self.on_message(connection, message)
                    if asyncio.iscoroutine(result):
                        await result
        except ConnectionClosed:
            return

    def sent(self, message_type: str) -> list[protocol.ClientMessage]:
        """Every message of one type the client sent, in order."""
        return [message for message in self.received if message.type == message_type]


def client_for(server: FakeBiflok, **options) -> BiflokClient:
    """A client pointed at the fake server, with the test token and short timeouts."""
    options.setdefault("request_timeout", 5.0)
    return BiflokClient(server.url, TOKEN, **options)


async def test_hello_is_answered_with_welcome_and_carries_the_bearer_header():
    async with FakeBiflok() as server, client_for(server) as client:
        welcome_message = await client.connect()

        assert welcome_message.bee.name == "Desktop"
        assert client.connected is True
        assert client.session == "3f6f1c2a-0000-4000-8000-000000000001"
        assert client.last_status is None

    hello = server.sent("hello")[0]
    assert hello.client == client_module.CLIENT_NAME
    assert hello.version == client_module.__version__
    assert hello.protocol == protocol.PROTOCOL_VERSION
    assert hello.platform == client_module.PLATFORM_NAME
    assert set(hello.capabilities) == {"click", "drag", "key", "scroll", "type", "remote"}
    # 02: the token is the upgrade request's bearer header, never a message field.
    assert server.authorizations == [f"Bearer {TOKEN}"]


async def test_a_turn_streams_deltas_and_runs_two_actions():
    seen_actions: list[protocol.ActionRequest] = []
    fresh_frame = frame_data_url((16, 9), (200, 100, 50))

    deltas = ["Two ", "actions ", "then done."]
    answering: list[str] = []

    async def on_message(connection, message):
        if message.type == "turn.start":
            answering.append(message.id)
            await connection.send(json.dumps(
                {"type": "turn.status", "re": message.id, "state": "thinking", "step": 0}
            ))
            for text in deltas:
                await connection.send(json.dumps(
                    {"type": "turn.delta", "re": message.id, "text": text}
                ))
            for index, tool in enumerate(("desktop.look", "desktop.click")):
                await connection.send(json.dumps({
                    "type": "action.request", "id": f"action-{index}", "re": message.id,
                    "tool": tool, "args": {"x": 640, "y": 360}, "why": "look, then click",
                }))
        elif message.type == "action.result":
            seen_actions.append(message)
            if len(seen_actions) == 2:  # both actions answered, so the turn can finish
                await connection.send(json.dumps({
                    "type": "turn.reply", "re": answering[0], "text": "".join(deltas),
                    "stopped": None, "steps": 2, "audio_url": None,
                }))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        streamed: list[str] = []
        handled: list[protocol.ActionRequest] = []

        async def on_action(request: protocol.ActionRequest) -> protocol.ActionResult:
            handled.append(request)
            return protocol.ActionResult(re=request.id, ok=True, frame=fresh_frame,
                                         active_window=protocol.ActiveWindow(app="kate"))

        result = await client.turn(
            "click the button",
            frame=frame_data_url(),
            context={"summary": "testing", "notes": [], "pinned": []},
            active_window={"app": "kate", "title": "test.txt"},
            history=[{"role": "user", "text": "earlier"}, {"role": "assistant", "text": "ok"}],
            allow_actions=True,
            on_delta=streamed.append,
            on_action=on_action,
        )

        assert streamed == ["Two ", "actions ", "then done."]
        assert result.text == "Two actions then done."
        assert result.stopped is None
        assert result.steps == 2
        assert result.cancelled is False and result.failed is False
        assert client.busy is False
        assert client.last_status.state == "thinking"

    start = server.sent("turn.start")[0]
    assert start.text == "click the button"
    assert start.allow_actions is True
    assert start.speak is False
    assert start.active_window == protocol.ActiveWindow(app="kate", title="test.txt")
    assert start.context.summary == "testing"
    assert [entry.text for entry in start.history] == ["earlier", "ok"]
    assert start.frame == frame_data_url()

    results = server.sent("action.result")
    assert sorted(result.re for result in results) == ["action-0", "action-1"]
    assert sorted(request.tool for request in handled) == ["desktop.click", "desktop.look"]
    assert all(request.why == "look, then click" for request in handled)
    assert all(result.ok for result in results)
    # 02: every action.result carries a fresh frame and the window it was taken in.
    assert all(result.frame == fresh_frame for result in results)
    assert all(result.active_window.app == "kate" for result in results)


async def test_a_second_turn_is_refused_while_one_is_in_flight():
    held: list[asyncio.Event] = []

    async def on_message(connection, message):
        if message.type != "turn.start":
            return
        released = asyncio.Event()
        held.append(released)
        await released.wait()
        await connection.send(json.dumps(
            {"type": "turn.reply", "re": message.id, "text": "done", "stopped": None}
        ))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        first = asyncio.create_task(client.turn("first question", frame=frame_data_url()))
        while not held:
            await asyncio.sleep(0.01)
        assert client.busy is True

        with pytest.raises(TurnBusyError, match="already running"):
            await client.turn("second question", frame=frame_data_url())

        held[0].set()
        assert (await first).text == "done"

    assert [start.text for start in server.sent("turn.start")] == ["first question"]


async def test_cancel_sends_turn_cancel_and_the_turn_ends_cancelled():
    started = asyncio.Event()

    async def on_message(connection, message):
        if message.type == "turn.start":
            started.set()
        elif message.type == "turn.cancel":
            await connection.send(json.dumps({
                "type": "turn.reply", "re": message.re, "text": "Stopped.",
                "stopped": "cancelled", "steps": 1,
            }))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        task = asyncio.create_task(client.turn("do something long", frame=frame_data_url()))
        await asyncio.wait_for(started.wait(), 5)

        assert await client.cancel() is True
        result = await asyncio.wait_for(task, 5)

        assert result.stopped == "cancelled"
        assert result.cancelled is True
        assert result.text == "Stopped."
        # STOP with nothing in flight is a no-op, not an error (06 §6.1).
        assert await client.cancel() is False

    cancel = server.sent("turn.cancel")[0]
    assert cancel.re == server.sent("turn.start")[0].id


async def test_a_turn_timeout_stops_the_turn_instead_of_waiting_for_ever():
    async def on_message(connection, message):
        if message.type == "turn.cancel":
            await connection.send(json.dumps({
                "type": "turn.reply", "re": message.re, "text": "Stopped.",
                "stopped": "cancelled",
            }))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        with pytest.raises(RequestTimeoutError, match="did not end the turn"):
            await client.turn("a question", frame=frame_data_url(), timeout=0.05)
        assert client.busy is False
        for _ in range(100):  # the cancel goes out before the error is raised
            if server.sent("turn.cancel"):
                break
            await asyncio.sleep(0.01)

    assert server.sent("turn.cancel")[0].re == server.sent("turn.start")[0].id


async def test_a_failing_action_handler_stops_the_turn_instead_of_hanging_it():
    started = asyncio.Event()

    async def on_message(connection, message):
        if message.type == "turn.start":
            await connection.send(json.dumps({
                "type": "action.request", "id": "a-1", "re": message.id,
                "tool": "desktop.click", "args": {"x": 1, "y": 2},
            }))
            started.set()

    async def on_action(request: protocol.ActionRequest) -> protocol.ActionResult:
        raise RuntimeError("the safety gate broke")

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        with pytest.raises(client_module.ActionHandlerError, match="RuntimeError"):
            await asyncio.wait_for(
                client.turn("click it", frame=frame_data_url(), on_action=on_action), 5
            )
        await asyncio.wait_for(started.wait(), 5)
        assert client.busy is False

    # 06 §6.1: a turn whose action cannot be run is cancelled, not left to time out.
    assert server.sent("turn.cancel")[0].re == server.sent("turn.start")[0].id


async def test_start_keeps_a_session_and_wait_connected_reports_it():
    async with FakeBiflok() as server:
        client = client_for(server)
        with pytest.raises(client_module.NotConnectedError):
            await client.wait_connected(timeout=1)

        await client.start()
        welcome_message = await client.wait_connected(timeout=5)

        assert welcome_message.bee.name == "Desktop"
        assert client.connected is True
        await client.close()

        with pytest.raises(SessionClosedError):
            await client.start()


async def test_a_cancel_for_a_stale_turn_is_sent_and_ignored_by_the_client():
    async with FakeBiflok() as server, client_for(server) as client:
        assert await client.cancel("a-turn-that-never-existed") is True

    assert server.sent("turn.cancel")[0].re == "a-turn-that-never-existed"


async def test_observe_and_summarize_are_request_response_with_ids():
    async def on_message(connection, message):
        if message.type == "observe":
            await connection.send(json.dumps({
                "type": "observe.result", "re": message.id,
                "note": {"text": "reading a ticket", "app": "kate", "activity": "reading",
                         "importance": 2, "tags": ["tickets"]},
                "skip_reason": None,
            }))
        elif message.type == "summarize":
            await connection.send(json.dumps({
                "type": "summarize.result", "re": message.id, "summary": "one summary",
            }))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        observation = await client.observe(
            frame_data_url(),
            previous=None,
            active_window={"app": "kate"},
            recent_notes=["wrote code"],
            summary="a session",
        )
        summary = await client.summarize(
            [{"at": "2026-12-16T10:02:00Z", "text": "wrote code", "app": "kate"}],
            summary="a session",
        )

    assert observation.note.text == "reading a ticket"
    assert observation.note.activity == "reading"
    assert observation.skip_reason is None
    assert summary.summary == "one summary"

    sent_observe, sent_summarize = server.sent("observe")[0], server.sent("summarize")[0]
    assert sent_observe.id and sent_summarize.id
    assert sent_observe.id != sent_summarize.id
    assert sent_observe.active_window.app == "kate"
    assert sent_observe.recent_notes == ["wrote code"]
    assert sent_summarize.notes[0].text == "wrote code"


async def test_an_observation_that_is_never_answered_times_out():
    async def on_message(connection, message):
        return None  # the server takes the message and never answers it

    async with FakeBiflok(on_message=on_message) as server:
        async with client_for(server, request_timeout=0.05) as client:
            with pytest.raises(RequestTimeoutError, match="did not answer the observe"):
                await client.observe(frame_data_url())

        assert client_module.REQUEST_TIMEOUT_SECONDS == 30.0
        # The default really is a 30 s wait, not the 50 ms this test injected.
        default_client = BiflokClient(server.url, TOKEN)
        assert default_client.request_timeout == client_module.REQUEST_TIMEOUT_SECONDS
        await default_client.close()


def test_the_default_observe_timeout_is_the_thirty_second_one_of_the_protocol():
    assert client_module.REQUEST_TIMEOUT_SECONDS == 30.0
    assert protocol.ACTION_RESULT_TIMEOUT_SECONDS == 30.0
    assert client_module.RECONNECT_DELAYS_SECONDS == (1.0, 2.0, 5.0, 10.0, 30.0)


async def test_a_server_error_fails_the_request_that_waited_for_it():
    async def on_message(connection, message):
        if message.type == "observe":
            await connection.send(json.dumps({
                "type": "error", "re": message.id, "code": "rate_limited",
                "message": "Too many observations.", "retry_after": 2.28,
            }))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        with pytest.raises(ServerError) as raised:
            await client.observe(frame_data_url())

    assert raised.value.code == "rate_limited"
    assert raised.value.retry_after == 2.28
    assert "rate_limited" in str(raised.value)


async def test_a_closed_session_fails_what_waits_and_refuses_new_work():
    async def on_message(connection, message):
        if message.type == "observe":  # the socket dies with the request in flight
            await connection.close()

    async with FakeBiflok(on_message=on_message) as server, \
            client_for(server, request_timeout=5.0) as client:
        with pytest.raises(SessionClosedError):
            await client.observe(frame_data_url())
        for _ in range(100):  # the reader notices the close on its own task
            if not client.connected:
                break
            await asyncio.sleep(0.01)
        assert client.connected is False
        with pytest.raises(client_module.NotConnectedError):
            await client.turn("anything")


async def test_reconnect_walks_the_backoff_from_one_second_to_thirty():
    assert list(_take(client_module.reconnect_backoff(), 7)) == [1, 2, 5, 10, 30, 30, 30]


async def test_a_dropped_session_reconnects_on_the_injected_sleep():
    delays: list[float] = []
    fifth = asyncio.Event()

    async def drop_after_welcome(connection, message):
        if message.type == "hello":  # the session opens and ends at once, over and over
            await connection.close()

    async def retry_sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) >= 5:
            fifth.set()
        await asyncio.sleep(0)

    async with FakeBiflok(on_message=drop_after_welcome) as server:
        # A frozen clock is what a session that never lasted looks like, so the whole
        # sequence is walked instead of resetting after a stable session.
        client = client_for(server, retry_sleep=retry_sleep, clock=lambda: 0.0)
        await client.start()
        await asyncio.wait_for(fifth.wait(), 10)
        await client.close()

    assert delays[:5] == [1.0, 2.0, 5.0, 10.0, 30.0]
    assert server.connections >= 5
    assert client.connected is False


async def test_a_connect_to_a_dead_port_is_a_clean_error_with_no_token_in_it():
    client = BiflokClient("ws://127.0.0.1:1/v1/desktop", TOKEN, request_timeout=1.0,
                          connect_timeout=1.0)
    with pytest.raises(ConnectionFailedError) as raised:
        await client.connect()

    assert TOKEN not in str(raised.value)
    assert TOKEN not in repr(raised.value)
    assert "127.0.0.1" in str(raised.value)


async def test_pings_keep_the_session_alive_and_default_to_every_thirty_seconds():
    pings = asyncio.Event()

    async def on_message(connection, message):
        if message.type == "ping":
            await connection.send(json.dumps({"type": "pong"}))
            pings.set()

    async with FakeBiflok(on_message=on_message) as server:
        client = client_for(server, ping_interval=0.05)
        await client.connect()
        await asyncio.wait_for(pings.wait(), 5)
        assert client.connected is True
        await client.close()

    assert len(server.sent("ping")) >= 1
    assert protocol.PING_INTERVAL_SECONDS == 30
    assert client_for(server).ping_interval == protocol.PING_INTERVAL_SECONDS


def test_a_plain_ws_url_is_refused_unless_the_host_is_this_machine():
    with pytest.raises(TLSRequiredError, match="needs wss"):
        BiflokClient("ws://biflok.example/v1/desktop", TOKEN)
    with pytest.raises(TLSRequiredError):
        BiflokClient("ws://203.0.113.5:8080/v1/desktop", TOKEN)
    # A session on this machine is allowed, and so is any wss:// endpoint.
    for url in ("ws://localhost:8765/v1/desktop", "ws://127.0.0.1:8765/v1/desktop",
                "ws://[::1]:8765/v1/desktop", "wss://biflok.example/v1/desktop"):
        assert client_module.check_tls(url) == url
        assert BiflokClient(url, TOKEN).url == url


def test_the_biflok_url_becomes_the_desktop_endpoint_and_refuses_plain_http():
    assert client_module.desktop_url("https://biflok.example") == \
        "wss://biflok.example/v1/desktop"
    assert client_module.desktop_url("wss://biflok.example/") == \
        "wss://biflok.example/v1/desktop"
    assert client_module.desktop_url("https://biflok.example/v1/desktop") == \
        "wss://biflok.example/v1/desktop"
    assert client_module.desktop_url("https://biflok.example/biflok") == \
        "wss://biflok.example/biflok/v1/desktop"
    assert client_module.desktop_url("http://127.0.0.1:8765") == \
        "ws://127.0.0.1:8765/v1/desktop"
    assert client_module.desktop_url("ws://localhost:8765") == \
        "ws://localhost:8765/v1/desktop"

    with pytest.raises(TLSRequiredError):
        client_module.desktop_url("http://biflok.example")
    with pytest.raises(TLSRequiredError):
        client_module.desktop_url("ws://biflok.example")
    with pytest.raises(client_module.BiflokError, match="no Biflok URL"):
        client_module.desktop_url("   ")
    with pytest.raises(client_module.BiflokError, match="username or password"):
        client_module.desktop_url("https://user:secret@biflok.example")
    with pytest.raises(client_module.BiflokError, match="query or a fragment"):
        client_module.desktop_url("https://biflok.example/?token=rtn_x")


def test_a_token_that_would_inject_a_header_is_refused_before_any_socket_opens():
    with pytest.raises(client_module.BiflokError) as raised:  # SecretError from secrets.py
        BiflokClient("wss://biflok.example/v1/desktop", "rtn_ok\r\nX-Evil: 1")
    assert "X-Evil" not in str(raised.value)
    with pytest.raises(client_module.BiflokError):
        BiflokClient("wss://biflok.example/v1/desktop", "   ")


def test_the_hello_reports_the_platform_screen_and_letterbox():
    info = StartInfo(platform="kde-wayland", screen_width=2560, screen_height=1440,
                     letterbox=Rect(0.0, 180.0, 1280.0, 720.0))
    screen = client_module.screen_from(info)

    assert screen.width == 2560 and screen.height == 1440
    assert screen.letterbox == protocol.Letterbox(x=0, y=180, w=1280, h=720)
    # An identity screen is assumed when a caller has not started a platform yet.
    assert client_module._identity_screen().letterbox.w == protocol.FRAME_WIDTH
    assert client_module._as_screen({"width": 1920, "height": 1080,
                                     "letterbox": {"x": 0, "y": 0, "w": 1280, "h": 720}}
                                    ).width == 1920
    assert client_module._as_screen(info) == screen


async def test_the_token_never_reaches_a_log_line_a_repr_or_an_exception(caplog):
    # DEBUG, so `websockets`' own per-message and per-header lines are produced at all: the
    # client hands it a logger that scrubs the token and drops anything carrying a frame.
    caplog.set_level(logging.DEBUG)

    async def on_message(connection, message):
        if message.type == "turn.start":
            await connection.send(json.dumps(
                {"type": "turn.delta", "re": message.id, "text": "hi"}
            ))
            await connection.send(json.dumps({
                "type": "action.request", "id": "a-1", "re": message.id,
                "tool": "desktop.look", "args": {},
            }))
            await connection.recv()
            await connection.send(json.dumps({
                "type": "turn.reply", "re": message.id, "text": "done", "stopped": None,
            }))
        elif message.type == "observe":
            await connection.send(json.dumps({
                "type": "error", "re": message.id, "code": "no_vision", "message": "nope",
            }))
        elif message.type == "ping":
            await connection.send(json.dumps({"type": "pong"}))
        await connection.send("{not json at all}")

    async def on_action(request: protocol.ActionRequest) -> protocol.ActionResult:
        return protocol.ActionResult(re=request.id, ok=True, frame=frame_data_url())

    async with FakeBiflok(on_message=on_message) as server:
        client = client_for(server, ping_interval=0.05)
        await client.connect()
        try:
            await client.turn("a question with a frame", frame=frame_data_url(),
                              on_delta=lambda _text: None, on_action=on_action)
            with pytest.raises(ServerError):
                await client.observe(frame_data_url())
            await asyncio.sleep(0.15)  # let a ping and a pong through
        finally:
            await client.close()

        # `websockets` does log the upgrade's headers at DEBUG; the point is what it says.
        assert "Bearer ***" in caplog.text
        assert server.authorizations == [f"Bearer {TOKEN}"]
        assert client.connected is False
        assert repr(client) == f"BiflokClient({server.url!r}, idle)"
        assert "data:image" not in caplog.text

    # The whole point: no record, at any level, carries the token.
    assert caplog.records, "the session should have logged something at DEBUG"
    assert TOKEN not in caplog.text
    for record in caplog.records:
        assert TOKEN not in record.getMessage()
        assert TOKEN not in repr(record.args)
        assert TOKEN not in (record.exc_text or "")


async def test_a_message_payload_is_dropped_from_the_wire_log_even_at_debug(caplog):
    caplog.set_level(logging.DEBUG)
    image = frame_data_url((32, 18), (250, 30, 60))
    marker = "note-text-that-must-not-be-logged"

    async def on_message(connection, message):
        if message.type == "observe":
            await connection.send(json.dumps({
                "type": "observe.result", "re": message.id,
                "note": {"text": "ok", "app": "kate", "activity": "reading",
                         "importance": 1, "tags": []},
            }))

    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        await client.observe(image, summary=marker)

    # 06 §6.5: a frame and the text around it are never written anywhere, so not even the
    # library's own per-frame DEBUG lines reach a handler — they are dropped, not shortened.
    assert caplog.records, "the session should have logged something at DEBUG"
    assert "data:image" not in caplog.text
    assert marker not in caplog.text
    assert "> TEXT" not in caplog.text
    assert "< TEXT" not in caplog.text


def _take(iterator, count: int) -> list[float]:
    return [next(iterator) for _ in range(count)]


# -- The settings DB-16 adds to config.py (04 §4.5, 06 §6.5) --------------------------------


def test_the_settings_of_04_4_5_have_the_documented_defaults():
    config = Config()

    assert config.biflok_url == ""
    assert config.observe_interval_seconds == 20
    assert config.grid_hint is False
    assert config.speak_replies is False
    assert config.voice == ""
    assert config.send_immediately is True  # 04 §4.6: a spoken transcript sends at once
    assert config.autostart is False
    assert config.debug_save_frames is False  # the red "save frames to disk" option
    assert config.retention_days == 30
    assert config.privacy_window_classes == DEFAULT_PRIVACY_WINDOW_CLASSES
    assert "org.keepassxc.KeePassXC" in config.privacy_window_classes
    assert "pinentry*" in config.privacy_window_classes
    assert config.privacy_title_patterns == DEFAULT_PRIVACY_TITLE_PATTERNS
    assert config.privacy_title_patterns == ("(?i)private browsing|incognito|inprivate",)
    assert config.confirm_type_classes == DEFAULT_CONFIRM_TYPE_CLASSES
    assert "firefox" in config.confirm_type_classes


def test_the_new_settings_round_trip_through_the_file(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        'biflok_url = "https://biflok.example"\n'
        "speak_replies = true\n"
        'voice = "da-DK-Standard-A"\n'
        "send_immediately = false\n"
        "autostart = true\n"
        "debug_save_frames = true\n"
        "privacy_window_classes = []\n"
        'privacy_title_patterns = ["(?i)bank"]\n'
        'confirm_type_classes = ["slack"]\n',
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.biflok_url == "https://biflok.example"
    assert config.speak_replies is True
    assert config.voice == "da-DK-Standard-A"
    assert config.send_immediately is False
    assert config.autostart is True
    assert config.debug_save_frames is True
    # An empty list clears a blocklist; a missing key gets the 06 §6.3 default.
    assert config.privacy_window_classes == ()
    assert config.privacy_title_patterns == ("(?i)bank",)
    assert config.confirm_type_classes == ("slack",)


def test_a_plain_http_biflok_url_is_refused_for_another_host():
    with pytest.raises(ConfigError, match="must use TLS"):
        Config.from_table({"biflok_url": "http://biflok.example"})
    with pytest.raises(ConfigError, match="must use TLS"):
        Config.from_table({"biflok_url": "ws://203.0.113.9:8080"})

    for local in ("http://localhost:8765", "http://127.0.0.1:8765", "ws://[::1]:8765"):
        assert Config.from_table({"biflok_url": local}).biflok_url == local
    assert Config.from_table({"biflok_url": "wss://biflok.example"}).biflok_url == \
        "wss://biflok.example"


def test_a_biflok_url_with_credentials_a_query_or_no_scheme_is_refused():
    for bad, message in (
        ("https://user:secret@biflok.example", "username or password"),
        ("https://biflok.example/?token=rtn_x", "query or a fragment"),
        ("biflok.example", "must start with https"),
        ("ftp://biflok.example", "must start with https"),
        ("https://", "has no host"),
    ):
        with pytest.raises(ConfigError, match=message):
            Config.from_table({"biflok_url": bad})


def test_a_title_pattern_that_is_not_a_regular_expression_is_refused():
    with pytest.raises(ConfigError, match="not a valid regular expression"):
        Config.from_table({"privacy_title_patterns": ["(?i)unclosed("]})

    assert Config.from_table({"privacy_title_patterns": []}).privacy_title_patterns == ()


def test_a_voice_is_bounded_and_one_line():
    with pytest.raises(ConfigError, match="at most"):
        Config.from_table({"voice": "v" * (VOICE_MAX_LENGTH + 1)})
    with pytest.raises(ConfigError, match="one line"):
        Config.from_table({"voice": "two\nlines"})

    assert Config.from_table({"voice": "  da-DK  "}).voice == "da-DK"


def test_the_observe_interval_stays_between_ten_and_three_hundred_seconds():
    for seconds in (9, 0, -5, 301):
        with pytest.raises(ConfigError, match="between 10 and 300"):
            Config.from_table({"observe_interval_seconds": seconds})

    assert Config.from_table({"observe_interval_seconds": 10}).observe_interval_seconds == 10
    assert Config.from_table({"observe_interval_seconds": 300}).observe_interval_seconds == 300


def test_the_debug_frames_directory_is_under_the_data_directory():
    # 06 §6.5: frames go to `<data>/debug-frames/` only while the red option is on.
    assert config_module.debug_frames_dir() == config_module.data_dir() / "debug-frames"


def test_the_environment_still_relocates_the_config_and_the_data(monkeypatch, tmp_path):
    # The two overrides DB-01 added keep working (this test suite relies on them).
    monkeypatch.setenv("BIFLOK_DESKTOP_CONFIG", str(tmp_path / "elsewhere" / "config.toml"))
    monkeypatch.setenv("BIFLOK_DESKTOP_DATA", str(tmp_path / "elsewhere-data"))

    assert config_module.config_path() == tmp_path / "elsewhere" / "config.toml"
    assert config_module.data_dir() == tmp_path / "elsewhere-data"
    assert config_module.debug_frames_dir() == tmp_path / "elsewhere-data" / "debug-frames"

    assert config_module.is_local_host("localhost") is True
    assert config_module.is_local_host("127.0.0.1") is True
    assert config_module.is_local_host("::1") is True
    assert config_module.is_local_host("biflok.example") is False


async def test_an_observe_over_the_size_cap_drops_the_previous_frame(monkeypatch):
    async def on_message(connection, message):
        if message.type == "observe":
            await connection.send(json.dumps({
                "type": "observe.result", "re": message.id, "note": None,
                "skip_reason": "unchanged",
            }))

    frame = frame_data_url()
    monkeypatch.setattr(protocol, "MESSAGE_MAX_BYTES", len(frame) + 300)
    async with FakeBiflok(on_message=on_message) as server, client_for(server) as client:
        await client.observe(frame, previous=frame)

    assert server.sent("observe")[0].previous is None


async def test_a_message_over_the_cap_is_refused_and_the_session_stays_open(monkeypatch):
    from biflok_desktop_bee.client import MessageTooBigError

    async with FakeBiflok() as server, client_for(server) as client:
        monkeypatch.setattr(protocol, "MESSAGE_MAX_BYTES", 10)
        with pytest.raises(MessageTooBigError):
            await client.observe(frame_data_url())
        monkeypatch.undo()
        assert client.connected


async def test_a_remote_turn_runs_off_the_reader_so_its_own_reply_still_arrives():
    """`remote.turn` starts a whole turn; the reader must keep delivering that turn's messages."""

    async def on_message(connection, message):
        if message.type == "hello":
            await connection.send(json.dumps(
                {"type": "remote.turn", "id": "p1", "text": "hi", "allow_actions": False}
            ))
        elif message.type == "turn.start":
            await connection.send(json.dumps({"type": "turn.delta", "re": message.id, "text": "ok"}))
            await connection.send(json.dumps({"type": "turn.reply", "re": message.id, "text": "ok"}))

    results: list = []
    async with FakeBiflok(on_message=on_message) as server:
        client = client_for(server)

        async def on_remote(message):
            results.append(await client.turn(message.text, origin="phone", turn_id=message.id))

        client.on_remote = on_remote
        async with client:
            for _ in range(200):
                if results:
                    break
                await asyncio.sleep(0.01)
    assert results and results[0].text == "ok" and results[0].turn_id == "p1"
    start = server.sent("turn.start")[0]
    assert (start.origin, start.remote_id) == ("phone", "p1")


def test_the_hello_names_this_computer():
    client = BiflokClient("wss://biflok.example/v1/desktop", "rtn_ok", device_name="  Desktop ")
    assert client._hello().device_name == "Desktop"
    client.device_name = ""
    assert client._hello().device_name is None


def test_the_device_name_defaults_to_the_hostname_and_is_bounded(monkeypatch):
    monkeypatch.setattr(config_module.socket, "gethostname", lambda: "workpc.lan")
    assert config_module.device_label(Config()) == "workpc"
    assert config_module.device_label(Config.from_table({"device_name": " Laptop "})) == "Laptop"
    with pytest.raises(ConfigError, match="at most"):
        Config.from_table({"device_name": "d" * (config_module.DEVICE_NAME_MAX_LENGTH + 1)})
