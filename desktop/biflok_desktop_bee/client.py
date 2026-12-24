"""The Biflok client: one `/v1/desktop` WebSocket, its handshake, turns and pings (04 §4.4).

The contract is `02-protocol.md`; the models are `protocol.py`, whose copy mirrors the server's.
This module owns the socket and nothing else: the bearer header on the upgrade, `hello` →
`welcome`, one `ping` every 30 s, `turn()` with streamed deltas and the action round trips, the
`observe` / `summarize` request–response pairs, `cancel()` for STOP, and reconnection with the
plan's backoff (1, 2, 5, 10, 30 s).

Three rules this module enforces itself:

**TLS** (06 §6.5). `desktop_url()` turns the Biflok URL a user typed into the endpoint and
refuses a plain `http://` or `ws://` for a host that is not this machine; `check_tls()` refuses a
plain `ws://` endpoint unless its host is `localhost` / `127.0.0.1` (or the IPv6 loopback
`::1`). Nothing is ever sent over an unencrypted connection to another machine.

**One turn in flight** (02, `TURNS_IN_FLIGHT`). A second `turn()` while one is running is
**refused** immediately with `TurnBusyError`; it does not queue, and it does not replace the
running turn. The overlay disables its send button while `busy` is true and shows the refusal,
which is also what the server answers a stray `turn.start` with (`error {code:"busy"}`).

**The token** (06 §6.5) lives in the Secret Service (`secrets.py`). It is validated for header
safety before it is used, it is only ever put in the `Authorization` header, and no log line, no
exception message and no `repr` produced here contains it — including the lines `websockets`
itself writes, because it logs the upgrade's headers and every frame at DEBUG and this module
hands it a logger that scrubs the token and drops anything carrying a frame.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Self
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, WebSocketException
from websockets.frames import Frame as _WireFrame

from . import __version__, protocol
from .config import is_local_host
from .platform.base import CAPABILITIES, StartInfo, WindowInfo
from .secrets import SecretError, redact, validate_token

#: What `hello.client` says (02). The server records it on `desktop_sessions`.
CLIENT_NAME = "biflok-desktop-bee"

#: What `hello.platform` says (02). DB-05/DB-14 make this the only platform there is in v1.
PLATFORM_NAME = "kde-wayland"

#: The route the socket lives on (02): `wss://<biflok>/v1/desktop`.
DESKTOP_PATH = "/v1/desktop"

#: How long Biflok has to answer an `observe`, a `summarize` or our `hello` (04 §4.4, 02).
REQUEST_TIMEOUT_SECONDS = 30.0

#: How long opening the socket may take before the attempt counts as failed.
CONNECT_TIMEOUT_SECONDS = 10.0

#: The waits between reconnection attempts, in order; the last one repeats (04 §4.4).
RECONNECT_DELAYS_SECONDS = (1.0, 2.0, 5.0, 10.0, 30.0)

#: A session that lasted this long resets the backoff, so a fresh drop retries after 1 s.
#: A server that accepts and drops straight away therefore walks up the whole sequence.
STABLE_SESSION_SECONDS = 60.0

#: 1000: the client closed the session on purpose (02's "On breach" table, clean closes).
CLOSE_NORMAL = 1000

#: The scheme pairs a Biflok URL may use, and the ones that are encrypted.
_URL_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_SECURE_URL_SCHEMES = frozenset({"https", "wss"})

#: What a log record must not contain: a frame, in the form `websockets` would print it.
_FRAME_MARKER = "data:image/"

log = logging.getLogger(__name__)

#: What Biflok relays from the owner's phone (android-app-plan/02 §B).
REMOTE_SERVER_MESSAGES = (
    protocol.RemoteTurn,
    protocol.RemoteCancel,
    protocol.RemoteConfirm,
    protocol.RemoteAnswer,
    protocol.RemoteSnapshot,
    protocol.RemoteWatch,
    protocol.RemoteAttached,
    # Not from the phone, but delivered the same way: a notification for this person.
    protocol.Notice,
)


# -- Errors ---------------------------------------------------------------------------------


class BiflokError(Exception):
    """Something about a session went wrong. No message it carries quotes the token."""


class TLSRequiredError(BiflokError, ValueError):
    """The URL would open a plain connection to another machine (06 §6.5)."""


class ConnectionFailedError(BiflokError):
    """The socket could not be opened."""


class HandshakeError(ConnectionFailedError):
    """The socket opened, but Biflok did not answer `hello` with `welcome`."""


class SessionClosedError(BiflokError):
    """The session ended while something was waiting on it."""


class NotConnectedError(BiflokError):
    """There is no session to send over."""


def _too_big(message: Any) -> bool:
    return len(message.model_dump_json().encode("utf-8")) > protocol.MESSAGE_MAX_BYTES


class MessageTooBigError(BiflokError):
    """A message over the protocol's size cap; sending it would make Biflok close the socket."""


class TurnBusyError(BiflokError):
    """A turn is already running; 02 allows one at a time."""


class RequestTimeoutError(BiflokError, TimeoutError):
    """Biflok did not answer a request within its timeout."""


class ActionHandlerError(BiflokError):
    """The injected action handler failed, so the turn was cancelled instead of left hanging."""


