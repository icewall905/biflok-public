"""Spoken snooze, done and repeat for a reminder a speaker announced."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import os
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import fast_path, spoken
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.identity import Principal
from biflok.jobs import JobQueue, NewJob


class PhraseTests(unittest.TestCase):
    def test_snooze_takes_ten_minutes_unless_a_delay_is_spoken(self):
        for text, minutes in (
            ("snooze", 10), ("Snooze.", 10), ("snooze it", 10), ("snooze for 10 minutes", 10),
            ("snooze 1 hour", 60), ("snooze for 2 hours", 120), ("snooze 45 mins", 45),
            ("snooze for 1440 minutes", 1440), ("snooze for 90 minutes", 90),
        ):
            with self.subTest(text=text):
                phrase = spoken.parse(text)
                self.assertEqual((phrase.kind, phrase.minutes), ("snooze", minutes))

    def test_snooze_clamps_a_delay_outside_the_supported_range(self):
        self.assertEqual(spoken.parse("snooze for 5000 minutes").minutes, 1440)
        self.assertEqual(spoken.parse("snooze for 0 minutes").minutes, 1)

    def test_done_phrases_are_recognised(self):
        for text in ("done", "Done!", "I'm done", "i've done it", "I have done it", "finished",
                     "mark it done", "mark done"):
            with self.subTest(text=text):
                self.assertEqual(spoken.parse(text), spoken.Phrase("done"))

    def test_remind_me_again_takes_ten_minutes_unless_a_delay_is_spoken(self):
        for text, minutes in (
            ("remind me again", 10), ("Remind me again.", 10),
            ("remind me again in 10 minutes", 10), ("remind me again in 1 hour", 60),
            ("remind me again in 20 minutes", 20),
            ("remind me again in 20", 20),
        ):
            with self.subTest(text=text):
                phrase = spoken.parse(text)
                self.assertEqual((phrase.kind, phrase.minutes), ("again", minutes))

    def test_other_requests_are_left_to_the_turn(self):
        for text in (
            "why is the sky blue", "remind me to buy milk tomorrow", "set a timer for 5 minutes",
            "snooze the washing machine until tomorrow", "remind me again about the bins",
            "I'm done with the model question, is the sky blue", "what is the state of light.example",
        ):
            with self.subTest(text=text):
                self.assertIsNone(spoken.parse(text))

    def test_a_delay_is_spoken_in_whole_hours_or_minutes(self):
        self.assertEqual(spoken.delay_words(1), "1 minute")
        self.assertEqual(spoken.delay_words(10), "10 minutes")
        self.assertEqual(spoken.delay_words(60), "1 hour")
        self.assertEqual(spoken.delay_words(90), "90 minutes")
        self.assertEqual(spoken.delay_words(1440), "24 hours")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class SpokenAcknowledgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"spoken-fixture-{uuid4()}"
        self.other = f"spoken-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.queue = JobQueue(self.engine)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            # A run killed halfway leaves its own fixtures behind, and they would be heard too.
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'spoken-fixture-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'spoken-fixture-%'"))
            for key in (self.owner, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Spoken fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'spoken-fixture-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'spoken-fixture-%'"))

    async def remind(
        self, owner: str, message: str = "Take the bread out of the oven", kind: str = "reminder",
    ) -> int:
        """Leave a job row, as the worker's own process would before it speaks it."""
        job, _ = await self.queue.create(owner, NewJob(
            kind=kind, message=message, idempotency_key=uuid4(),
            due_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        ))
        return job.id

    async def announce(
        self, job_id: int, channel: str = "speaker_area:office", *,
        notified_at: datetime | None = None,
    ) -> None:
        """Record a delivery the way notify.record does once a channel spoke."""
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now(),
                    notify_status = 'sent', notify_channel = :channel,
                    notified_at = COALESCE(CAST(:notified_at AS timestamptz), now())
                WHERE id = :id
            """), {"id": job_id, "channel": channel, "notified_at": notified_at})

    async def jobs(self, owner: str | None = None) -> list:
        return await self.queue.list(owner or self.owner, before=2**63 - 1, limit=50)

    def turn(self, area_id: str | None = "office"):
        return SimpleNamespace(text="snooze", area_id=area_id, satellite_id=None, turn_id=uuid4())

    def settings(self, mode: str | None = None) -> Settings:
        """Build the deployment settings, with the fast path left at its default."""
        fields = {} if mode is None else {"fast_path_mode": mode}
        return Settings(
            api_key="fixture", primary=Backend(url="http://fixture.test/v1", model="fixture"), **fields,
        )

    async def acknowledge(self, phrase_text: str, owner: str | None = None, *, now=None):
        return await spoken.acknowledge(
            self.engine, self.turn(), spoken.parse(phrase_text), owner or self.owner, now=now,
        )

    async def reminders(self, owner: str | None = None) -> list:
        return [job for job in await self.jobs(owner) if job.kind == "reminder"]

    async def test_a_speaker_reminder_is_found_for_its_own_person_only(self):
        mine = await self.remind(self.owner, "Take the bread out of the oven")
        await self.announce(mine)
        theirs = await self.remind(self.other, "Their own reminder")
        await self.announce(theirs)
        recent = await self.queue.spoken_reminders(self.owner)
        self.assertEqual([(job.id, job.message, job.target) for job in recent],
                         [(mine, "Take the bread out of the oven", "office")])
        self.assertEqual([job.id for job in await self.queue.spoken_reminders(self.other)], [theirs])
        await self.acknowledge("snooze")
        snoozed = [job for job in await self.reminders() if job.id != mine]
        self.assertEqual([job.message for job in snoozed], ["Take the bread out of the oven"])
        self.assertEqual([job.message for job in await self.reminders(self.other)], ["Their own reminder"])

    async def test_snooze_makes_one_reminder_ten_minutes_out_from_the_same_message(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered)
        moment = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        answer = await self.acknowledge("snooze", now=moment)
        self.assertEqual((answer.reply, answer.outcome), ("Snoozed for 10 minutes.", "snoozed"))
        new = [job for job in await self.reminders() if job.id != delivered]
        self.assertEqual(len(new), 1)
        self.assertEqual((new[0].message, new[0].kind, new[0].status),
                         ("Take the bread out of the oven", "reminder", "queued"))
        delay = new[0].due_at - moment
        self.assertTrue(timedelta(minutes=9) < delay <= timedelta(minutes=10), delay)
        # The delivered row keeps its own status and notify_status.
        kept, = [job for job in await self.reminders() if job.id == delivered]
        self.assertEqual((kept.status, kept.notify_status), ("delivered", "sent"))
        # A repeat anywhere in that minute is the same job; the next minute is a new one.
        repeat = await self.acknowledge("snooze", now=moment + timedelta(seconds=30))
        self.assertEqual(repeat.outcome, "already_snoozed")
        self.assertEqual(len([job for job in await self.reminders() if job.id != delivered]), 1)
        later = await self.acknowledge("snooze", now=moment + timedelta(minutes=1))
        self.assertEqual(later.outcome, "snoozed")
        self.assertEqual(len([job for job in await self.reminders() if job.id != delivered]), 2)

    async def test_a_snoozed_reminder_keeps_the_satellite_that_announced_it(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered, channel="speaker_area:assist_satellite.office")
        await self.acknowledge("snooze")
        new, = [job for job in await self.reminders() if job.id != delivered]
        self.assertEqual((new.origin_satellite, new.origin_area),
                         ("assist_satellite.office", None))

    async def test_a_snoozed_reminder_announced_in_a_room_keeps_the_room(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered, channel="speaker_area:office")
        await self.acknowledge("snooze")
        new, = [job for job in await self.reminders() if job.id != delivered]
        self.assertEqual((new.origin_satellite, new.origin_area), (None, "office"))

    async def test_snooze_for_an_hour_and_remind_me_again_honour_the_spoken_delay(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered)
        before = datetime.now(timezone.utc)
        hour = await self.acknowledge("snooze for 1 hour")
        self.assertEqual(hour.reply, "Snoozed for 1 hour.")
        again = await self.acknowledge("remind me again in 20 minutes")
        self.assertEqual(again.reply, "I'll remind you again in 20 minutes.")
        delays = sorted(job.due_at - before for job in await self.reminders() if job.id != delivered)
        self.assertEqual(len(delays), 2)
        self.assertTrue(timedelta(minutes=19) < delays[0] <= timedelta(minutes=20), delays[0])
        self.assertTrue(timedelta(minutes=59) < delays[1] <= timedelta(minutes=60), delays[1])

    async def test_done_creates_no_job_and_leaves_the_delivered_row_alone(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered)
        answer = await self.acknowledge("done")
        self.assertEqual((answer.reply, answer.outcome), ("I've marked that reminder as done.", "done"))
        self.assertEqual([job.id for job in await self.reminders()], [delivered])
        kept, = await self.reminders()
        self.assertEqual((kept.status, kept.notify_status), ("delivered", "sent"))
        self.assertEqual(await self.queue.spoken_reminders(self.owner), [])

    async def test_a_phone_delivery_is_not_snoozed(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered, "ha_notify:notify_resident")
        self.assertEqual(await self.queue.spoken_reminders(self.owner), [])
        answer = await self.acknowledge("snooze")
        self.assertEqual((answer.reply, answer.outcome),
                         ("There's nothing recent to snooze.", "nothing_recent"))
        done = await self.acknowledge("done")
        self.assertEqual((done.reply, done.outcome), (None, "nothing_recent"))
        self.assertEqual([job.id for job in await self.reminders()], [delivered])

    async def test_a_timer_announced_by_a_speaker_is_not_a_reminder(self):
        timer = await self.remind(self.owner, "Pasta", kind="timer")
        await self.announce(timer)
        self.assertEqual(await self.queue.spoken_reminders(self.owner), [])
        answer = await self.acknowledge("snooze")
        self.assertEqual(answer.outcome, "nothing_recent")
        self.assertEqual([job.id for job in await self.reminders()], [])

    async def test_a_reminder_older_than_the_window_is_not_acted_on(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered, notified_at=datetime.now(timezone.utc) - timedelta(minutes=46))
        self.assertEqual(await self.queue.spoken_reminders(self.owner), [])
        answer = await self.acknowledge("snooze")
        self.assertEqual(answer.outcome, "nothing_recent")

    async def test_the_reminder_announced_in_the_speakers_own_room_is_preferred(self):
        elsewhere = await self.remind(self.owner, "Water the plants")
        await self.announce(elsewhere, "speaker_area:kitchen")
        here = await self.remind(self.owner, "Take the bread out of the oven")
        await self.announce(here, "speaker_area:office")
        # The kitchen reminder was announced first, so it is the older of the two.
        self.assertEqual((await self.queue.spoken_reminders(self.owner))[0].id, here)
        answer = await spoken.acknowledge(
            self.engine, self.turn(area_id="kitchen"), spoken.parse("remind me again"), self.owner,
        )
        self.assertEqual(answer.reply, "I'll remind you again in 10 minutes.")
        messages = sorted(job.message for job in await self.reminders() if job.id not in {here, elsewhere})
        self.assertEqual(messages, ["Water the plants"])

    async def test_a_shared_caller_without_a_scheduling_owner_is_not_served(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered)
        spans: list[tuple[str, str]] = []
        state = SimpleNamespace(
            settings=self.settings("active"),
            db=self.engine,
        )
        shared = self.turn()
        shared._principal = Principal(None, "household", "satellite", shared=True)
        shared.text = "snooze"
        reply = await fast_path.respond(
            state, shared, lambda stage, started, outcome: spans.append((stage, outcome)),
        )
        self.assertIsNone(reply)
        self.assertEqual(spans, [("route.fast.reminder.ack", "identity_required")])
        self.assertEqual([job.id for job in await self.reminders()], [delivered])

        owner = self.turn()
        owner.text = "snooze"
        owner._principal = Principal(self.owner, "recognized", "speaker_id", kind="adult", shared=True)
        reply = await fast_path.respond(
            state, owner, lambda stage, started, outcome: spans.append((stage, outcome)),
        )
        self.assertEqual(reply, "Snoozed for 10 minutes.")
        self.assertEqual(spans[-1], ("route.fast.reminder.ack", "snoozed"))
        self.assertEqual(len([job for job in await self.reminders() if job.id != delivered]), 1)

    async def test_shadow_mode_observes_without_creating_a_job(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered)
        spans: list[tuple[str, str]] = []
        state = SimpleNamespace(
            settings=self.settings("shadow"), db=self.engine,
        )
        turn = self.turn()
        turn.text = "snooze"
        turn._principal = Principal(self.owner, "recognized", "speaker_id", kind="adult")
        reply = await fast_path.respond(
            state, turn, lambda stage, started, outcome: spans.append((stage, outcome)),
        )
        self.assertIsNone(reply)
        self.assertEqual(spans, [("route.fast.reminder.ack", "observed")])
        self.assertEqual([job.id for job in await self.reminders()], [delivered])

    async def test_the_fast_path_is_off_by_default(self):
        delivered = await self.remind(self.owner)
        await self.announce(delivered)
        state = SimpleNamespace(settings=self.settings(), db=self.engine)
        turn = self.turn()
        turn.text = "snooze"
        turn._principal = Principal(self.owner, "recognized", "speaker_id", kind="adult")
        spans: list[tuple[str, str]] = []
        self.assertIsNone(await fast_path.respond(
            state, turn, lambda stage, started, outcome: spans.append((stage, outcome)),
        ))
        self.assertEqual(spans, [])
        self.assertEqual([job.id for job in await self.reminders()], [delivered])
