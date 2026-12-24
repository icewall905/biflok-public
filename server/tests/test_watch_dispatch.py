"""Worker integration: a due watch becomes a run, and its news becomes an intention job."""

import asyncio
from datetime import datetime, timedelta, timezone
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import watch_runs
from biflok.hive import runner
from biflok.hive.bees import TEMPLATES_BY_ID
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.jobs import JobQueue, watch_dispatcher
from biflok.schedules import NewSchedule, ScheduleStore, expand_due
from biflok.watches import NewWatch, WatchStore

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
# 1 January 2026 is a Thursday, so a daily rule starts on the day it was given.
THURSDAY = datetime(2026, 1, 1, 8, 0, tzinfo=COPENHAGEN)


def answer(status: str = "No Qwen4 release yet.", *, facts: dict | None = None, notify: bool = False,
           message: str | None = None, outcome: str = "success") -> dict:
    """One answer of a standing task, in the shape a run reports it."""
    return {
        "summary": status, "status": status,
        "facts": {"release": "none"} if facts is None else facts,
        "changed": False, "notify": notify, "message": status if message is None else message,
        "structured": outcome == "success", "outcome": outcome, "trace_id": None,
    }


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class WatchDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"watch-run-fixture-{uuid4().hex[:8]}"
        self.engine = create_async_engine(database_url())
        self.store = WatchStore(self.engine)
        self.schedules = ScheduleStore(self.engine)
        self.queue = JobQueue(self.engine)
        self.dispatchers: list[watch_runs.WatchDispatcher] = []
        # Cleanups run last in, first out: stop the runs, drop the rows, then the engine.
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        self.addAsyncCleanup(self.stop_dispatchers)
        async with self.engine.begin() as connection:
            # A run killed halfway leaves its own fixtures behind, and they would be due too.
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'watch-run-fixture-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'watch-run-fixture-%'"))
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Watch run fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})
            # The worker bee runs these watches; one an earlier run left without tools gets its own back.
            await connection.execute(text("""
                UPDATE bees SET tool_grants = CAST(:grants AS text[])
                WHERE id = 'worker' AND tool_pack IS NULL AND cardinality(tool_grants) = 0
            """), {"grants": TEMPLATES_BY_ID["worker"]["tool_grants"]})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :owner"), {"owner": self.owner})
            await connection.execute(text("DELETE FROM people WHERE key = :owner"), {"owner": self.owner})

    async def stop_dispatchers(self):
        for dispatcher in self.dispatchers:
            await dispatcher.stop()
        self.dispatchers.clear()

    async def subject(self, *, condition: str = "change", tools=("hf.search_models",), **overrides):
        """A schedule of kind watch with the watch it is in charge of."""
        schedule = await self.schedules.create(NewSchedule(
            person_key=self.owner, kind="automation", title="Qwen4 release",
            message="Check for a Qwen4 27B release", rrule="FREQ=DAILY", dtstart=THURSDAY,
            timezone="Europe/Copenhagen", created_by="agent",
        ))
        watch = await self.store.create(NewWatch(**{
            "person_key": self.owner, "title": "Qwen4 release",
            "instruction": "Check Hugging Face for a Qwen4 27B release",
            "schedule_id": schedule.id, "tools": list(tools), "condition": condition, **overrides,
        }))
        return schedule, watch

    def model(self, *answers, error: Exception | None = None) -> list[dict]:
        """A fake run_instruction that answers in turn, and remembers how it was called."""
        seen: list[dict] = []

        async def run(state, person_key, instruction, tool_ids, budget=None, **options):
            seen.append({"person_key": person_key, "instruction": instruction,
                         "tools": list(tool_ids), "budget": budget, "state": state})
            if error is not None:
                raise error
            return answers[min(len(seen) - 1, len(answers) - 1)]

        patcher = patch.object(runner, "run_instruction", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def dispatcher(self, *, concurrency: int = watch_runs.CONCURRENT_RUNS):
        dispatcher = watch_runs.WatchDispatcher(SimpleNamespace(db=self.engine), concurrency=concurrency)
        self.dispatchers.append(dispatcher)
        return dispatcher

    async def fired(self, dispatcher, moment: datetime) -> int:
        count = await expand_due(self.engine, moment, dispatch=dispatcher)
        await dispatcher.drain()
        return count

    async def jobs(self, kind: str | None = None) -> list:
        return await self.queue.list(self.owner, before=2**63 - 1, limit=50, kind=kind)

    async def keys(self, kind: str = "intention") -> list:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT idempotency_key FROM jobs WHERE owner = :owner AND kind = :kind
            """), {"owner": self.owner, "kind": kind})
            return [row[0] for row in rows]

    async def test_a_due_watch_is_run_once_and_never_becomes_a_reminder(self):
        schedule, watch = await self.subject()
        seen = self.model(answer())
        occurrence = schedule.next_run_at
        dispatcher = self.dispatcher()

        self.assertEqual(schedule.kind, "automation")
        self.assertEqual(await self.fired(dispatcher, occurrence), 1)

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["person_key"], self.owner)
        self.assertEqual(seen[0]["instruction"], watch.instruction)
        self.assertEqual(seen[0]["tools"], ["hf.search_models"])
        self.assertIsNone(seen[0]["budget"])
        self.assertEqual(await self.jobs("reminder"), [])
        self.assertEqual(await self.jobs("intention"), [])
        runs = await self.store.history(watch.id)
        self.assertEqual([(run.outcome, run.changed) for run in runs], [("success", False)])
        self.assertIsNotNone(runs[0].duration_ms)
        counted = await self.store.get(watch.id)
        self.assertEqual((counted.runs, counted.status), (1, "active"))
        self.assertEqual(counted.last_result, "No Qwen4 release yet.")
        self.assertEqual((await self.schedules.get(schedule.id)).next_run_at, occurrence + timedelta(days=1))

    async def test_a_legacy_watch_schedule_is_dispatched_to_the_automation_runner(self):
        schedule = await self.schedules.create(NewSchedule(
            person_key=self.owner, kind="watch", title="Legacy Qwen4 release",
            message="Check for a Qwen4 27B release", rrule="FREQ=DAILY", dtstart=THURSDAY,
            timezone="Europe/Copenhagen", created_by="agent",
        ))
        watch = await self.store.create(NewWatch(**{
            "person_key": self.owner, "title": "Legacy Qwen4 release",
            "instruction": "Check Hugging Face for a Qwen4 27B release",
            "schedule_id": schedule.id, "tools": ["hf.search_models"], "condition": "change",
        }))
        # Put the schedule back in the legacy kind the frozen rows still carry.
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE schedules SET kind = 'watch' WHERE id = :id"), {"id": schedule.id})
            queue_before = await connection.scalar(text("SELECT count(*) FROM watch_queue"))
            legacy_before = await connection.scalar(text(
                "SELECT count(*) FROM watches WHERE person_key = :key"), {"key": self.owner})
        seen = self.model(answer())
        dispatcher = self.dispatcher()
        occurrence = schedule.next_run_at

        self.assertEqual((await self.schedules.get(schedule.id)).kind, "watch")
        self.assertEqual(await self.fired(dispatcher, occurrence), 1)

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["instruction"], watch.instruction)
        runs = await self.store.history(watch.id)
        self.assertEqual([run.outcome for run in runs], ["success"])
        self.assertEqual(await self.jobs("reminder"), [])
        async with self.engine.connect() as connection:
            self.assertEqual(
                await connection.scalar(text("SELECT count(*) FROM watch_queue")), queue_before)
            self.assertEqual(await connection.scalar(text(
                "SELECT count(*) FROM watches WHERE person_key = :key"), {"key": self.owner}),
                legacy_before)

    async def test_the_same_moment_twice_runs_the_watch_once(self):
        schedule, watch = await self.subject()
        seen = self.model(answer(notify=True))
        occurrence = schedule.next_run_at
        dispatcher = self.dispatcher()

        self.assertEqual(await self.fired(dispatcher, occurrence), 1)
        self.assertEqual(await expand_due(self.engine, occurrence, dispatch=dispatcher), 0)
        await dispatcher.drain()

        self.assertEqual(len(seen), 1)
        self.assertEqual(len(await self.store.history(watch.id)), 1)
        self.assertEqual(await self.jobs("intention"), [])

    async def test_a_second_run_with_the_same_facts_tells_nobody(self):
        schedule, watch = await self.subject()
        self.model(answer(notify=True))
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)
        second = (await self.schedules.get(schedule.id)).next_run_at
        await self.fired(dispatcher, second)

        runs = await self.store.history(watch.id)
        self.assertEqual([run.changed for run in runs], [False, False])
        self.assertEqual(await self.jobs("intention"), [])

    async def test_changed_facts_make_exactly_one_intention_for_the_owner(self):
        schedule, watch = await self.subject()
        seen = self.model(
            answer(),
            answer("A Qwen4 27B checkpoint appeared.", facts={"model": "Qwen4-27B"}, notify=True,
                   message="A Qwen4 27B checkpoint is on the hub."),
        )
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)
        self.assertEqual(await self.jobs("intention"), [], "the baseline is not news")

        second = (await self.schedules.get(schedule.id)).next_run_at
        await self.fired(dispatcher, second)

        self.assertEqual(len(seen), 2)
        intention, = await self.jobs("intention")
        self.assertEqual((intention.kind, intention.message),
                         ("intention", "A Qwen4 27B checkpoint is on the hub."))
        self.assertLessEqual(intention.due_at, datetime.now(timezone.utc))
        runs = await self.store.history(watch.id)
        self.assertEqual([run.changed for run in runs], [True, False])
        self.assertEqual(await self.keys(), [uuid5(NAMESPACE_URL, f"automation:{watch.id}:{runs[0].id}")])
        self.assertEqual((await self.store.get(watch.id)).status, "active")

    async def test_a_watch_that_reaches_its_goal_is_done_and_its_schedule_is_off(self):
        schedule, watch = await self.subject()
        self.model(
            answer(),
            answer("Qwen4 27B was released today.", facts={"release": "27B"}, notify=True,
                   message="Qwen4 27B was released today."),
        )
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)
        self.assertEqual((await self.store.get(watch.id)).status, "active")

        second = (await self.schedules.get(schedule.id)).next_run_at
        await self.fired(dispatcher, second)

        done = await self.store.get(watch.id)
        self.assertEqual((done.status, done.last_result), ("done", "Qwen4 27B was released today."))
        self.assertFalse((await self.schedules.get(schedule.id)).enabled)
        intention, = await self.jobs("intention")
        self.assertEqual(intention.message, "Qwen4 27B was released today.")
        self.assertEqual(await expand_due(self.engine, second + timedelta(days=1),
                                          dispatch=dispatcher), 0)

    async def test_a_goal_that_has_not_happened_yet_leaves_the_watch_alone(self):
        schedule, watch = await self.subject()
        self.model(answer("Qwen4 27B has not been released yet."))
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)
        self.assertEqual((await self.store.get(watch.id)).status, "active")

    async def test_a_failed_run_keeps_the_watch_active_and_tells_nobody(self):
        schedule, watch = await self.subject(condition="always")
        self.model(answer("Nothing could be checked.", outcome="failed", notify=True))
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)

        run, = await self.store.history(watch.id)
        self.assertEqual(run.outcome, "failed")
        self.assertFalse(run.changed)
        self.assertEqual((await self.store.get(watch.id)).status, "active")
        self.assertTrue((await self.schedules.get(schedule.id)).enabled)
        self.assertEqual(await self.jobs("intention"), [])

    async def test_a_run_that_throws_is_recorded_failed_and_the_next_watch_still_runs(self):
        first, broken = await self.subject()
        second, healthy = await self.subject(
            title="Another watch", instruction="Read the Qwen4 news page")
        seen: list[str] = []

        async def run(state, person_key, instruction, tool_ids, budget=None, **options):
            seen.append(instruction)
            if instruction == broken.instruction:
                raise ValueError("the model client went away")
            return answer()

        patcher = patch.object(runner, "run_instruction", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        dispatcher = self.dispatcher()
        moment = first.next_run_at
        self.assertEqual(await self.fired(dispatcher, moment), 2)

        run_row, = await self.store.history(broken.id)
        self.assertEqual(run_row.outcome, "failed")
        self.assertEqual(run_row.summary, watch_runs.FAILED_SUMMARY)
        self.assertEqual((await self.store.get(broken.id)).status, "active")
        self.assertEqual(len(await self.store.history(healthy.id)), 1)
        self.assertEqual(len(seen), 2)
        self.assertEqual(dispatcher.running, set())

    async def test_a_watch_that_has_used_its_runs_is_skipped_and_marked_done(self):
        schedule, watch = await self.subject(max_runs=1)
        await self.store.record_run(watch.id, outcome="success", summary="Checked once already")
        seen = self.model(answer())
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)

        self.assertEqual(seen, [])
        skipped, kept = await self.store.history(watch.id)
        self.assertEqual((skipped.outcome, kept.outcome), ("skipped", "success"))
        self.assertIn("1", skipped.summary)
        counted = await self.store.get(watch.id)
        self.assertEqual((counted.status, counted.runs), ("done", 2))
        self.assertFalse((await self.schedules.get(schedule.id)).enabled)

    async def test_an_expired_watch_is_skipped_and_marked_done(self):
        schedule, watch = await self.subject(expires_at=datetime.now(timezone.utc) - timedelta(hours=1))
        seen = self.model(answer())
        dispatcher = self.dispatcher()
        await self.fired(dispatcher, schedule.next_run_at)

        self.assertEqual(seen, [])
        run, = await self.store.history(watch.id)
        self.assertEqual((run.outcome, run.changed), ("skipped", False))
        self.assertEqual((await self.store.get(watch.id)).status, "done")
        self.assertFalse((await self.schedules.get(schedule.id)).enabled)

    async def test_no_more_than_two_watches_run_at_once(self):
        for _ in range(4):
            await self.subject()
        release = asyncio.Event()
        both_started = asyncio.Event()
        running = 0
        peak = 0

        async def run(state, person_key, instruction, tool_ids, budget=None, **options):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            if running == 2:
                both_started.set()
            await release.wait()
            running -= 1
            return answer()

        patcher = patch.object(runner, "run_instruction", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        dispatcher = self.dispatcher()
        moment = THURSDAY.astimezone(timezone.utc)
        self.assertEqual(await expand_due(self.engine, moment, dispatch=dispatcher), 4)
        await asyncio.wait_for(both_started.wait(), 10)

        self.assertEqual(len(dispatcher.running), 2)
        self.assertEqual((running, peak), (2, 2))
        release.set()
        await asyncio.wait_for(dispatcher.drain(), 20)
        self.assertEqual((running, peak), (0, 2))
        self.assertEqual(dispatcher.running, set())

    async def test_a_watch_that_fails_outside_its_run_does_not_stop_the_others(self):
        for _ in range(2):
            await self.subject()

        async def run(state, watch, **kwargs):
            raise RuntimeError("a bug in the dispatcher's own path")

        patcher = patch.object(runner, "run_automation", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        dispatcher = self.dispatcher()
        self.assertEqual(await expand_due(self.engine, THURSDAY.astimezone(timezone.utc),
                                          dispatch=dispatcher), 2)
        await asyncio.wait_for(dispatcher.drain(), 20)
        self.assertEqual(dispatcher.running, set())

    async def test_a_schedule_that_is_not_a_watch_still_makes_its_reminder_job(self):
        reminder = await self.schedules.create(NewSchedule(
            person_key=self.owner, kind="reminder", title="Water the orchid",
            message="Time to water the orchid", rrule=None, dtstart=THURSDAY,
            timezone="Europe/Copenhagen", created_by="agent",
        ))
        seen = self.model(answer())
        dispatcher = self.dispatcher()
        self.assertEqual(await self.fired(dispatcher, reminder.next_run_at), 1)

        job, = await self.jobs("reminder")
        self.assertEqual(job.message, "Time to water the orchid")
        self.assertEqual(await self.jobs("intention"), [])
        self.assertEqual(seen, [])


class GoalWordTests(unittest.TestCase):
    def test_a_goal_is_read_from_the_status_or_the_summary(self):
        for reached in ("Qwen4 27B was released.", "The parcel was delivered.",
                        "Tickets are available.", "Sold out", "It arrived at the door",
                        "The paper was published", "All done"):
            with self.subTest(status=reached):
                self.assertTrue(watch_runs.goal_reached(answer(reached)))
        self.assertTrue(watch_runs.goal_reached({"status": "", "summary": "The parcel was delivered."}))

    def test_what_has_not_happened_is_not_a_goal(self):
        for waiting in ("Qwen4 27B has not been released yet.", "It is not delivered.",
                        "Nothing is available.", "Not sold out", "The paper was never published",
                        "There is no release yet, nothing is done"):
            with self.subTest(status=waiting):
                self.assertFalse(watch_runs.goal_reached(answer(waiting)))

    def test_a_skip_reason_names_the_limit_that_was_reached(self):
        watch = SimpleNamespace(status="active", max_runs=2, runs=2, expires_at=None)
        self.assertIn("2", watch_runs.skip_reason(watch, datetime.now(timezone.utc)))
        expired = SimpleNamespace(status="active", max_runs=None, runs=0,
                                  expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        self.assertIn("expiry", watch_runs.skip_reason(expired, datetime.now(timezone.utc)))
        fresh = SimpleNamespace(status="active", max_runs=None, runs=0, expires_at=None)
        self.assertIsNone(watch_runs.skip_reason(fresh, datetime.now(timezone.utc)))


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class WorkerWiringTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)

    async def test_a_worker_with_no_model_still_delivers_its_jobs(self):
        with patch.object(Settings, "from_env", side_effect=KeyError("BIFLOK_PRIMARY_URL")):
            dispatcher, client = await watch_dispatcher(self.engine)
        self.assertIsNone(dispatcher)
        self.assertIsNone(client)

    async def test_a_worker_with_a_model_gets_a_dispatcher_with_the_shared_limit(self):
        settings = Settings(api_key="fixture",
                            primary=Backend(url="http://model.test/v1", model="fixture"))
        with patch.object(Settings, "from_env", return_value=settings):
            dispatcher, client = await watch_dispatcher(self.engine)
        self.addAsyncCleanup(client.aclose)
        self.assertIsInstance(dispatcher, watch_runs.WatchDispatcher)
        self.assertEqual(dispatcher.concurrency, watch_runs.CONCURRENT_RUNS)
        self.assertEqual((dispatcher.state.db, dispatcher.state.settings), (self.engine, settings))
        self.assertEqual(dispatcher.state.client, client)
        await dispatcher.stop()


if __name__ == "__main__":
    unittest.main()