class ServerError(BiflokError):
    """Biflok answered with `error` (02). `code` is the protocol's, or one it added."""

    def __init__(self, code: str, message: str = "", *, retry_after: float | None = None) -> None:
        self.code = code
        self.message = redact(message)
        self.retry_after = retry_after
        detail = f": {self.message}" if self.message else ""
        retry = f" (retry after {retry_after:g} s)" if retry_after else ""
        super().__init__(f"Biflok answered {code!r}{detail}{retry}")


# -- Values -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TurnResult:
    """What a finished turn produced: its reply text and why it stopped (02 `turn.reply`)."""

    turn_id: str
    text: str
    stopped: str | None = None
    steps: int = 0
    audio_url: str | None = None

    @property
    def cancelled(self) -> bool:
        """Whether STOP ended the turn."""
        return self.stopped == "cancelled"

    @property
    def failed(self) -> bool:
        """Whether Biflok ended the turn on an error."""
        return self.stopped == "error"


# -- URLs and the TLS rule (06 §6.5) --------------------------------------------------------


def desktop_url(base: str) -> str:
    """The `/v1/desktop` WebSocket URL for the Biflok URL a user typed (04 §4.5, 06 §6.5).

    `https://biflok.example` becomes `wss://biflok.example/v1/desktop`, an existing path is kept
    (`https://host/biflok` → `wss://host/biflok/v1/desktop`), and a plain `http://` or `ws://` is
    accepted only for a host on this machine. A query or fragment is refused outright: a secret
    never travels in a URL (06 §6.5), so there is nothing there for us to keep.
    """
    text = (base or "").strip()
    if not text:
        raise BiflokError("no Biflok URL is set; enter one in Settings (04 §4.5)")
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme not in _URL_SCHEMES:
        raise BiflokError(
            "the Biflok URL must start with https://, wss://, http:// or ws:// "
            "(for example https://biflok.example)"
        )
    host = parts.hostname or ""
    if not host:
        raise BiflokError("the Biflok URL has no host")
    if parts.username or parts.password:
        raise BiflokError(
            "the Biflok URL must not carry a username or password; the token belongs in the "
            "keyring, never in a URL (06 §6.5)"
        )
    if parts.query or parts.fragment:
        raise BiflokError(
            "the Biflok URL must not carry a query or a fragment; a secret never goes in a URL "
            "(06 §6.5)"
        )
    secure = scheme in _SECURE_URL_SCHEMES
    if not secure and not is_local_host(host):
        raise TLSRequiredError(
            f"refusing a plain {scheme}:// connection to {host!r}: Biflok needs TLS (wss:// or "
            "https://) for a host that is not this machine (06 §6.5)"
        )
    path = parts.path.rstrip("/")
    if not path.endswith(DESKTOP_PATH):
        path = f"{path}{DESKTOP_PATH}"
    return urlunsplit(("wss" if secure else "ws", parts.netloc, path, "", ""))


