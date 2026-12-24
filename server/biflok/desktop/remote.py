"""The phone's socket to Desktop Bee: `/admin/api/desktop/remote` (android-app-plan/03 §3.4).

The Android app signs in like the console, so this socket authenticates with the
`biflok_session` cookie, not a token. The account must be linked to a person
(`identity.console_account`): a phone controls its own person's PC and nobody else's, admins
included (02 §A). `desktop.remote_enabled` is the admin's kill switch; each PC opts in on its
own (`remote.state {allowed}`).

The socket only relays: a phone's turn becomes `remote.turn` on the PC's `/v1/desktop`
session, where the client runs it like a typed turn, with its own safety gate and confirm
cards. Everything the PC's turn does comes back through :mod:`.registry`.

`GET /admin/api/desktop/live` lists the same sessions for a screen that is not on the socket yet.
(`/admin/api/desktop/sessions` is the older admin-only history table, a different thing.)

Audit rows carry ids only, never turn text (06 §6.2).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from .. import api_tokens, auth, identity
from . import protocol
from . import remote_protocol as rp
from . import settings as desktop_settings
from .registry import DesktopRegistry, LiveDesktop, PhoneLink, registry_for

LOGGER = logging.getLogger("biflok.desktop.remote")

router = APIRouter()

AUDIT_ATTACH = "desktop.remote.attach"
AUDIT_TURN = "desktop.remote.turn"
AUDIT_SNAPSHOT = "desktop.remote.snapshot"

#: How often an open phone socket re-checks its sign-in and the kill switch (pings come every 30 s).
RECHECK_SECONDS = 30.0


@router.get("/admin/api/desktop/live")
async def live_sessions(request: Request,
                        user: Annotated[dict, Depends(auth.session_user)]) -> dict:
    """The live Desktop Bee sessions this account may see, in the phone socket's shape."""
    principal = await identity.console_account(request.app.state, user["username"])
    person = principal.person_key if principal is not None else ""
    is_admin = user["role"] == "admin"
    if not person and not is_admin:
        return {"items": []}
    return {"items": registry_for(request.app).visible_to(person or "", is_admin)}


@router.websocket("/admin/api/desktop/remote")
async def phone_socket(socket: WebSocket) -> None:
    """One phone, from the cookie check to its last message."""
    engine = socket.app.state.db
    await socket.accept()
    token = socket.cookies.get(auth.COOKIE, "")
    try:
        user = await auth.user_for_token(engine, token)
    except SQLAlchemyError:
        await socket.close(code=1011)
        return
    if user is None:
        await socket.close(code=rp.CLOSE_UNAUTHENTICATED)
        return
    principal = await identity.console_account(socket.app.state, user["username"])
    if principal is None or not principal.person_key:
        await socket.close(code=rp.CLOSE_NO_PERSON)
        return
    if not await _enabled(engine):
        await _send(socket, rp.PhoneError(code=rp.ERROR_DISABLED,
                                          message="Phone control is switched off in Biflok."))
        await socket.close(code=rp.CLOSE_DISABLED)
        return
    registry = registry_for(socket.app)
    person = principal.person_key
    if registry.phone_count(person) >= rp.PHONE_SOCKETS_PER_PERSON:
        await socket.close(code=protocol.CLOSE_TRY_AGAIN_LATER)
        return
    phone = PhoneLink(person_key=person, username=user["username"],
                      is_admin=user["role"] == "admin", send=_sender(socket))
    registry.add_phone(phone)
    try:
        if not await _hello(socket, phone, user):
            return
        await phone.deliver(await registry.sessions_for(phone))
        await _serve(socket, registry, phone, token)
    except WebSocketDisconnect:
        pass
    except Exception as error:  # noqa: BLE001 - the phone's slot must still be given back
        LOGGER.warning("A phone socket failed: %s", type(error).__name__)
    finally:
        await registry.remove_phone(phone)


