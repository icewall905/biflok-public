"""Schedules never replay a backlog, never repeat faster than 15 minutes, and read "tonight" as evening."""

from datetime import datetime, timedelta, timezone
import os
import unittest
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import recurrence, timeparse
from biflok.db import database_url
from biflok.jobs import JobQueue
from biflok.schedules import NewSchedule, ScheduleChange, ScheduleStore, expand_due

COPENHAGEN = ZoneInfo("Europe/Copenhagen")


class FrequencyTests(unittest.TestCase):
    def test_rules_faster_than_fifteen_minutes_are_refused(self):
        for rule in ("FREQ=SECONDLY", "FREQ=MINUTELY", "FREQ=MINUTELY;INTERVAL=5"):
            with self.assertRaises(ValueError, msg=rule):
                recurrence.check_frequency(rule)
            with self.assertRaises(ValidationError, msg=rule):
                ScheduleChange(rrule=rule)
        for rule in ("FREQ=MINUTELY;INTERVAL=15", "FREQ=HOURLY", "FREQ=WEEKLY;BYDAY=TH", None):
            self.assertEqual(recurrence.check_frequency(rule), rule)

    def test_tonight_at_nine_is_nine_in_the_evening(self):
        now = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
        when = timeparse.resolve_when("tonight at 9", "Europe/Copenhagen", now, {})
        self.assertEqual(when.at.astimezone(COPENHAGEN).hour, 21)
        self.assertEqual(when.at.date(), now.date())


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class BacklogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"safety-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.store = ScheduleStore(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.cleanup)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Safety fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})

    async def cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :key"), {"key": self.owner})
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.owner})

    async def weekly(self, weeks_ago: int):
        start = datetime.now(COPENHAGEN).replace(hour=8, minute=0, second=0, microsecond=0) - timedelta(weeks=weeks_ago)
        schedule = await self.store.create(NewSchedule(
            person_key=self.owner, kind="reminder", title="Bins", message="Take the bins out",
            rrule=f"FREQ=WEEKLY;BYDAY={'MO TU WE TH FR SA SU'.split()[start.weekday()]}",
            dtstart=start, timezone="Europe/Copenhagen", created_by="console",
        ))
        return schedule

    async def test_a_missed_backlog_fires_once_and_moves_past_now(self):
        schedule = await self.weekly(5)
        now = datetime.now(timezone.utc)
        for _ in range(5):
            await expand_due(self.engine, now)
        jobs = await JobQueue(self.engine).list(self.owner, before=2**63 - 1, limit=50)
        self.assertEqual(len(jobs), 1)
        current = await self.store.get(schedule.id)
        self.assertGreater(current.next_run_at, now)

    async def test_resuming_a_paused_schedule_skips_what_it_missed(self):
        schedule = await self.weekly(5)
        await self.store.set_enabled(schedule.id, False)
        resumed = await self.store.set_enabled(schedule.id, True)
        self.assertGreater(resumed.next_run_at, datetime.now(timezone.utc) - timedelta(seconds=1))
        changed = await self.store.update(schedule.id, ScheduleChange(enabled=True, paused_until=None))
        self.assertGreater(changed.next_run_at, datetime.now(timezone.utc) - timedelta(seconds=1))
        self.assertEqual(await expand_due(self.engine), 0)
