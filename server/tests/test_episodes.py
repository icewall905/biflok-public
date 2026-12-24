"""Closed sessions become episodes, and an episode becomes a summary with its open loops."""

from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import episodes
from biflok.config import Backend
from biflok.db import database_url
from biflok.memory_v2_settings import MemoryV2Settings

DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"
ASSISTANT = "mycroft"
MODEL = "fixture-curator"
WHEN = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)
NOBODY = object()


def exchange(seconds: int = 0, *, user: str = "Fixture question", reply: str = "Fixture reply") -> dict:
    """A transcript row as ``render_transcript`` reads it."""
    return {"created_at": WHEN + timedelta(seconds=seconds), "user_text": user,
            "reply_text": reply}


def objects(value):
    """A jsonb column, however the driver hands it over."""
    return json.loads(value) if isinstance(value, str) else value


class Encoder:
    """The memory encoder, remembering what it was asked to embed."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts.extend(texts)
        return [[0.01] * 384 for _ in texts]


class TranscriptTests(unittest.TestCase):
    def test_each_message_is_a_line_of_its_speaker_and_its_time(self):
        rows = [exchange(0, user="Book the dentist", reply="Done, Friday at nine."),
                {"created_at": WHEN, "user_text": None, "reply_text": "Reminder: dentist on Friday"}]
        self.assertEqual(episodes.render_transcript(rows, "Hugo", "Europe/Copenhagen"), "\n".join([
            "2026-12-08 21:00 Hugo: Book the dentist",
            "2026-12-08 21:00 You: Done, Friday at nine.",
            "2026-12-08 21:00 You: Reminder: dentist on Friday",
        ]))

    def test_a_time_is_read_in_the_zone_of_the_person(self):
        self.assertIn("2026-12-08 21:00 Hugo:", episodes.render_transcript([exchange()], "Hugo",
                                                                            "Europe/Copenhagen"))
        self.assertIn("2026-12-08 20:00 Hugo:", episodes.render_transcript([exchange()], "Hugo", None))

    def test_a_long_transcript_keeps_its_opening_and_its_ending(self):
        rows = [exchange(index * 60, user=f"Question number {index} " + "x" * 60,
                         reply=f"Answer number {index} " + "y" * 60) for index in range(200)]
        long = episodes.render_transcript(rows, "Hugo")
        self.assertLessEqual(len(long), episodes.TRANSCRIPT_LIMIT)
        head, tail = long.split(episodes.OMITTED)
        self.assertTrue(head.startswith("2026-12-08 20:00 Hugo: Question number 0 "))
        self.assertTrue(tail.endswith("You: Answer number 199 " + "y" * 60))

    def test_a_transcript_that_fits_is_left_alone(self):
        self.assertEqual(episodes.capped("one line"), "one line")


class SummaryPayloadTests(unittest.TestCase):
    PAYLOAD = {"title": "Dentist", "summary": "Hugo booked a dentist visit for Friday.",
               "keywords": ["Dentist", "Friday"], "importance": 0.7, "open_loops": []}

    def test_a_well_formed_payload_is_read(self):
        summary = episodes.Summary.model_validate_json(json.dumps(self.PAYLOAD))
        self.assertEqual((summary.title, summary.importance), ("Dentist", 0.7))
        self.assertEqual(episodes.keywords_of(summary), ["dentist", "friday"])

    def test_a_payload_with_another_key_is_refused(self):
        for change in ({"mood": "good"}, {"title": "x" * 81}, {"importance": 2}, {"summary": ""}):
            with self.subTest(change=change):
                with self.assertRaises(ValidationError):
                    episodes.Summary.model_validate_json(json.dumps({**self.PAYLOAD, **change}))

    def test_a_loop_due_before_the_session_ended_is_refused(self):
        with self.assertRaises(ValidationError):
            episodes.Summary.model_validate_json(json.dumps({
                **self.PAYLOAD, "open_loops": [{"text": "Ask", "due_in_hours": -1}],
            }))

    def test_at_most_ten_keywords_are_kept(self):
        summary = episodes.Summary.model_validate_json(json.dumps(
            {**self.PAYLOAD, "keywords": [f"Word{index}" for index in range(14)] * 2}))
        self.assertEqual(episodes.keywords_of(summary), [f"word{index}" for index in range(10)])


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class EpisodeTests(unittest.IsolatedAsyncioTestCase):
    """One person whose turns a worker closes into episodes, and a curator that answers."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        suffix = uuid4().hex[:8]
        self.person = f"episode-fixture-{suffix}"
        self.thread = f"p:{self.person}:{ASSISTANT}"
        self.satellite = f"assist_satellite.episode_fixture_{suffix}"
        self.backend = Backend(url="http://curator.test/v1", model=MODEL, disable_thinking=True)
        self.addAsyncCleanup(self.remove_rows)
        await self.remove_rows()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:person, 'Episode fixture', 'adult', 'Europe/Copenhagen')
            """), {"person": self.person})

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM open_loops WHERE person_key LIKE :pattern"),
                                     {"pattern": "episode-fixture-%"})
            await connection.execute(text("""
                DELETE FROM episodes WHERE person_key LIKE :pattern OR thread_key LIKE :thread
            """), {"pattern": "episode-fixture-%", "thread": "%episode-fixture-%"})
            await connection.execute(text("""
                DELETE FROM conversation_turns WHERE person_key LIKE :pattern
                    OR thread_key LIKE :thread OR thread_key LIKE :satellite
            """), {"pattern": "episode-fixture-%", "thread": "%episode-fixture-%",
                   "satellite": "%episode_fixture_%"})
            await connection.execute(text("DELETE FROM people WHERE key LIKE :pattern"),
                                     {"pattern": "episode-fixture-%"})

    async def said(self, *, seconds: float, thread: str | None = None, person=NOBODY,
                   kind: str = "exchange", channel: str = "voice", user: str = "Fixture question",
                   reply: str = "Fixture reply") -> None:
        """One transcript row, ``seconds`` before now, as ``transcript.record`` writes it."""
        who = self.person if person is NOBODY else person
        outbound = kind == "outbound"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO conversation_turns (
                    assistant_id, person_key, trust, thread_key, channel, source, satellite_id,
                    user_text, reply_text, kind, outbound_kind, created_at
                ) VALUES (
                    :assistant, :person, :trust, :thread, :channel, :source, NULL,
                    :user_text, :reply_text, :kind, :outbound_kind,
                    now() - make_interval(secs => :seconds)
                )
            """), {
                "assistant": ASSISTANT, "person": who, "trust": "verified" if who else "household",
                "thread": thread or self.thread, "channel": channel,
                "source": "outbound" if outbound else "stream",
                "user_text": None if outbound else user, "reply_text": reply, "kind": kind,
                "outbound_kind": "reminder" if outbound else None, "seconds": seconds,
            })

    def curator(self, content: str, seen: list | None = None) -> httpx.AsyncClient:
        """A curator server that answers every completion with ``content``."""
        def handler(request: httpx.Request) -> httpx.Response:
            if seen is not None:
                seen.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        return self.transport(handler)

    def transport(self, handler) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return client

    async def episodes_of(self, thread: str | None = None):
        async with self.engine.connect() as connection:
            return (await connection.execute(text("""
                SELECT id, status, title, summary, keywords, importance, open_loops, turn_count,
                       channels, person_key, assistant_id, thread_key, started_at, ended_at,
                       attempts, embedding IS NOT NULL AS embedded
                FROM episodes WHERE thread_key = :thread ORDER BY id
            """), {"thread": thread or self.thread})).mappings().all()

    async def linked(self, thread: str | None = None) -> int:
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT count(*) FROM conversation_turns
                WHERE thread_key = :thread AND episode_id IS NOT NULL
            """), {"thread": thread or self.thread})

    async def newest_episode(self, thread: str | None = None):
        """The episode of the newest turn of a thread, or None while that turn still waits."""
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT episode_id FROM conversation_turns
                WHERE thread_key = :thread ORDER BY created_at DESC, id DESC LIMIT 1
            """), {"thread": thread or self.thread})

    async def test_a_session_older_than_the_gap_closes_and_a_running_one_waits(self):
        await self.said(seconds=7200)
        await self.said(seconds=7100, channel="matrix", user="And the dentist on Friday")
        await self.said(seconds=120, channel="matrix")
        await self.said(seconds=60, user="Still talking")
        self.assertEqual(await episodes.close_due(self.engine, MemoryV2Settings()), 1)
        found = await self.episodes_of()
        self.assertEqual(len(found), 1)
        episode = found[0]
        self.assertEqual((episode["status"], episode["turn_count"]), ("pending", 2))
        self.assertEqual((episode["person_key"], episode["assistant_id"]), (self.person, ASSISTANT))
        self.assertEqual(episode["channels"], ["matrix", "voice"])
        self.assertLess(abs((episode["ended_at"] - episode["started_at"]).total_seconds() - 100), 1)
        self.assertEqual(await self.linked(), 2)
        # The session that is still going keeps its turns for a later pass.
        self.assertIsNone(await self.newest_episode())

    async def test_a_gap_inside_one_thread_makes_two_episodes(self):
        await self.said(seconds=7200)
        await self.said(seconds=7100)
        await self.said(seconds=4000)
        await self.said(seconds=3900)
        async with self.engine.connect() as connection:
            self.assertEqual(await episodes.close_due(connection, MemoryV2Settings()), 2)
        found = await self.episodes_of()
        self.assertEqual([episode["turn_count"] for episode in found], [2, 2])
        self.assertEqual(await self.linked(), 4)

    async def test_a_session_too_short_for_a_summary_is_linked_once_and_left_invisible(self):
        await self.said(seconds=7200)
        async with self.engine.connect() as connection:
            self.assertEqual(await episodes.close_due(connection, MemoryV2Settings()), 1)
        episode = (await self.episodes_of())[0]
        self.assertEqual((episode["status"], episode["title"], episode["summary"]), ("ready", None, None))
        self.assertEqual((episode["turn_count"], await self.linked()), (1, 1))
        self.assertEqual(await episodes.close_due(self.engine, MemoryV2Settings()), 0)
        self.assertEqual(len(await self.episodes_of()), 1)
        client = self.curator(json.dumps({"title": "Never", "summary": "Never", "importance": .5}))
        self.assertFalse(await episodes.summarize_once(self.engine, client, backend=self.backend))

    async def test_the_switch_says_how_short_a_session_may_be(self):
        await self.said(seconds=7200)
        self.assertEqual(await episodes.close_due(self.engine, MemoryV2Settings(episode_min_turns=1)), 1)
        self.assertEqual((await self.episodes_of())[0]["status"], "pending")

    async def test_a_message_the_assistant_sent_belongs_to_the_session_around_it(self):
        await self.said(seconds=7200)
        await self.said(seconds=7000, kind="outbound", reply="Reminder: dentist on Friday")
        await self.said(seconds=6900)
        await episodes.close_due(self.engine, MemoryV2Settings())
        episode = (await self.episodes_of())[0]
        self.assertEqual((episode["turn_count"], episode["status"]), (3, "pending"))
        self.assertEqual(await self.linked(), 3)

    async def test_only_the_persons_own_thread_closes(self):
        await self.said(seconds=7200, thread=f"s:{self.satellite}", person=None)
        await self.said(seconds=7100, thread=f"s:{self.satellite}", person=None)
        await self.said(seconds=7200, thread=f"c:episode-fixture-{self.person}", person=None)
        await self.said(seconds=7100, thread=f"c:episode-fixture-{self.person}", person=None)
        self.assertEqual(await episodes.close_due(self.engine, MemoryV2Settings()), 0)
        self.assertEqual(await self.episodes_of(f"s:{self.satellite}"), [])
        self.assertEqual(await self.episodes_of(), [])

    async def test_a_payload_that_does_not_validate_costs_an_attempt_and_then_fails_the_episode(self):
        await self.said(seconds=7200)
        await self.said(seconds=7100)
        await episodes.close_due(self.engine, MemoryV2Settings())
        client = self.curator("not JSON at all")
        for attempt, status in ((1, "pending"), (2, "pending"), (3, "failed")):
            with self.subTest(attempt=attempt):
                self.assertTrue(await episodes.summarize_once(self.engine, client, backend=self.backend))
                episode = (await self.episodes_of())[0]
                self.assertEqual((episode["attempts"], episode["status"]), (attempt, status))
                self.assertIsNone(episode["title"])
        self.assertFalse(await episodes.summarize_once(self.engine, client, backend=self.backend))

    async def test_a_curator_that_answers_with_a_failure_costs_an_attempt_too(self):
        await self.said(seconds=7200)
        await self.said(seconds=7100)
        await episodes.close_due(self.engine, MemoryV2Settings())
        client = self.transport(lambda request: httpx.Response(503, json={}))
        self.assertTrue(await episodes.summarize_once(self.engine, client, backend=self.backend))
        self.assertEqual((await self.episodes_of())[0]["attempts"], 1)

    async def test_with_no_curator_configured_nothing_is_claimed(self):
        await self.said(seconds=7200)
        await self.said(seconds=7100)
        await episodes.close_due(self.engine, MemoryV2Settings())
        client = self.transport(lambda request: httpx.Response(500, json={}))
        with patch.dict(os.environ, {"BIFLOK_CURATOR_URL": "", "BIFLOK_CURATOR_MODEL": ""}):
            self.assertFalse(await episodes.summarize_once(self.engine, client))
        self.assertEqual((await self.episodes_of())[0]["attempts"], 0)

    async def test_the_summary_its_open_loops_and_its_embedding_land_on_the_episode(self):
        await self.said(seconds=7200, user="Remind me about the dentist on Friday")
        await self.said(seconds=7100, user="And I need a bike lock")
        await episodes.close_due(self.engine, MemoryV2Settings())
        payload = {
            "title": "Dentist on Friday",
            "summary": "Hugo booked a dentist appointment for Friday and asked the assistant "
                       "to remind him, and he still needs a bike lock.",
            "keywords": ["Dentist", "Bike_lock", "bike_lock", "Friday"],
            "importance": 0.8,
            "open_loops": [
                {"text": "Ask how the dentist appointment went", "due_in_hours": 72,
                 "expires_in_days": 5},
                {"text": "Ask whether he bought the bike lock", "due_in_hours": 24,
                 "expires_in_days": 3},
                {"text": "Ask about the bike ride", "due_in_hours": 48, "expires_in_days": 7},
            ],
        }
        seen: list = []
        encoder = Encoder()
        self.assertTrue(await episodes.summarize_once(
            self.engine, self.curator(json.dumps(payload), seen), backend=self.backend, encoder=encoder))
        episode = (await self.episodes_of())[0]
        self.assertEqual((episode["status"], episode["title"]), ("ready", payload["title"]))
        self.assertEqual(episode["summary"], payload["summary"])
        self.assertEqual(episode["keywords"], ["dentist", "bike_lock", "friday"])
        self.assertAlmostEqual(episode["importance"], 0.8, places=5)
        # Only the first two loops of a payload are kept, and the episode holds them too.
        self.assertEqual([loop["text"] for loop in objects(episode["open_loops"])],
                         ["Ask how the dentist appointment went", "Ask whether he bought the bike lock"])
        self.assertTrue(episode["embedded"])
        self.assertEqual(encoder.texts, [f"{payload['title']}\n{payload['summary']}"])
        # What the curator read is the session itself, with both speakers and their times.
        messages = seen[0]["messages"]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        lines = messages[1]["content"].splitlines()
        self.assertRegex(lines[0], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} Episode fixture: "
                                   r"Remind me about the dentist on Friday$")
        self.assertRegex(lines[1], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} You: Fixture reply$")
        self.assertRegex(lines[2], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} Episode fixture: "
                                   r"And I need a bike lock$")
        async with self.engine.connect() as connection:
            loops = (await connection.execute(text("""
                SELECT o.text, o.status, o.person_key, o.assistant_id, o.episode_id,
                       o.due_after - e.ended_at AS due_after, o.expires_at - e.ended_at AS expires_at
                FROM open_loops o JOIN episodes e ON e.id = o.episode_id
                WHERE o.person_key = :person ORDER BY o.text
            """), {"person": self.person})).mappings().all()
        self.assertEqual(len(loops), 2)
        self.assertEqual({(loop["due_after"], loop["expires_at"]) for loop in loops},
                         {(timedelta(hours=72), timedelta(days=5)),
                          (timedelta(hours=24), timedelta(days=3))})
        for loop in loops:
            self.assertEqual((loop["status"], loop["person_key"], loop["assistant_id"], loop["episode_id"]),
                             ("open", self.person, ASSISTANT, episode["id"]))

    async def test_an_episode_is_summarized_once_and_a_second_pass_finds_nothing(self):
        await self.said(seconds=7200)
        await self.said(seconds=7100)
        await episodes.close_due(self.engine, MemoryV2Settings())
        client = self.curator(json.dumps({"title": "Fixture", "summary": "Fixture session.",
                                          "importance": .4, "open_loops": []}))
        self.assertTrue(await episodes.summarize_once(self.engine, client, backend=self.backend))
        self.assertFalse(await episodes.summarize_once(self.engine, client, backend=self.backend))
        self.assertEqual((await self.episodes_of())[0]["status"], "ready")
