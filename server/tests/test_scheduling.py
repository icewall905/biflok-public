"""Reminder tools v2 through the shared policy, ledger and a fake schedule store."""

from datetime import datetime, time, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import identity, pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.jobs import Job, JobQueue, NewJob
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.schedules import NewSchedule, Schedule, ScheduleChange, ScheduleStore, first_run
from biflok.tools.execution import Budget, Decision, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry, Tool
from biflok.tools.scheduling import ReminderCancelArguments, ReminderSnoozeArguments, reminder_tools

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
BINS = "take the bins out"
DENTIST = "call the dentist"
MISSING = object()


def tomorrow_morning(now: datetime) -> datetime:
    """Return tomorrow at 08:00 in the person's timezone."""
    local = now.astimezone(COPENHAGEN)
    return datetime.combine(local.date() + timedelta(days=1), time(8, 0), tzinfo=COPENHAGEN)


def next_thursday(now: datetime) -> datetime:
    """Return the next Thursday at 08:00, the way the parser resolves "Thursday"."""
    local = now.astimezone(COPENHAGEN)
    ahead = (3 - local.weekday()) % 7
    at = datetime.combine(local.date() + timedelta(days=ahead), time(8, 0), tzinfo=COPENHAGEN)
    return at if at > local else at + timedelta(days=7)


def profile(**preferences: object) -> SimpleNamespace:
    """Stand in for identity.PersonSettings."""
    return SimpleNamespace(timezone="Europe/Copenhagen", language="da", preferences=preferences,
                           channels=())


def loading(person: SimpleNamespace | None):
    """Return the async settings loader the tools take."""
    async def loader() -> SimpleNamespace | None:
        return person
    return loader


class FakeScheduleStore:
    """An in-memory ScheduleStore: the real models and rule maths, no database."""

    def __init__(self) -> None:
        self.rows: dict[int, Schedule] = {}
        self.created: list[NewSchedule] = []

    async def create(self, data: NewSchedule) -> Schedule:
        self.created.append(data)
        now = datetime.now(timezone.utc)
        row = Schedule(
            id=len(self.rows) + 1, person_key=data.person_key, kind=data.kind, title=data.title,
            message=data.message, rrule=data.rrule, dtstart=data.dtstart, timezone=data.timezone,
            next_run_at=first_run(data.rrule, data.dtstart, data.timezone), until=data.until,
            channel=data.channel, area_id=data.area_id, enabled=data.enabled,
            paused_until=data.paused_until, created_by=data.created_by,
            source_turn_id=data.source_turn_id, external_uid=data.external_uid,
            created_at=now, updated_at=now,
        )
        self.rows[row.id] = row
        return row

    async def get(self, schedule_id: int, *, person_key: str | None = None) -> Schedule | None:
        row = self.rows.get(schedule_id)
        return row if row is not None and row.person_key == (person_key or row.person_key) else None

    async def list(self, person_key: str, *, kinds=None, limit: int = 50) -> list[Schedule]:
        rows = [row for row in self.rows.values()
                if row.person_key == person_key and (kinds is None or row.kind in kinds)]
        return sorted(rows, key=lambda row: row.id, reverse=True)[:limit]

    async def update(self, schedule_id: int, change: ScheduleChange, *,
                     person_key: str | None = None) -> Schedule | None:
        row = await self.get(schedule_id, person_key=person_key)
        if row is None:
            return None
        values = change.model_dump(exclude_unset=True)
        merged = row.model_copy(update={**values, "updated_at": datetime.now(timezone.utc)})
        if values.keys() & {"rrule", "dtstart", "timezone"}:
            merged = merged.model_copy(update={
                "next_run_at": first_run(merged.rrule, merged.dtstart, merged.timezone),
            })
        self.rows[merged.id] = merged
        return merged

    async def set_enabled(self, schedule_id: int, enabled: bool, *,
                          person_key: str | None = None) -> Schedule | None:
        row = await self.get(schedule_id, person_key=person_key)
        if row is None:
            return None
        updated = row.model_copy(update={"enabled": enabled, "updated_at": datetime.now(timezone.utc)})
        self.rows[row.id] = updated
        return updated


class FakeQueue:
    """A JobQueue stand-in: it keeps what it created, keyed as the table is."""

    def __init__(self, *delivered: Job) -> None:
        self.history = list(delivered)
        self.jobs: dict[UUID, Job] = {}
        self.requests: list[NewJob] = []

    async def create(self, owner: str, data: NewJob) -> tuple[Job, bool]:
        if (existing := self.jobs.get(data.idempotency_key)) is not None:
            return existing, False
        job = Job(id=len(self.jobs) + 1, kind=data.kind, message=data.message,
                  created_at=datetime.now(timezone.utc), due_at=data.due_at, status="queued",
                  attempts=0, delivered_at=None)
        self.jobs[data.idempotency_key] = job
        self.requests.append(data)
        return job, True

    async def list(self, owner: str, *, before: int, limit: int, kind=None, status=None,
                   search=None) -> list[Job]:
        return [job for job in self.history
                if (kind is None or job.kind == kind)
                and (status is None or job.status == status)][:limit]


