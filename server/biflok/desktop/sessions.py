"""One accepted `/v1/desktop` socket, and the two writes that bracket its row.

`api.py` owns the socket itself: the token check, the limits and the dispatch loop. This
module owns what belongs to a single session once its `hello` was answered with `welcome`:
the counters `desktop_sessions` keeps, the futures a turn waits on, the cancel flag, and the
`desktop_sessions` insert and close (plus their `desktop.session.start` / `.end` audits).

Nothing that was on screen ever reaches this module's writes: a row carries the token, the
person, the client's version and platform, four counters and why the session ended
(06 §6.5). No frame, no note text, no typed text, and no log line of ours carries one.

The turn loop is **not** here. DB-08 installs :attr:`Handlers.turn` (and DB-09
:attr:`Handlers.observe` and :attr:`Handlers.summarize`) through :data:`HANDLERS`, either by
assignment at import time of its own module or from the application's startup. Until a
handler is installed the socket stays usable and answers `error {code:"unsupported"}`, which
02 allows ("other codes may be added by the server"), so the client sees a clear refusal
instead of a hung socket.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import api_tokens
from . import protocol
from .protocol import ActionResult, ActionRequest, Observe, Summarize, TurnStart
from .settings import DesktopSettings

LOGGER = logging.getLogger("biflok.desktop")

#: Why a session ended, as `desktop_sessions.end_reason` records it.
END_NORMAL = "normal"                    # the client closed the socket with a clean code
END_SOCKET_LOST = "socket_lost"          # the peer vanished, or the socket failed
END_CLIENT_TIMEOUT = "client_timeout"    # no message for the idle timeout: close 1000
END_PROTOCOL_ERROR = "protocol_error"    # a bad or late hello, an unknown protocol major: 1002
END_MESSAGE_TOO_BIG = "message_too_big"  # a message over the size cap: close 1009
END_ERROR = "error"                      # the route itself failed; the server logs why

#: The ends that are the protocol working as designed, for the `ok` flag of the end audit.
GRACEFUL_ENDS = (END_NORMAL, END_CLIENT_TIMEOUT)

#: The longest client version or platform label stored on a row; a client sends its own.
MAX_LABEL = 120

#: How long a cancelled turn is given to stop before the session gives up on it.
TURN_CANCEL_SECONDS = 5.0

Sender = Callable[[protocol.ServerMessage], Awaitable[None]]
TurnHandler = Callable[["DesktopSession", TurnStart], Awaitable[None]]
ObserveHandler = Callable[["DesktopSession", Observe], Awaitable[None]]
SummarizeHandler = Callable[["DesktopSession", Summarize], Awaitable[None]]

#: How a turn starts, from the session's point of view.
BeginTurn = Literal["started", "busy", "unsupported"]


@dataclass
class Handlers:
    """What the tickets after this one fill in.

    DB-08 sets :attr:`turn` to its `run_turn(session, message)`; DB-09 sets :attr:`observe`
    and :attr:`summarize`. A handler is started as its own task, never awaited by the
    dispatch loop, so the socket keeps answering `ping` and delivering `action.result`
    while a model call runs. A handler reports its own outcome to the client as
    `turn.reply` / `observe.result` / `summarize.result`.
    """

    turn: TurnHandler | None = None
    observe: ObserveHandler | None = None
    summarize: SummarizeHandler | None = None


#: The handlers every new session picks up. Sessions keep a reference, not a copy, so a
#: handler installed after a socket was accepted still serves that socket's next message.
HANDLERS = Handlers()


class DesktopSession:
    """One open socket: its counters, and the seams a turn loop or an observer uses."""

    def __init__(
        self,
        *,
        session_id: UUID,
        token_id: int,
        person_key: str,
        hello: protocol.Hello,
        settings: DesktopSettings,
        send: Sender,
        handlers: Handlers | None = None,
    ) -> None:
        self.session_id = session_id
        self.token_id = token_id
        self.person_key = person_key
        self.hello = hello
        self.settings = settings
        self.send = send
        self.handlers = HANDLERS if handlers is None else handlers
        # The four counters `desktop_sessions` keeps (03 §3.1).
        self.turns = 0
        self.actions = 0
        self.observations = 0
        self.declined = 0
        # The turn in flight. One at a time (02: TURNS_IN_FLIGHT), so a second `turn.start`
        # is `busy`; `pending_turn` completes when the turn's task ends, however it ends.
        self.current_turn: str | None = None
        self.turn_task: asyncio.Task | None = None
        self.pending_turn: asyncio.Future[None] | None = None
        # The action `request_action` calls are waiting for, by the action's id.
        self.waiting_actions: dict[str, asyncio.Future[ActionResult | None]] = {}
        # The cancel flag: the turn STOP arrived for, or None.
        self.cancelled_turn: str | None = None
        self.background: set[asyncio.Task] = set()
        # Set once the socket is gone; a turn loop that sees it stops calling out.
        self.closed = False
        self.end_reason: str | None = None

    # -- Counters and identity -------------------------------------------------------------

    def counters(self) -> dict[str, int]:
        """The four `desktop_sessions` counters, content-free by construction."""
        return {"turns": self.turns, "actions": self.actions,
                "observations": self.observations, "declined": self.declined}

    # -- The turn seams (DB-08) ------------------------------------------------------------

    def begin_turn(self, message: TurnStart) -> BeginTurn:
        """Start one turn, or say why not.

        The handler runs as a task of its own: the socket has to keep receiving, because
        `action.result`, `turn.cancel` and `ping` all arrive while the turn is running.
        """
        if self.turn_task is not None and not self.turn_task.done():
            return "busy"
        handler = self.handlers.turn
        if handler is None:
            return "unsupported"
        loop = asyncio.get_running_loop()
        self.current_turn = message.id
        self.cancelled_turn = None
        self.turns += 1
        self.pending_turn = loop.create_future()
        self.turn_task = loop.create_task(
            self._run_turn(handler, message), name=f"desktop-turn-{message.id}",
        )
        self.turn_task.add_done_callback(self._settle_turn)
        return "started"

    async def _run_turn(self, handler: TurnHandler, message: TurnStart) -> None:
        try:
            await handler(self, message)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a failed turn must not kill the socket
            # The loop reports its own failures as `turn.reply {stopped:"error"}`; the type
            # is all this line may say, because an exception's text can quote a payload.
            LOGGER.warning("A desktop turn ended with %s", type(error).__name__)

    def _settle_turn(self, task: asyncio.Task) -> None:
        pending, self.pending_turn = self.pending_turn, None
        if pending is not None and not pending.done():
            pending.set_result(None)

    def cancelled(self, turn_id: str) -> bool:
        """Whether STOP arrived for this turn; 03 §3.5 checks it before every step."""
        return self.cancelled_turn == turn_id

    def cancel(self, turn_id: str) -> bool:
        """STOP: flag the turn and release whatever action it is waiting for. False if stale."""
        if self.current_turn is None or turn_id != self.current_turn:
            return False
        self.cancelled_turn = turn_id
        self._release_actions()
        return True

    async def request_action(
        self,
        *,
        turn_id: str,
        action_id: str,
        tool: str,
        args: dict,
        why: str | None = None,
        needs_confirmation: bool = False,
        timeout: float = protocol.ACTION_RESULT_TIMEOUT_SECONDS,
    ) -> ActionResult | None:
        """Ask the client to run one `desktop.*` tool and wait for its `action.result`.

        Returns None when the client did not answer within ``timeout`` or the turn was
        cancelled. Both end the turn (`client_timeout` / `cancelled`); neither is an error
        at this level, and :meth:`cancelled` tells them apart.
        """
        if self.closed:
            return None
        future: asyncio.Future[ActionResult | None] = asyncio.get_running_loop().create_future()
        self.waiting_actions[action_id] = future
        try:
            await self.send(ActionRequest(
                id=action_id, re=turn_id, tool=tool, args=args, why=why,
                needs_confirmation=needs_confirmation,
            ))
            async with asyncio.timeout(timeout):
                return await future
        except TimeoutError:
            return None
        finally:
            self.waiting_actions.pop(action_id, None)

    def deliver_action_result(self, message: ActionResult) -> bool:
        """Hand one `action.result` to the action waiting for it; False when none does.

        A late result — the action timed out or the turn was cancelled — is not an error:
        nobody is waiting, so it is dropped and nothing is answered.
        """
        future = self.waiting_actions.get(message.re)
        if future is None or future.done():
            return False
        self.actions += 1
        if not message.ok and message.note == "user declined":
            self.declined += 1
        future.set_result(message)
        return True

    def _release_actions(self) -> None:
        for future in list(self.waiting_actions.values()):
            if not future.done():
                future.set_result(None)
        self.waiting_actions.clear()

    # -- The observer seams (DB-09) --------------------------------------------------------

    def begin_observe(self, message: Observe) -> bool:
        """Count one observation and hand it to DB-09's observer; False when it is missing."""
        handler = self.handlers.observe
        if handler is None:
            return False
        self.observations += 1
        self._spawn(handler(self, message), kind="observe")
        return True

    def begin_summarize(self, message: Summarize) -> bool:
        """Hand one compaction to DB-09's summarizer; False when it is not installed."""
        handler = self.handlers.summarize
        if handler is None:
            return False
        self._spawn(handler(self, message), kind="summarize")
        return True

    def _spawn(self, coroutine: Awaitable[None], *, kind: str) -> None:
        task = asyncio.get_running_loop().create_task(
            coroutine, name=f"desktop-{kind}-{self.session_id}",
        )
        self.background.add(task)
        task.add_done_callback(self._settle_background)

    def _settle_background(self, task: asyncio.Task) -> None:
        self.background.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            LOGGER.warning("A desktop %s call ended with %s", task.get_name(),
                           type(error).__name__)

    # -- The end of the socket -------------------------------------------------------------

    async def shutdown(self, reason: str) -> None:
        """The socket is gone: stop the work, settle every wait, and mark the session ended.

        Safe to call twice: the second call has nothing left to stop.
        """
        self.closed = True
        self.end_reason = reason
        if self.current_turn is not None:
            self.cancelled_turn = self.current_turn
        self._release_actions()
        tasks = list(self.background)
        self.background.clear()
        turn, self.turn_task = self.turn_task, None
        if turn is not None:
            tasks.append(turn)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            _finished, pending = await asyncio.wait(tasks, timeout=TURN_CANCEL_SECONDS)
            if pending:
                LOGGER.warning("A desktop session's work did not stop when its socket closed")
        for task in tasks:
            if task.done() and not task.cancelled():
                # Retrieved, never raised: the handler logged its own failure, and the
                # session is over, so nothing is left to answer.
                task.exception()


