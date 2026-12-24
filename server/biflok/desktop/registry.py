"""Live Desktop Bee sessions and the phones watching them (android-app-plan/03 §3.2, §3.3).

One :class:`DesktopRegistry` per application (`app.state.desktop_registry`, made on first use).
It knows every open `/v1/desktop` session, every open phone socket, and relays between them:

* **Mirror.** `register` wraps the session's `send`, so every `turn.status`, `turn.delta`,
  `action.request` and `turn.reply` the turn loop sends the PC is also mapped to the phone's
  shapes (`remote_protocol`) and fanned out to the phones attached to that session. Inbound
  `turn.start` and `action.result` are reported by `api.py` the same way.
* **Frames.** Only for a turn the phone started, and for a snapshot a phone asked for: the
  frame is sent once to the attached phones and dropped. A frame is never logged or kept.
* **History.** The last 12 turn texts of a live session, in memory only, so a phone that
  attaches mid-session sees what happened; gone when the session ends.

Visibility (02 §A): a person sees their own sessions; an admin sees everyone's, but another
person's session is never controllable and never shows its active app. Only the session's own
person may attach, admins included.

Nothing here raises into a session: a phone that went away is dropped and forgotten.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.applications import Starlette

from . import protocol
from . import remote_protocol as rp

LOGGER = logging.getLogger("biflok.desktop.remote")

#: How long a phone's turn may wait for the PC's `turn.start` before the session is free again.
PENDING_TURN_SECONDS = 15.0

#: Turn ids the registry remembers per session (origin and the phone's own id).
TURN_MEMORY = 32

#: Longest a send to one phone may take; a slower phone is dropped, so a bad mobile link can
#: never hold up the PC's own socket (or its STOP).
PHONE_SEND_SECONDS = 5.0

PhoneSend = Callable[[str], Awaitable[None]]


def now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class PhoneLink:
    """One open phone socket: who it is, what it is attached to, and how to reach it."""

    def __init__(self, *, person_key: str, username: str, is_admin: bool, send: PhoneSend) -> None:
        self.person_key = person_key
        self.username = username
        self.is_admin = is_admin
        self._send = send
        self.attached: str | None = None
        self.closed = False

    async def deliver(self, message: rp.ProtocolModel) -> None:
        """Send one message; a phone that has gone is marked closed, never raised."""
        if self.closed:
            return
        try:
            async with asyncio.timeout(PHONE_SEND_SECONDS):
                await self._send(message.model_dump_json())
        except Exception:  # noqa: BLE001 - a dead or stalled phone must not break the relay
            self.closed = True


@dataclass
class LiveDesktop:
    """One open Desktop Bee session, as the phones see it."""

    session: Any  # sessions.DesktopSession
    person_key: str
    person_name: str
    platform: str
    client_version: str
    started_at: str
    remote_capable: bool
    device_name: str | None = None
    remote_allowed: bool = False
    mode: str = "idle"
    active_app: str | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=rp.REMOTE_HISTORY_ENTRIES))
    #: turn id → "phone" | "desktop"
    origins: dict[str, str] = field(default_factory=dict)
    #: the client's turn id → the phone's turn id, for phone turns
    aliases: dict[str, str] = field(default_factory=dict)
    #: action id → (turn id, tool, args, why, needs_confirmation) for the `action` mirror
    actions: dict[str, tuple] = field(default_factory=dict)
    #: phone turn id → monotonic time it was sent, until the PC's `turn.start` arrives
    #: (`DesktopRegistry.turn_wait` tells the phone when the PC never starts it)
    pending_turns: dict[str, float] = field(default_factory=dict)
    last_snapshot: float = float("-inf")
    #: snapshot id → the phone waiting for it
    snapshots: dict[str, PhoneLink] = field(default_factory=dict)

    @property
    def session_id(self) -> str:
        return str(self.session.session_id)

    @property
    def busy(self) -> bool:
        task = getattr(self.session, "turn_task", None)
        if task is not None and not task.done():
            return True
        # Expired entries count as free but stay until `turn_wait` tells their phone.
        cutoff = time.monotonic() - PENDING_TURN_SECONDS
        return any(sent >= cutoff for sent in self.pending_turns.values())

    def remember(self, turn_id: str, origin: str, phone_id: str | None) -> None:
        self.origins[turn_id] = origin
        if phone_id and phone_id != turn_id:
            self.aliases[turn_id] = phone_id
        while len(self.origins) > TURN_MEMORY:
            oldest = next(iter(self.origins))
            self.origins.pop(oldest, None)
            self.aliases.pop(oldest, None)

    def phone_id(self, turn_id: str | None) -> str | None:
        """The id a phone knows a turn by: its own for a phone turn, the PC's otherwise."""
        if turn_id is None:
            return None
        return self.aliases.get(turn_id, turn_id)

    def client_id(self, phone_turn_id: str) -> str:
        """The PC's id for a turn a phone names (the reverse of :meth:`phone_id`)."""
        for client, phone in self.aliases.items():
            if phone == phone_turn_id:
                return client
        return phone_turn_id

    def item(self, viewer_person: str) -> rp.SessionItem:
        own = viewer_person == self.person_key
        return rp.SessionItem(
            id=self.session_id, person=self.person_key, person_name=self.person_name,
            platform=self.platform, client_version=self.client_version,
            started_at=self.started_at, device_name=self.device_name, mode=self.mode, remote_allowed=self.remote_allowed,
            controllable=own and self.remote_allowed and self.remote_capable,
            busy=self.busy, active_app=self.active_app if own else None,
        )


