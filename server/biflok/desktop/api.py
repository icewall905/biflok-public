"""The Desktop bee's `/v1/desktop` WebSocket: the token check, the handshake, the loop.

02-protocol.md is the contract. A socket presents an API token in its `Authorization: Bearer`
header; only a token that is live, carries `can_desktop` and is bound to a person may open a
session (a `full` token without a person has nobody for the bee to act as). The socket is then
accepted, `hello` is expected, `welcome` answers it, and every further message is validated
against the protocol models and handed to :class:`~biflok.desktop.sessions.DesktopSession`.

The limits are the protocol's, read from `protocol.py` so both sides agree: a message over
2 MiB closes 1009, a third socket for one token closes 1013, 120 s without a message closes
1000, and a bad or late `hello` closes 1002 after `error {code:"protocol"}`.

The turn loop is DB-08 and the observer is DB-09; they install themselves in
`sessions.HANDLERS`, and this module needs no change when they land. Their `POST` routes
(DB-10's speech) join `router` at the bottom of this file.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
from typing import NamedTuple
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.applications import Starlette

from .. import api_tokens
from . import protocol, sessions
from .registry import registry_for
from . import settings as desktop_settings
from .protocol import ErrorMessage, Ping, Pong
from .settings import DesktopSettings

LOGGER = logging.getLogger("biflok.desktop")

#: The client messages that only the phone relay reads (android-app-plan/02 §B).
REMOTE_CLIENT_MESSAGES = (
    protocol.RemoteState, protocol.ConfirmPending, protocol.ConfirmDone, protocol.AskPending,
    protocol.AskDone, protocol.SnapshotResult,
)

router = APIRouter()

#: The hive's built-in Desktop bee (03 §3.2); the welcome names it even before it is seeded.
DESKTOP_BEE_ID = "desktop"
DESKTOP_BEE_NAME = "Desktop"

#: 1011: the server hit a problem that is not the client's, so the socket cannot go on.
CLOSE_UNAVAILABLE = 1011
#: The close codes a client sends when it means to end a session rather than to drop it.
CLEAN_CLOSES = frozenset({1000, 1001, 1005})

#: `error.code` values this route adds; 02 lets a server add its own.
ERROR_MALFORMED = "malformed"      # the message is not a valid client message
ERROR_UNSUPPORTED = "unsupported"  # DB-08/DB-09 have not installed a handler yet
ERROR_DISABLED = "disabled"        # the kill switch in the Desktop settings is off
ERROR_UNAVAILABLE = "unavailable"  # Biflok could not reach its database


@dataclass
class DesktopSockets:
    """The sockets each token holds open, and the limits the route applies.

    One object per application (`app.state.desktop_sockets`), created on first use, so the
    counts are shared by every socket the process serves. A second worker process would keep
    its own counts; Biflok runs one.
    """

    limit: int = protocol.SOCKETS_PER_TOKEN
    idle_timeout: float = protocol.IDLE_TIMEOUT_SECONDS
    message_limit: int = protocol.MESSAGE_MAX_BYTES
    counts: dict[int, int] = field(default_factory=dict)

    def count(self, token_id: int) -> int:
        """How many sockets this token holds open right now."""
        return self.counts.get(token_id, 0)

    def open(self, token_id: int) -> bool:
        """Take a slot for one more socket, or False when the token is at its limit."""
        if self.count(token_id) >= self.limit:
            return False
        self.counts[token_id] = self.count(token_id) + 1
        return True

    def close(self, token_id: int) -> None:
        """Give a slot back, whatever ended the socket."""
        remaining = self.count(token_id) - 1
        if remaining > 0:
            self.counts[token_id] = remaining
        else:
            self.counts.pop(token_id, None)

    def active(self) -> int:
        """Every socket this process holds open, for a health glance or a test."""
        return sum(self.counts.values())


class _Read(NamedTuple):
    """What one read from the socket produced: text, or the reason the session is over."""

    text: str | None = None
    end_reason: str | None = None


@router.websocket("/v1/desktop")
async def desktop_socket(socket: WebSocket) -> None:
    """One Desktop session, from the token check to the row that says it ended."""
    token = await _token(socket)
    if token is None:
        return
    token_id = int(token["id"])
    sockets = _sockets(socket.app)
    if not sockets.open(token_id):
        # 02: a third socket for the same token. The two open ones keep working.
        await socket.close(code=protocol.CLOSE_TRY_AGAIN_LATER)
        return
    session: sessions.DesktopSession | None = None
    end_reason = sessions.END_SOCKET_LOST
    try:
        await socket.accept()
        session = await _handshake(socket, token_id=token_id, person_key=str(token["person_key"]),
                                   sockets=sockets)
        if session is not None:
            await registry_for(socket.app).register(socket.app.state.db, session)
            end_reason = await _dispatch(socket, session, sockets)
    except Exception as error:  # noqa: BLE001 - the socket must still be closed and recorded
        end_reason = sessions.END_ERROR
        LOGGER.warning("A desktop session failed: %s", type(error).__name__)
    finally:
        sockets.close(token_id)
        if session is not None:
            await registry_for(socket.app).unregister(session, end_reason)
            await _end(socket.app.state.db, session, end_reason)


async def _token(socket: WebSocket) -> dict | None:
    """The stored token behind the upgrade's `Authorization` header, or None after a 1008.

    A token is a secret (06 §6.5): nothing here logs, re-raises or answers with the header.
    A refusal is one generic line and a close code, and that is all anyone sees.
    """
    scheme, _, presented = socket.headers.get("authorization", "").partition(" ")
    presented = presented.strip()
    if scheme.casefold() != "bearer" or not presented:
        await socket.close(code=protocol.CLOSE_POLICY_VIOLATION)
        return None
    try:
        token = await api_tokens.resolve(socket.app.state.db, presented)
    except SQLAlchemyError:
        LOGGER.warning("A desktop socket could not check its token")
        await socket.close(code=CLOSE_UNAVAILABLE)
        return None
    if token is None or not token["can_desktop"] or not token["person_key"]:
        LOGGER.warning("A desktop socket was refused: the token may not open one")
        await socket.close(code=protocol.CLOSE_POLICY_VIOLATION)
        return None
    return token


async def _handshake(socket: WebSocket, *, token_id: int, person_key: str,
                     sockets: DesktopSockets) -> sessions.DesktopSession | None:
    """Wait for `hello`, refuse anything else, and answer it with `welcome`.

    Returns None when there is no session to run: the socket is already closed, with
    `error {code:"protocol"}` and 1002 when it did not open in this protocol.
    """
    engine = socket.app.state.db
    read = await _read(socket, sockets)
    if read.text is None:
        return None
    try:
        message = protocol.parse_client_message(read.text)
    except ValidationError:
        await _refuse(socket, protocol.CLOSE_PROTOCOL_ERROR, protocol.ERROR_PROTOCOL,
                      "The first message must be a hello.")
        return None
    if not isinstance(message, protocol.Hello):
        await _refuse(socket, protocol.CLOSE_PROTOCOL_ERROR, protocol.ERROR_PROTOCOL,
                      "The first message must be a hello.")
        return None
    if message.protocol != protocol.PROTOCOL_VERSION:
        await _refuse(socket, protocol.CLOSE_PROTOCOL_ERROR, protocol.ERROR_PROTOCOL,
                      f"This Biflok speaks desktop protocol {protocol.PROTOCOL_VERSION}.")
        return None
    try:
        settings: DesktopSettings = await desktop_settings.read(engine)
    except SQLAlchemyError:
        await _refuse(socket, CLOSE_UNAVAILABLE, ERROR_UNAVAILABLE,
                      "Biflok could not read the Desktop settings.")
        return None
    if not settings.enabled:
        # 03 §3.1: `desktop.enabled` off refuses every desktop session.
        await _refuse(socket, protocol.CLOSE_POLICY_VIOLATION, ERROR_DISABLED,
                      "The Desktop bee is switched off.")
        return None
    session = sessions.DesktopSession(
        session_id=uuid4(), token_id=token_id, person_key=person_key, hello=message,
        settings=settings, send=_sender(socket),
    )
    try:
        await sessions.start_session(engine, session)
    except SQLAlchemyError:
        LOGGER.warning("A desktop session row could not be opened")
        await _refuse(socket, CLOSE_UNAVAILABLE, ERROR_UNAVAILABLE,
                      "Biflok could not open a Desktop session.")
        return None
    await session.send(protocol.Welcome(
        session=str(session.session_id), bee=await _bee(engine),
        settings=protocol.WelcomeSettings(
            max_steps=settings.max_steps, observe_min_seconds=settings.observe_min_seconds,
            confirm_tools=list(settings.confirm_tools),
        ),
    ))
    return session


async def _dispatch(socket: WebSocket, session: sessions.DesktopSession,
                    sockets: DesktopSockets) -> str:
    """Answer the client's messages one at a time; returns why the session ended."""
    relay = registry_for(socket.app)
    while True:
        read = await _read(socket, sockets)
        if read.text is None:
            return read.end_reason or sessions.END_SOCKET_LOST
        try:
            message = protocol.parse_client_message(read.text)
        except ValidationError as invalid:
            # A frame over its own limit is `bad_frame` (02), anything else `malformed`;
            # neither quotes the payload, and neither closes the socket.
            code, text_value = _refusal(invalid)
            await session.send(ErrorMessage(code=code, message=text_value))
            continue
        if isinstance(message, Ping):
            await session.send(Pong())
        elif isinstance(message, protocol.Hello):
            await _refuse(socket, protocol.CLOSE_PROTOCOL_ERROR, protocol.ERROR_PROTOCOL,
                          "The session already has its hello.")
            return sessions.END_PROTOCOL_ERROR
        elif isinstance(message, protocol.TurnStart):
            started = session.begin_turn(message)
            if started == "busy":
                await session.send(ErrorMessage(code=protocol.ERROR_BUSY, re=message.id,
                                                message="A turn is already running."))
            elif started == "unsupported":
                await session.send(ErrorMessage(code=ERROR_UNSUPPORTED, re=message.id,
                                                message="The turn loop is not installed."))
            else:
                await relay.turn_started(session, message)
        elif isinstance(message, protocol.ActionResult):
            if session.deliver_action_result(message):
                await relay.action_result(session, message)
        elif isinstance(message, protocol.TurnCancel):
            session.cancel(message.re)
        elif isinstance(message, protocol.Observe):
            if not session.begin_observe(message):
                await session.send(ErrorMessage(code=ERROR_UNSUPPORTED, re=message.id,
                                                message="The observer is not installed."))
        elif isinstance(message, protocol.Summarize):
            if not session.begin_summarize(message):
                await session.send(ErrorMessage(code=ERROR_UNSUPPORTED, re=message.id,
                                                message="The summarizer is not installed."))
        elif isinstance(message, REMOTE_CLIENT_MESSAGES):
            # android-app-plan/02 §B: what the phone relay needs to hear from the PC.
            await relay.client_message(session, message)


