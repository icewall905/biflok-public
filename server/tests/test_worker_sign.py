"""The readiness check knows that the worker stopped, also when no reminder is due."""

import os
import unittest
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import heartbeat, overview
from biflok.db import database_url


@unittest.skipUnless(os.environ.get("POSTGRES_PASSWORD"), "needs the test database")
class WorkerSignTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.forget)
        await self.forget()

    async def forget(self):
        heartbeat._saved = 0.0
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = :key"), {"key": heartbeat.KEY})

    async def test_a_silent_worker_is_down_and_a_heard_one_is_not(self):
        state = SimpleNamespace(db=self.engine)
        self.assertNotEqual((await overview._worker_probe(state))[0], "down", "an older worker never reported")
        await heartbeat.save(self.engine)
        self.assertNotEqual((await overview._worker_probe(state))[0], "down")
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE settings SET value = jsonb_build_object('at', now() - interval '6 minutes') WHERE key = :key
            """), {"key": heartbeat.KEY})
        word, detail = await overview._worker_probe(state)
        self.assertEqual((word, detail), ("down", "The worker was last heard from 6 minutes ago."))
