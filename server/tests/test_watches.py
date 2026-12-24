"""Watch store and its migration checks on the disposable PostgreSQL test database."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.schedules import NewSchedule, ScheduleStore
from biflok.watches import NewWatch, WatchChange, WatchStore

from migration_head import migration_head
from disposable import scratch_database

HEAD = migration_head()
BEFORE = "0017_person_rules"
WATCH_COLUMNS = {
    "id", "person_key", "title", "instruction", "schedule_id", "tools", "condition", "match_hint",
    "state", "last_run_at", "last_result", "status", "expires_at", "max_runs", "runs", "created_at",
    "updated_at",
}
RUN_COLUMNS = {
    "id", "watch_id", "started_at", "duration_ms", "outcome", "summary", "changed", "trace_turn_id",
    "occurrence",
}


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class WatchStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"watch-fixture-{uuid4().hex[:8]}"
        self.other = f"watch-fixture-{uuid4().hex[:8]}"
        self.engine = create_async_engine(database_url())
        self.store = WatchStore(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            # A run killed halfway leaves its own fixtures behind, and watches go with them.
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'watch-fixture-%'"))
            for key in (self.owner, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Watch fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'watch-fixture-%'"))

    def draft(self, **overrides):
        return NewWatch(**{
            "person_key": self.owner,
            "title": "Qwen4 release",
            "instruction": "Check Hugging Face for a Qwen4 27B release",
            "tools": ["hf.search_models"],
            "condition": "change",
            **overrides,
        })

    async def watch_count(self, person_key):
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT count(*) FROM automations WHERE kind = 'watch' AND person_key = :key"),
                {"key": person_key})

    async def run_count(self, watch_id):
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT count(*) FROM automation_runs WHERE automation_id = :id"),
                {"id": watch_id})

    async def test_a_watch_is_created_read_changed_and_forgotten(self):
        watch = await self.store.create(self.draft(match_hint="a 27B checkpoint", max_runs=10))
        self.assertEqual(
            (watch.person_key, watch.title, watch.tools, watch.condition, watch.match_hint),
            (self.owner, "Qwen4 release", ["hf.search_models"], "change", "a 27B checkpoint"),
        )
        self.assertEqual((watch.status, watch.runs, watch.state), ("active", 0, {}))
        self.assertEqual((watch.last_run_at, watch.last_result, watch.expires_at), (None, None, None))
        self.assertEqual((await self.store.get(watch.id)).id, watch.id)
        self.assertEqual([row.id for row in await self.store.list(self.owner)], [watch.id])

        changed = await self.store.update(watch.id, WatchChange(
            title="Qwen4 27B release", condition="match", tools=["web_search", "web.fetch"],
            state={"last_hash": "abc"}, max_runs=3,
        ))
        self.assertEqual(
            (changed.title, changed.condition, changed.tools, changed.state, changed.max_runs),
            ("Qwen4 27B release", "match", ["web_search", "web.fetch"], {"last_hash": "abc"}, 3),
        )
        self.assertEqual((await self.store.update(watch.id, WatchChange())).title, "Qwen4 27B release")

        self.assertEqual((await self.store.pause(watch.id)).status, "paused")
        self.assertEqual((await self.store.set_status(watch.id, "failed")).status, "failed")
        done = await self.store.complete(watch.id, summary="It was released.")
        self.assertEqual((done.status, done.last_result), ("done", "It was released."))

        self.assertTrue(await self.store.delete(watch.id))
        self.assertIsNone(await self.store.get(watch.id))
        self.assertFalse(await self.store.delete(watch.id))

    async def test_the_list_narrows_by_status_and_stays_newest_first(self):
        quiet = await self.store.create(self.draft(title="Quiet"))
        await self.store.create(self.draft(title="Old", condition="always"))
        held = await self.store.create(self.draft(title="Held"))
        await self.store.pause(held.id)
        await self.store.complete(quiet.id)

        listed = await self.store.list(self.owner)
        self.assertEqual([row.title for row in listed], ["Held", "Old", "Quiet"])
        paused = await self.store.list(self.owner, statuses=["paused"])
        self.assertEqual([row.id for row in paused], [held.id])
        self.assertEqual([row.title for row in await self.store.list(
            self.owner, statuses=["active", "done"])], ["Old", "Quiet"])
        self.assertEqual(await self.store.list(self.owner, statuses=["failed"]), [])
        self.assertEqual(len(await self.store.list(self.owner, limit=2)), 2)

    async def test_a_run_is_recorded_and_the_watch_counts_it(self):
        watch = await self.store.create(self.draft())
        started = datetime.now(timezone.utc) - timedelta(seconds=3)
        first = await self.store.record_run(
            watch.id, outcome="success", summary="Nothing new", changed=False,
            duration_ms=1200.5, started_at=started,
        )
        self.assertEqual((first.watch_id, first.outcome, first.changed), (watch.id, "success", False))
        self.assertEqual((first.summary, first.duration_ms), ("Nothing new", 1200.5))
        self.assertEqual(first.started_at, started)
        self.assertIsNone(first.trace_turn_id)
        counted = await self.store.get(watch.id)
        self.assertEqual((counted.runs, counted.last_run_at, counted.last_result),
                         (1, started, "Nothing new"))

        await self.store.record_run(
            watch.id, outcome="budget_exceeded", summary="Ran out of tool calls", changed=True,
            duration_ms=6000, last_result="Two releases today",
        )
        counted = await self.store.get(watch.id)
        self.assertEqual((counted.runs, counted.last_result), (2, "Two releases today"))
        history = await self.store.history(watch.id)
        self.assertEqual([run.outcome for run in history], ["budget_exceeded", "success"])
        self.assertEqual([run.changed for run in history], [True, False])

        # A run may be recorded without a summary, and the watch keeps the last one it had.
        await self.store.record_run(watch.id, outcome="skipped")
        self.assertEqual((await self.store.get(watch.id)).last_result, "Two releases today")

    async def test_a_watch_and_its_runs_go_with_the_person_and_delete_softly(self):
        kept = await self.store.create(self.draft(title="Kept"))
        dropped = await self.store.create(self.draft(title="Dropped"))
        for watch in (kept, dropped):
            await self.store.record_run(watch.id, outcome="success", summary="Checked")
        self.assertEqual(await self.run_count(dropped.id), 1)

        self.assertTrue(await self.store.delete(dropped.id))
        self.assertIsNone(await self.store.get(dropped.id))
        self.assertEqual(await self.run_count(dropped.id), 1)
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text(
                "SELECT status FROM automations WHERE id = :id"), {"id": dropped.id}), "done")

        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.owner})
        self.assertEqual(await self.watch_count(self.owner), 0)
        self.assertEqual(await self.run_count(kept.id), 0)

    async def test_a_schedule_in_charge_of_a_watch_may_go_and_the_watch_stays(self):
        async with self.engine.begin() as connection:
            schedule_id = await connection.scalar(text("""
                INSERT INTO schedules (person_key, kind, title, message, dtstart, timezone,
                    next_run_at, created_by)
                VALUES (:key, 'watch', 'Daily check', 'Check the release', now(), 'UTC', now(), 'agent')
                RETURNING id
            """), {"key": self.owner})
        watch = await self.store.create(self.draft(schedule_id=schedule_id))
        self.assertEqual(watch.schedule_id, schedule_id)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM schedules WHERE id = :id"), {"id": schedule_id})
        self.assertIsNone((await self.store.get(watch.id)).schedule_id)
        self.assertEqual(await self.watch_count(self.owner), 1)

    async def test_one_person_never_reads_or_changes_another_persons_watch(self):
        watch = await self.store.create(self.draft())
        await self.store.record_run(watch.id, outcome="success", summary="Checked")

        self.assertIsNone(await self.store.get(watch.id, person_key=self.other))
        self.assertEqual(await self.store.list(self.other), [])
        self.assertIsNone(await self.store.update(
            watch.id, WatchChange(title="Mine now"), person_key=self.other))
        self.assertIsNone(await self.store.set_status(watch.id, "paused", person_key=self.other))
        self.assertIsNone(await self.store.complete(watch.id, person_key=self.other))
        self.assertIsNone(await self.store.record_run(
            watch.id, outcome="success", summary="Not mine", person_key=self.other))
        self.assertEqual(await self.store.history(watch.id, person_key=self.other), [])
        self.assertFalse(await self.store.delete(watch.id, person_key=self.other))

        mine = await self.store.get(watch.id, person_key=self.owner)
        self.assertEqual((mine.title, mine.status, mine.runs), ("Qwen4 release", "active", 1))
        self.assertEqual(len(await self.store.history(watch.id, person_key=self.owner)), 1)

    async def schedule_watch(self, **schedule_overrides):
        """A scheduled watch and the schedule row in charge of it."""
        now = datetime.now(timezone.utc)
        values = {
            "person_key": self.owner, "kind": "automation", "title": "Qwen4 release",
            "message": "Check for a Qwen4 27B release", "rrule": "FREQ=DAILY",
            "dtstart": (now + timedelta(hours=2)).replace(microsecond=0),
            "timezone": "Europe/Copenhagen",
            "until": now + timedelta(days=10), "created_by": "agent",
        }
        values.update(schedule_overrides)
        schedule = await ScheduleStore(self.engine).create(NewSchedule(**values))
        watch = await self.store.create(self.draft(schedule_id=schedule.id))
        return schedule, watch

    async def trigger_of(self, watch_id):
        async with self.engine.connect() as connection:
            value = await connection.scalar(
                text("SELECT trigger FROM automations WHERE id = :id"), {"id": watch_id})
        return json.loads(value) if isinstance(value, str) else value

    async def schedule_row(self, schedule_id):
        async with self.engine.connect() as connection:
            return dict((await connection.execute(text("""
                SELECT kind, rrule, timezone, until, enabled, next_run_at, updated_at
                FROM schedules WHERE id = :id
            """), {"id": schedule_id})).mappings().one())

    async def test_until_only_update_preserves_the_schedule_trigger_and_schedule(self):
        schedule, watch = await self.schedule_watch()
        old_updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE schedules SET updated_at = :old WHERE id = :id"
            ), {"old": old_updated_at, "id": schedule.id})
        new_until = datetime.now(timezone.utc) + timedelta(days=4)

        updated = await self.store.update(watch.id, WatchChange(until=new_until))

        self.assertEqual(updated.trigger["type"], "schedule")
        self.assertEqual(updated.trigger["rrule"], "FREQ=DAILY")
        self.assertEqual(updated.trigger["timezone"], "Europe/Copenhagen")
        self.assertEqual(datetime.fromisoformat(updated.trigger["until"]), new_until)
        trigger = await self.trigger_of(watch.id)
        self.assertEqual(trigger["type"], "schedule")
        self.assertEqual(trigger["rrule"], "FREQ=DAILY")
        self.assertEqual(trigger["timezone"], "Europe/Copenhagen")
        self.assertEqual(datetime.fromisoformat(trigger["until"]), new_until)
        row = await self.schedule_row(schedule.id)
        self.assertEqual((row["kind"], row["rrule"], row["timezone"]),
                         ("automation", "FREQ=DAILY", "Europe/Copenhagen"))
        self.assertEqual(row["until"], new_until)
        self.assertTrue(row["enabled"])
        self.assertGreater(row["updated_at"], old_updated_at)

    async def test_every_only_update_preserves_stored_until_and_timezone(self):
        schedule, watch = await self.schedule_watch(timezone="America/New_York")
        stored_until = schedule.until
        future = datetime.now(timezone.utc) + timedelta(days=30)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE schedules SET next_run_at = :future, updated_at = :old WHERE id = :id
            """), {"future": future, "old": future, "id": schedule.id})

        updated = await self.store.update(
            watch.id, WatchChange(rrule="FREQ=HOURLY;INTERVAL=2"))

        self.assertEqual(updated.trigger["type"], "schedule")
        self.assertEqual(updated.trigger["rrule"], "FREQ=HOURLY;INTERVAL=2")
        self.assertEqual(updated.trigger["timezone"], "America/New_York")
        self.assertEqual(datetime.fromisoformat(updated.trigger["until"]), stored_until)
        row = await self.schedule_row(schedule.id)
        self.assertEqual((row["kind"], row["rrule"], row["timezone"], row["until"]),
                         ("automation", "FREQ=HOURLY;INTERVAL=2", "America/New_York", stored_until))
        self.assertTrue(row["enabled"])
        self.assertLess(row["next_run_at"], future)
        self.assertLessEqual(row["next_run_at"], datetime.now(timezone.utc) + timedelta(hours=2))

    async def test_switching_every_to_manual_disables_the_schedule(self):
        schedule, watch = await self.schedule_watch()
        self.assertTrue((await self.schedule_row(schedule.id))["enabled"])

        updated = await self.store.update(watch.id, WatchChange(rrule=None))

        self.assertEqual(updated.trigger["type"], "manual")
        self.assertEqual((await self.trigger_of(watch.id))["type"], "manual")
        self.assertFalse((await self.schedule_row(schedule.id))["enabled"])

    async def test_an_explicit_until_clear_keeps_the_schedule(self):
        schedule, watch = await self.schedule_watch()
        self.assertIsNotNone(schedule.until)

        updated = await self.store.update(watch.id, WatchChange(until=None))

        self.assertEqual(updated.trigger["type"], "schedule")
        self.assertEqual(updated.trigger["rrule"], "FREQ=DAILY")
        self.assertEqual(updated.trigger["timezone"], "Europe/Copenhagen")
        self.assertIsNone(updated.trigger.get("until"))
        self.assertEqual((await self.trigger_of(watch.id))["type"], "schedule")
        self.assertIsNone((await self.trigger_of(watch.id)).get("until"))
        row = await self.schedule_row(schedule.id)
        self.assertTrue(row["enabled"])
        self.assertEqual((row["kind"], row["rrule"], row["timezone"]), ("automation", "FREQ=DAILY", "Europe/Copenhagen"))
        self.assertIsNone(row["until"])
        self.assertEqual(await self.scalar_legacy_watch_count(), 0)

    async def scalar_legacy_watch_count(self):
        async with self.engine.connect() as connection:
            return await connection.scalar(
                text("SELECT count(*) FROM watches WHERE person_key = :key"), {"key": self.owner})

    async def test_a_watch_needs_a_person_and_a_recognised_condition(self):
        with self.assertRaises(ValueError):
            await self.store.create(self.draft(person_key="household"))
        with self.assertRaises(Exception):
            NewWatch(person_key=self.owner, title="  ", instruction="Check")
        with self.assertRaises(Exception):
            NewWatch(person_key=self.owner, title="Qwen", instruction="Check", condition="sometimes")
        with self.assertRaises(Exception):
            NewWatch(person_key=self.owner, title="Qwen", instruction="Check", max_runs=0)


