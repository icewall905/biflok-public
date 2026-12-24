"""The conversation transcript table: its shape, its generated search text and its defaults."""

import asyncio
import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url

COLUMNS = {
    "id", "turn_id", "created_at", "assistant_id", "person_key", "trust", "sticky", "thread_key",
    "channel", "source", "satellite_id", "device_id", "area_id", "room_id", "conversation_id",
    "user_text", "reply_text", "kind", "outbound_kind", "recallable", "episode_id", "embedding", "tsv", "recalled",
}
INDEXES = {
    "conversation_turns_turn_id_idx",
    "conversation_turns_thread_created_idx",
    "conversation_turns_person_created_idx",
    "conversation_turns_satellite_created_idx",
    "conversation_turns_tsv_idx",
    "conversation_turns_embedding_idx",
    "conversation_turns_unepisoded_idx",
}


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                columns = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'conversation_turns'"))}
                indexes = {row[0]: row[1] for row in await connection.execute(text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename = 'conversation_turns'"))}
                embedding = await connection.scalar(text(
                    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                    "WHERE attrelid = 'conversation_turns'::regclass AND attname = 'embedding'"))
                tsv = await connection.scalar(text(
                    "SELECT generation_expression FROM information_schema.columns "
                    "WHERE table_name = 'conversation_turns' AND column_name = 'tsv'"))
            return {"columns": columns, "indexes": indexes, "embedding": embedding, "tsv": tsv}
        finally:
            await engine.dispose()
    return asyncio.run(read())


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ConversationTurnsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.thread = f"fixture-{uuid4().hex[:8]}"
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM conversation_turns WHERE thread_key = :thread"), {"thread": self.thread})

    def test_the_migration_creates_the_table_with_its_indexes_and_generated_tsv(self):
        found = schema()
        self.assertEqual(found["columns"], COLUMNS)
        self.assertLessEqual(INDEXES, set(found["indexes"]))
        self.assertEqual(found["embedding"], "vector(384)")
        self.assertIn("USING gin (tsv)", found["indexes"]["conversation_turns_tsv_idx"])
        self.assertIn("USING hnsw (embedding vector_cosine_ops)", found["indexes"]["conversation_turns_embedding_idx"])
        self.assertIn("WHERE (episode_id IS NULL)", found["indexes"]["conversation_turns_unepisoded_idx"])
        self.assertIn("(thread_key, created_at DESC)", found["indexes"]["conversation_turns_thread_created_idx"])
        self.assertIn("(person_key, created_at DESC)", found["indexes"]["conversation_turns_person_created_idx"])
        self.assertIn("(satellite_id, created_at DESC)", found["indexes"]["conversation_turns_satellite_created_idx"])
        self.assertIn("to_tsvector('simple'", found["tsv"])

    async def test_an_exchange_takes_its_defaults_and_indexes_its_own_text(self):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            row = (await connection.execute(text("""
                INSERT INTO conversation_turns
                    (turn_id, assistant_id, person_key, trust, thread_key, channel, source,
                     satellite_id, area_id, user_text, reply_text, embedding)
                VALUES (:turn, 'mycroft', 'fixture-adult', 'recognized', :thread, 'voice', 'stream',
                        'assist_satellite.kitchen', 'kitchen', :user, :reply, CAST(:embedding AS vector))
                RETURNING id, kind, sticky, recallable, created_at, episode_id,
                    tsv @@ to_tsquery('simple', 'toilet & paper') AS matched
            """), {
                "turn": turn_id, "thread": self.thread, "user": "add toilet paper to the list",
                "reply": "Added toilet paper.", "embedding": "[" + ",".join(["0.25"] * 384) + "]",
            })).mappings().one()
            self.assertEqual((row["kind"], row["sticky"], row["recallable"]), ("exchange", False, True))
            self.assertIsNotNone(row["created_at"])
            self.assertIsNone(row["episode_id"])
            self.assertTrue(row["matched"])
            stored = await connection.scalar(text(
                "SELECT turn_id FROM conversation_turns WHERE id = :id"), {"id": row["id"]})
            self.assertEqual(stored, turn_id)
        async with self.engine.connect() as connection:
            with self.assertRaises(Exception):
                await connection.execute(text("""
                    INSERT INTO conversation_turns (assistant_id, trust, thread_key, channel, source, kind)
                    VALUES ('mycroft', 'recognized', :thread, 'carrier_pigeon', 'stream', 'exchange')
                """), {"thread": self.thread})