class DesktopRegistry:
    """Every live desktop session and every phone socket of this process."""

    def __init__(self) -> None:
        self.sessions: dict[str, LiveDesktop] = {}
        self.phones: dict[str, set[PhoneLink]] = {}
        self._tasks: set[asyncio.Task] = set()

    # -- Desktop sessions -----------------------------------------------------------------

    async def register(self, engine: AsyncEngine | None, session: Any) -> LiveDesktop:
        """Add a session that has just been welcomed, and wrap its `send` for the mirror."""
        hello = session.hello
        live = LiveDesktop(
            session=session, person_key=session.person_key,
            person_name=await _person_name(engine, session.person_key),
            platform=hello.platform[:120], client_version=hello.version[:120],
            started_at=now_iso(),
            remote_capable=protocol.CAPABILITY_REMOTE in hello.capabilities,
            device_name=(hello.device_name or "").strip() or None,
        )
        self.sessions[live.session_id] = live
        inner = session.send

        async def send(message: protocol.ServerMessage) -> None:
            await inner(message)
            await self.outbound(live, message)

        session.send = send
        await self._sessions_changed(live.person_key)
        return live

    async def unregister(self, session: Any, reason: str = "") -> None:
        """The session ended: tell its watchers, then forget it and its history."""
        live = self.sessions.pop(str(session.session_id), None)
        if live is None:
            return
        ended = rp.SessionEnded(session=live.session_id, reason=reason or "")
        for phone in self._attached(live.session_id):
            phone.attached = None
            await phone.deliver(ended)
        live.history.clear()
        live.snapshots.clear()
        await self._sessions_changed(live.person_key)

    def get(self, session_id: str) -> LiveDesktop | None:
        return self.sessions.get(session_id)

    async def update(self, session_id: str, **state: Any) -> None:
        live = self.sessions.get(session_id)
        if live is None:
            return
        for key, value in state.items():
            setattr(live, key, value)
        await self._state_changed(live)

    def visible_to(self, person_key: str, is_admin: bool) -> list[dict]:
        return [live.item(person_key).model_dump(mode="json")
                for live in self.sessions.values()
                if is_admin or live.person_key == person_key]

    def controllable(self, session_id: str, person_key: str) -> bool:
        live = self.sessions.get(session_id)
        return live is not None and live.item(person_key).controllable

    # -- Phones ---------------------------------------------------------------------------

    def phone_count(self, person_key: str) -> int:
        return len(self.phones.get(person_key, ()))

    def add_phone(self, phone: PhoneLink) -> None:
        self.phones.setdefault(phone.person_key, set()).add(phone)

    async def remove_phone(self, phone: PhoneLink) -> None:
        phone.closed = True
        links = self.phones.get(phone.person_key)
        if links is not None:
            links.discard(phone)
            if not links:
                self.phones.pop(phone.person_key, None)
        if phone.attached is not None:
            session_id, phone.attached = phone.attached, None
            await self._tell_attached_count(session_id)

    async def attach(self, phone: PhoneLink, session_id: str) -> LiveDesktop | None:
        """Attach a phone to its own person's session; None when it is not theirs or gone."""
        live = self.sessions.get(session_id)
        if live is None or live.person_key != phone.person_key:
            return None
        previous, phone.attached = phone.attached, session_id
        if previous is not None and previous != session_id:
            await self._tell_attached_count(previous)
        await self._tell_attached_count(session_id)
        return live

    async def detach(self, phone: PhoneLink) -> None:
        if phone.attached is None:
            return
        session_id, phone.attached = phone.attached, None
        await self._tell_attached_count(session_id)

    def attached_count(self, session_id: str) -> int:
        return len(self._attached(session_id))

    async def fan_out(self, session_id: str, message: rp.ProtocolModel) -> None:
        """Send to every phone attached to this session; never raises."""
        for phone in self._attached(session_id):
            await phone.deliver(message)

    async def sessions_for(self, phone: PhoneLink) -> rp.Sessions:
        return rp.Sessions(items=[rp.SessionItem.model_validate(item) for item in
                                  self.visible_to(phone.person_key, phone.is_admin)])

    # -- The mirror: what the turn loop sends the PC ----------------------------------------

    async def outbound(self, live: LiveDesktop, message: Any) -> None:
        """Map one server → client message to the phones' shape and fan it out."""
        try:
            mapped = self._map_outbound(live, message)
            if mapped is not None:
                await self.fan_out(live.session_id, mapped)
            if isinstance(message, protocol.TurnReply):
                if message.text:
                    live.history.append({"role": "assistant", "text": message.text, "at": now_iso()})
                await self._state_changed(live)
        except Exception as error:  # noqa: BLE001 - the mirror must never break a turn
            LOGGER.warning("The desktop mirror failed: %s", type(error).__name__)

    def _map_outbound(self, live: LiveDesktop, message: Any) -> rp.ProtocolModel | None:
        if isinstance(message, protocol.TurnStatus):
            return rp.PhoneTurnStatus(re=live.phone_id(message.re), state=message.state,
                                      step=message.step)
        if isinstance(message, protocol.TurnDelta):
            return rp.PhoneTurnDelta(re=live.phone_id(message.re), text=message.text)
        if isinstance(message, protocol.ActionRequest):
            live.actions[message.id] = (message.re, message.tool, dict(message.args), message.why,
                                        message.needs_confirmation)
            return rp.PhoneAction(id=message.id, re=live.phone_id(message.re), tool=message.tool,
                                  args=dict(message.args), why=message.why,
                                  needs_confirmation=message.needs_confirmation)
        if isinstance(message, protocol.TurnReply):
            return rp.PhoneTurnReply(re=live.phone_id(message.re), text=message.text,
                                     stopped=message.stopped, steps=message.steps)
        return None

    # -- What the PC sends ----------------------------------------------------------------

    async def turn_started(self, session: Any, message: protocol.TurnStart) -> None:
        live = self.sessions.get(str(session.session_id))
        if live is None:
            return
        phone_id = message.remote_id if message.origin == "phone" else None
        if phone_id:
            live.pending_turns.pop(phone_id, None)
        live.remember(message.id, message.origin, phone_id)
        live.history.append({"role": "user", "text": message.text, "at": now_iso()})
        await self.fan_out(live.session_id, rp.TurnStarted(
            id=live.phone_id(message.id), origin=message.origin, text=message.text))
        await self._state_changed(live)

    async def action_result(self, session: Any, message: protocol.ActionResult) -> None:
        live = self.sessions.get(str(session.session_id))
        if live is None:
            return
        request = live.actions.pop(message.re, None)
        if request is None:
            return
        turn_id, tool, args, why, needs_confirmation = request
        state = "done" if message.ok else (
            "declined" if (message.note or "").strip().casefold() == "user declined" else "failed")
        await self.fan_out(live.session_id, rp.PhoneAction(
            id=message.re, re=live.phone_id(turn_id), tool=tool, args=args, why=why,
            needs_confirmation=needs_confirmation, state=state,
            error=(message.error or None) if state == "failed" else None))
        if live.origins.get(turn_id) == "phone" and message.frame:
            await self.fan_out(live.session_id, rp.Frame(
                re=live.phone_id(turn_id), at=now_iso(), data=message.frame))
        if message.active_window is not None and message.active_window.app != live.active_app:
            live.active_app = message.active_window.app[:120] or None

    async def client_message(self, session: Any, message: Any) -> None:
        """The client messages only the phone relay cares about (02 §B)."""
        live = self.sessions.get(str(session.session_id))
        if live is None:
            return
        if isinstance(message, protocol.RemoteState):
            live.remote_allowed = message.allowed
            live.mode = message.mode
            if message.active_app is not None:
                live.active_app = message.active_app[:120] or None
            await self._state_changed(live)
        elif isinstance(message, protocol.ConfirmPending):
            turn = live.actions.get(message.re, (None,))[0]
            await self.fan_out(live.session_id, rp.ConfirmRequest(
                id=message.re, re=live.phone_id(turn), text=message.text, reason=message.reason))
        elif isinstance(message, protocol.ConfirmDone):
            await self.fan_out(live.session_id, rp.ConfirmResolved(
                re=message.re, ok=message.ok, by=message.by))
        elif isinstance(message, protocol.AskPending):
            turn = live.actions.get(message.re, (None,))[0]
            await self.fan_out(live.session_id, rp.AskRequest(
                id=message.re, re=live.phone_id(turn), question=message.question))
        elif isinstance(message, protocol.AskDone):
            await self.fan_out(live.session_id, rp.AskResolved(re=message.re, by=message.by))
        elif isinstance(message, protocol.SnapshotResult):
            phone = live.snapshots.pop(message.re, None)
            if phone is not None:
                await phone.deliver(rp.Frame(
                    re=message.re, at=now_iso(),
                    data=None if message.private else message.frame, private=message.private))

    # -- Snapshots ------------------------------------------------------------------------

    def snapshot_wait(self, live: LiveDesktop, phone: PhoneLink, snapshot_id: str,
                      timeout: float = rp.SNAPSHOT_TIMEOUT_SECONDS) -> None:
        """Remember who asked for a snapshot; tell them `timeout` when the PC stays silent."""
        live.snapshots[snapshot_id] = phone

        async def expire() -> None:
            await asyncio.sleep(timeout)
            if live.snapshots.pop(snapshot_id, None) is not None:
                await phone.deliver(rp.PhoneError(re=snapshot_id, code=rp.ERROR_TIMEOUT,
                                                  message="The PC did not send its screen."))

        task = asyncio.get_running_loop().create_task(expire())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def turn_wait(self, live: LiveDesktop, phone: PhoneLink, turn_id: str,
                  timeout: float = PENDING_TURN_SECONDS) -> None:
        """A phone's turn waits for the PC's `turn.start`; if the PC refuses it (busy, paused,
        locked, opted out) it never comes, and the phone is told instead of waiting for ever."""
        live.pending_turns[turn_id] = time.monotonic()

        async def expire() -> None:
            await asyncio.sleep(timeout)
            if live.pending_turns.pop(turn_id, None) is not None:
                await phone.deliver(rp.PhoneError(
                    re=turn_id, code=rp.ERROR_TIMEOUT,
                    message="The PC did not start the turn (busy, paused, locked or not allowed)."))
                await self._state_changed(live)

        task = asyncio.get_running_loop().create_task(expire())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- Fan-out of state -----------------------------------------------------------------

    def _attached(self, session_id: str) -> list[PhoneLink]:
        return [phone for links in self.phones.values() for phone in links
                if phone.attached == session_id and not phone.closed]

    async def _tell_attached_count(self, session_id: str) -> None:
        live = self.sessions.get(session_id)
        if live is None or not live.remote_capable:
            return
        try:
            await live.session.send(protocol.RemoteAttached(phones=self.attached_count(session_id)))
        except Exception:  # noqa: BLE001 - the PC's socket may be going away
            LOGGER.debug("A desktop session missed its phone count")

    async def _state_changed(self, live: LiveDesktop) -> None:
        for phone in self._attached(live.session_id):
            await phone.deliver(rp.SessionState(session=live.session_id,
                                                state=live.item(phone.person_key)))
        await self._sessions_changed(live.person_key)

    async def _sessions_changed(self, person_key: str) -> None:
        """Send the session list to the person's phones and to every admin's phone."""
        for links in list(self.phones.values()):
            for phone in list(links):
                if phone.person_key == person_key or phone.is_admin:
                    await phone.deliver(await self.sessions_for(phone))


async def _person_name(engine: AsyncEngine | None, person_key: str) -> str:
    if engine is None:
        return person_key
    try:
        async with engine.connect() as connection:
            name = await connection.scalar(
                text("SELECT display_name FROM people WHERE key = :key"), {"key": person_key})
    except SQLAlchemyError:
        name = None
    return str(name) if name else person_key


def registry_for(app: Starlette) -> DesktopRegistry:
    """The application's registry, made on first use (like `api._sockets`)."""
    registry: DesktopRegistry | None = getattr(app.state, "desktop_registry", None)
    if registry is None:
        registry = DesktopRegistry()
        app.state.desktop_registry = registry
    return registry


__all__ = ["DesktopRegistry", "LiveDesktop", "PhoneLink", "now_iso", "registry_for"]