def check_tls(url: str) -> str:
    """Return `url` when a session may use it, else raise `TLSRequiredError` (06 §6.5).

    A `wss://` URL always passes. A `ws://` URL passes only for a host on this machine. The
    message names the scheme and the host and never the whole URL, which could carry anything.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme == "wss":
        return url
    if scheme == "ws" and is_local_host(host):
        return url
    raise TLSRequiredError(
        f"refusing a {scheme or 'scheme-less'} URL for host {host!r}: a Biflok session needs "
        "wss:// unless the host is localhost or 127.0.0.1 (06 §6.5)"
    )


def reconnect_backoff(delays: Sequence[float] = RECONNECT_DELAYS_SECONDS) -> Iterator[float]:
    """The waits between reconnection attempts: 1, 2, 5, 10, 30, then 30 for ever (04 §4.4)."""
    if not delays:
        raise ValueError("the backoff needs at least one delay")
    index = 0
    while True:
        yield float(delays[index])
        index = min(index + 1, len(delays) - 1)


def screen_from(info: StartInfo) -> protocol.Screen:
    """The `hello.screen` for a started platform: real screen size and the letterbox (02)."""
    letterbox = info.letterbox
    return protocol.Screen(
        width=max(1, info.screen_width),
        height=max(1, info.screen_height),
        frame_w=max(1, info.frame_width),
        frame_h=max(1, info.frame_height),
        letterbox=protocol.Letterbox(
            x=max(0, round(letterbox.x)),
            y=max(0, round(letterbox.y)),
            w=max(1, round(letterbox.w)),
            h=max(1, round(letterbox.h)),
        ),
    )


def _identity_screen() -> protocol.Screen:
    """The screen a client assumes when it is given none: the frame itself, 1:1."""
    return protocol.Screen(
        width=protocol.FRAME_WIDTH,
        height=protocol.FRAME_HEIGHT,
        letterbox=protocol.Letterbox(x=0, y=0, w=protocol.FRAME_WIDTH, h=protocol.FRAME_HEIGHT),
    )


def _as_screen(value: protocol.Screen | Mapping[str, Any] | StartInfo | None) -> protocol.Screen:
    if value is None:
        return _identity_screen()
    if isinstance(value, protocol.Screen):
        return value
    if isinstance(value, StartInfo):
        return screen_from(value)
    return protocol.Screen.model_validate(dict(value))


def _as_active_window(
    value: protocol.ActiveWindow | Mapping[str, Any] | WindowInfo | None,
) -> protocol.ActiveWindow | None:
    if value is None:
        return None
    if isinstance(value, protocol.ActiveWindow):
        return value
    if isinstance(value, WindowInfo):
        return protocol.ActiveWindow(app=value.app, title=value.title)
    return protocol.ActiveWindow.model_validate(dict(value))


def _as_context(value: protocol.TurnContext | Mapping[str, Any] | None) -> protocol.TurnContext:
    if value is None:
        return protocol.TurnContext()
    if isinstance(value, protocol.TurnContext):
        return value
    return protocol.TurnContext.model_validate(dict(value))


def _as_history(
    value: Sequence[protocol.HistoryEntry | Mapping[str, Any]] | None,
) -> list[protocol.HistoryEntry]:
    return [
        entry if isinstance(entry, protocol.HistoryEntry) else protocol.HistoryEntry.model_validate(
            dict(entry)
        )
        for entry in (value or ())
    ]


# -- Logging safety (06 §6.5) --------------------------------------------------------------


class _WireFilter(logging.Filter):
    """Scrub the token out of `websockets`' own lines, and drop any that carries a frame.

    `websockets` logs the upgrade's request headers at DEBUG — which is where the
    `Authorization: Bearer …` value would go — and logs every frame it sends, whose text carries
    the whole `turn.start` JSON including the image. Both are exactly what 06 §6.5 forbids, so
    the client hands `websockets` a logger with this filter attached, and a record that mentions
    a frame never reaches a handler.
    """

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        if _carries_a_frame(record):
            return False
        record.msg = _scrub(record.msg, self._token)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub(arg, self._token) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: _scrub(value, self._token) for key, value in record.args.items()}
        if record.exc_text:
            record.exc_text = redact(record.exc_text, self._token)
        return True


def _carries_a_frame(record: logging.LogRecord) -> bool:
    """Whether a record is one of `websockets`' per-frame debug lines."""
    args = record.args if isinstance(record.args, tuple) else (record.args,)
    if any(isinstance(arg, _WireFrame) for arg in args):
        return True
    try:
        rendered = record.getMessage()
    except Exception:  # noqa: BLE001 - a broken format string is not worth a traceback
        return False
    return _FRAME_MARKER in rendered


def _scrub(value: Any, token: str) -> Any:
    return redact(value, token) if isinstance(value, str) else value


# -- Handlers and the turn in flight --------------------------------------------------------

#: A streamed piece of the reply; it may be a plain function or a coroutine function.
DeltaHandler = Callable[[str], Awaitable[None] | None]

#: Runs one `desktop.*` tool and answers with a fresh frame; it must not raise.
ActionHandler = Callable[[protocol.ActionRequest], Awaitable[protocol.ActionResult]]


@dataclass(slots=True)
class _Pending:
    """One `observe` / `summarize` waiting for the answer whose `re` is its id (02)."""

    future: asyncio.Future[Any]
    expected: type


@dataclass(slots=True)
class _Turn:
    """The turn in flight: its id, its reply future and the two callbacks it uses."""

    id: str
    reply: asyncio.Future[protocol.TurnReply]
    on_delta: DeltaHandler | None = None
    on_action: ActionHandler | None = None
    actions: set[asyncio.Task[None]] = field(default_factory=set)


# -- The client -----------------------------------------------------------------------------


