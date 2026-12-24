"""Health delivery (HB-05): health_message jobs, idempotency, quiet hours, phone feed.

DB tests skip unless POSTGRES_DB is ``biflok_tool_test``; each uses unique person keys,
deleted with their jobs afterwards. No network: queue, store and feed are SQL only.
"""

from __future__ import annotations

import os
import unittest
from datetime import UTC, datetime, time, timedelta
from typing import get_args
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import notify, phone_feed
from biflok.db import database_url
from biflok.health import delivery, store
from biflok.health.principles import BUILTIN_IDS
from biflok.jobs import JobKind, JobQueue, StoredJobKind

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database",
)


class DeliveryUnits(unittest.TestCase):
    """The pure helpers; no database needed."""

    def test_kinds_title_key_and_message(self):
        # health_message is a system kind like mail_alert, not part of the public contract.
        assert "health_message" not in get_args(JobKind)
        assert "health_message" in get_args(StoredJobKind)
        assert notify.notification_title("health_message") == "Health"
        key = delivery.message_key(7, "2026-12-20@fallback")
        assert key == delivery.message_key(7, "2026-12-20@fallback")
        assert key != delivery.message_key(7, "2026-12-21@fallback")
        assert key != delivery.message_key(8, "2026-12-20@fallback")
        assert delivery.job_message("Brief") == "Brief" + delivery.FULL_TEXT_NOTE
        assert len(delivery.job_message("x" * 5000)) == (
            delivery.MESSAGE_CHARS + len(delivery.FULL_TEXT_NOTE)) <= 1000

    def test_quiet_hours_and_due_at(self):
        q = delivery.in_quiet_hours
        assert not q(None, None, time(12)) and not q(time(22), None, time(23))
        assert q(time(22), time(7), time(23)) and q(time(22), time(7), time(3))  # crosses midnight
        assert not q(time(22), time(7), time(12)) and not q(time(22), time(7), time(7))  # end exclusive
        assert q(time(9), time(17), time(12)) and not q(time(9), time(17), time(17))
        assert not q(time(9), time(9), time(12))  # equal bounds: no window
        now = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)  # 00:30 in Copenhagen (CET)
        assert delivery.due_at_for(now, "Europe/Copenhagen", time(22), time(7)) == (
            datetime(2026, 12, 21, 6, 0, tzinfo=UTC))  # the next 07:00 local
        noon = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # 13:00 local, outside the window
        assert delivery.due_at_for(noon, "Europe/Copenhagen", time(22), time(7)) == noon
        assert delivery.due_at_for(now, "Europe/Copenhagen", None, None) == now
        # An unreadable zone falls back to UTC rather than failing the delivery.
        assert delivery.due_at_for(now, "Not/AZone", time(22), time(7)) == (
            datetime(2026, 12, 21, 7, 0, tzinfo=UTC))


