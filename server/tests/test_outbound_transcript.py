"""What the assistant sends on its own, remembered in the thread it was sent to."""

from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import assistants, background, matrix_bot, memory_v2_settings, notify
from biflok.db import database_url
from biflok.jobs import JobQueue, NewJob
from biflok.notify import (
    NotificationSettings, outbound_channel, outbound_kind, save_notifications,
)

MESSAGE = "buy toilet paper"
BRIEF = "Good morning. You have 2 reminders due today."
ANNOUNCEMENT = "The invoices are in your inbox."


class OutboundNamingTests(unittest.TestCase):
    def test_each_job_kind_says_why_the_assistant_sent_it(self):
        cases = {"reminder": "reminder", "timer": "reminder", "intention": "proactive",
                 "errand": "notify"}
        for job_kind, expected in cases.items():
            with self.subTest(job_kind):
                self.assertEqual(outbound_kind({"kind": job_kind}), expected)

    def test_a_job_with_no_kind_is_a_plain_notification(self):
        self.assertEqual(outbound_kind({}), "notify")
        self.assertEqual(outbound_kind({"kind": None}), "notify")

    def test_each_route_says_where_the_message_went(self):
        cases = {"matrix": "matrix", "speaker_area": "voice", "console": "console",
                 "ha_notify": "api", "ntfy": "api", "gotify": "api"}
        for route_kind, expected in cases.items():
            with self.subTest(route_kind):
                self.assertEqual(outbound_channel(route_kind), expected)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class OutboundTranscriptTests(unittest.IsolatedAsyncioTestCase):
    """A person whose reminders land in their console, and a satellite to announce on."""

    SENT = {"sent": 1, "failed": 0, "uncertain": 0, "skipped": 0}

    async def asyncSetUp(self):
        suffix = uuid4().hex[:8]
        self.person = f"outbound-fixture-{suffix}"
        self.author = f"outbound-fixture-{suffix}"
        self.satellite = f"assist_satellite.fixture_{suffix}"
        self.room = f"!outbound-fixture-{suffix}:example.org"
        self.engine = create_async_engine(database_url())
        self.queue = JobQueue(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Outbound fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.person})
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'default_channel', CAST(:value AS jsonb), 'explicit', 1)
            """), {"person": self.person, "value": json.dumps("console")})

    async def clear(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key IN ('notifications', 'memory_v2')"))
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'outbound-fixture-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'outbound-fixture-%'"))
            await connection.execute(text("""
                DELETE FROM conversation_turns
                WHERE person_key LIKE 'outbound-fixture-%'
                    OR satellite_id LIKE 'assist_satellite.fixture_%'
                    OR room_id LIKE '!outbound-fixture-%'
            """))
        memory_v2_settings.invalidate()

    async def remove_fixture(self):
        await self.clear()
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM settings_revisions WHERE author = :author"), {"author": self.author},
            )

    async def the_flag(self, enabled: bool) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('memory_v2', CAST(:value AS jsonb), :author)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"value": json.dumps({"enabled": enabled}), "author": self.author})
        memory_v2_settings.invalidate()

    async def notifications_on(self) -> None:
        await save_notifications(self.engine, self.author, NotificationSettings(enabled=True))

    async def deliver(self, kind: str = "reminder", message: str = MESSAGE) -> int:
        job, _ = await self.queue.create(self.person, NewJob(
            kind=kind, message=message,
            due_at=datetime.now(timezone.utc) - timedelta(hours=1), idempotency_key=uuid4(),
        ))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now() WHERE id = :id
            """), {"id": job.id})
        return job.id

    async def notified(self, job_id: int) -> str | None:
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT notify_status FROM jobs WHERE id = :id"), {"id": job_id})

    async def rows(self) -> list[dict]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text("""
                SELECT assistant_id, person_key, thread_key, channel, source, kind, outbound_kind,
                    reply_text, satellite_id, room_id, trust
                FROM conversation_turns
                WHERE person_key = :person OR satellite_id = :satellite OR room_id = :room
                ORDER BY id
            """), {"person": self.person, "satellite": self.satellite, "room": self.room})
            return [dict(row) for row in result.mappings()]

    async def test_a_delivered_reminder_is_remembered_in_the_persons_thread(self):
        await self.the_flag(True)
        await self.notifications_on()
        job = await self.deliver()
        self.assertEqual(await notify.notify_pending(self.engine, lambda: None), self.SENT)
        (row,) = await self.rows()
        self.assertEqual(row["thread_key"], f"p:{self.person}:{assistants.DEFAULT_ASSISTANT}")
        self.assertEqual(row["person_key"], self.person)
        self.assertEqual(row["assistant_id"], assistants.DEFAULT_ASSISTANT)
        self.assertEqual((row["kind"], row["outbound_kind"]), ("outbound", "reminder"))
        self.assertEqual((row["channel"], row["source"]), ("console", "outbound"))
        self.assertEqual(row["reply_text"], MESSAGE)
        self.assertEqual(row["trust"], "verified")
        self.assertIsNone(row["satellite_id"])
        self.assertIsNone(row["room_id"])
        self.assertEqual(await self.notified(job), "sent")

    async def test_an_opted_in_brief_is_remembered_as_a_proactive_message(self):
        await self.the_flag(True)
        await self.notifications_on()
        await self.deliver(kind="intention", message=BRIEF)
        await notify.notify_pending(self.engine, lambda: None)
        (row,) = await self.rows()
        self.assertEqual(row["outbound_kind"], "proactive")
        self.assertEqual(row["reply_text"], BRIEF)
        self.assertEqual(row["thread_key"], f"p:{self.person}:{assistants.DEFAULT_ASSISTANT}")

    async def test_a_background_apology_is_remembered_as_a_failure_nobody_recalls(self):
        await self.the_flag(True)
        await self.notifications_on()
        state = SimpleNamespace(db=self.engine)
        self.assertTrue(await background.queue_copy(state, self.person, uuid4(), BRIEF, failed=True))
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now()
                WHERE owner = :person AND outbound_kind = 'background_failure'
            """), {"person": self.person})
        await notify.notify_pending(self.engine, lambda: None)
        (row,) = await self.rows()
        self.assertEqual(row["outbound_kind"], "background_failure")
        async with self.engine.connect() as connection:
            self.assertFalse(await connection.scalar(text(
                "SELECT recallable FROM conversation_turns WHERE person_key = :person"), {"person": self.person}))

    async def test_a_satellite_announcement_lands_in_the_satellite_thread(self):
        await self.the_flag(True)
        state = SimpleNamespace(db=self.engine)
        home = SimpleNamespace(url="https://ha.test", verify_tls=True, token=SecretStr("fixture"))
        with patch.object(background, "read_home_assistant", AsyncMock(return_value=home)), \
                patch.object(background, "send_speaker", AsyncMock(return_value=("sent", None))):
            self.assertEqual(await background.announce(state, self.satellite, ANNOUNCEMENT), "sent")
        (row,) = await self.rows()
        self.assertEqual(row["thread_key"], f"s:{self.satellite}")
        self.assertEqual(row["satellite_id"], self.satellite)
        self.assertIsNone(row["person_key"])
        self.assertEqual(row["trust"], "household")
        self.assertEqual((row["channel"], row["outbound_kind"]), ("voice", "background"))
        self.assertEqual(row["reply_text"], ANNOUNCEMENT)

    async def test_a_matrix_push_is_remembered_in_its_room(self):
        await self.the_flag(True)
        message = matrix_bot.Message(room_id=self.room, event_id="$fixture",
                                     sender="@fixture:example.org", body="fixture", mentions=(),
                                     shared=False)
        loop = matrix_bot.MatrixLoop(SimpleNamespace(state=SimpleNamespace(db=self.engine)))
        client = httpx.AsyncClient(
            base_url="https://matrix.test",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"event_id": "$fixture"})),
        )
        self.addAsyncCleanup(client.aclose)
        self.assertTrue(await loop.apologise(message, client))
        (row,) = await self.rows()
        self.assertEqual(row["thread_key"], f"m:{self.room}")
        self.assertEqual(row["room_id"], self.room)
        self.assertIsNone(row["person_key"])
        self.assertEqual((row["channel"], row["outbound_kind"]), ("matrix", "notify"))
        self.assertEqual(row["reply_text"], matrix_bot.APOLOGY)

    async def test_the_flag_off_writes_nothing(self):
        await self.notifications_on()
        unsaved = await self.deliver()
        self.assertEqual(await notify.notify_pending(self.engine, lambda: None), self.SENT)
        self.assertEqual(await self.rows(), [])
        self.assertEqual(await self.notified(unsaved), "sent")
        saved_off = await self.deliver()
        await self.the_flag(False)
        self.assertEqual(await notify.notify_pending(self.engine, lambda: None), self.SENT)
        self.assertEqual(await self.rows(), [])
        self.assertEqual(await self.notified(saved_off), "sent")

    async def test_a_failing_transcript_never_stops_a_delivery(self):
        await self.the_flag(True)
        await self.notifications_on()
        job = await self.deliver()
        down = AsyncMock(side_effect=RuntimeError("the transcript is unavailable"))
        with patch.object(notify.transcript, "record_outbound", down):
            self.assertEqual(await notify.notify_pending(self.engine, lambda: None), self.SENT)
        down.assert_awaited_once()
        self.assertEqual(await self.notified(job), "sent")
        self.assertEqual(await self.rows(), [])

    async def test_the_same_reminder_is_not_written_twice(self):
        await self.the_flag(True)
        await self.notifications_on()
        await self.deliver()
        for _ in range(2):
            await notify.notify_pending(self.engine, lambda: None)
        self.assertEqual(len(await self.rows()), 1)