class BiflokClient:
    """One `/v1/desktop` session with Biflok (04 §4.4).

    `connect()` opens one session and raises if it cannot; `start()` keeps a session up by
    reconnecting with the plan's backoff. `turn()` runs one question at a time; `observe()` and
    `summarize()` are request/response with a 30 s timeout; `cancel()` is STOP; `close()` ends it.
    """

    def __init__(  # the hello's fields, each injectable so tests need no server
        self,
        url: str,
        token: str,
        *,
        client: str = CLIENT_NAME,
        version: str = __version__,
        platform: str = PLATFORM_NAME,
        screen: protocol.Screen | Mapping[str, Any] | StartInfo | None = None,
        capabilities: Sequence[str] = CAPABILITIES,
        ping_interval: float | None = protocol.PING_INTERVAL_SECONDS,
        request_timeout: float = REQUEST_TIMEOUT_SECONDS,
        connect_timeout: float | None = CONNECT_TIMEOUT_SECONDS,
        device_name: str | None = None,
        reconnect_delays: Sequence[float] = RECONNECT_DELAYS_SECONDS,
        retry_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        connect: Callable[..., Any] = connect,
    ) -> None:
        self.url = check_tls(url)
        # The one place the token lives on this object. It is never logged, never in a repr.
        try:
            self._token = validate_token(token)
        except SecretError as error:
            # One error family for whoever drives the client; the message quotes no token.
            raise BiflokError(str(error)) from None
        self._client_name = client
        self._version = version
        self._platform = platform
        #: What this computer is called in the hello; read at each (re)connect.
        self.device_name = device_name
        self._screen = _as_screen(screen)
        # android-app-plan/02 §B: this client takes `remote.*` messages from the owner's phone.
        caps = tuple(capabilities)
        self._capabilities = caps if protocol.CAPABILITY_REMOTE in caps else (
            *caps, protocol.CAPABILITY_REMOTE)
        #: Set by the controller: every `remote.*` message from Biflok, and each new session.
        self.on_remote: Callable[[protocol.ServerMessage], Any] | None = None
        self.on_connected: Callable[[], Any] | None = None
        self.ping_interval = ping_interval
        self.request_timeout = request_timeout
        self._connect_timeout = connect_timeout
        self._reconnect_delays = tuple(reconnect_delays)
        self._retry_sleep = retry_sleep
        self._clock = clock
        self._connect = connect
        self._connection: ClientConnection | None = None
        self._welcome: protocol.Welcome | None = None
        self._last_status: protocol.TurnStatus | None = None
        self._turn: _Turn | None = None
        self._on_action: ActionHandler | None = None
        self._pending: dict[str, _Pending] = {}
        self._action_tasks: set[asyncio.Task[None]] = set()
        self._send_lock = asyncio.Lock()
        self._reader: asyncio.Task[None] | None = None
        self._pinger: asyncio.Task[None] | None = None
        self._supervisor: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._disconnected = asyncio.Event()
        self._closing = False
        self._wire_log = logging.getLogger(f"{__name__}.wire")
        self._wire_filter = _WireFilter(self._token)
        self._wire_log.addFilter(self._wire_filter)

    # -- State ------------------------------------------------------------------------------

    @property
    def welcome(self) -> protocol.Welcome | None:
        """What the last `welcome` said, or None while there is no session."""
        return self._welcome

    @property
    def session(self) -> str | None:
        """The server's session id, or None while there is no session."""
        return None if self._welcome is None else self._welcome.session

    @property
    def connected(self) -> bool:
        """Whether a socket is open and has said `welcome`."""
        return self._connection is not None and self._welcome is not None

    @property
    def busy(self) -> bool:
        """Whether a turn is in flight (a second `turn()` is refused)."""
        return self._turn is not None

    @property
    def current_turn_id(self) -> str | None:
        """The id of the turn in flight, or None."""
        return None if self._turn is None else self._turn.id

    @property
    def last_status(self) -> protocol.TurnStatus | None:
        """The last `turn.status` (thinking / acting / waiting_user), for the overlay."""
        return self._last_status

    def __repr__(self) -> str:
        state = "connected" if self.connected else "idle"
        return f"BiflokClient({self.url!r}, {state})"

    # -- Lifecycle --------------------------------------------------------------------------

    async def connect(self) -> protocol.Welcome:
        """Open the socket, send `hello` and wait for `welcome`; raise `BiflokError` if not."""
        if self.connected:
            return self._welcome  # type: ignore[return-value]
        if self._closing:
            raise SessionClosedError("this client has been closed")
        connection = await self._open()
        try:
            welcome = await self._handshake(connection)
        except BaseException:
            await _close_quietly(connection)
            raise
        self._connection = connection
        self._welcome = welcome
        self._disconnected = asyncio.Event()
        self._ready.set()
        self._reader = asyncio.create_task(
            self._read_forever(connection), name="biflok-client-reader"
        )
        if self.ping_interval:
            self._pinger = asyncio.create_task(self._ping_forever(), name="biflok-client-ping")
        log.info(
            "session %s open (bee %s, %s), max %s steps",
            welcome.session,
            welcome.bee.name,
            self.url,
            welcome.settings.max_steps,
        )
        if self.on_connected is not None:
            await _invoke(self.on_connected)
        return welcome

    async def start(self) -> None:
        """Keep a session open: connect now, and reconnect with backoff when it drops (04 §4.4).

        Returns at once; `wait_connected()` is how a caller waits for the first session, and
        `close()` stops the reconnection.
        """
        if self._closing:
            raise SessionClosedError("this client has been closed")
        if self._supervisor is not None:
            return
        self._supervisor = asyncio.create_task(self._keep_connected(), name="biflok-client")

    async def wait_connected(self, timeout: float | None = None) -> protocol.Welcome:
        """Wait for `start()` to have a session; `RequestTimeoutError` if it does not in time."""
        try:
            async with asyncio.timeout(timeout):
                while not self.connected:
                    if self._closing:
                        raise SessionClosedError("this client has been closed")
                    if self._supervisor is None:
                        raise NotConnectedError("start() has not been called")
                    await self._ready.wait()
        except TimeoutError as error:
            raise RequestTimeoutError(
                f"no session to Biflok within {timeout if timeout is not None else 'any'} s"
            ) from error
        return self._welcome  # type: ignore[return-value]

    async def close(self) -> None:
        """End the session: stop reconnecting, close the socket cleanly, settle every waiter."""
        self._closing = True
        supervisor, self._supervisor = self._supervisor, None
        await _cancel(supervisor)
        pinger, self._pinger = self._pinger, None
        await _cancel(pinger)
        # Close the socket while the reader is still draining: the close handshake needs it.
        connection = self._connection
        self._connection = None
        if connection is not None:
            with contextlib.suppress(WebSocketException, OSError, RuntimeError):
                await connection.close(code=CLOSE_NORMAL, reason="bye")
        reader, self._reader = self._reader, None
        await _cancel(reader)
        for task in list(self._action_tasks):
            await _cancel(task)
        self._action_tasks.clear()
        self._forget_connection("closed by the user")
        self._wire_log.removeFilter(self._wire_filter)

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_exception: object) -> None:
        await self.close()

    # -- Opening the socket ----------------------------------------------------------------

    async def _open(self) -> ClientConnection:
        """Open the socket with the bearer header; wrap every failure in `BiflokError`."""
        try:
            return await self._connect(
                self.url,
                additional_headers={"Authorization": f"Bearer {self._token}"},
                # 02 has its own `ping`/`pong` and the server's idle timeout is 120 s; the
                # library's keepalive would be a second, undocumented heartbeat.
                ping_interval=None,
                max_size=protocol.MESSAGE_MAX_BYTES,
                open_timeout=self._connect_timeout,
                logger=self._wire_log,
            )
        except (InvalidHandshake, WebSocketException, OSError, RuntimeError) as error:
            raise ConnectionFailedError(
                self._describe(f"cannot open a session to {self.url}", error)
            ) from error

    async def _handshake(self, connection: ClientConnection) -> protocol.Welcome:
        """Send `hello` and read the answer, which has to be `welcome` (02)."""
        try:
            async with self._send_lock:
                await connection.send(self._hello().model_dump_json())
        except (ConnectionClosed, OSError, RuntimeError) as error:
            raise ConnectionFailedError(self._describe("cannot send the hello", error)) from error
        try:
            async with asyncio.timeout(self.request_timeout):
                raw = await connection.recv()
        except TimeoutError as error:
            raise HandshakeError(
                f"Biflok did not answer the hello within {self.request_timeout:g} s"
            ) from error
        except (ConnectionClosed, OSError) as error:
            raise ConnectionFailedError(
                self._describe("Biflok closed the session before its welcome", error)
            ) from error
        if isinstance(raw, bytes):
            raise HandshakeError("Biflok answered the hello with binary; desktop messages are text")
        try:
            message = protocol.parse_server_message(raw)
        except ValidationError as error:
            raise HandshakeError(
                "Biflok's first message is not a desktop message; check that the URL points at "
                "a Biflok with the Desktop bee enabled"
            ) from error
        if isinstance(message, protocol.ErrorMessage):
            raise ServerError(message.code, self._redact(message.message),
                              retry_after=message.retry_after)
        if not isinstance(message, protocol.Welcome):
            raise HandshakeError(
                f"Biflok answered the hello with {message.type!r}, not a welcome"
            )
        return message

    def _hello(self) -> protocol.Hello:
        """The `hello` for this session (02, client → server)."""
        return protocol.Hello(
            client=self._client_name,
            version=self._version,
            protocol=protocol.PROTOCOL_VERSION,
            platform=self._platform,
            screen=self._screen,
            capabilities=list(self._capabilities),
            device_name=(self.device_name or "").strip()[: protocol.DEVICE_NAME_MAX] or None,
        )

    # -- Reading ----------------------------------------------------------------------------

    async def _read_forever(self, connection: ClientConnection) -> None:
        """Hand every message to `_receive` until the socket ends, then settle what waits."""
        reason = "closed by the user" if self._closing else "closed by Biflok"
        try:
            async for raw in connection:
                await self._receive(raw)
        except ConnectionClosed as error:
            reason = f"closed by Biflok ({error.rcvd.code if error.rcvd else 'no code'})"
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - one bad message must not kill the loop
            reason = f"failed ({type(error).__name__})"
            log.warning("the session to Biflok failed (%s)", type(error).__name__)
        finally:
            self._forget_connection(reason)

    async def _receive(self, raw: str | bytes) -> None:
        """Validate one server message and dispatch it; a bad one is a warning, not a close."""
        if isinstance(raw, bytes):
            log.warning("Biflok sent a binary message; desktop messages are JSON text")
            return
        try:
            message = protocol.parse_server_message(raw)
        except ValidationError:
            # The validation error's own text is never logged: it can quote a field's value.
            log.warning("a message from Biflok did not parse as a desktop message")
            return
        await self._dispatch(message)

    async def _dispatch(self, message: protocol.ServerMessage) -> None:
        """Route one server message to the turn, a pending request or a log line."""
        if isinstance(message, protocol.TurnDelta):
            turn = self._turn_for(message.re)
            if turn is None:
                return
            await _call(turn.on_delta, message.text)
        elif isinstance(message, protocol.TurnStatus):
            self._last_status = message
        elif isinstance(message, protocol.ActionRequest):
            self._start_action(message)
        elif isinstance(message, protocol.TurnReply):
            turn = self._turn_for(message.re)
            if turn is not None and not turn.reply.done():
                turn.reply.set_result(message)
        elif isinstance(message, (protocol.ObserveResult, protocol.SummarizeResult)):
            self._settle(message)
        elif isinstance(message, protocol.ErrorMessage):
            self._fail(message)
        elif isinstance(message, protocol.Welcome):
            log.debug("a second welcome arrived; ignored")
        elif isinstance(message, protocol.Pong):
            pass
        elif isinstance(message, REMOTE_SERVER_MESSAGES):
            if self.on_remote is None:
                log.debug("a %s arrived with nobody to take it", message.type)
                return
            # Its own task: a `remote.turn` runs a whole turn, whose deltas and action requests
            # this reader has to keep delivering meanwhile.
            task = asyncio.create_task(
                _invoke(self.on_remote, message), name=f"biflok-{message.type}"
            )
            self._action_tasks.add(task)
            task.add_done_callback(self._action_tasks.discard)

    async def send_remote(self, message: protocol.ClientMessage) -> bool:
        """Send one phone-relay message (02 §B); False when there is no session, never raises."""
        try:
            await self._send(message)
        except BiflokError as error:
            log.debug("a %s did not reach Biflok (%s)", message.type, type(error).__name__)
            return False
        return True

    def _turn_for(self, turn_id: str) -> _Turn | None:
        turn = self._turn
        return turn if turn is not None and turn.id == turn_id else None

    # -- Actions ----------------------------------------------------------------------------

    def _start_action(self, request: protocol.ActionRequest) -> None:
        """Run one `desktop.*` request in its own task, so deltas and pings keep flowing."""
        turn = self._turn_for(request.re)
        # A request that names no turn in flight still gets answered when the session has a
        # handler from the last turn: the gate is stateless, and the server is waiting 30 s.
        handler = turn.on_action if turn is not None else self._on_action
        if handler is None:
            # Nothing can build an `action.result` without a frame, so the only honest answer
            # is this warning; the server ends the turn with `client_timeout` (02).
            log.warning("an action.request for %s arrived with no action handler", request.tool)
            return
        task = asyncio.create_task(
            self._run_action(request, handler, turn), name=f"biflok-action-{request.id}"
        )
        self._action_tasks.add(task)
        task.add_done_callback(self._action_tasks.discard)
        if turn is not None:
            turn.actions.add(task)
            task.add_done_callback(turn.actions.discard)

    async def _run_action(
        self,
        request: protocol.ActionRequest,
        handler: ActionHandler,
        turn: _Turn | None,
    ) -> None:
        """Await the injected handler and send its `action.result` (which carries a frame)."""
        try:
            result = await handler(request)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a gate that raises must not wedge a turn
            log.warning(
                "the action handler failed for %s (%s); cancelling the turn",
                request.tool,
                type(error).__name__,
            )
            await self._abandon_turn(turn, error)
            return
        if not isinstance(result, protocol.ActionResult):
            log.warning(
                "the action handler for %s returned %s, not an action.result; cancelling the turn",
                request.tool,
                type(result).__name__,
            )
            await self._abandon_turn(turn, TypeError("not an ActionResult"))
            return
        try:
            await self._send(result)
        except BiflokError as error:
            log.warning("an action.result could not be sent (%s)", type(error).__name__)

    async def _abandon_turn(self, turn: _Turn | None, error: BaseException) -> None:
        """A local action failed: STOP the turn so the caller is not left waiting on it."""
        if turn is None:
            return
        if not turn.reply.done():
            turn.reply.set_exception(
                ActionHandlerError(
                    f"the action handler failed ({type(error).__name__}); the turn was cancelled"
                )
            )
        with contextlib.suppress(BiflokError):
            await self._send(protocol.TurnCancel(re=turn.id))

    # -- Turns ------------------------------------------------------------------------------

    async def turn(
        self,
        text: str,
        frame: str | None = None,
        context: protocol.TurnContext | Mapping[str, Any] | None = None,
        active_window: protocol.ActiveWindow | Mapping[str, Any] | WindowInfo | None = None,
        history: Sequence[protocol.HistoryEntry | Mapping[str, Any]] | None = None,
        allow_actions: bool = False,
        on_delta: DeltaHandler | None = None,
        on_action: ActionHandler | None = None,
        *,
        speak: bool = False,
        timeout: float | None = None,
        origin: str = "desktop",
        turn_id: str | None = None,
    ) -> TurnResult:
        """Ask something, run the actions it takes, and return the reply (02 `turn.start`).

        `on_delta` receives the reply text as it streams; `on_action` is handed every
        `action.request` and must return the `action.result` to send back, frame included. One
        turn at a time: a second call while `busy` raises `TurnBusyError` straight away rather
        than queueing. `timeout` is a safety net for a silent server — by default the turn waits
        for Biflok's own `turn.reply` (02 caps the steps, not the clock).
        """
        if self._connection is None:
            raise NotConnectedError("there is no session to Biflok")
        if self._turn is not None:
            raise TurnBusyError("a turn is already running; Biflok allows one at a time")
        start = protocol.TurnStart(
            id=turn_id or str(uuid4()),
            text=text,
            frame=frame,
            active_window=_as_active_window(active_window),
            context=_as_context(context),
            history=_as_history(history),
            allow_actions=allow_actions,
            speak=speak,
            # A phone's turn keeps the phone's id, so both ends name it the same (02 §B).
            origin="phone" if origin == "phone" else "desktop",
            remote_id=turn_id if origin == "phone" else None,
        )
        turn = _Turn(
            id=start.id,
            reply=asyncio.get_running_loop().create_future(),
            on_delta=on_delta,
            on_action=on_action,
        )
        self._turn = turn
        self._on_action = on_action
        try:
            await self._send(start)
            if timeout is None:
                reply = await turn.reply
            else:
                try:
                    reply = await asyncio.wait_for(turn.reply, timeout)
                except TimeoutError as error:
                    # The safety net fired: tell Biflok to stop rather than leave it running.
                    with contextlib.suppress(BiflokError):
                        await self._send(protocol.TurnCancel(re=start.id))
                    raise RequestTimeoutError(
                        f"Biflok did not end the turn within {timeout:g} s"
                    ) from error
        finally:
            self._turn = None
            turn.actions.clear()
        log.debug(
            "turn %s ended (%s, %s steps)", start.id, reply.stopped or "done", reply.steps
        )
        return TurnResult(
            turn_id=start.id,
            text=reply.text,
            stopped=reply.stopped,
            steps=reply.steps,
            audio_url=reply.audio_url,
        )

    async def cancel(self, turn_id: str | None = None) -> bool:
        """STOP: ask Biflok to cancel this turn (the one in flight by default); False if none."""
        target = turn_id
        if target is None:
            target = None if self._turn is None else self._turn.id
        if target is None:
            log.debug("STOP arrived with no turn in flight")
            return False
        try:
            await self._send(protocol.TurnCancel(re=target))
        except BiflokError as error:
            # STOP must never raise: the hotkey's job is to leave the desktop in a safe state.
            log.warning("STOP could not reach Biflok (%s)", type(error).__name__)
            return False
        return True

    # -- Observer requests ------------------------------------------------------------------

    async def observe(
        self,
        frame: str,
        previous: str | None = None,
        active_window: protocol.ActiveWindow | Mapping[str, Any] | WindowInfo | None = None,
        recent_notes: Sequence[str] | None = None,
        summary: str = "",
        *,
        timeout: float | None = None,
    ) -> protocol.ObserveResult:
        """Ask whether the screen is worth a note; answers within the request timeout (02)."""
        request = protocol.Observe(
            id=str(uuid4()),
            frame=frame,
            previous=previous,
            active_window=_as_active_window(active_window),
            recent_notes=list(recent_notes or ()),
            summary=summary,
        )
        if previous is not None and _too_big(request):
            # Two dense frames can pass the cap together; the current one alone is what matters.
            request = request.model_copy(update={"previous": None})
        return await self._request(request, protocol.ObserveResult, timeout)

    async def summarize(
        self,
        notes: Sequence[protocol.NoteEntry | Mapping[str, Any]] | None = None,
        summary: str = "",
        *,
        timeout: float | None = None,
    ) -> protocol.SummarizeResult:
        """Compact these notes into a session summary; answers within the request timeout."""
        request = protocol.Summarize(
            id=str(uuid4()),
            notes=[
                note if isinstance(note, protocol.NoteEntry) else protocol.NoteEntry.model_validate(
                    dict(note)
                )
                for note in (notes or ())
            ],
            summary=summary,
        )
        return await self._request(request, protocol.SummarizeResult, timeout)

    async def _request(
        self,
        message: protocol.Observe | protocol.Summarize,
        expected: type,
        timeout: float | None,
    ) -> Any:
        """Send one request and wait for the answer with its id, or time out."""
        if self._connection is None:
            raise NotConnectedError("there is no session to Biflok")
        wait = self.request_timeout if timeout is None else timeout
        pending = _Pending(future=asyncio.get_running_loop().create_future(), expected=expected)
        self._pending[message.id] = pending
        try:
            await self._send(message)
            try:
                return await asyncio.wait_for(pending.future, wait)
            except TimeoutError as error:
                raise RequestTimeoutError(
                    f"Biflok did not answer the {message.type} within {wait:g} s"
                ) from error
        finally:
            self._pending.pop(message.id, None)

    def _settle(self, message: protocol.ObserveResult | protocol.SummarizeResult) -> None:
        """Hand an answer to the request whose id is in its `re`."""
        pending = self._pending.get(message.re)
        if pending is None:
            log.debug("an answer for an unknown %s id arrived; ignored", message.type)
            return
        if pending.future.done():
            return
        if not isinstance(message, pending.expected):
            pending.future.set_exception(
                BiflokError(f"Biflok answered with {message.type}, not {pending.expected.__name__}")
            )
            return
        pending.future.set_result(message)

    def _fail(self, message: protocol.ErrorMessage) -> None:
        """An `error` from Biflok fails what is waiting for that `re`."""
        if message.re is not None:
            pending = self._pending.get(message.re)
            if pending is not None and not pending.future.done():
                pending.future.set_exception(
                    ServerError(message.code, self._redact(message.message),
                                retry_after=message.retry_after)
                )
                return
            turn = self._turn_for(message.re)
            if turn is not None and not turn.reply.done():
                turn.reply.set_exception(
                    ServerError(message.code, self._redact(message.message),
                                retry_after=message.retry_after)
                )
                return
        log.warning("Biflok reported an error (%s)", message.code)

    # -- Sending ----------------------------------------------------------------------------

    async def _send(self, message: protocol.ClientMessage) -> None:
        """Send one client message, serialised so two tasks never interleave one."""
        connection = self._connection
        if connection is None:
            raise NotConnectedError("there is no session to Biflok")
        payload = message.model_dump_json()
        if len(payload.encode("utf-8")) > protocol.MESSAGE_MAX_BYTES:
            # Biflok would close the whole session with 1009; refuse this one message instead.
            raise MessageTooBigError(
                f"a {message.type} message of {len(payload)} bytes is over the size cap"
            )
        try:
            async with self._send_lock:
                await connection.send(payload)
        except (ConnectionClosed, OSError, RuntimeError) as error:
            raise SessionClosedError(
                self._describe("the session to Biflok ended before the message went out", error)
            ) from error

    async def _ping_forever(self) -> None:
        """Send `ping` every 30 s, which is what keeps the server's 120 s idle timer open."""
        interval = self.ping_interval or protocol.PING_INTERVAL_SECONDS
        while True:
            await asyncio.sleep(interval)
            try:
                await self._send(protocol.Ping())
            except BiflokError as error:
                log.debug("stopping pings (%s)", type(error).__name__)
                return

    # -- Reconnection -----------------------------------------------------------------------

    async def _keep_connected(self) -> None:
        """Connect, wait for the session to end, back off, connect again (04 §4.4)."""
        backoff = reconnect_backoff(self._reconnect_delays)
        while not self._closing:
            started = self._clock()
            try:
                await self.connect()
            except BiflokError as error:
                log.warning("Biflok is not reachable (%s); retrying", self._redact(str(error)))
            else:
                await self._disconnected.wait()
                if self._closing:
                    break
                if self._clock() - started >= STABLE_SESSION_SECONDS:
                    backoff = reconnect_backoff(self._reconnect_delays)
            if self._closing:
                break
            delay = next(backoff)
            log.info("reconnecting to Biflok in %g s", delay)
            await self._retry_sleep(delay)

    def _forget_connection(self, reason: str) -> None:
        """Drop the socket: fail whoever was waiting and let the supervisor reconnect."""
        self._connection = None
        self._welcome = None
        self._last_status = None
        self._ready.clear()
        reader, self._reader = self._reader, None
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
        pinger, self._pinger = self._pinger, None
        if pinger is not None and pinger is not asyncio.current_task():
            pinger.cancel()
        self._disconnected.set()
        for pending in list(self._pending.values()):
            if not pending.future.done():
                pending.future.set_exception(
                    SessionClosedError(f"the session to Biflok ended ({reason})")
                )
        self._pending.clear()
        turn = self._turn
        if turn is not None and not turn.reply.done():
            turn.reply.set_exception(
                SessionClosedError(f"the session to Biflok ended during the turn ({reason})")
            )
        log.info("the session to Biflok ended (%s)", reason)

    # -- Keeping the token out of everything ------------------------------------------------

    def _redact(self, text: str) -> str:
        """`text` with the token (and any bearer value) scrubbed out (06 §6.5)."""
        return redact(text, self._token)

    def _describe(self, what: str, error: BaseException) -> str:
        """One line about `error`, redacted: its type and message, never the header."""
        return self._redact(f"{what}: {type(error).__name__}: {error}")


