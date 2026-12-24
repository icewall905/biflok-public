"""Schedule store and expansion checks on the disposable PostgreSQL test database."""

from datetime import datetime, timedelta, timezone
import os
import unittest
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.jobs import JobQueue
from biflok.schedules import NewSchedule, ScheduleStore, expand_due

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
# 1 January 2026 is a Thursday, so a Thursday rule starts on the day it was given.
THURSDAY = datetime(2026, 1, 1, 8, 0, tzinfo=COPENHAGEN)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ScheduleExpansionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"schedule-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.store = ScheduleStore(self.engine)
        self.queue = JobQueue(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            # A run killed halfway leaves its own fixtures behind, and they would be due too.
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'schedule-fixture-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'schedule-fixture-%'"))
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Schedule fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :owner"), {"owner": self.owner})
            await connection.execute(text("DELETE FROM people WHERE key = :owner"), {"owner": self.owner})

    def draft(self, **overrides):
        return NewSchedule(**{
            "person_key": self.owner, "kind": "reminder", "title": "Change the litterbox",
            "message": "Time to change the litterbox", "rrule": "FREQ=WEEKLY;BYDAY=TH",
            "dtstart": THURSDAY, "timezone": "Europe/Copenhagen", "created_by": "voice", **overrides,
        })

    async def jobs(self):
        return await self.queue.list(self.owner, before=2**63 - 1, limit=50)

    async def schedule_of(self, job_id: int) -> int | None:
        async with self.engine.connect() as connection:
            return await connection.scalar(text("SELECT schedule_id FROM jobs WHERE id = :id"), {"id": job_id})

    async def set_next_run_at(self, schedule_id: int, moment: datetime) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE schedules SET next_run_at = :moment WHERE id = :id
            """), {"id": schedule_id, "moment": moment})

    async def test_an_overdue_run_still_fires_once_after_its_rule_moves(self):
        from biflok.schedules import ScheduleChange
        schedule = await self.store.create(self.draft(rrule="FREQ=DAILY;BYHOUR=5;BYMINUTE=0", timezone="UTC"))
        now = datetime(2026, 12, 18, 5, 37, tzinfo=timezone.utc)
        missed = datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc)
        await self.set_next_run_at(schedule.id, missed)
        moved = await self.store.update(schedule.id, ScheduleChange(
            rrule="FREQ=DAILY;BYHOUR=6;BYMINUTE=0", timezone="Europe/Copenhagen"), now=now)
        self.assertLessEqual(moved.next_run_at, now)
        await self.set_next_run_at(schedule.id, datetime(2026, 12, 19, 5, 0, tzinfo=timezone.utc))
        later = await self.store.update(schedule.id, ScheduleChange(rrule="FREQ=DAILY;BYHOUR=7;BYMINUTE=0"),
                                        now=now)
        self.assertGreater(later.next_run_at, now)

    async def test_a_weekly_schedule_fires_three_times_across_weeks(self):
        schedule = await self.store.create(self.draft())
        start = schedule.next_run_at
        self.assertEqual((start, schedule.timezone), (THURSDAY.astimezone(timezone.utc), "Europe/Copenhagen"))
        for week in range(3):
            occurrence = start + timedelta(weeks=week)
            await self.set_next_run_at(schedule.id, occurrence)
            self.assertEqual(await expand_due(self.engine, occurrence), 1)
            advanced = await self.store.get(schedule.id)
            self.assertEqual(advanced.next_run_at, occurrence + timedelta(weeks=1))
            fired = await self.jobs()
            self.assertEqual(sorted(job.due_at for job in fired),
                             [start + timedelta(weeks=index) for index in range(week + 1)])
        for job in fired:
            self.assertEqual(await self.schedule_of(job.id), schedule.id)

    async def test_expanding_the_same_moment_twice_makes_one_job(self):
        schedule = await self.store.create(self.draft())
        moment = schedule.next_run_at
        self.assertEqual(await expand_due(self.engine, moment), 1)
        self.assertEqual(await expand_due(self.engine, moment), 0)
        self.assertEqual(len(await self.jobs()), 1)

    async def test_a_crash_before_advancing_replays_into_the_same_job(self):
        schedule = await self.store.create(self.draft())
        occurrence = schedule.next_run_at
        self.assertEqual(await expand_due(self.engine, occurrence), 1)
        first, = await self.jobs()
        # The job committed and the advance did not, as a crash between the two leaves it.
        await self.set_next_run_at(schedule.id, occurrence)
        self.assertEqual(await expand_due(self.engine, occurrence), 1)
        replay, = await self.jobs()
        self.assertEqual((replay.id, replay.due_at), (first.id, occurrence))
        self.assertEqual((await self.store.get(schedule.id)).next_run_at, occurrence + timedelta(weeks=1))

    async def test_a_one_shot_switches_itself_off_after_it_fires(self):
        schedule = await self.store.create(self.draft(rrule=None))
        self.assertIsNone(schedule.rrule)
        self.assertEqual(schedule.next_run_at, THURSDAY.astimezone(timezone.utc))
        self.assertEqual(await expand_due(self.engine, schedule.next_run_at), 1)
        fired, = await self.jobs()
        self.assertEqual(fired.due_at, schedule.next_run_at)
        self.assertFalse((await self.store.get(schedule.id)).enabled)
        self.assertEqual(await expand_due(self.engine, schedule.next_run_at + timedelta(days=1)), 0)
        self.assertEqual(len(await self.jobs()), 1)

    async def test_an_expanded_reminder_remembers_where_it_was_asked(self):
        schedule = await self.store.create(self.draft(
            rrule=None, origin_satellite="assist_satellite.office", area_id="office",
        ))
        self.assertEqual(await expand_due(self.engine, schedule.next_run_at), 1)
        fired, = await self.jobs()
        self.assertEqual((fired.origin_satellite, fired.origin_area),
                         ("assist_satellite.office", "office"))
        self.assertEqual(fired.kind, "reminder")
        self.assertEqual(await self.schedule_of(fired.id), schedule.id)

    async def test_a_paused_schedule_waits_and_then_fires(self):
        schedule = await self.store.create(self.draft())
        occurrence = schedule.next_run_at
        paused = await self.store.pause(schedule.id, occurrence + timedelta(hours=2))
        self.assertEqual(paused.paused_until, occurrence + timedelta(hours=2))
        self.assertEqual(await expand_due(self.engine, occurrence), 0)
        self.assertEqual(await self.jobs(), [])
        self.assertEqual((await self.store.get(schedule.id)).next_run_at, occurrence)
        self.assertEqual(await expand_due(self.engine, occurrence + timedelta(hours=3)), 1)
        self.assertEqual([job.due_at for job in await self.jobs()], [occurrence])

    async def test_a_rule_that_runs_out_switches_the_schedule_off(self):
        exhausted = await self.store.create(self.draft(rrule="FREQ=DAILY;COUNT=2", title="Twice only"))
        self.assertEqual(await expand_due(self.engine, exhausted.next_run_at), 1)
        second = (await self.store.get(exhausted.id)).next_run_at
        self.assertEqual(await expand_due(self.engine, second), 1)
        self.assertFalse((await self.store.get(exhausted.id)).enabled)
        bounded = await self.store.create(self.draft(until=THURSDAY + timedelta(days=10), title="Until later"))
        self.assertEqual(await expand_due(self.engine, bounded.next_run_at), 1)
        last = (await self.store.get(bounded.id)).next_run_at
        self.assertEqual(await expand_due(self.engine, last), 1)
        self.assertFalse((await self.store.get(bounded.id)).enabled)
        self.assertEqual(len(await self.jobs()), 4)