async def _read(socket: WebSocket, sockets: DesktopSockets) -> _Read:
    """Read one client message, closing the socket when it is late, binary or too big."""
    try:
        async with asyncio.timeout(sockets.idle_timeout):
            event = await socket.receive()
    except TimeoutError:
        await socket.close(code=protocol.CLOSE_IDLE)
        return _Read(end_reason=sessions.END_CLIENT_TIMEOUT)
    if event["type"] == "websocket.disconnect":
        clean = int(event.get("code", 1005)) in CLEAN_CLOSES
        return _Read(end_reason=sessions.END_NORMAL if clean else sessions.END_SOCKET_LOST)
    payload: str | bytes = event.get("text") if event.get("text") is not None else event.get("bytes", b"")
    size = len(payload.encode()) if isinstance(payload, str) else len(payload)
    if size > sockets.message_limit:
        await socket.close(code=protocol.CLOSE_MESSAGE_TOO_BIG)
        return _Read(end_reason=sessions.END_MESSAGE_TOO_BIG)
    if not isinstance(payload, str):
        await _refuse(socket, protocol.CLOSE_PROTOCOL_ERROR, protocol.ERROR_PROTOCOL,
                      "Desktop messages are JSON text.")
        return _Read(end_reason=sessions.END_PROTOCOL_ERROR)
    return _Read(text=payload)


