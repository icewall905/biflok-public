"""The episodes and open loops tables: their shape, their defaults and the turn link."""

import asyncio
import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url

EPISODE_COLUMNS = {
    "id", "assistant_id", "person_key", "thread_key", "started_at", "ended_at", "turn_count",
    "channels", "title", "summary", "keywords", "open_loops", "importance", "recallable",
    "embedding", "tsv", "status", "attempts", "created_at",
}
OPEN_LOOP_COLUMNS = {
    "id", "person_key", "assistant_id", "episode_id", "text", "due_after", "expires_at",
    "status", "surfaced_at", "created_at",
}
INDEXES = {
    "episodes_person_ended_idx",
    "episodes_tsv_idx",
    "episodes_embedding_idx",
    "episodes_pending_idx",
    "open_loops_person_status_due_idx",
}


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                columns = {
                    table: {row[0] for row in await connection.execute(text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table"), {"table": table})}
                    for table in ("episodes", "open_loops")
                }
                indexes = {row[0]: row[1] for row in await connection.execute(text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename IN ('episodes', 'open_loops')"))}
                embedding = await connection.scalar(text(
                    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                    "WHERE attrelid = 'episodes'::regclass AND attname = 'embedding'"))
                tsv = await connection.scalar(text(
                    "SELECT generation_expression FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'episodes' AND column_name = 'tsv'"))
                link = await connection.scalar(text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'conversation_turns_episode_id_fkey'"))
            return {"columns": columns, "indexes": indexes, "embedding": embedding, "tsv": tsv, "link": link}
        finally:
            await engine.dispose()
    return asyncio.run(read())


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class EpisodeMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"episode-fixture-{uuid4().hex[:8]}"
        self.thread = f"p:{self.person}:mycroft"
        self.addAsyncCleanup(self.remove_fixture)

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM conversation_turns WHERE thread_key = :thread"), {"thread": self.thread})
            await connection.execute(
                text("DELETE FROM open_loops WHERE person_key = :person"), {"person": self.person})
            await connection.execute(
                text("DELETE FROM episodes WHERE thread_key = :thread"), {"thread": self.thread})

    async def episode(self, connection, *, title=None, summary=None, keywords=None) -> int:
        return await connection.scalar(text("""
            INSERT INTO episodes (thread_key, person_key, title, summary, keywords, ended_at)
            VALUES (:thread, :person, :title, :summary, :keywords, now())
            RETURNING id
        """), {
            "thread": self.thread, "person": self.person,
            "title": title, "summary": summary, "keywords": keywords,
        })

    def test_the_migration_creates_both_tables_with_their_indexes_and_the_turn_link(self):
        found = schema()
        self.assertEqual(found["columns"], {"episodes": EPISODE_COLUMNS, "open_loops": OPEN_LOOP_COLUMNS})
        self.assertLessEqual(INDEXES, set(found["indexes"]))
        self.assertEqual(found["embedding"], "vector(384)")
        self.assertIn("USING gin (tsv)", found["indexes"]["episodes_tsv_idx"])
        self.assertIn("USING hnsw (embedding vector_cosine_ops)", found["indexes"]["episodes_embedding_idx"])
        self.assertIn("WHERE (embedding IS NOT NULL)", found["indexes"]["episodes_embedding_idx"])
        self.assertIn("WHERE (status = 'pending'::text)", found["indexes"]["episodes_pending_idx"])
        self.assertIn("(person_key, ended_at DESC)", found["indexes"]["episodes_person_ended_idx"])
        self.assertIn("(person_key, status, due_after)", found["indexes"]["open_loops_person_status_due_idx"])
        self.assertIn("to_tsvector('simple'", found["tsv"])
        self.assertIn("COALESCE(title", found["tsv"])
        self.assertIn("COALESCE(summary", found["tsv"])
        self.assertEqual(
            found["link"], "FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE SET NULL")

    async def test_an_episode_takes_its_defaults(self):
        async with self.engine.begin() as connection:
            episode_id = await self.episode(connection)
            row = (await connection.execute(text("""
                SELECT status, importance, recallable, open_loops::text AS open_loops, turn_count
                FROM episodes WHERE id = :id
            """), {"id": episode_id})).mappings().one()
        self.assertEqual(
            dict(row),
            {"status": "ready", "importance": 0.5, "recallable": True, "open_loops": "[]", "turn_count": None})

    async def test_an_open_loop_takes_its_defaults(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO open_loops (person_key, text, due_after)
                VALUES (:person, 'Ask how the dentist went', now() + interval '2 days')
            """), {"person": self.person})
            row = (await connection.execute(text("""
                SELECT status, surfaced_at, expires_at, episode_id, assistant_id
                FROM open_loops WHERE person_key = :person
            """), {"person": self.person})).mappings().one()
        self.assertEqual(
            dict(row),
            {"status": "open", "surfaced_at": None, "expires_at": None, "episode_id": None,
             "assistant_id": None})

    async def test_the_generated_search_text_covers_the_title_and_the_summary(self):
        async with self.engine.begin() as connection:
            episode_id = await self.episode(
                connection,
                title="Lena birthday party planning",
                summary="Booked the bouncy castle for Saturday.",
                keywords=["lagkagehuset"],
            )
            matches = await connection.execute(text("""
                SELECT tsv @@ to_tsquery('simple', :word) FROM episodes WHERE id = :id
            """), {"id": episode_id, "word": "birthday"})
            self.assertTrue(matches.scalar_one())
            matches = await connection.execute(text("""
                SELECT tsv @@ to_tsquery('simple', :word) FROM episodes WHERE id = :id
            """), {"id": episode_id, "word": "castle"})
            self.assertTrue(matches.scalar_one())
            # Keywords are not part of tsv, so the search query matches them itself.
            matches = await connection.execute(text("""
                SELECT tsv @@ to_tsquery('simple', :word) FROM episodes WHERE id = :id
            """), {"id": episode_id, "word": "lagkagehuset"})
            self.assertFalse(matches.scalar_one())

    async def test_a_deleted_episode_clears_the_turn_link_and_removes_its_open_loops(self):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            episode_id = await self.episode(connection)
            await connection.execute(text("""
                INSERT INTO open_loops (person_key, assistant_id, episode_id, text, due_after)
                VALUES (:person, 'mycroft', :episode, 'Ask how the dentist went', now() + interval '2 days')
            """), {"person": self.person, "episode": episode_id})
            await connection.execute(text("""
                INSERT INTO conversation_turns
                    (turn_id, assistant_id, person_key, trust, thread_key, channel, source,
                     user_text, reply_text, episode_id)
                VALUES (:turn, 'mycroft', :person, 'verified', :thread, 'matrix', 'api',
                    'book the castle', 'booked it', :episode)
            """), {"turn": turn_id, "person": self.person, "thread": self.thread, "episode": episode_id})
            await connection.execute(text("DELETE FROM episodes WHERE id = :id"), {"id": episode_id})
            self.assertIsNone(await connection.scalar(
                text("SELECT episode_id FROM conversation_turns WHERE turn_id = :turn"), {"turn": turn_id}))
            self.assertEqual(await connection.scalar(
                text("SELECT count(*) FROM open_loops WHERE person_key = :person"), {"person": self.person}), 0)
            self.assertEqual(await connection.scalar(
                text("SELECT count(*) FROM conversation_turns WHERE turn_id = :turn"), {"turn": turn_id}), 1)