def delivered(message: str = BINS) -> Job:
    """Return a reminder job as the worker leaves it once it reached the inbox."""
    return Job(id=1, kind="reminder", message=message, created_at=datetime.now(timezone.utc),
               due_at=datetime.now(timezone.utc) - timedelta(minutes=5), status="delivered",
               attempts=1, delivered_at=datetime.now(timezone.utc))


def adult(role: str = "adult", *, writes: bool = True) -> Context:
    return Context(uuid4(), Actor("resident", role), allow_writes=writes)


class OriginTests(unittest.TestCase):
    def test_an_origin_is_kept_only_when_it_names_a_place(self):
        now = datetime.now(timezone.utc)
        kept = NewJob(kind="timer", message="Tea", due_at=now, idempotency_key=uuid4(),
                      origin_satellite=" assist_satellite.office ", origin_area="office")
        self.assertEqual((kept.origin_satellite, kept.origin_area),
                         ("assist_satellite.office", "office"))
        dropped = NewJob(kind="timer", message="Tea", due_at=now, idempotency_key=uuid4(),
                         origin_satellite="device-123", origin_area="Not An Area")
        self.assertEqual((dropped.origin_satellite, dropped.origin_area), (None, None))


class Harness:
    """The five reminder tools over a fake store, a fake queue and a settings row."""

    def __init__(self, *, person=MISSING, queue: FakeQueue | None = None,
                 origin_satellite: str | None = None, origin_area: str | None = None) -> None:
        self.store = FakeScheduleStore()
        self.queue = queue if queue is not None else FakeQueue()
        self.person = profile() if person is MISSING else person
        self.owner = "resident"
        self.registry = Registry(reminder_tools(
            self.store, owner=self.owner, queue=self.queue,
            settings=loading(self.person), turn=uuid4(),
            origin_satellite=origin_satellite, origin_area=origin_area,
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def invoke(self, tool: str, arguments: dict | None = None, *,
                     context: Context | None = None) -> Decision:
        return await self.executor.invoke(tool, arguments or {}, context or adult(), Budget())

    def confirming(self) -> list[str | None]:
        """Ask for confirmation as a spoken turn does, keeping the label it was given."""
        labels: list[str | None] = []

        def request(tool: str, arguments: dict, context: Context, fingerprint: str,
                    label: str | None = None) -> str:
            labels.append(label)
            return f"Delete {label}? Say yes, delete it, within 45 seconds." if label else "Delete it?"

        self.executor.request_confirmation = request
        return labels

    async def schedule(self, *, person_key: str | None = None, **overrides) -> Schedule:
        """Put one reminder straight into the store, as an earlier turn would have."""
        drafts = {
            "person_key": person_key or self.owner, "kind": "reminder", "title": BINS,
            "message": BINS, "dtstart": datetime.now(timezone.utc) + timedelta(hours=1),
            "timezone": "Europe/Copenhagen", "created_by": "voice",
        }
        return await self.store.create(NewSchedule(**{**drafts, **overrides}))


class CreateTests(unittest.IsolatedAsyncioTestCase):
    async def test_tomorrow_morning_creates_eight_in_the_persons_timezone(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.create", {"text": BINS, "when": "tomorrow morning"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.target, "resident")
        draft, = harness.store.created
        expected = tomorrow_morning(before)
        self.assertEqual(draft.dtstart, expected)
        self.assertEqual((draft.kind, draft.created_by), ("reminder", "voice"))
        self.assertEqual((draft.title, draft.message), (BINS, BINS))
        self.assertEqual(draft.timezone, "Europe/Copenhagen")
        self.assertIsNone(draft.rrule)
        self.assertIsNone(draft.channel)
        self.assertEqual(decision.data["when"], "tomorrow at 08:00")
        self.assertEqual(decision.data["when_iso"], expected.astimezone(timezone.utc).isoformat())
        self.assertIn("Reminder set tomorrow at 08:00.", decision.data["echo"])
        stored = harness.store.rows[decision.data["schedule_id"]]
        self.assertEqual(stored.next_run_at, expected.astimezone(timezone.utc))

    async def test_every_thursday_morning_is_a_weekly_rule(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.create", {
            "text": "change the litterbox", "when": "thursday", "repeat": "every Thursday morning",
        })
        self.assertEqual(decision.status, "applied")
        draft, = harness.store.created
        thursday = next_thursday(before)
        self.assertEqual(draft.rrule, "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0")
        self.assertEqual(draft.dtstart, thursday)
        stored = harness.store.rows[decision.data["schedule_id"]]
        self.assertEqual(stored.next_run_at, thursday.astimezone(timezone.utc))
        self.assertEqual(decision.data["repeats"], "every Thursday at 08:00")
        self.assertEqual(decision.data["rrule"], "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0")
        self.assertTrue(decision.data["echo"].endswith(
            "repeating every Thursday at 08:00."), decision.data["echo"])

    async def test_in_twenty_minutes_is_a_one_shot_about_twenty_minutes_out(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.create", {"text": BINS, "when": "in 20 minutes"})
        after = datetime.now(timezone.utc)
        self.assertEqual(decision.status, "applied")
        draft, = harness.store.created
        self.assertIsNone(draft.rrule)
        self.assertGreaterEqual(draft.dtstart, before + timedelta(minutes=20))
        self.assertLessEqual(draft.dtstart, after + timedelta(minutes=20))
        self.assertEqual(decision.data["when"], "in 20 minutes")
        stored = harness.store.rows[decision.data["schedule_id"]]
        self.assertEqual(stored.next_run_at, draft.dtstart.astimezone(timezone.utc))

    async def test_the_old_message_and_duration_arguments_still_work(self):
        harness = Harness()
        before = datetime.now(timezone.utc)
        decision = await harness.invoke(
            "reminders.create", {"message": BINS, "duration_seconds": 300},
        )
        after = datetime.now(timezone.utc)
        self.assertEqual(decision.status, "applied")
        draft, = harness.store.created
        self.assertEqual((draft.title, draft.message), (BINS, BINS))
        self.assertGreaterEqual(draft.dtstart, before + timedelta(seconds=300))
        self.assertLessEqual(draft.dtstart, after + timedelta(seconds=300))
        self.assertEqual(decision.data["when"], "in 5 minutes")

    async def test_a_long_text_is_cut_to_eighty_characters_for_the_title(self):
        harness = Harness()
        text = "a" * 70 + " " + "b" * 70
        await harness.invoke("reminders.create", {"text": text, "when": "in 2 hours"})
        draft, = harness.store.created
        self.assertEqual(draft.title, text[:80])
        self.assertEqual(draft.message, text)

    async def test_the_speaker_that_asked_is_kept_for_playback(self):
        harness = Harness(origin_satellite="assist_satellite.office", origin_area="office")
        await harness.invoke("reminders.create", {"text": BINS, "when": "in 2 hours"})
        draft, = harness.store.created
        self.assertEqual((draft.origin_satellite, draft.area_id),
                         ("assist_satellite.office", "office"))

    async def test_a_console_turn_keeps_no_playback_origin(self):
        harness = Harness()
        await harness.invoke("reminders.create", {"text": BINS, "when": "in 2 hours"})
        draft, = harness.store.created
        self.assertEqual((draft.origin_satellite, draft.area_id), (None, None))

    async def test_the_channel_is_stored_and_only_known_channels_are_accepted(self):
        harness = Harness()
        applied = await harness.invoke(
            "reminders.create", {"text": BINS, "when": "in 2 hours", "channel": "speaker"},
        )
        self.assertEqual(applied.status, "applied")
        self.assertEqual(harness.store.created[0].channel, "speaker")
        refused = await harness.invoke(
            "reminders.create", {"text": BINS, "when": "in 2 hours", "channel": "email"},
        )
        self.assertEqual((refused.status, refused.reason), ("denied", "invalid_arguments"))
        self.assertEqual(len(harness.store.created), 1)

    async def test_the_persons_own_morning_time_and_zone_are_used(self):
        harness = Harness(person=SimpleNamespace(
            timezone="Europe/Copenhagen", language="da", preferences={"morning_time": "07:30"},
            channels=(),
        ))
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.create", {"text": BINS, "when": "tomorrow morning"})
        draft, = harness.store.created
        self.assertEqual(draft.dtstart, tomorrow_morning(before).replace(hour=7, minute=30))
        self.assertEqual(decision.data["when"], "tomorrow at 07:30")

    async def test_a_missing_person_row_falls_back_to_utc_and_no_preferences(self):
        harness = Harness(person=None)
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.create", {"text": BINS, "when": "tomorrow morning"})
        self.assertEqual(decision.status, "applied")
        draft, = harness.store.created
        self.assertEqual(draft.timezone, "UTC")
        expected = datetime.combine(before.date() + timedelta(days=1), time(8, 0),
                                    tzinfo=timezone.utc)
        self.assertEqual(draft.dtstart, expected)

    async def test_a_raw_rrule_is_taken_as_it_was_written(self):
        harness = Harness()
        start = next_thursday(datetime.now(timezone.utc))
        decision = await harness.invoke("reminders.create", {
            "text": BINS, "when": start.isoformat(), "repeat": "FREQ=WEEKLY;BYDAY=TH",
        })
        self.assertEqual(decision.status, "applied")
        draft, = harness.store.created
        self.assertEqual(draft.rrule, "FREQ=WEEKLY;BYDAY=TH")
        stored = harness.store.rows[decision.data["schedule_id"]]
        self.assertEqual(stored.next_run_at, start.astimezone(timezone.utc))

    async def test_unusable_arguments_are_refused_before_anything_is_created(self):
        harness = Harness()
        for arguments in (
            {"when": "tomorrow morning"},
            {"text": "   ", "when": "tomorrow morning"},
            {"text": BINS},
            {"text": BINS, "duration_seconds": 59},
            {"text": BINS, "duration_seconds": 604801},
            {"text": BINS, "when": "sometime soon"},
            {"text": BINS, "when": "tomorrow", "repeat": "whenever"},
            {"text": BINS, "when": "tomorrow", "owner": "someone-else"},
        ):
            decision = await harness.invoke("reminders.create", arguments)
            self.assertEqual(
                (decision.status, decision.reason), ("denied", "invalid_arguments"), arguments,
            )
        self.assertEqual(harness.store.created, [])

    async def test_writes_stay_closed_without_an_explicit_allow(self):
        harness = Harness()
        arguments = {"text": BINS, "when": "in 20 minutes"}
        denied = await harness.invoke("reminders.create", arguments, context=adult(writes=False))
        self.assertEqual((denied.status, denied.reason), ("denied", "writes_disabled"))
        anonymous = await harness.invoke(
            "reminders.create", arguments,
            context=Context(uuid4(), Actor(None, "anonymous"), allow_writes=True),
        )
        self.assertEqual((anonymous.status, anonymous.reason), ("denied", "identity_required"))
        self.assertEqual(harness.store.created, [])

    async def test_a_child_may_schedule_when_writes_are_allowed(self):
        harness = Harness()
        decision = await harness.invoke(
            "reminders.create", {"text": "feed the cat", "when": "in 10 minutes"}, context=adult("child"),
        )
        self.assertEqual(decision.status, "applied")
        self.assertEqual(len(harness.store.created), 1)

    async def test_the_same_request_twice_in_one_turn_is_a_duplicate(self):
        harness = Harness()
        context = adult()
        arguments = {"text": BINS, "when": "in 20 minutes"}
        first = await harness.invoke("reminders.create", arguments, context=context)
        second = await harness.invoke("reminders.create", arguments, context=context)
        self.assertEqual(first.status, "applied")
        self.assertEqual((second.status, second.reason), ("duplicate", "applied"))
        self.assertEqual(len(harness.store.created), 1)


class ListTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = Harness()
        now = datetime.now(timezone.utc).astimezone(COPENHAGEN)
        self.late_today = now.replace(hour=23, minute=59, second=0, microsecond=0)
        self.in_two_days = self.late_today + timedelta(days=2)
        self.in_three_days = self.late_today + timedelta(days=3)
        self.next_month = self.late_today + timedelta(days=30)
        self.today = await self.harness.schedule(
            title="Bins", message=BINS, dtstart=self.late_today)
        self.weekly = await self.harness.schedule(
            title="Litterbox", message="Change the litterbox", dtstart=self.in_two_days,
            rrule="FREQ=DAILY")
        self.later = await self.harness.schedule(
            title="Dentist", message=DENTIST, dtstart=self.in_three_days)
        self.beyond = await self.harness.schedule(
            title="Passport renewal", message="Renew the passport", dtstart=self.next_month)
        self.closed = await self.harness.schedule(
            title="Old bins", message="An old bins reminder", dtstart=self.in_two_days)
        await self.harness.store.set_enabled(self.closed.id, False)

    def ids(self, decision: Decision) -> list[int]:
        return [entry["id"] for entry in decision.data["reminders"]]

    async def test_today_is_the_local_calendar_day(self):
        decision = await self.harness.invoke("reminders.list", {"range": "today"})
        self.assertEqual(decision.status, "read")
        self.assertEqual(self.ids(decision), [self.today.id])
        entry, = decision.data["reminders"]
        self.assertEqual(entry["next_run_at"], self.late_today.isoformat())
        self.assertEqual(entry["when"], "today at 23:59")
        self.assertEqual((entry["title"], entry["message"]), ("Bins", BINS))
        self.assertIsNone(entry["rrule"])
        self.assertIsNone(entry["repeats"])
        self.assertIs(entry["enabled"], True)
        self.assertEqual(decision.data["timezone"], "Europe/Copenhagen")

    async def test_upcoming_is_the_next_seven_days_and_is_the_default(self):
        decision = await self.harness.invoke("reminders.list")
        self.assertEqual(decision.data["range"], "upcoming")
        self.assertEqual(self.ids(decision), [self.today.id, self.weekly.id, self.later.id])
        self.assertEqual(decision.data["count"], 3)

    async def test_a_due_reminder_stays_in_upcoming(self):
        overdue = await self.harness.schedule(
            title="Overdue", message="Missed it", dtstart=self.late_today - timedelta(days=2))
        decision = await self.harness.invoke("reminders.list", {"range": "upcoming"})
        self.assertIn(overdue.id, self.ids(decision))

    async def test_recurring_lists_only_the_repeating_reminders(self):
        decision = await self.harness.invoke("reminders.list", {"range": "recurring"})
        self.assertEqual(self.ids(decision), [self.weekly.id])
        entry, = decision.data["reminders"]
        self.assertEqual(entry["rrule"], "FREQ=DAILY")
        self.assertEqual(entry["repeats"], "every day")

    async def test_all_keeps_the_cancelled_reminders_visible(self):
        decision = await self.harness.invoke("reminders.list", {"range": "all"})
        self.assertEqual(set(self.ids(decision)),
                         {self.today.id, self.weekly.id, self.later.id, self.beyond.id, self.closed.id})
        closed = next(entry for entry in decision.data["reminders"] if entry["id"] == self.closed.id)
        self.assertIs(closed["enabled"], False)

    async def test_an_unknown_range_is_refused(self):
        decision = await self.harness.invoke("reminders.list", {"range": "eventually"})
        self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"))

    async def test_listing_is_a_read_and_needs_no_write_permission(self):
        harness = Harness()
        await harness.schedule()
        decision = await harness.invoke("reminders.list", context=adult(writes=False))
        self.assertEqual(decision.status, "read")


class CancelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = Harness()
        self.bins = await self.harness.schedule(title="Take the bins out", message=BINS)
        self.dentist = await self.harness.schedule(title="Dentist", message=DENTIST)

    async def test_words_from_the_reminder_find_it_whatever_the_case(self):
        decision = await self.harness.invoke("reminders.cancel", {"match": "BINS"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["outcome"], "cancelled")
        self.assertEqual(decision.data["schedule_id"], self.bins.id)
        self.assertIn("Take the bins out", decision.data["echo"])
        self.assertFalse(self.harness.store.rows[self.bins.id].enabled)
        self.assertTrue(self.harness.store.rows[self.dentist.id].enabled)

    async def test_an_id_cancels_exactly_that_reminder(self):
        decision = await self.harness.invoke("reminders.cancel", {"id": self.dentist.id})
        self.assertEqual(decision.data["outcome"], "cancelled")
        self.assertFalse(self.harness.store.rows[self.dentist.id].enabled)
        self.assertTrue(self.harness.store.rows[self.bins.id].enabled)

    async def test_two_matches_are_reported_with_their_ids(self):
        again = await self.harness.schedule(title="Bins again", message="Take the bins out twice")
        decision = await self.harness.invoke("reminders.cancel", {"match": "bins"})
        self.assertEqual(decision.data["outcome"], "ambiguous")
        self.assertIs(decision.verified, False)
        self.assertEqual({candidate["schedule_id"] for candidate in decision.data["candidates"]},
                         {self.bins.id, again.id})
        self.assertTrue(self.harness.store.rows[self.bins.id].enabled)

    async def test_no_match_says_so_and_cancels_nothing(self):
        decision = await self.harness.invoke("reminders.cancel", {"match": "hoover"})
        self.assertEqual(decision.data["outcome"], "not_found")
        self.assertIs(decision.verified, False)
        self.assertTrue(all(row.enabled for row in self.harness.store.rows.values()))

    async def test_another_persons_reminder_is_never_matched_or_named(self):
        elsewhere = await self.harness.schedule(person_key="neighbour", title="Bins next door")
        by_words = await self.harness.invoke("reminders.cancel", {"match": "next door"})
        self.assertEqual(by_words.data["outcome"], "not_found")
        by_id = await self.harness.invoke("reminders.cancel", {"id": elsewhere.id})
        self.assertEqual(by_id.data["outcome"], "not_found")
        self.assertTrue(self.harness.store.rows[elsewhere.id].enabled)

    async def test_a_calendar_alarm_of_the_same_id_is_not_a_reminder(self):
        alarm = await self.harness.schedule(kind="calendar_alarm", title="Wake up")
        decision = await self.harness.invoke("reminders.cancel", {"id": alarm.id})
        self.assertEqual(decision.data["outcome"], "not_found")
        self.assertTrue(self.harness.store.rows[alarm.id].enabled)

    async def test_a_reminder_needs_naming_or_saying_which(self):
        decision = await self.harness.invoke("reminders.cancel", {})
        self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"))

    async def test_the_confirmation_names_the_reminder_rather_than_its_id(self):
        alarm = await self.harness.schedule(kind="calendar_alarm", title="Change the litterbox",
                                            external_uid="biflok-abc@biflok", enabled=False)
        labels = self.harness.confirming()
        refused = await self.harness.invoke("reminders.cancel", {"id": alarm.id})
        self.assertEqual(refused.reason, "confirmation_required")
        self.assertEqual(labels, ['the reminder "Change the litterbox" and its calendar event'])
        self.assertNotIn(str(alarm.id), labels[0])

    async def test_a_plain_reminder_names_only_itself(self):
        bins = await self.harness.schedule(title="Take the bins out", message="Take the bins out")
        label = self.harness.registry.tools["reminders.cancel"].confirmation_label
        self.assertEqual(await label(ReminderCancelArguments(id=bins.id)), 'the reminder "Take the bins out"')

    async def test_a_reminder_that_cannot_be_named_has_no_label(self):
        label = self.harness.registry.tools["reminders.cancel"].confirmation_label
        self.assertIsNone(await label(ReminderCancelArguments(id=999)))


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = Harness()
        self.bins = await self.harness.schedule(title="Take the bins out", message=BINS)

    async def test_a_new_time_moves_the_next_run(self):
        before = datetime.now(timezone.utc)
        decision = await self.harness.invoke(
            "reminders.update", {"match": "bins", "when": "in 30 minutes"})
        after = datetime.now(timezone.utc)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["schedule_id"], self.bins.id)
        stored = self.harness.store.rows[self.bins.id]
        self.assertGreaterEqual(stored.next_run_at, before + timedelta(minutes=30))
        self.assertLessEqual(stored.next_run_at, after + timedelta(minutes=30))
        self.assertEqual(stored.dtstart, stored.next_run_at)
        self.assertEqual(decision.data["when_iso"], stored.next_run_at.isoformat())

    async def test_a_new_repetition_turns_it_into_a_weekly_reminder(self):
        before = datetime.now(timezone.utc)
        decision = await self.harness.invoke("reminders.update", {
            "id": self.bins.id, "when": "thursday", "repeat": "every Thursday morning",
        })
        thursday = next_thursday(before)
        stored = self.harness.store.rows[self.bins.id]
        self.assertEqual((stored.rrule, stored.next_run_at),
                         ("FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0", thursday.astimezone(timezone.utc)))
        self.assertEqual(decision.data["repeats"], "every Thursday at 08:00")
        self.assertIn("repeating every Thursday at 08:00", decision.data["echo"])

    async def test_new_words_change_the_title_and_the_message_only(self):
        was = self.harness.store.rows[self.bins.id].next_run_at
        decision = await self.harness.invoke(
            "reminders.update", {"match": "take the bins", "text": "put the bins back"})
        stored = self.harness.store.rows[self.bins.id]
        self.assertEqual((stored.title, stored.message), ("put the bins back", "put the bins back"))
        self.assertEqual(stored.next_run_at, was)
        self.assertIn("put the bins back is now due", decision.data["echo"])

    async def test_an_update_needs_something_to_change(self):
        decision = await self.harness.invoke("reminders.update", {"id": self.bins.id})
        self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"))

    async def test_two_matches_are_reported_rather_than_guessed(self):
        await self.harness.schedule(title="Bins again", message="Take the bins out twice")
        was = {row.id: row.next_run_at for row in self.harness.store.rows.values()}
        decision = await self.harness.invoke(
            "reminders.update", {"match": "bins", "when": "in 30 minutes"})
        self.assertEqual(decision.data["outcome"], "ambiguous")
        self.assertEqual(len(decision.data["candidates"]), 2)
        self.assertEqual({row.id: row.next_run_at for row in self.harness.store.rows.values()}, was)

    async def test_a_cancelled_reminder_is_not_updated(self):
        await self.harness.store.set_enabled(self.bins.id, False)
        decision = await self.harness.invoke(
            "reminders.update", {"id": self.bins.id, "when": "in 30 minutes"})
        self.assertEqual(decision.data["outcome"], "not_found")


class SnoozeTests(unittest.IsolatedAsyncioTestCase):
    async def test_snooze_puts_the_last_delivered_reminder_ten_minutes_out(self):
        queue = FakeQueue(delivered())
        harness = Harness(queue=queue)
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.snooze", {})
        after = datetime.now(timezone.utc)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["minutes"], 10)
        request, = queue.requests
        self.assertEqual((request.kind, request.message), ("reminder", BINS))
        self.assertGreaterEqual(request.due_at, before + timedelta(minutes=9))
        self.assertLessEqual(request.due_at, after + timedelta(minutes=10))
        self.assertEqual(decision.data["due_at"], request.due_at.astimezone(COPENHAGEN).isoformat())
        self.assertEqual(decision.data["outcome"], "snoozed")

    async def test_saying_how_long_wins_over_the_default(self):
        queue = FakeQueue(delivered())
        harness = Harness(queue=queue)
        before = datetime.now(timezone.utc)
        decision = await harness.invoke("reminders.snooze", {"minutes": 45})
        request, = queue.requests
        self.assertEqual(decision.data["minutes"], 45)
        self.assertGreaterEqual(request.due_at, before + timedelta(minutes=44))
        self.assertLessEqual(request.due_at, before + timedelta(minutes=45))

    async def test_a_repeated_snooze_in_the_same_turn_makes_one_job(self):
        queue = FakeQueue(delivered())
        harness = Harness(queue=queue)
        handler = harness.registry.tools["reminders.snooze"].handler
        first = await handler(ReminderSnoozeArguments(minutes=10))
        second = await handler(ReminderSnoozeArguments())
        self.assertEqual(len(queue.jobs), 1)
        self.assertEqual(second.data["job_id"], first.data["job_id"])
        self.assertEqual(second.data["due_at"], first.data["due_at"])
        self.assertEqual((first.data["outcome"], second.data["outcome"]),
                         ("snoozed", "already_snoozed"))

    async def test_one_snooze_a_turn_however_it_is_asked_for(self):
        queue = FakeQueue(delivered())
        harness = Harness(queue=queue)
        context = adult()
        first = await harness.invoke("reminders.snooze", {}, context=context)
        second = await harness.invoke("reminders.snooze", {"minutes": 10}, context=context)
        self.assertEqual((first.status, second.status), ("applied", "duplicate"))
        self.assertEqual(len(queue.jobs), 1)

    async def test_snooze_minutes_are_bounded(self):
        harness = Harness(queue=FakeQueue(delivered()))
        for minutes in (0, 1441):
            decision = await harness.invoke("reminders.snooze", {"minutes": minutes})
            self.assertEqual(
                (decision.status, decision.reason), ("denied", "invalid_arguments"), minutes,
            )
        self.assertEqual(harness.queue.requests, [])

    async def test_nothing_delivered_leaves_nothing_to_snooze(self):
        harness = Harness()
        decision = await harness.invoke("reminders.snooze", {})
        self.assertEqual(decision.data["outcome"], "no_delivered_reminder")
        self.assertIs(decision.verified, False)
        self.assertEqual(harness.queue.requests, [])

    async def test_snoozing_is_a_write(self):
        harness = Harness(queue=FakeQueue(delivered()))
        denied = await harness.invoke("reminders.snooze", {}, context=adult(writes=False))
        self.assertEqual((denied.status, denied.reason), ("denied", "writes_disabled"))
        self.assertEqual(harness.queue.requests, [])


class TargetRuleTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_context_target_cannot_also_be_an_argument(self):
        harness = Harness()
        tool = harness.registry.tools["reminders.create"]
        with self.assertRaises(ValueError):
            Registry([Tool(tool.id, tool.description, tool.arguments, tool.handler, "write",
                           target_field="text", target_source="context")])

    async def test_a_write_still_needs_a_target_or_a_context_source(self):
        harness = Harness()
        tool = harness.registry.tools["reminders.create"]
        with self.assertRaises(ValueError):
            Registry([Tool("bad.write", "No target", tool.arguments, tool.handler, "write")])

    async def test_the_five_speaking_tools_carry_the_expected_access(self):
        harness = Harness()
        access = {tool_id: tool.access for tool_id, tool in harness.registry.tools.items()}
        self.assertEqual(access, {
            "reminders.create": "write", "reminders.list": "read", "reminders.cancel": "write",
            "reminders.update": "write", "reminders.snooze": "write",
        })


class WiringTests(unittest.TestCase):
    def state(self, adults: set[str]) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            settings=Settings(
                api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                tool_adults=frozenset(adults),
            ),
        )

    def test_a_registered_adult_is_offered_the_reminder_and_timer_tools(self):
        turn = Turn(text="remind me", user_id="ha-user-1")
        turn._principal = Principal("resident", "verified", "ha_user", kind="adult")
        registry = pipeline.turn_registry(self.state(set()), turn)
        self.assertTrue({
            "reminders.create", "reminders.list", "reminders.cancel", "reminders.update",
            "reminders.snooze", "timers.start", "timers.list", "timers.cancel",
        } <= registry.tools.keys())

    def test_a_mapped_person_owns_the_job(self):
        state = self.state({"ha-user-1"})
        turn = Turn(text="remind me", user_id="ha-user-1")
        turn._principal = Principal("resident", "recognized", "speaker_id", kind="adult")
        self.assertEqual(pipeline.scheduling_owner(state, turn), "resident")

    def test_an_unlisted_speaker_gets_no_scheduling_tool(self):
        state = self.state(set())
        state.router.catalog.people["ha-user-2"] = "resident"
        registry = pipeline.turn_registry(state, Turn(text="remind me", user_id="ha-user-2"))
        for tool_id in ("reminders.create", "reminders.list", "reminders.cancel",
                        "reminders.update", "reminders.snooze",
                        "timers.start", "timers.list", "timers.cancel"):
            self.assertNotIn(tool_id, registry.tools)
        self.assertIsNone(pipeline.scheduling_owner(state, Turn(text="x", user_id="ha-user-2")))

    def test_turns_980_985_a_voice_at_a_speaker_has_the_rooms_timers(self):
        state = self.state(set())
        state.db = object()
        for principal in (Principal(None, "probable", "sticky_satellite", shared=True),
                          Principal("hugo", "probable", "said_name", kind="adult")):
            turn = Turn(text="how much time left on the timer?", satellite_id="assist_satellite.kitchen")
            turn._principal = principal
            registry = pipeline.turn_registry(state, turn)
            self.assertTrue({"timers.start", "timers.list", "timers.cancel"} <= registry.tools.keys())
            self.assertNotIn("reminders.create", registry.tools)
            self.assertTrue(all(registry.tools[tool].house_control
                                for tool in ("timers.start", "timers.list", "timers.cancel")))
            self.assertEqual(pipeline.room_timer_owner(turn), "household:assist_satellite.kitchen")

    def test_turns_1741_1742_a_guest_or_a_half_recognised_child_has_the_rooms_timers(self):
        state = self.state(set())
        state.db = object()
        satellite = "assist_satellite.kitchen_speaker_assist_satellite"
        for principal in (Principal("lily", "probable", "speaker_id", kind="child", shared=True),
                          Principal(None, "household", "satellite", ("no mapped identity",), shared=True),
                          Principal("visitor", "recognized", "speaker_id", kind="guest", shared=True),
                          Principal(None, "unknown", "none", shared=True)):
            with self.subTest(principal=principal):
                turn = Turn(text="I'm a guest. Please set a timer for 10 minutes.", satellite_id=satellite)
                turn._principal = principal
                registry = pipeline.turn_registry(state, turn)
                self.assertTrue({"timers.start", "timers.list", "timers.cancel"} <= registry.tools.keys())
                self.assertNotIn("reminders.create", registry.tools)
                self.assertEqual(pipeline.room_timer_owner(turn), f"household:{satellite}")

    def test_a_room_voice_without_a_speaker_gets_no_room_timers(self):
        state = self.state(set())
        state.db = object()
        turn = Turn(text="how much time left on the timer?")
        turn._principal = Principal(None, "probable", "sticky_satellite", shared=True)
        self.assertNotIn("timers.list", pipeline.turn_registry(state, turn).tools)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ScheduleStoreDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """The tools speak to the real ScheduleStore and the person's real settings row."""

    async def asyncSetUp(self):
        self.owner = f"reminder-fixture-{uuid4()}"
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'reminder-fixture-%'"))
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Reminder fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": self.owner})
        self.state = SimpleNamespace(db=self.engine)
        self.registry = Registry(reminder_tools(
            ScheduleStore(self.engine), owner=self.owner, queue=JobQueue(self.engine),
            settings=lambda: identity.person_settings(self.state, self.owner), turn=uuid4(),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": self.owner})

    async def invoke(self, tool: str, arguments: dict) -> Decision:
        return await self.executor.invoke(
            tool, arguments, Context(uuid4(), Actor(self.owner, "adult"), allow_writes=True), Budget(),
        )

    async def test_a_reminder_is_stored_listed_moved_and_cancelled(self):
        before = datetime.now(timezone.utc)
        created = await self.invoke("reminders.create", {"text": BINS, "when": "tomorrow morning"})
        self.assertEqual(created.status, "applied")
        expected = tomorrow_morning(before).astimezone(timezone.utc)
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT kind, title, message, rrule, dtstart, timezone, next_run_at, channel,
                    enabled, created_by, source_turn_id
                FROM schedules WHERE id = :id
            """), {"id": created.data["schedule_id"]})).mappings().one()
        self.assertEqual((row["kind"], row["title"], row["message"]), ("reminder", BINS, BINS))
        self.assertEqual((row["rrule"], row["timezone"], row["channel"]), (None, "Europe/Copenhagen", None))
        self.assertEqual((row["dtstart"], row["next_run_at"]), (expected, expected))
        self.assertEqual((row["enabled"], row["created_by"]), (True, "voice"))
        self.assertIsNone(row["source_turn_id"])

        row_id = created.data["schedule_id"]
        listed = await self.invoke("reminders.list", {"range": "upcoming"})
        self.assertEqual([entry["id"] for entry in listed.data["reminders"]], [row_id])
        self.assertEqual(listed.data["reminders"][0]["next_run_at"],
                         expected.astimezone(COPENHAGEN).isoformat())

        moved = await self.invoke("reminders.update", {"id": row_id, "when": "in 40 minutes"})
        self.assertEqual(moved.status, "applied")
        self.assertIsNone(moved.data["rrule"])
        self.assertIsNone(moved.data["repeats"])
        self.assertIsNotNone(moved.data["when_iso"])

        cancelled = await self.invoke("reminders.cancel", {"match": BINS})
        self.assertEqual(cancelled.data["outcome"], "cancelled")
        async with self.engine.connect() as connection:
            enabled = await connection.scalar(
                text("SELECT enabled FROM schedules WHERE id = :id"), {"id": row_id},
            )
        self.assertIs(enabled, False)
        self.assertEqual((await self.invoke("reminders.list", {"range": "upcoming"})).data["count"], 0)
