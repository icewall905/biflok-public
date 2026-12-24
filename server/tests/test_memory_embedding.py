"""Filling embeddings, counting what is left, and living without an encoder."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import memory_embedding
from biflok.agent_api import render_recall
from biflok.db import database_url
from biflok.school import measure

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
COMPOSE = Path(__file__).parents[2] / "deploy" / "docker-compose.yml"


class Encoder:
    def embed(self, texts):
        return [[0.01] * 384 for _ in texts]


class WithoutEncoderTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_model_that_does_not_load_is_no_encoder_and_no_error(self):
        with patch.object(memory_embedding, "load", side_effect=ModuleNotFoundError("fastembed")):
            with self.assertLogs("biflok.memory_embedding", "WARNING") as logs:
                self.assertIsNone(await memory_embedding.load_or_none("/nowhere"))
        self.assertIn("recall goes by words only", logs.output[0])

    async def test_the_backfill_ends_when_there_is_no_encoder(self):
        with patch.object(memory_embedding, "load", side_effect=OSError), self.assertLogs(level="WARNING"):
            async with asyncio.timeout(2):
                await memory_embedding.backfill(None, "/nowhere", asyncio.Event())

    def test_the_overview_line_says_when_recall_by_meaning_is_off(self):
        counts = {"turns": {"total": 9, "embedded": 0}}
        self.assertEqual(render_recall({"encoder": False, "embedded": counts}),
                         "recall by meaning: off, no encoder  embedded turns 0/9")
        self.assertIn(": on ", render_recall({"encoder": True, "embedded": counts}))

    def test_both_containers_can_read_the_model(self):
        self.assertEqual(COMPOSE.read_text(encoding="utf-8").count(
            "- ${BIFLOK_EMBED_CACHE_DIR:-embeddings}:/embeddings:ro"), 2)


@unittest.skipUnless(DATABASE, "Set POSTGRES_DB=biflok_tool_test for the database tests")
class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"school-{uuid4().hex[:8]}"

    async def test_health_chunks_without_an_embedding_are_filled_and_counted(self):
        async with self.engine.begin() as connection:
            document = await connection.scalar(text("""
                INSERT INTO health_documents (title, source, mime, visibility, status, text, bytes)
                VALUES (:title, 'upload', 'text/plain', 'household', 'indexed', 'Sleep well', 10) RETURNING id
            """), {"title": self.person})
            await connection.execute(text("""
                INSERT INTO health_knowledge_chunks (document_id, ord, text) VALUES (:id, 0, 'Sleep'), (:id, 1, 'well')
            """), {"id": document})

        async def remove():
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM health_documents WHERE id = :id"), {"id": document})

        self.addAsyncCleanup(remove)
        before = (await memory_embedding.coverage(self.engine))["health"]
        self.assertLessEqual(before["embedded"], before["total"] - 2)
        while await memory_embedding.fill_health(self.engine, Encoder()):
            pass
        after = await memory_embedding.coverage(self.engine)
        self.assertEqual(set(after), {"memories", "turns", "episodes", "health"})
        self.assertEqual(after["health"]["embedded"], after["health"]["total"])

    async def test_the_sample_reads_one_person_and_unknown_voices_only(self):
        when = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        made = []

        async def add(said, person, *, source="stream", at=when):
            messages = {"input": said, "output": "Fine.", "context": {
                "satellite_id": self.person, "principal": {"person_key": person, "trust": "recognized"}}}
            async with self.engine.begin() as connection:
                made.append(await connection.scalar(text("""
                    INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages, created_at)
                    VALUES (:turn, :source, 'ok', 5, (SELECT max(id) FROM config_revisions), '[]', CAST(:messages AS json), :at) RETURNING id
                """), {"turn": uuid4(), "source": source, "messages": json.dumps(messages), "at": at}))

        async def remove():
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM turns WHERE id = ANY(:ids)"), {"ids": made})

        self.addAsyncCleanup(remove)
        await add("mine", self.person)
        await add("somebody", None)
        await add("another person", "someone-else")
        await add("typed", self.person, source="matrix")
        # 23:30 UTC on the 21st is the 22nd at home, a day of testing.
        await add("test day", self.person, at=when + timedelta(days=1, hours=11, minutes=30))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO turn_followups (turn_id, created_by) VALUES (:id, 'fixture')"""), {"id": made[0]})
        rows = await measure.load(self.engine, self.person, 36_500, [datetime(2026, 12, 22).date()],
                                  "Europe/Copenhagen")
        rows = [row for row in rows if row.place == self.person]
        self.assertEqual([(row.said, row.marked) for row in rows], [("mine", True), ("somebody", False)])


if __name__ == "__main__":
    unittest.main()
