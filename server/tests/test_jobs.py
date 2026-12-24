"""Job lifecycle checks on the disposable PostgreSQL test database."""

import asyncio
from datetime import datetime, timedelta, timezone
import os
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.jobs import JobConflict, JobQueue, NewJob
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry
from biflok.tools.scheduling import timer_tools
from disposable import console_admin


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class JobQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"job-fixture-{uuid4()}"
        self.primary = create_async_engine(database_url())
        self.secondary = create_async_engine(database_url())
        self.queue = JobQueue(self.primary)
        self.other = JobQueue(self.secondary)
        self.future = datetime.now(timezone.utc) + timedelta(days=1)
        self.past = self.future - timedelta(days=2)
        self.addAsyncCleanup(self.primary.dispose)
        self.addAsyncCleanup(self.secondary.dispose)
        self.addAsyncCleanup(self.remove_jobs)
        # The queue is shared by all tests of this disposable database: a job another one left would be claimed.
        async with self.primary.begin() as connection:
            await connection.execute(text("UPDATE jobs SET due_at = now() + interval '30 days' WHERE status = 'queued'"))

    async def remove_owner(self, owner):
        async with self.primary.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :owner"), {"owner": owner})

    async def remove_jobs(self):
        async with self.primary.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :owner"), {"owner": self.owner})

    def job(self, due_at):
        return NewJob(kind="reminder", message="Synthetic fixture", due_at=due_at, idempotency_key=uuid4())

    async def test_extend_timer_is_owner_scoped_and_concurrent_extensions_accumulate(self):
        room = dict(satellite="assist_satellite.office", area="office")
        timer = NewJob(
            kind="timer", message="Tea", due_at=self.future, idempotency_key=uuid4(),
            origin_satellite=room["satellite"], origin_area=room["area"],
        )
        first, _ = await self.queue.create(self.owner, timer)
        other, _ = await self.queue.create(self.owner, timer.model_copy(update={"idempotency_key": uuid4()}))
        self.assertEqual(await self.queue.extend_timer(self.owner, 60, timer_id=None, **room), (None, True))
        self.assertEqual(await self.queue.extend_timer("other-owner", 60, timer_id=first.id, **room), (None, False))

        await asyncio.gather(
            self.queue.extend_timer(self.owner, 60, timer_id=first.id, **room),
            self.other.extend_timer(self.owner, 120, timer_id=first.id, **room),
        )
        pending = {item.id: item for item in await self.queue.pending_timers(self.owner, after=0, limit=3)}
        self.assertEqual(pending[first.id].due_at, self.future + timedelta(seconds=180))
        self.assertEqual(pending[other.id].due_at, self.future)

    async def test_conversation_timer_tools_only_change_the_speakers_timers(self):
        context = Context(uuid4(), Actor(self.owner, "adult"), allow_writes=True)
        executor = Executor(Registry(timer_tools(self.queue, owner=self.owner)), MemoryLedger(), Approvals(b"fixture"))
        start = {"label": "Synthetic timer", "duration_seconds": 600}
        denied = await executor.invoke(
            "timers.start", start, Context(uuid4(), Actor(self.owner, "adult")), Budget(),
        )
        self.assertEqual(denied.reason, "writes_disabled")
        timer = await executor.invoke("timers.start", start, context, Budget())
        self.assertEqual(timer.status, "applied")
        timer_id = timer.data["timer_id"]
        replay = await executor.invoke("timers.start", start, context, Budget())
        self.assertEqual(replay.status, "duplicate")
        reminder, _ = await self.queue.create(self.owner, self.job(self.future))
        page = await executor.invoke("timers.list", {}, context, Budget())
        self.assertEqual([item["timer_id"] for item in page.data["timers"]], [timer_id])
        other_owner = self.owner + "-other"
        other = Executor(Registry(timer_tools(self.other, owner=other_owner)), MemoryLedger(), Approvals(b"fixture"))
        other_context = Context(uuid4(), Actor(other_owner, "adult"), allow_writes=True)
        other_page = await other.invoke("timers.list", {}, other_context, Budget())
        self.assertEqual(other_page.data["timers"], [])
        wrong_owner = await other.invoke("timers.cancel", {"timer_id": timer_id}, other_context, Budget())
        self.assertEqual(wrong_owner.data["outcome"], "timer_not_found")
        wrong_kind = await executor.invoke("timers.cancel", {"timer_id": reminder.id}, context, Budget())
        self.assertEqual(wrong_kind.data["outcome"], "timer_not_found")
        cancelled = await executor.invoke("timers.cancel", {"timer_id": timer_id}, context, Budget())
        self.assertEqual((cancelled.status, cancelled.data["outcome"]), ("applied", "cancelled"))
        pending = await self.queue.pending_timers(self.owner, after=0, limit=10)
        self.assertEqual(pending, [])
        jobs = await self.queue.list(self.owner, before=2**63 - 1, limit=10)
        self.assertEqual({job.kind: job.status for job in jobs}, {"timer": "cancelled", "reminder": "queued"})

    async def test_a_person_hears_the_rooms_timers_but_a_room_not_a_persons(self):
        # Turn 779: a timer set at the kitchen speaker was missing from Hugo's list.
        room = f"household:{self.owner}"
        self.addAsyncCleanup(self.remove_owner, room)
        kitchen, _ = await self.queue.create(room, NewJob(
            kind="timer", message="Timer", due_at=self.future, idempotency_key=uuid4(),
            origin_satellite="assist_satellite.kitchen", origin_area="kitchen"))
        own, _ = await self.queue.create(self.owner, NewJob(
            kind="timer", message="Tea", due_at=self.future, idempotency_key=uuid4()))
        person = Executor(Registry(timer_tools(self.queue, owner=self.owner)), MemoryLedger(), Approvals(b"fixture"))
        page = await person.invoke("timers.list", {}, Context(uuid4(), Actor(self.owner, "adult")), Budget())
        listed = {item["timer_id"]: item for item in page.data["timers"]}
        self.assertEqual(set(listed) & {kitchen.id, own.id}, {kitchen.id, own.id})
        self.assertEqual(listed[kitchen.id]["room"], "kitchen")
        speaker = Executor(Registry(timer_tools(self.queue, owner=room)), MemoryLedger(), Approvals(b"fixture"))
        heard = await speaker.invoke("timers.list", {}, Context(uuid4(), Actor(room, "adult")), Budget())
        self.assertNotIn(own.id, {item["timer_id"] for item in heard.data["timers"]})

    async def test_listing_after_a_timer_rang_names_that_timer(self):
        context = Context(uuid4(), Actor(self.owner, "adult"), allow_writes=True)
        executor = Executor(Registry(timer_tools(self.queue, owner=self.owner)), MemoryLedger(), Approvals(b"fixture"))
        timer = await executor.invoke("timers.start", {"label": "Timer", "duration_seconds": 600}, context, Budget())
        async with self.primary.begin() as connection:
            await connection.execute(text(
                "UPDATE jobs SET status = 'delivered', delivered_at = now() - interval '3 minutes' WHERE id = :id"
            ), {"id": timer.data["timer_id"]})
        page = await executor.invoke("timers.list", {}, context, Budget())
        self.assertEqual(page.data["timers"], [])
        self.assertEqual((page.data["finished"]["timer_id"], page.data["finished"]["duration_seconds"]),
                         (timer.data["timer_id"], 600))
        async with self.primary.begin() as connection:
            await connection.execute(text(
                "UPDATE jobs SET delivered_at = now() - interval '2 hours' WHERE id = :id"
            ), {"id": timer.data["timer_id"]})
        stale = await executor.invoke("timers.list", {}, context, Budget())
        self.assertNotIn("finished", stale.data)

    async def test_a_timer_keeps_the_speaker_that_started_it(self):
        context = Context(uuid4(), Actor(self.owner, "adult"), allow_writes=True)
        executor = Executor(Registry(timer_tools(
            self.queue, owner=self.owner,
            origin_satellite="assist_satellite.office", origin_area="office",
        )), MemoryLedger(), Approvals(b"fixture"))
        started = await executor.invoke(
            "timers.start", {"label": "Synthetic timer", "duration_seconds": 600}, context, Budget(),
        )
        self.assertEqual(started.status, "applied")
        stored, = [job for job in await self.queue.list(self.owner, before=2**63 - 1, limit=10)
                   if job.id == started.data["timer_id"]]
        self.assertEqual((stored.origin_satellite, stored.origin_area),
                         ("assist_satellite.office", "office"))

    async def test_creation_retries_survive_reschedule_and_reject_a_different_payload(self):
        draft = self.job(self.future)
        results = await asyncio.gather(self.queue.create(self.owner, draft), self.other.create(self.owner, draft))
        self.assertCountEqual([created for _, created in results], [True, False])
        first, _ = results[0]
        self.assertEqual(results[1][0].id, first.id)
        self.assertIsNone(await self.other.change("other-owner", first.id))
        self.assertEqual(await self.other.list("other-owner", before=2**63 - 1, limit=1), [])
        rescheduled = self.future + timedelta(hours=1)
        await self.queue.change(self.owner, first.id, due_at=rescheduled)
        retry, created = await self.other.create(self.owner, draft)
        self.assertFalse(created)
        self.assertEqual(retry.due_at, rescheduled)
        with self.assertRaises(JobConflict):
            await self.other.create(self.owner, draft.model_copy(update={"message": "Different payload"}))

    async def test_job_filters_and_totals_keep_owner_boundaries(self):
        created = []
        for kind, message, due_at in (
            ("timer", "Pasta 100% done", self.past), ("timer", "pasta soon", self.future),
            ("reminder", "Pasta reminder", self.future), ("timer", "different", self.future),
        ):
            job, _ = await self.queue.create(self.owner, NewJob(
                kind=kind, message=message, due_at=due_at, idempotency_key=uuid4(),
            ))
            created.append(job)
        await self.queue.change(self.owner, created[-1].id)
        selected = {"kind": "timer", "status": "queued", "search": "PASTA", "limit": 1}
        first = await self.queue.list(self.owner, before=2**63 - 1, **selected)
        second = await self.queue.list(self.owner, before=first[0].id, **selected)
        self.assertEqual([first[0].id, second[0].id], [created[1].id, created[0].id])
        literal = await self.queue.list(self.owner, before=2**63 - 1, search="100%", limit=5)
        self.assertEqual([job.id for job in literal], [created[0].id])
        self.assertEqual(await self.queue.summary(self.owner),
                         {"pending": 3, "overdue": 1, "delivered": 0, "cancelled": 1})
        self.assertEqual(await self.queue.list("other-owner", before=2**63 - 1, **selected), [])

    async def test_cancel_and_reschedule_invalidate_a_claimed_lease(self):
        first, _ = await self.queue.create(self.owner, self.job(self.past))
        lease = await self.queue.claim()
        self.assertEqual(lease.job_id, first.id)
        later = await self.other.change(self.owner, first.id, due_at=self.future)
        self.assertEqual(later.status, "queued")
        self.assertFalse(await self.queue.deliver(lease))
        self.assertIsNone(await self.queue.claim())
        await self.other.change(self.owner, first.id, due_at=self.past)
        lease = await self.queue.claim()
        cancelled = await self.other.change(self.owner, first.id)
        self.assertEqual(cancelled.status, "cancelled")
        self.assertEqual(await self.other.change(self.owner, first.id), cancelled)
        self.assertFalse(await self.queue.deliver(lease))
        with self.assertRaises(JobConflict):
            await self.queue.change(self.owner, first.id, due_at=self.future)

    async def test_restart_reclaims_expired_lease_and_delivers_once(self):
        job, _ = await self.queue.create(self.owner, self.job(self.past))
        claimed = await asyncio.gather(self.queue.claim(), self.other.claim())
        self.assertEqual(claimed.count(None), 1)
        stale = next(lease for lease in claimed if lease)
        await self.primary.dispose()
        async with self.secondary.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET lease_until = now() - interval '1 second' WHERE id = :id
            """), {"id": job.id})
        fresh = await self.other.claim()
        self.assertEqual(fresh.job_id, job.id)
        self.assertFalse(await self.queue.deliver(stale))
        results = await asyncio.gather(self.queue.deliver(fresh), self.other.deliver(fresh))
        self.assertCountEqual(results, [True, False])
        self.assertIsNone(await self.queue.claim())
        rows = await self.other.list(self.owner, before=2**63 - 1, limit=5)
        self.assertEqual([(row.status, row.attempts) for row in rows], [("delivered", 2)])
        self.assertIsNotNone(rows[0].delivered_at)
        with self.assertRaises(JobConflict):
            await self.queue.change(self.owner, job.id)

    async def test_admin_jobs_api_creates_reschedules_and_cancels(self):
        from biflok.api import create_app
        from biflok.config import Backend, Settings

        app = create_app(Settings(
            api_key="fixture", primary=Backend(url="http://fixture.test/v1", model="fixture"), secure_cookie=False,
        ))
        async with console_admin() as account, app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture.test",
        ) as client:
            path = "/admin/api/jobs"
            self.assertEqual((await client.get(path)).status_code, 401)
            login = await client.post("/admin/api/login", json=account)
            self.assertEqual(login.status_code, 200)
            draft = self.job(self.future).model_dump(mode="json")
            created = await client.post(path, json=draft)
            self.assertEqual(created.status_code, 201)
            job_id = created.json()["id"]
            retry = await client.post(path, json=draft)
            self.assertEqual((retry.status_code, retry.json()["id"]), (200, job_id))
            new_due_time = self.future + timedelta(hours=2)
            rescheduled = await client.post(f"{path}/{job_id}/reschedule", json={"due_at": new_due_time.isoformat()})
            self.assertEqual(rescheduled.status_code, 200)
            self.assertEqual(datetime.fromisoformat(rescheduled.json()["due_at"]), new_due_time)
            cancelled = await client.post(f"{path}/{job_id}/cancel")
            self.assertEqual((cancelled.status_code, cancelled.json()["status"]), (200, "cancelled"))
            history = (await client.get(path)).json()
            self.assertIn(job_id, {item["id"] for item in history})