async def _hello(socket: WebSocket, phone: PhoneLink, user: dict) -> bool:
    try:
        async with asyncio.timeout(rp.HELLO_TIMEOUT_SECONDS):
            raw = await socket.receive_text()
        message = rp.parse_phone_message(raw)
    except (TimeoutError, ValidationError, KeyError):
        message = None
    if not isinstance(message, rp.PhoneHello) or message.protocol != protocol.PROTOCOL_VERSION:
        await _send(socket, rp.PhoneError(code=rp.ERROR_BAD_REQUEST,
                                          message="The first message must be a hello."))
        await socket.close(code=protocol.CLOSE_PROTOCOL_ERROR)
        return False
    await phone.deliver(rp.PhoneWelcome(person=phone.person_key, role=user["role"],
                                        remote_enabled=True))
    return True


async def _serve(socket: WebSocket, registry: DesktopRegistry, phone: PhoneLink,
                 token: str) -> None:
    engine = socket.app.state.db
    checked = time.monotonic()
    while True:
        if phone.closed:  # a send to this phone stalled or failed: drop the socket
            await socket.close(code=protocol.CLOSE_IDLE)
            return
        try:
            async with asyncio.timeout(rp.PHONE_IDLE_TIMEOUT_SECONDS):
                event = await socket.receive()
        except TimeoutError:
            await socket.close(code=protocol.CLOSE_IDLE)
            return
        if event["type"] == "websocket.disconnect":
            return
        raw = event.get("text")
        if raw is None:
            await socket.close(code=protocol.CLOSE_PROTOCOL_ERROR)
            return
        if len(raw.encode()) > rp.PHONE_MESSAGE_MAX_BYTES:
            await socket.close(code=protocol.CLOSE_MESSAGE_TOO_BIG)
            return
        if time.monotonic() - checked >= RECHECK_SECONDS:
            # A sign-out or the kill switch ends a phone that is already connected too.
            checked = time.monotonic()
            if not await _still_allowed(socket, registry, phone, token):
                return
        try:
            message = rp.parse_phone_message(raw)
        except ValidationError:
            await phone.deliver(rp.PhoneError(code=rp.ERROR_BAD_REQUEST,
                                              message="That is not a phone message."))
            continue
        await _handle(engine, registry, phone, message)


async def _handle(engine: Any, registry: DesktopRegistry, phone: PhoneLink, message: Any) -> None:
    if isinstance(message, rp.PhonePing):
        await phone.deliver(rp.PhonePong())
        return
    if isinstance(message, rp.PhoneHello):
        await phone.deliver(rp.PhoneError(code=rp.ERROR_BAD_REQUEST, message="Already said hello."))
        return
    if isinstance(message, rp.Attach):
        if not await _enabled(engine):
            await phone.deliver(rp.PhoneError(code=rp.ERROR_DISABLED,
                                              message="Phone control is switched off in Biflok."))
            return
        live = await registry.attach(phone, message.session)
        if live is None:
            code = rp.ERROR_OFFLINE if registry.get(message.session) is None else rp.ERROR_NOT_CONTROLLABLE
            await phone.deliver(rp.PhoneError(code=code, message="You cannot attach to that session."))
            return
        await phone.deliver(rp.Attached(
            session=live.session_id, state=live.item(phone.person_key),
            history=[rp.RemoteHistoryEntry(**entry) for entry in live.history]))
        await _audit(engine, live, AUDIT_ATTACH, phone)
        return
    if isinstance(message, rp.Detach):
        await registry.detach(phone)
        return
    re = getattr(message, "id", None) or getattr(message, "re", None)
    live = registry.get(phone.attached) if phone.attached else None
    if live is None:
        await phone.deliver(rp.PhoneError(re=re, code=rp.ERROR_NOT_ATTACHED,
                                          message="Attach to a session first."))
        return
    session = live.session
    if isinstance(message, rp.PhoneCancel):
        # STOP only ever reduces what runs, so it goes through even after the PC opted out or
        # the kill switch went off mid-turn (06 §6.1 item 6).
        live.pending_turns.pop(message.re, None)
        await session.send(protocol.RemoteCancel(re=live.client_id(message.re)))
        return
    if not live.item(phone.person_key).controllable:
        await phone.deliver(rp.PhoneError(re=re, code=rp.ERROR_NOT_CONTROLLABLE,
                                          message="This PC does not allow control from your phone."))
        return
    if not await _enabled(engine):
        await phone.deliver(rp.PhoneError(re=re, code=rp.ERROR_DISABLED,
                                          message="Phone control is switched off in Biflok."))
        return
    if isinstance(message, rp.PhoneTurn):
        if live.busy:
            await phone.deliver(rp.PhoneError(re=message.id, code=rp.ERROR_BUSY,
                                              message="Desktop Bee is busy with another turn."))
            return
        registry.turn_wait(live, phone, message.id)
        await session.send(protocol.RemoteTurn(id=message.id, text=message.text,
                                               allow_actions=message.allow_actions,
                                               speak=message.speak))
        await registry.update(live.session_id)
        await _audit(engine, live, AUDIT_TURN, phone, turn=message.id)
    elif isinstance(message, rp.PhoneConfirm):
        await session.send(protocol.RemoteConfirm(re=message.re, ok=message.ok))
    elif isinstance(message, rp.PhoneAnswer):
        await session.send(protocol.RemoteAnswer(re=message.re, text=message.text))
    elif isinstance(message, rp.PhoneWatch):
        await session.send(protocol.RemoteWatch(on=message.on))
    elif isinstance(message, rp.PhoneSnapshot):
        await _snapshot(engine, registry, live, phone, message)


