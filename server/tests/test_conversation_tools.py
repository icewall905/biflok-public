"""The assistant's own conversation tools, and forgetting a subject hides its past turns."""

from datetime import UTC, datetime
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import memory_v2_settings, personal_memory
from biflok.db import database_url
from biflok.identity import Principal
from biflok.memory_v2_settings import MemoryV2Settings
from biflok.tools.conversation_history import SearchArguments, conversation_tools
from biflok.tools.registry import Registry

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ON = MemoryV2Settings(enabled=True)


def said(person, trust="verified", kind="adult", sticky=False):
    return SimpleNamespace(_principal=Principal(person, trust, "ha_user", (), kind, False, sticky=sticky),
                           persona="biflok")


class OfferTests(unittest.TestCase):
    def test_offered_to_a_known_person_with_the_switch_on(self):
        with patch.object(memory_v2_settings, "peek", return_value=ON):
            tools = conversation_tools(SimpleNamespace(db=None), said("hugo"))
        self.assertEqual({tool.id for tool in tools}, {"conversation.search", "conversation.recent"})
        Registry(tools)

    def test_not_offered_with_the_switch_off(self):
        with patch.object(memory_v2_settings, "peek", return_value=MemoryV2Settings()):
            self.assertEqual(conversation_tools(SimpleNamespace(db=None), said("hugo")), [])
        with patch.object(memory_v2_settings, "peek", return_value=None):
            self.assertEqual(conversation_tools(SimpleNamespace(db=None), said("hugo")), [])

    def test_not_offered_to_a_sticky_or_unknown_voice(self):
        with patch.object(memory_v2_settings, "peek", return_value=ON):
            self.assertEqual(conversation_tools(SimpleNamespace(db=None),
                                                said("hugo", "probable", sticky=True)), [])
            self.assertEqual(conversation_tools(SimpleNamespace(db=None), said(None, "household", None)), [])


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class ConversationToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.suffix = uuid4().hex[:8]
        self.person = f"tools-fixture-{self.suffix}"
        self.other = f"tools-fixture-{self.suffix}-mila"
        self.addAsyncCleanup(self.remove_rows)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:person, 'Hugo', 'adult', 'Europe/Copenhagen'),
                       (:other, 'Mila', 'adult', 'Europe/Copenhagen')
            """), {"person": self.person, "other": self.other})

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM conversation_turns WHERE person_key LIKE :p"),
                                     {"p": f"tools-fixture-{self.suffix}%"})
            await connection.execute(text("DELETE FROM people WHERE key LIKE :p"),
                                     {"p": f"tools-fixture-{self.suffix}%"})

    async def store(self, person, user, reply="ok", days=2) -> int:
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO conversation_turns (turn_id, assistant_id, person_key, trust, thread_key,
                    channel, source, user_text, reply_text, created_at)
                VALUES (:turn, 'biflok', :person, 'verified', :thread, 'matrix', 'matrix', :user, :reply,
                    now() - make_interval(days => :days))
                RETURNING id
            """), {"turn": uuid4(), "person": person, "thread": f"p:{person}:biflok", "user": user,
                   "reply": reply, "days": days})

    async def test_search_reads_only_the_speakers_own_thread(self):
        mine = await self.store(self.person, "the Mia birthday plan", "Saturday at noon")
        await self.store(self.other, "the Mia surprise party", "keep it secret")
        with patch.object(memory_v2_settings, "peek", return_value=ON):
            tools = {tool.id: tool for tool in conversation_tools(SimpleNamespace(db=self.engine),
                                                                  said(self.person))}
        output = await tools["conversation.search"].handler(SearchArguments(query="Mia plan"))
        joined = " ".join(output.data.get("lines", []))
        self.assertIn("Saturday at noon", joined)
        self.assertNotIn("secret", joined)
        self.assertTrue(mine)

    async def test_forgetting_a_subject_hides_its_conversations(self):
        hidden = await self.store(self.person, "remember that Mia is my mum", "noted")
        kept = await self.store(self.person, "turn on the lights", "done")
        theirs = await self.store(self.other, "Mia is coming over", "nice")
        with patch.object(memory_v2_settings, "peek", return_value=ON):
            async with self.engine.begin() as connection:
                count = await personal_memory.hide_conversations(connection, self.person, "Mia")
        self.assertEqual(count, 1)
        async with self.engine.connect() as connection:
            rows = dict((await connection.execute(text(
                "SELECT id, recallable FROM conversation_turns WHERE id = ANY(:ids)"),
                {"ids": [hidden, kept, theirs]})).all())
        self.assertEqual(rows, {hidden: False, kept: True, theirs: True})

    async def test_forget_that_hides_nothing(self):
        await self.store(self.person, "that thing", "ok")
        with patch.object(memory_v2_settings, "peek", return_value=ON):
            async with self.engine.begin() as connection:
                self.assertEqual(await personal_memory.hide_conversations(connection, self.person, "that"), 0)