async def _cancel(task: asyncio.Task[None] | None) -> None:
    """Cancel one task and wait for it to stop, whatever it was doing."""
    if task is None or task.done():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


async def _close_quietly(connection: ClientConnection) -> None:
    """Close a socket whose handshake failed, without letting that failure escape."""
    with contextlib.suppress(WebSocketException, OSError, RuntimeError):
        await connection.close(code=CLOSE_NORMAL, reason="no welcome")


async def _call(handler: DeltaHandler | None, text: str) -> None:
    """Call a delta handler, awaiting it when it is a coroutine function."""
    if handler is None:
        return
    result = handler(text)
    if asyncio.iscoroutine(result):
        await result


async def _invoke(handler: Callable[..., Any], *args: Any) -> None:
    """Call a controller hook, awaiting it when it returns a coroutine; a failing hook is logged."""
    try:
        result = handler(*args)
        if asyncio.iscoroutine(result):
            await result
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - one bad hook must not end the session
        log.warning("a remote hook failed (%s)", type(error).__name__)


__all__ = [
    "MessageTooBigError",
    "CLIENT_NAME",
    "CLOSE_NORMAL",
    "CONNECT_TIMEOUT_SECONDS",
    "DESKTOP_PATH",
    "PLATFORM_NAME",
    "RECONNECT_DELAYS_SECONDS",
    "REQUEST_TIMEOUT_SECONDS",
    "STABLE_SESSION_SECONDS",
    "ActionHandler",
    "ActionHandlerError",
    "BiflokClient",
    "BiflokError",
    "ConnectionFailedError",
    "DeltaHandler",
    "HandshakeError",
    "NotConnectedError",
    "RequestTimeoutError",
    "ServerError",
    "SessionClosedError",
    "TLSRequiredError",
    "TurnBusyError",
    "TurnResult",
    "check_tls",
    "desktop_url",
    "reconnect_backoff",
    "screen_from",
]
