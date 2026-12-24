"""Live Hive events: small Postgres NOTIFY messages and one SSE fan-out hub.

Events cross containers through ``pg_notify('hive_events', ...)`` because the API and the
worker are separate processes. Payloads are deliberately small (under 8 KB); clients
fetch details through the existing Hive routes. Publishing must never fail the caller:
errors are swallowed and logged at most once per minute.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import secrets
from time import monotonic
from typing import Any, Literal

import asyncpg
from sqlalchemy import text

LOGGER = logging.getLogger("biflok.hive.events")

EVENT_KINDS = (
    "run.started",
    "run.step",
    "run.finished",
    "probe.checked",
    "board.posted",
    "board.message",
    "team.round",
    "research.status",
    "bee.state",
    "hive.paused",
)
EventKind = Literal[
    "run.started",
    "run.step",
    "run.finished",
    "probe.checked",
    "board.posted",
    "board.message",
    "team.round",
    "research.status",
    "bee.state",
    "hive.paused",
]
CHANNEL = "hive_events"
BOOT = secrets.token_hex(4)
MAX_EVENT_BYTES = 7800
_counter = 0
_last_failure_log: float | None = None
_last_failure_message = "Biflok could not publish a Hive event"


def next_id() -> str:
    """A per-process monotonic event id: ``{boot}-{n}``."""
    global _counter
    _counter += 1
    return f"{BOOT}-{_counter}"


def _clip(value: Any, limit: int = 500) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"
    return value


def _serialize(event: dict[str, Any]) -> str:
    """Compact JSON, bounded under the Postgres NOTIFY payload limit."""
    encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded.encode("utf-8")) <= MAX_EVENT_BYTES:
        return encoded
    data = event.get("data")
    if isinstance(data, dict):
        trimmed: dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, str):
                trimmed[key] = _clip(value, 200)
            elif isinstance(value, (int, float, bool)) or value is None:
                trimmed[key] = value
            else:
                trimmed[key] = _clip(str(value), 200)
        event = {**event, "data": trimmed}
        encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(encoded.encode("utf-8")) <= MAX_EVENT_BYTES:
            return encoded
    event = {**event, "data": {"truncated": True}}
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str)


def _log_failure(message: str, *, exc_info: bool = False) -> None:
    global _last_failure_log, _last_failure_message
    now = monotonic()
    if _last_failure_log is not None and now - _last_failure_log < 60.0:
        return
    _last_failure_log = now
    _last_failure_message = message
    LOGGER.warning(message, exc_info=exc_info)


async def publish(engine, kind: str, data: dict, *, person_key: str | None = None) -> None:
    """Publish one Hive event on the Postgres ``hive_events`` channel.

    Never raises: a broken or missing database is logged at most once per minute and the
    caller carries on.
    """
    if engine is None:
        return
    if kind not in EVENT_KINDS:
        LOGGER.warning("Ignoring unknown Hive event kind %r", kind)
        return
    try:
        event = {
            "id": next_id(),
            "kind": kind,
            "at": datetime.now(timezone.utc).isoformat(),
            "person_key": person_key,
            "data": data if isinstance(data, dict) else {"value": data},
        }
        payload = _serialize(event)
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": CHANNEL, "payload": payload},
            )
    except Exception as error:  # noqa: BLE001 - publishing must never fail the caller
        _log_failure(
            f"Biflok could not publish Hive event {kind!r}: {type(error).__name__}: {error}",
        )


def _dsn(engine) -> str:
    url = engine.url
    if isinstance(url, str):
        return url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def _public_frame(event: dict[str, Any]) -> str:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"id: {event.get('id', '')}\nevent: {event.get('kind', '')}\ndata: {data}\n\n"


RESET_FRAME = "event: reset\ndata: {}\n\n"
PING_FRAME = ": ping\n\n"


@dataclass(eq=False)
class Subscriber:
    is_admin: bool
    person_key: str | None
    queue: asyncio.Queue[dict[str, Any]]
    overflowed: asyncio.Event = field(default_factory=asyncio.Event)


class EventHub:
    """One shared asyncpg LISTEN connection per API process, fanned out to subscribers."""

    def __init__(
        self,
        engine,
        *,
        channel: str = CHANNEL,
        queue_size: int = 200,
        ping_interval: float = 20.0,
    ) -> None:
        self.engine = engine
        self.channel = channel
        self.queue_size = queue_size
        self.ping_interval = ping_interval
        self.subscribers: set[Subscriber] = set()
        self._connection: asyncpg.Connection | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing = asyncio.Event()
        self._started = False

    @property
    def closed(self) -> bool:
        return self._closing.is_set()

    async def start(self) -> None:
        """Open the shared LISTEN connection (idempotent)."""
        if self._started and not self._closing.is_set():
            return
        self._closing.clear()
        await self._connect()
        self._started = True
        self._task = asyncio.create_task(self._watch_connection())

    async def _connect(self) -> None:
        connection = await asyncpg.connect(dsn=_dsn(self.engine))
        try:
            await connection.add_listener(self.channel, self._on_notify)
        except Exception:
            await connection.close()
            raise
        self._connection = connection

    def _on_notify(
        self,
        connection: asyncpg.Connection,
        pid: int,
        channel: str,
        payload: str,
    ) -> None:
        try:
            event = json.loads(payload)
        except (TypeError, ValueError):
            LOGGER.warning("Ignoring an invalid Hive event payload")
            return
        if not isinstance(event, dict):
            return
        person_key = event.get("person_key")
        for subscriber in list(self.subscribers):
            if not subscriber.is_admin:
                if person_key is not None and person_key != subscriber.person_key:
                    continue
            try:
                subscriber.queue.put_nowait(event)
            except asyncio.QueueFull:
                self._overflow(subscriber)

    def _overflow(self, subscriber: Subscriber) -> None:
        """A slow client's queue is full: drop it and let its stream emit reset."""
        self.subscribers.discard(subscriber)
        subscriber.overflowed.set()

    async def _watch_connection(self) -> None:
        """Reconnect the listener with backoff if its connection drops."""
        backoff = 0.5
        while not self._closing.is_set():
            connection = self._connection
            if connection is None:
                try:
                    await self._connect()
                    backoff = 0.5
                except asyncio.CancelledError:
                    raise
                except Exception as error:  # noqa: BLE001
                    LOGGER.warning(
                        "Biflok could not reconnect the Hive event listener: %s: %s",
                        type(error).__name__, error,
                    )
                    try:
                        await asyncio.wait_for(self._closing.wait(), timeout=backoff)
                    except TimeoutError:
                        pass
                    backoff = min(backoff * 2, 30.0)
                    continue
                connection = self._connection
            closed = asyncio.Event()
            try:
                connection.add_termination_listener(lambda _connection: closed.set())
                if connection.is_closed():
                    closed.set()
            except Exception:  # noqa: BLE001
                closed.set()
            closed_task = asyncio.create_task(closed.wait())
            closing_task = asyncio.create_task(self._closing.wait())
            try:
                done, _ = await asyncio.wait(
                    {closed_task, closing_task}, return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                for task in (closed_task, closing_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(closed_task, closing_task, return_exceptions=True)
            if self._closing.is_set():
                break
            if closed_task in done:
                LOGGER.warning("Biflok Hive event listener connection closed; reconnecting")
                self._connection = None
                try:
                    await connection.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await asyncio.wait_for(self._closing.wait(), timeout=backoff)
                except TimeoutError:
                    pass

    async def subscribe(self, *, is_admin: bool, person_key: str | None) -> Subscriber:
        await self.start()
        subscriber = Subscriber(
            is_admin=is_admin,
            person_key=person_key,
            queue=asyncio.Queue(maxsize=self.queue_size),
        )
        self.subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        self.subscribers.discard(subscriber)

    async def stream(
        self,
        subscriber: Subscriber,
        *,
        last_event_id: str | None = None,
    ) -> AsyncIterator[str]:
        """Yield SSE frames for one subscriber, with pings and slow-client reset."""
        try:
            if last_event_id:
                yield RESET_FRAME
            while not self._closing.is_set():
                if subscriber.overflowed.is_set():
                    yield RESET_FRAME
                    return
                get_task = asyncio.create_task(subscriber.queue.get())
                overflow_task = asyncio.create_task(subscriber.overflowed.wait())
                try:
                    done, _ = await asyncio.wait(
                        {get_task, overflow_task},
                        timeout=self.ping_interval,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        yield PING_FRAME
                        continue
                    if overflow_task in done:
                        yield RESET_FRAME
                        return
                    event = get_task.result()
                finally:
                    for task in (get_task, overflow_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(get_task, overflow_task, return_exceptions=True)
                if subscriber.overflowed.is_set():
                    yield RESET_FRAME
                    return
                yield _public_frame(event)
            if subscriber.overflowed.is_set():
                yield RESET_FRAME
        finally:
            self.unsubscribe(subscriber)

    async def aclose(self) -> None:
        """Stop listening, wake any open streams and close the connection."""
        self._closing.set()
        self._started = False
        for subscriber in list(self.subscribers):
            subscriber.overflowed.set()
        self.subscribers.clear()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                if not connection.is_closed():
                    await asyncio.wait_for(connection.close(), timeout=2.0)
            except (Exception, asyncio.CancelledError):  # noqa: BLE001
                try:
                    connection.terminate()
                except Exception:  # noqa: BLE001
                    pass
