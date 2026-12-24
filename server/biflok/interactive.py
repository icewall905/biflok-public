"""Tell the jobs worker when a person is waiting on the model in the API process.

The bees, agents and standing tasks run in the worker, a separate process, so the API's
:data:`biflok.llm.interactive_gate` cannot be read there directly. While the API has a live
turn it holds a shared Postgres advisory lock on a connection of its own; the worker looks
for that lock in ``pg_locks`` (cached for a second) before each background model request.
The lock needs no table, and it goes away by itself when the API process or its
connection dies, so a crash never leaves background work waiting: at worst it waits
``BACKGROUND_MAX_WAIT_SECONDS`` and goes on one stream at a time.
"""

from __future__ import annotations

import asyncio
import logging
from time import monotonic

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import llm

LOGGER = logging.getLogger(__name__)

# The advisory lock's two keys: "BFLK" and "interactive turn".
LOCK_KEYS = {"a": 0x42464C4B, "b": 1}
POLL_SECONDS = 0.2
# While it holds the lock, the API checks the lock's connection this often; a dead one has
# lost the lock with it, so the API takes it again on a new connection.
KEEPALIVE_SECONDS = 5.0

PING = text("SELECT 1")
HOLD = text("SELECT pg_advisory_lock_shared(CAST(:a AS integer), CAST(:b AS integer))")
RELEASE = text("SELECT pg_advisory_unlock_shared(CAST(:a AS integer), CAST(:b AS integer))")
HELD = text("""
    SELECT EXISTS (
        SELECT 1 FROM pg_locks
        WHERE locktype = 'advisory' AND granted AND objsubid = 2
          AND classid = CAST(CAST(:a AS integer) AS oid) AND objid = CAST(CAST(:b AS integer) AS oid)
    )
""")


class Publisher:
    """Hold the lock while the gate is busy (API process)."""

    def __init__(self, engine: AsyncEngine, gate: llm.InteractiveGate | None = None) -> None:
        self.engine = engine
        self.gate = gate or llm.interactive_gate
        self.connection = None
        self.checked = 0.0

    @property
    def holding(self) -> bool:
        return self.connection is not None

    async def hold(self) -> None:
        connection = await self.engine.connect()
        try:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            await connection.execute(HOLD, LOCK_KEYS)
        except BaseException:
            await connection.close()
            raise
        self.connection = connection
        self.checked = monotonic()

    async def alive(self) -> bool:
        """Whether the held lock's connection still answers; a dead one is dropped."""
        if monotonic() - self.checked < KEEPALIVE_SECONDS:
            return True
        try:
            await self.connection.execute(PING)
        except Exception:  # noqa: BLE001 - the server or the network dropped the connection
            LOGGER.warning("The interactive lock's connection died; taking the lock again")
            connection, self.connection = self.connection, None
            try:
                await connection.invalidate()
                await connection.close()
            except Exception:  # noqa: BLE001 - it is gone either way
                LOGGER.debug("Could not close the dead interactive lock connection", exc_info=True)
            return False
        self.checked = monotonic()
        return True

    async def release(self) -> None:
        connection, self.connection = self.connection, None
        if connection is None:
            return
        try:
            await connection.execute(RELEASE, LOCK_KEYS)
        except Exception:  # noqa: BLE001 - a connection that cannot unlock is thrown away
            LOGGER.debug("Could not release the interactive lock", exc_info=True)
            await connection.invalidate()
        finally:
            await connection.close()

    async def step(self) -> None:
        busy = self.gate.local_busy()
        if busy and (not self.holding or not await self.alive()):
            await self.hold()
        elif not busy and self.holding:
            await self.release()

    async def run(self) -> None:
        try:
            while True:
                try:
                    await self.step()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - priority is best effort, turns go on without it
                    LOGGER.warning("Could not publish the interactive-turn signal; retrying")
                    await asyncio.sleep(5)
                await asyncio.sleep(POLL_SECONDS)
        finally:
            await self.release()


def probe(engine: AsyncEngine):
    """An async check, for :attr:`llm.InteractiveGate.remote`, of whether the API has a live turn."""
    async def held() -> bool:
        async with engine.connect() as connection:
            return bool(await connection.scalar(HELD, LOCK_KEYS))
    return held


def start_publisher(engine: AsyncEngine) -> asyncio.Task:
    return asyncio.create_task(Publisher(engine).run())


def watch_api(engine: AsyncEngine) -> None:
    """In the worker: every model call is background work and gives way to the API's turns."""
    llm.mark_background_process(probe(engine))
