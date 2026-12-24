"""Confirm cards and questions that the owner's phone may answer too (android-app-plan/04 §4.3).

When a phone is watching, or the turn came from the phone, a confirm card is shared: the PC
says `confirm.pending`, keeps showing its own card, and takes the **first** answer of three —
a click on the PC, `remote.confirm` from the phone, or the timeout (a No). It then says
`confirm.done` with who answered, and the PC's card goes away. Questions (`desktop.ask_user`)
work the same way with `ask.pending` / `remote.answer` / `ask.done`.

Only answers are shared. Whatever `safety.py` refuses is refused before a card is ever shown,
so nothing the phone says can turn a refusal into an action (06 §6.1 item 4).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from . import protocol

log = logging.getLogger(__name__)

Send = Callable[[protocol.ClientMessage], Awaitable[Any]]

#: 06 §6.1 item 5: no answer within this long is a No.
REMOTE_CONFIRM_TIMEOUT_SECONDS = float(protocol.REMOTE_CONFIRM_TIMEOUT_SECONDS)


async def first_answer[T](
    local: Awaitable[T], remote: asyncio.Future[T], timeout: float
) -> tuple[T | None, str]:
    """Wait for the local card or the phone, whichever answers first, or the timeout.

    Returns (answer, by) with by in desktop / phone / timeout; the loser is cancelled, which
    takes the PC's card down (the card's awaitable hides it in its own `finally`).
    """
    local_task = asyncio.ensure_future(local)
    try:
        done, _pending = await asyncio.wait(
            {local_task, remote}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if remote in done and not remote.cancelled():
            return remote.result(), "phone"
        if remote.cancelled():  # STOP on the PC closed every shared card
            return None, "desktop"
        if local_task in done and not local_task.cancelled() and local_task.exception() is None:
            return local_task.result(), "desktop"
        if local_task in done:
            log.warning("the local card failed; treating it as no answer")
            return None, "desktop"
        return None, "timeout"
    finally:
        for waiter in (local_task, remote):
            if not waiter.done():
                waiter.cancel()
        try:
            await local_task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise  # our own task is being cancelled: do not swallow it
        except Exception as error:  # noqa: BLE001 - the card failed; its answer is a No
            log.debug("the local card ended with %s", type(error).__name__)


class RemoteAnswers:
    """The confirm cards and questions open right now, so a phone's answer can find them."""

    def __init__(self, send: Send, *, timeout: float = REMOTE_CONFIRM_TIMEOUT_SECONDS) -> None:
        self._send = send
        self.timeout = float(timeout)
        self._confirms: dict[str, asyncio.Future[bool]] = {}
        self._asks: dict[str, asyncio.Future[str]] = {}

    @property
    def open(self) -> int:
        return len(self._confirms) + len(self._asks)

    def answer_confirm(self, action_id: str, ok: bool) -> bool:
        """`remote.confirm`: answer the card for this action; False when none is open."""
        future = self._confirms.get(action_id)
        if future is None or future.done():
            return False
        future.set_result(bool(ok))
        return True

    def answer_question(self, action_id: str, text: str) -> bool:
        """`remote.answer`: answer the question for this action; False when none is open."""
        future = self._asks.get(action_id)
        if future is None or future.done():
            return False
        future.set_result(text)
        return True

    async def confirm(
        self, action_id: str, local: Awaitable[bool], *, text: str, reason: str
    ) -> bool:
        """Share one confirm card; True only for an explicit Allow from the PC or the phone."""
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._confirms[action_id] = future
        await self._quietly(protocol.ConfirmPending(re=action_id, text=text[:500], reason=reason))
        ok, by = False, "desktop"
        try:
            answer, by = await first_answer(local, future, self.timeout)
            ok = bool(answer)
        finally:
            # Always, even when the turn is cancelled, so no phone keeps a stale card.
            self._confirms.pop(action_id, None)
            await self._quietly(protocol.ConfirmDone(re=action_id, ok=ok, by=by))
        log.info("the confirmation was answered by %s (%s)", by, "allowed" if ok else "declined")
        return ok

    async def ask(self, action_id: str, local: Awaitable[Any], *, question: str) -> Any:
        """Share one question; returns the local card's answer, the phone's text, or None."""
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._asks[action_id] = future
        await self._quietly(protocol.AskPending(re=action_id, question=question[:500]))
        answer, by = None, "desktop"
        try:
            answer, by = await first_answer(local, future, self.timeout)
        finally:
            self._asks.pop(action_id, None)
            await self._quietly(protocol.AskDone(re=action_id, by=by))
        return answer, by

    def cancel_all(self) -> None:
        """STOP: every open card and question is answered No / nothing."""
        for future in [*self._confirms.values(), *self._asks.values()]:
            if not future.done():
                future.cancel()

    async def _quietly(self, message: protocol.ClientMessage) -> None:
        try:
            await self._send(message)
        except Exception as error:  # noqa: BLE001 - a lost relay message never blocks a card
            log.debug("a %s did not reach Biflok (%s)", message.type, type(error).__name__)


__all__ = ["REMOTE_CONFIRM_TIMEOUT_SECONDS", "RemoteAnswers", "first_answer"]