# -- The `desktop_sessions` row ------------------------------------------------------------


async def start_session(engine: AsyncEngine, session: DesktopSession) -> None:
    """Write the row that says this session is open, then audit it (the id, nothing else)."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO desktop_sessions (id, token_id, person_key, client_version, platform,
                                          seen_at)
            VALUES (CAST(:id AS uuid), :token_id, :person_key, :client_version, :platform, now())
        """), {"id": str(session.session_id), "token_id": session.token_id,
               "person_key": session.person_key,
               "client_version": session.hello.version[:MAX_LABEL],
               "platform": session.hello.platform[:MAX_LABEL]})
    await _audit(engine, session, api_tokens.DESKTOP_SESSION_START, ok=True)


async def finish_session(engine: AsyncEngine, session: DesktopSession) -> None:
    """Close the row: the counters, `ended_at` and why, then the end audit."""
    reason = session.end_reason
    if reason is None:
        raise RuntimeError("A desktop session needs an end reason before its row is closed")
    async with engine.begin() as connection:
        closed = await connection.scalar(text("""
            UPDATE desktop_sessions
            SET ended_at = now(), end_reason = :reason, turns = :turns, actions = :actions,
                observations = :observations, declined = :declined
            WHERE id = CAST(:id AS uuid)
            RETURNING id
        """), {"id": str(session.session_id), "reason": reason, **session.counters()})
    if closed is None:
        LOGGER.warning("A desktop session row was missing when its session ended")
    await _audit(engine, session, api_tokens.DESKTOP_SESSION_END, ok=reason in GRACEFUL_ENDS)


async def _audit(engine: AsyncEngine, session: DesktopSession, action: str, *, ok: bool) -> None:
    """Record the session's start or end. An audit failure never ends a session."""
    try:
        await api_tokens.record_desktop_session(
            engine, session.token_id, action, session.session_id, ok=ok,
        )
    except SQLAlchemyError:
        LOGGER.warning("A desktop session audit row could not be written")