async def _snapshot(engine: Any, registry: DesktopRegistry, live: LiveDesktop,
                    phone: PhoneLink, message: rp.PhoneSnapshot) -> None:
    waited = time.monotonic() - live.last_snapshot
    if waited < rp.SNAPSHOT_MIN_INTERVAL_SECONDS:
        await phone.deliver(rp.PhoneError(
            re=message.id, code=rp.ERROR_RATE_LIMITED, message="One screen a second.",
            retry_after=round(rp.SNAPSHOT_MIN_INTERVAL_SECONDS - waited, 1)))
        return
    live.last_snapshot = time.monotonic()
    registry.snapshot_wait(live, phone, message.id)
    await live.session.send(protocol.RemoteSnapshot(id=message.id))
    await _audit(engine, live, AUDIT_SNAPSHOT, phone)


async def _still_allowed(socket: WebSocket, registry: DesktopRegistry, phone: PhoneLink,
                         token: str) -> bool:
    """Re-check the session cookie and the kill switch; close the socket when either is gone."""
    engine = socket.app.state.db
    try:
        user = await auth.user_for_token(engine, token)
    except SQLAlchemyError:
        return True  # the database blinked: keep the phone until the next check
    if user is None:
        await registry.detach(phone)
        await socket.close(code=rp.CLOSE_UNAUTHENTICATED)
        return False
    if not await _enabled(engine):
        await registry.detach(phone)
        await _send(socket, rp.PhoneError(code=rp.ERROR_DISABLED,
                                          message="Phone control is switched off in Biflok."))
        await socket.close(code=rp.CLOSE_DISABLED)
        return False
    return True


async def _enabled(engine: Any) -> bool:
    try:
        settings = await desktop_settings.read(engine)
    except SQLAlchemyError:
        return False
    return settings.enabled and settings.remote_enabled


async def _audit(engine: Any, live: LiveDesktop, action: str, phone: PhoneLink,
                 **ids: str) -> None:
    """Ids only: the session, the phone's account and, for a turn, its id. Never text."""
    try:
        await api_tokens.record_audit(
            engine, live.session.token_id, action,
            {"session": live.session_id, "by": phone.username, **ids})
    except (SQLAlchemyError, ValueError, RuntimeError):
        LOGGER.warning("A phone remote audit row could not be written")


def _sender(socket: WebSocket):
    lock = asyncio.Lock()

    async def send(payload: str) -> None:
        async with lock:
            await socket.send_text(payload)

    return send


async def _send(socket: WebSocket, message: rp.ProtocolModel) -> None:
    try:
        await socket.send_text(message.model_dump_json())
    except (RuntimeError, WebSocketDisconnect):
        pass


__all__ = ["AUDIT_ATTACH", "AUDIT_SNAPSHOT", "AUDIT_TURN", "live_sessions", "phone_socket", "router"]
