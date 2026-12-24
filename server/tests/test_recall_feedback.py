"""A correction weakens what the previous answer recalled."""

from datetime import timedelta
import json
import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import recall_feedback
from biflok.db import database_url

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"


class CorrectionTests(unittest.TestCase):
    def test_corrections_in_english_and_danish(self):
        for said in ("No, that was Tuesday", "That's wrong", "that's not what I meant", "You're wrong",
                     "Nej, det var i går", "Det er forkert", "no, not that one"):
            with self.subTest(said=said):
                self.assertTrue(recall_feedback.is_correction(said))

    def test_ordinary_turns_are_not_corrections(self):
        for said in ("no worries", "turn on the lights", "nothing wrong with the heating?", "now play jazz"):
            with self.subTest(said=said):
                self.assertFalse(recall_feedback.is_correction(said))


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"feedback-fixture-{uuid4().hex[:8]}"
        self.thread = f"p:{self.person}:biflok"
        self.addAsyncCleanup(self.remove_rows)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind) VALUES (:p, 'Hugo', 'adult')
            """), {"p": self.person})
            self.memory = await connection.scalar(text("""
                INSERT INTO memories (assistant, person, category, content, status, confidence)
                VALUES ('biflok', :p, 'fact', 'The film was Druk', 'active', 0.9) RETURNING id
            """), {"p": self.person})
            self.episode = await connection.scalar(text("""
                INSERT INTO episodes (assistant_id, person_key, thread_key, summary, importance)
                VALUES ('biflok', :p, :t, 'Talked about films', 0.6) RETURNING id
            """), {"p": self.person, "t": self.thread})
            await connection.execute(text("""
                INSERT INTO conversation_turns (turn_id, assistant_id, person_key, trust, thread_key,
                    channel, source, user_text, reply_text, recalled, created_at)
                VALUES (:turn, 'biflok', :p, 'verified', :t, 'matrix', 'matrix', 'which film?',
                    'Druk', CAST(:recalled AS jsonb), now() - interval '1 minute')
            """), {"turn": uuid4(), "p": self.person, "t": self.thread, "recalled": json.dumps(
                [{"kind": "memory", "id": self.memory}, {"kind": "episode", "id": self.episode}])})

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            for statement in ("DELETE FROM conversation_turns WHERE person_key = :p",
                              "DELETE FROM episodes WHERE person_key = :p",
                              "DELETE FROM memory_events WHERE person = :p",
                              "DELETE FROM memories WHERE person = :p",
                              "DELETE FROM people WHERE key = :p"):
                await connection.execute(text(statement), {"p": self.person})

    async def values(self):
        async with self.engine.connect() as connection:
            confidence = await connection.scalar(text("SELECT confidence FROM memories WHERE id = :i"),
                                                 {"i": self.memory})
            importance = await connection.scalar(text("SELECT importance FROM episodes WHERE id = :i"),
                                                 {"i": self.episode})
        return round(float(confidence), 2), round(float(importance), 2)

    async def test_a_correction_weakens_what_was_recalled(self):
        async with self.engine.begin() as connection:
            refs = await recall_feedback.apply(connection, person=self.person, thread=self.thread,
                                               said="No, that was another film", gap=timedelta(minutes=30))
        self.assertEqual(len(refs), 2)
        self.assertEqual(await self.values(), (0.75, 0.5))

    async def test_an_ordinary_turn_changes_nothing(self):
        async with self.engine.begin() as connection:
            await recall_feedback.apply(connection, person=self.person, thread=self.thread,
                                        said="thanks!", gap=timedelta(minutes=30))
        self.assertEqual(await self.values(), (0.9, 0.6))

    async def test_a_correction_after_the_session_changes_nothing(self):
        async with self.engine.begin() as connection:
            await recall_feedback.apply(connection, person=self.person, thread=self.thread,
                                        said="That's wrong", gap=timedelta(seconds=10))
        self.assertEqual(await self.values(), (0.9, 0.6))