async def _refuse(socket: WebSocket, code: int, error: str, message: str) -> None:
    """Answer with one `error` and close: a refused handshake is a close, not a session."""
    try:
        await socket.send_text(ErrorMessage(code=error, message=message).model_dump_json())
    except (RuntimeError, WebSocketDisconnect):  # the socket was already gone
        pass
    await socket.close(code=code)


def _refusal(invalid: ValidationError) -> tuple[str, str]:
    """The `error.code` and a payload-free line for one message that did not validate.

    A frame that is not an image within the limits is 02's `bad_frame`; anything else does
    not parse. The message never quotes the payload, and a validation error's own text is
    never sent, because it can carry a piece of one (06 §6.5).
    """
    for detail in invalid.errors():
        if {"frame", "previous"} & set(detail.get("loc", ())):
            return protocol.ERROR_BAD_FRAME, "The frame is not a JPEG, PNG or WebP within the limits."
    return ERROR_MALFORMED, "The message is not a valid client message."


def _sender(socket: WebSocket) -> sessions.Sender:
    """A send function for one socket, serialised so two tasks never interleave a frame.

    The dispatch loop answers `pong` and errors while DB-08's turn loop streams `turn.delta`
    and `action.request` from its own task; one lock keeps whole messages whole, in order.
    """
    lock = asyncio.Lock()

    async def send(message: protocol.ServerMessage) -> None:
        async with lock:
            await socket.send_text(message.model_dump_json())

    return send