def alembic(*arguments: str) -> str:
    result = subprocess.run(
        ["alembic", *arguments], cwd=os.getcwd(), capture_output=True, text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                tables = {row[0] for row in await connection.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
                columns = {
                    table: {row[0] for row in await connection.execute(text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table"), {"table": table})}
                    for table in ("watches", "watch_runs") if table in tables
                }
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename IN ('watches', 'watch_runs')"))}
                head = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            return {"tables": tables, "columns": columns, "indexes": indexes, "head": head}
        finally:
            await engine.dispose()
    return asyncio.run(read())


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class WatchMigrationTests(unittest.TestCase):
    def test_the_watches_migration_upgrades_downgrades_and_upgrades_again(self):
        self.enterContext(scratch_database())
        upgraded = schema()
        self.assertEqual(upgraded["head"], HEAD)
        self.assertEqual(upgraded["columns"], {"watches": WATCH_COLUMNS, "watch_runs": RUN_COLUMNS})
        self.assertLessEqual(
            {"watches_person_idx", "watches_schedule_idx", "watch_runs_watch_idx"}, upgraded["indexes"])

        alembic("downgrade", BEFORE)
        downgraded = schema()
        self.assertEqual(downgraded["head"], BEFORE)
        self.assertEqual(downgraded["tables"] & {"watches", "watch_runs"}, set())

        alembic("upgrade", "head")
        restored = schema()
        self.assertEqual(restored["head"], HEAD)
        self.assertEqual(restored["columns"], {"watches": WATCH_COLUMNS, "watch_runs": RUN_COLUMNS})
        self.assertLessEqual(
            {"watches_person_idx", "watches_schedule_idx", "watch_runs_watch_idx"}, restored["indexes"])