@requires_database
class DeliveryCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb5-{uuid4().hex[:8]}"
        self.other = f"hb5-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Delivery', 'adult')"),
                    {"k": key})
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            # ensure_profile seeds every built-in (HB-12): remember which already existed.
            self.had_builtins = [row[0] for row in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            keys = [self.person, self.other]
            await connection.execute(text("DELETE FROM jobs WHERE owner = ANY(CAST(:keys AS text[]))"),
                                     {"keys": keys})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": keys})
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id = 'mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind = 'builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})

    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    async def execute(self, statement, **params):
        async with self.engine.begin() as connection:
            await connection.execute(text(statement), params)

    async def routine(self, name="morning", person=None):
        person = person or self.person
        await store.ensure_profile(self.engine, person)
        return next(r for r in await store.list_routines(self.engine, person) if r.routine == name)

    async def test_a_message_is_hales_and_an_open_room_counts_as_connected(self):
        if not await self.scalar("SELECT count(*) FROM bees WHERE id = 'health'"):
            await self.execute("INSERT INTO bees (id, name, role, description, prompt, kind) "
                               "VALUES ('health', 'Hale', 'worker', 'Coach', 'Coach.', 'builtin')")
            self.addAsyncCleanup(self.execute, "DELETE FROM bees WHERE id = 'health'")
        row = await self.routine()
        job = await delivery.queue_message(self.engine, self.person, row.id, "2026-12-21", "Brief")
        from biflok.health import routines
        reminder, problem = await routines._queue_reminder_job(
            self.engine, self.person, uuid4().int % 10**9, "Take it", datetime.now(UTC))
        assert problem is None
        for job_id in (job, reminder):
            assert await self.scalar("SELECT bee_id FROM jobs WHERE id = :id", id=job_id) == "health"
        assert not await store.has_matrix_room(self.engine, self.person)
        room = f"!{uuid4().hex}"
        await self.execute("INSERT INTO bee_matrix_rooms (room_id, bee_id, person_key, mxid) "
                           "VALUES (:room, 'health', :p, '@a:test')", room=room, p=self.person)
        assert await store.has_matrix_room(self.engine, self.person)
        assert not await store.has_matrix_room(self.engine, self.other)
        await self.execute("UPDATE bee_matrix_rooms SET state = 'left' WHERE room_id = :room", room=room)
        assert not await store.has_matrix_room(self.engine, self.person)

    async def test_same_slot_queues_one_job_and_a_conflict_keeps_the_first(self):
        row = await self.routine()
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

        async def queue(slot, text_value, at):
            return await delivery.queue_message(self.engine, self.person, row.id, slot, text_value,
                                                now=at)

        first = await queue("2026-12-20", "Brief", now)
        assert await queue("2026-12-20", "Brief", now) == first  # identical retry: same job
        # A retry whose due time or text moved conflicts inside the queue; the first is kept.
        assert await queue("2026-12-20", "Brief", now + timedelta(hours=1)) == first
        assert await queue("2026-12-20", "Other", now) == first
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner = :p", p=self.person) == 1
        async with self.engine.connect() as connection:
            stored = (await connection.execute(text(
                "SELECT kind, message, due_at FROM jobs WHERE id = :id"), {"id": first})).mappings().one()
        assert stored["kind"] == "health_message"
        assert stored["message"] == "Brief" + delivery.FULL_TEXT_NOTE
        assert stored["due_at"] == now
        # The row reads back through the queue's Job model (StoredJobKind carries the kind).
        assert [j.kind for j in await JobQueue(self.engine).list(
            self.person, before=2**63 - 1, limit=10)] == ["health_message"]
        assert await queue("2026-12-21", "Brief", now) != first  # a different slot: its own job
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner = :p", p=self.person) == 2

    async def test_quiet_hours_delay_the_due_at(self):
        row = await self.routine()
        await self.execute("UPDATE people SET timezone = 'Europe/Copenhagen' WHERE key = :p", p=self.person)
        await self.execute("UPDATE health_profiles SET quiet_start = '22:00', quiet_end = '07:00' "
                           "WHERE person_key = :p", p=self.person)
        night = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)  # 00:30 local, inside 22:00-07:00
        job_id = await delivery.queue_message(self.engine, self.person, row.id, "night", "Text", now=night)
        assert await self.scalar("SELECT due_at FROM jobs WHERE id = :id", id=job_id) == (
            datetime(2026, 12, 21, 6, 0, tzinfo=UTC))  # the next 07:00 local
        noon = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # 13:00 local, outside the window
        day_id = await delivery.queue_message(self.engine, self.person, row.id, "day", "Text", now=noon)
        assert await self.scalar("SELECT due_at FROM jobs WHERE id = :id", id=day_id) == noon

    async def test_phone_feed_lists_an_inbox_run_only(self):
        row = await self.routine()
        await self.execute("UPDATE health_routines SET delivery = 'inbox' WHERE id = :id", id=row.id)
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

        async def finish(run, md, minutes):
            return await store.finish_run(self.engine, run, "ok", message_md=md,
                                          now=now + timedelta(minutes=minutes))

        run_id = await store.claim_slot(self.engine, row.id, "2026-12-20@fallback", now=now)
        assert run_id is not None and await finish(run_id, "Drink **more** water", 5)
        # A silent routine's run is stored only, and another person's inbox run is not listed.
        insights = await self.routine("insights")  # silent by default (ROUTINE_DEFAULTS)
        silent_run = await store.claim_slot(self.engine, insights.id, "2026-12-20", now=now)
        assert silent_run is not None and await finish(silent_run, "Quiet insight", 6)
        other_row = await self.routine("morning", self.other)
        await self.execute("UPDATE health_routines SET delivery = 'inbox' WHERE id = :id", id=other_row.id)
        foreign_run = await store.claim_slot(self.engine, other_row.id, "2026-12-20@fallback", now=now)
        assert foreign_run is not None and await finish(foreign_run, "Someone else's brief", 7)

        found = await phone_feed.feed(self.engine, self.person, is_admin=False,
                                      after=now - timedelta(days=1))
        health = [item for item in found["items"] if item["kind"] == "health"]
        assert [item["id"] for item in health] == [f"health:{run_id}"]
        assert health[0]["title"] == "Health: morning"
        assert health[0]["body"] == "Drink more water"  # markdown scrubbed by the feed
        assert health[0]["link"] == "biflok://health"
        assert datetime.fromisoformat(health[0]["at"]) == now + timedelta(minutes=5)
