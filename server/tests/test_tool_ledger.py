"""PostgreSQL write reservations across independent connections."""

import asyncio
import os
import unittest
from uuid import uuid4

from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.tools.ledger import Action, PostgresLedger


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable tool test database")
class PostgresLedgerTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_one_connection_claims_an_action(self):
        primary = create_async_engine(database_url())
        secondary = create_async_engine(database_url())
        self.addAsyncCleanup(primary.dispose)
        self.addAsyncCleanup(secondary.dispose)
        first = PostgresLedger(primary)
        second = PostgresLedger(secondary)
        turn = uuid4()
        action = Action(turn.hex * 2, turn, "fixture-actor", "ha.light_on", "light.fixture")
        claims = await asyncio.gather(first.claim(action), second.claim(action))
        self.assertEqual(claims.count(None), 1)
        self.assertEqual(claims.count("running"), 1)
        await first.finish(action.id, "uncertain")
        self.assertEqual(await second.claim(action), "uncertain")
        with self.assertRaises(RuntimeError):
            await second.finish(action.id, "applied")
