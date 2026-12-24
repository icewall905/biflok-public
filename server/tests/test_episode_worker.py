"""The episode worker summarizes closed sessions, and the embedding backfill fills the new tables."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import jobs, memory_embedding, memory_v2_settings
from biflok.config import Backend
from biflok.db import database_url

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "mycroft"
MODEL = "fixture-curator"
SUMMARY = {
    "title": "Dentist on Friday",
    "summary": "Hugo booked a dentist appointment for Friday and still needs a bike lock.",
    "keywords": ["dentist", "friday"],
    "importance": 0.6,
    "open_loops": [],
}


class Encoder:
    """The memory encoder, remembering what it was asked to embed."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts.extend(texts)
        return [[0.02] * 384 for _ in texts]


class TextTests(unittest.TestCase):
    def test_a_turn_is_embedded_from_both_sides_of_its_exchange(self):
        self.assertEqual(
            memory_embedding.turn_text({"user_text": "Book the dentist", "reply_text": "Friday at nine."}),
            "Book the dentist / Friday at nine.")
        self.assertEqual(memory_embedding.turn_text({"user_text": None, "reply_text": "Reminder"}), "Reminder")
        self.assertEqual(
            memory_embedding.turn_text({"user_text": "x" * 2_000, "reply_text": None}),
            "x" * memory_embedding.TURN_LIMIT)

    def test_an_episode_is_embedded_from_its_title_and_its_summary(self):
        self.assertEqual(
            memory_embedding.episode_text({"title": "Dentist", "summary": "He booked it."}),
            "Dentist He booked it.")


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class EpisodeWorkerTests(unittest.IsolatedAsyncioTestCase):
    """One person with a closed session, a curator that answers, and an encoder that remembers."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        suffix = uuid4().hex[:8]
        self.person = f"episode-worker-fixture-{suffix}"
        self.thread = f"p:{self.person}:{ASSISTANT}"
        self.backend = Backend(url="http://curator.test/v1", model=MODEL, disable_thinking=True)
        self.addAsyncCleanup(self.remove_rows)
        await self.remove_rows()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:person, 'Episode worker fixture', 'adult', 'Europe/Copenhagen')
            """), {"person": self.person})
        memory_v2_settings.invalidate()

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM open_loops WHERE person_key = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM episodes WHERE person_key = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM conversation_turns WHERE person_key = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :person"), {"person": self.person})

    async def said(self, *, seconds: float, kind: str = "exchange", user: str | None = "Fixture question",
                   reply: str | None = "Fixture reply") -> None:
        """One transcript row, ``seconds`` before now, as ``transcript.record`` writes it."""
        outbound = kind == "outbound"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO conversation_turns (
                    assistant_id, person_key, trust, thread_key, channel, source,
                    user_text, reply_text, kind, outbound_kind, created_at
                ) VALUES (
                    :assistant, :person, 'verified', :thread, 'voice', :source,
                    :user_text, :reply_text, :kind, :outbound_kind, now() - make_interval(secs => :seconds)
                )
            """), {
                "assistant": ASSISTANT, "person": self.person, "thread": self.thread,
                "source": "outbound" if outbound else "stream",
                "user_text": None if outbound else user, "reply_text": reply, "kind": kind,
                "outbound_kind": "reminder" if outbound else None, "seconds": seconds,
            })

    async def episode(self, *, title: str | None, summary: str | None, minutes: float = 180) -> int:
        """An episode row as ``close_due`` leaves it, with nothing embedded yet."""
        ended = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                INSERT INTO episodes (assistant_id, person_key, thread_key, started_at, ended_at,
                                      turn_count, channels, title, summary, keywords, status)
                VALUES (:assistant, :person, :thread, :started, :ended, 2, CAST(:channels AS text[]),
                        :title, :summary, CAST(:keywords AS text[]), 'ready')
                RETURNING id
            """), {
                "assistant": ASSISTANT, "person": self.person, "thread": self.thread,
                "started": ended - timedelta(minutes=10), "ended": ended,
                "channels": ["voice"], "title": title, "summary": summary,
                "keywords": ["dentist"] if summary else [],
            })

    def curator(self, content: str) -> httpx.AsyncClient:
        """A curator server that answers every completion with ``content``."""
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": content}}]})))
        self.addAsyncCleanup(client.aclose)
        return client

    async def episodes_of(self):
        async with self.engine.connect() as connection:
            return (await connection.execute(text("""
                SELECT id, status, title, summary, turn_count, embedding IS NOT NULL AS embedded
                FROM episodes WHERE thread_key = :thread ORDER BY id
            """), {"thread": self.thread})).mappings().all()

    async def linked(self) -> int:
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT count(*) FROM conversation_turns
                WHERE thread_key = :thread AND episode_id IS NOT NULL
            """), {"thread": self.thread})

    async def embedded_turns(self) -> list[tuple[str | None, str | None, bool]]:
        async with self.engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT user_text, reply_text, embedding IS NOT NULL AS embedded
                FROM conversation_turns WHERE person_key = :person ORDER BY id
            """), {"person": self.person})).mappings().all()
        return [(row["user_text"], row["reply_text"], row["embedded"]) for row in rows]

    async def held_locks(self) -> int:
        """How many sessions this database still shows holding the episode pass's lock."""
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT count(*) FROM pg_locks
                WHERE locktype = 'advisory' AND objid = :objid AND granted
                    AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
            """), {"objid": jobs.EPISODE_LOCK_KEY & 0xFFFFFFFF})

    async def wait_until(self, ready) -> None:
        for _ in range(200):
            if await ready():
                return
            await asyncio.sleep(0.05)
        self.fail("the backfill did not fill the embeddings in time")

    async def test_a_cycle_closes_the_session_summarizes_it_and_keeps_the_embedding(self):
        await self.said(seconds=7_200, user="Remind me about the dentist on Friday")
        await self.said(seconds=7_100, user="And I need a bike lock")
        encoder = Encoder()
        loop = jobs.EpisodeLoop(self.engine, client=self.curator(json.dumps(SUMMARY)),
                           backend=self.backend, encoder=encoder)
        await loop.run_once()
        episode = (await self.episodes_of())[0]
        self.assertEqual((episode["status"], episode["title"], episode["summary"]),
                         ("ready", SUMMARY["title"], SUMMARY["summary"]))
        self.assertEqual((episode["turn_count"], await self.linked()), (2, 2))
        self.assertTrue(episode["embedded"])
        self.assertEqual(encoder.texts, [f"{SUMMARY['title']}\n{SUMMARY['summary']}"])
        self.assertEqual(await self.held_locks(), 0)

    async def test_a_worker_that_finds_the_lock_held_leaves_the_pass_alone(self):
        await self.said(seconds=7_200)
        await self.said(seconds=7_100)
        loop = jobs.EpisodeLoop(self.engine, client=self.curator(json.dumps(SUMMARY)), backend=self.backend)
        async with self.engine.connect() as other:
            await other.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": jobs.EPISODE_LOCK_KEY})
            await loop.run_once()
            self.assertEqual(await self.episodes_of(), [])
            await other.scalar(text("SELECT pg_advisory_unlock(:key)"), {"key": jobs.EPISODE_LOCK_KEY})
        await loop.run_once()
        self.assertEqual([episode["status"] for episode in await self.episodes_of()], ["ready"])
        self.assertEqual(await self.held_locks(), 0)

    async def test_with_no_curator_url_the_cycle_does_nothing_and_says_so_once(self):
        await self.said(seconds=7_200)
        loop = jobs.EpisodeLoop(self.engine)
        with patch.dict(os.environ, {"BIFLOK_CURATOR_URL": "", "BIFLOK_CURATOR_MODEL": ""}):
            with self.assertLogs("biflok.jobs", level="INFO") as captured:
                await loop.run_once()
                await loop.run_once()
        self.assertEqual(len(captured.records), 1)
        self.assertIn("episodes are off", captured.records[0].getMessage())
        self.assertEqual(await self.episodes_of(), [])
        self.assertIsNone(loop.client)

    async def test_the_backfill_embeds_turns_and_episodes_and_leaves_the_placeholders(self):
        await self.said(seconds=7_200, user=f"Book the dentist {self.person}", reply="Friday at nine.")
        await self.said(seconds=7_100, kind="outbound", reply=f"Reminder: dentist on Friday {self.person}")
        await self.said(seconds=7_000, user=None, reply=None)
        summarized = await self.episode(title=f"Dentist {self.person}", summary="He booked a dentist visit.")
        placeholder = await self.episode(title=None, summary=None)
        encoder = Encoder()
        stopping = asyncio.Event()
        worker = asyncio.create_task(memory_embedding.backfill(self.engine, None, stopping, model=encoder))
        try:
            await self.wait_until(self.embedded)
        finally:
            stopping.set()
            await asyncio.wait_for(worker, 10)
        self.assertEqual(await self.embedded_turns(), [
            (f"Book the dentist {self.person}", "Friday at nine.", True),
            (None, f"Reminder: dentist on Friday {self.person}", True),
            (None, None, False),
        ])
        async with self.engine.connect() as connection:
            embedded = (await connection.execute(text("""
                SELECT id, embedding IS NOT NULL AS embedded FROM episodes WHERE person_key = :person
            """), {"person": self.person})).mappings().all()
        self.assertEqual({row["id"]: row["embedded"] for row in embedded}, {summarized: True, placeholder: False})
        self.assertEqual([content for content in encoder.texts if self.person in content], [
            f"Book the dentist {self.person} / Friday at nine.",
            f"Reminder: dentist on Friday {self.person}",
            f"Dentist {self.person} He booked a dentist visit.",
        ])

    async def test_the_open_loops_are_swept_on_the_first_cycle_of_the_day_only(self):
        swept: list[datetime] = []

        async def expire(session, now):
            swept.append(now)
            return 0

        loop = jobs.EpisodeLoop(self.engine, client=self.curator(json.dumps(SUMMARY)), backend=self.backend)
        with patch.object(jobs, "expiry_sweep", lambda: expire):
            await loop.run_once()
            await loop.run_once()
        self.assertEqual(len(swept), 1)
        self.assertIsNotNone(swept[0].tzinfo)

    async def embedded(self) -> bool:
        """Whether this person's two spoken turns and their summarized episode are embedded."""
        rows = await self.embedded_turns()
        async with self.engine.connect() as connection:
            episodes = await connection.scalar(text("""
                SELECT count(*) FROM episodes WHERE person_key = :person AND summary IS NOT NULL
                    AND embedding IS NOT NULL
            """), {"person": self.person})
        return sum(1 for row in rows if row[2]) >= 2 and episodes == 1
