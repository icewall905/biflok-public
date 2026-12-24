"""A fun fact on a person's first answered turn of the morning, once a day (U05)."""

import asyncio
from datetime import UTC, datetime
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import conversation
from biflok.config import Backend, Settings
from biflok.conversation import Mornings, Turn, TurnTrace
from biflok.conversation_settings import ConversationSettings
from biflok.db import database_url
from biflok.identity import Principal

MILA = SimpleNamespace(person_key="mila", trust="recognized", kind="adult")
EIGHT = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)


class MorningsTests(unittest.TestCase):
    def test_once_a_day_and_only_in_the_morning(self):
        days = Mornings()
        self.assertTrue(days.due(MILA, "UTC", EIGHT))
        self.assertFalse(days.due(MILA, "UTC", EIGHT.replace(hour=9)))
        self.assertTrue(days.due(MILA, "UTC", datetime(2026, 12, 11, 7, 0, tzinfo=UTC)))
        self.assertFalse(Mornings().due(MILA, "UTC", EIGHT.replace(hour=14)))

    def test_on_the_persons_own_clock(self):
        # 04:30 UTC is 05:30 in Copenhagen in December.
        early = datetime(2026, 12, 10, 4, 30, tzinfo=UTC)
        self.assertFalse(Mornings().due(MILA, "UTC", early))
        self.assertTrue(Mornings().due(MILA, "Europe/Copenhagen", early))

    def test_only_someone_recognised(self):
        for trust in ("probable", "unknown"):
            stranger = SimpleNamespace(person_key="mila", trust=trust, kind="adult")
            self.assertFalse(Mornings().due(stranger, "UTC", EIGHT))
        self.assertFalse(Mornings().due(SimpleNamespace(person_key=None, trust="recognized"), "UTC", EIGHT))


class FunFactPromptTests(unittest.IsolatedAsyncioTestCase):
    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            db=None, memory_encoder=None, client=None, mornings=Mornings(clock=lambda: EIGHT),
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    async def prepared(self, state, *, enabled: bool = True, kind: str = "adult"):
        said = Turn(text="Good morning", satellite_id="assist_satellite.kitchen")
        said._principal = Principal("mila", "recognized", "speaker_id", (), kind, True)
        trace = TurnTrace(retain_messages=True)
        with patch.object(conversation.db, "active_config",
                          return_value={"id": 1, "assistant_name": "Mycroft", "system_prompt": "Fixture."}), \
                patch.object(conversation.conversation_settings, "get",
                             return_value=(ConversationSettings(daily_fun_fact=enabled), None)):
            _, messages, _, _ = await trace.prepare(said, SimpleNamespace(app=SimpleNamespace(state=state)),
                                                    authenticated_ha=True)
        return messages[-1]["content"], trace

    async def test_the_first_morning_turn_carries_the_fact_and_the_second_does_not(self):
        state = self.state()
        first, trace = await self.prepared(state)
        second, _ = await self.prepared(state)
        self.assertIn("first conversation this morning", first)
        self.assertIn("suitable for an adult", first)
        self.assertIn({"stage": "fun_fact", "person": "mila"}, trace.diagnostics)
        self.assertNotIn("first conversation this morning", second)

    async def test_a_child_gets_one_for_a_child(self):
        content, _ = await self.prepared(self.state(), kind="child")
        self.assertIn("suitable for a child", content)

    async def test_off_unless_the_household_asked(self):
        state = self.state()
        content, _ = await self.prepared(state, enabled=False)
        self.assertNotIn("first conversation this morning", content)
        # A day it was off does not use up the fact.
        self.assertEqual(state.mornings.days, {})


class ClaimWithoutDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_database_that_fails_gives_no_fact_and_no_error(self):
        broken = SimpleNamespace(begin=Mock(side_effect=RuntimeError("no database")))
        with self.assertLogs(conversation.logger, "WARNING"):
            self.assertFalse(await Mornings(clock=lambda: EIGHT).claim(broken, MILA, "UTC"))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ClaimTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Every claim here opens its own connection, which a busy machine may not do in time.
        patience = patch.object(conversation, "CLAIM_SECONDS", 10)
        patience.start()
        self.addCleanup(patience.stop)
        self.engine = create_async_engine(database_url(), poolclass=NullPool)
        await self.forget()

    async def asyncTearDown(self):
        await self.forget()
        await self.engine.dispose()

    async def forget(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = :key"),
                                     {"key": conversation.MORNINGS_KEY})

    def restarted(self, moment: datetime = EIGHT) -> Mornings:
        return Mornings(clock=lambda: moment)

    async def test_a_restart_does_not_give_a_second_fact_the_same_day(self):
        self.assertTrue(await self.restarted().claim(self.engine, MILA, "UTC"))
        self.assertFalse(await self.restarted().claim(self.engine, MILA, "UTC"))
        self.assertTrue(await self.restarted(EIGHT.replace(day=11)).claim(self.engine, MILA, "UTC"))

    async def test_each_person_has_their_own_day(self):
        hugo = SimpleNamespace(person_key="hugo", trust="recognized", kind="adult")
        self.assertTrue(await self.restarted().claim(self.engine, MILA, "UTC"))
        self.assertTrue(await self.restarted().claim(self.engine, hugo, "UTC"))
        self.assertFalse(await self.restarted().claim(self.engine, MILA, "UTC"))

    async def test_two_processes_asking_at_once_give_one_fact(self):
        given = await asyncio.gather(*(self.restarted().claim(self.engine, MILA, "UTC") for _ in range(4)))
        self.assertEqual(given.count(True), 1)