async def _bee(engine: AsyncEngine) -> protocol.BeeInfo:
    """The Desktop bee as the hive seeds it, or its own name when the row is not there yet.

    DB-06 seeds the bee; a session that starts before the seed has run — a test, or a
    deployment that has not restarted — still gets a usable bee rather than no welcome.
    """
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(
                text("SELECT name, avatar FROM bees WHERE id = :id"), {"id": DESKTOP_BEE_ID},
            )).mappings().first()
    except SQLAlchemyError:
        row = None
    return bee_info(row)


def bee_info(row: Mapping | None) -> protocol.BeeInfo:
    """A `bees` row as the welcome names it, with the route's own defaults for no row."""
    name = row["name"] if row is not None and row["name"] else DESKTOP_BEE_NAME
    return protocol.BeeInfo(id=DESKTOP_BEE_ID, name=name,
                            avatar_url=_avatar_url(row["avatar"] if row is not None else None))


def _avatar_url(avatar: str | None) -> str | None:
    """The console's portrait path for a bee's avatar slug: a relative URL the client joins."""
    return f"/avatars/bees/{avatar}.webp" if avatar else None


async def _end(engine: AsyncEngine, session: sessions.DesktopSession, reason: str) -> None:
    """Stop the session's work and close its row, even when this task is being cancelled.

    A socket that goes away takes the route's task with it, and the row still has to say
    when the session ended. The write therefore runs as its own task, shielded from that
    cancellation, and reports its own failure.
    """
    recorder = asyncio.create_task(_record_end(engine, session, reason),
                                  name=f"desktop-end-{session.session_id}")
    try:
        await asyncio.shield(recorder)
    except asyncio.CancelledError:
        recorder.add_done_callback(_report_end_failure)
        raise


async def _record_end(engine: AsyncEngine, session: sessions.DesktopSession, reason: str) -> None:
    """Stop whatever the session was running, then close its row whatever that did."""
    try:
        await session.shutdown(reason)
    except Exception as error:  # noqa: BLE001 - the row still has to be closed
        LOGGER.warning("A desktop session did not stop cleanly: %s", type(error).__name__)
    await sessions.finish_session(engine, session)


def _report_end_failure(task: asyncio.Task) -> None:
    """Consume a shielded write's outcome: the socket is gone, so a log line is all there is."""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        LOGGER.warning("A desktop session row could not be closed: %s", type(error).__name__)


def _sockets(app: Starlette) -> DesktopSockets:
    """The application's socket registry, made on first use.

    `create_app` does not build it, so a deployment needs no extra wiring and a test can
    install its own with a short idle timeout.
    """
    sockets: DesktopSockets | None = getattr(app.state, "desktop_sockets", None)
    if sockets is None:
        sockets = DesktopSockets()
        app.state.desktop_sockets = sockets
    return sockets


# -- Routes the tickets after this one add --------------------------------------------------
#
# DB-09 (the observer's own endpoints), DB-10 (`POST /v1/desktop/transcribe`,
# `POST /v1/desktop/speak`) and DB-11 (`GET /admin/api/desktop/sessions`,
# `GET /agent/api/desktop/sessions`) bring their own modules and join this router here, for
# example
#     from . import speech as desktop_speech
#     router.include_router(desktop_speech.router)
# so the WebSocket route above is never edited to add one.

from . import speech as desktop_speech  # noqa: E402 - joined after the route, as documented above

router.include_router(desktop_speech.router)

from . import listing as desktop_listing  # noqa: E402 - DB-11, joined the same way

router.include_router(desktop_listing.router)

from . import remote as desktop_remote  # noqa: E402 - the phone socket, joined the same way

router.include_router(desktop_remote.router)

