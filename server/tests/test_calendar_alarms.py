"""A reminder the person keeps on their calendar: one event, one mirrored row, no job.

A9 of the personal-assistant plan. A phrase that says calendar becomes a CalDAV event with
its RRULE and VALARM instead of a Biflok schedule, and the schedule row that mirrors it is
kept switched off so the worker cannot fire a second reminder. The store here is the real
``ScheduleStore`` and the real ``JobQueue`` on the disposable database; only the calendar
server is fake, and it is an ``httpx.MockTransport`` that records what it was sent.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import caldav, identity
from biflok.accounts import AccountStore, NewAccount
from biflok.db import database_url
from biflok.jobs import JobQueue
from biflok.schedules import ScheduleStore, expand_due
from biflok.settings_store import SecretBox
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context, action_key
from biflok.tools.registry import Registry
from biflok.tools.scheduling import reminder_tools

CALENDAR = "https://cloud.example/remote.php/dav/calendars/me/personal"
SECRET = "fixture-calendar-password"
COPENHAGEN = ZoneInfo("Europe/Copenhagen")
THURSDAY_RULE = "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0"
LITTERBOX = "Change the litterbox"
SAID = "Create a repeating calendar reminder every Thursday morning to change the litterbox"


class Fake:
    """A CalDAV server that records what it was sent and answers as told."""

    def __init__(self, status: int = 201) -> None:
        self.requests: list[httpx.Request] = []
        self.status = status

    @property
    def methods(self) -> list[str]:
        return [request.method for request in self.requests]

    def bodies(self, method: str) -> list[str]:
        return [request.content.decode() for request in self.requests if request.method == method]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if request.method == "PROPFIND":
                return httpx.Response(207, text=(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop>'
                    '<d:getetag>"1-etag"</d:getetag></d:prop>'
                    "<d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
                    "</d:response></d:multistatus>"
                ))
            return httpx.Response(self.status)

        return httpx.MockTransport(handle)


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test",
                     "requires the disposable test database")
class CalendarAlarmTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = f"calendar-alarm-fixture-{uuid4()}"
        self.quiet = f"calendar-alarm-fixture-{uuid4()}"
        self.key = Fernet.generate_key().decode()
        self.box = SecretBox(self.key)
        self.engine = create_async_engine(database_url())
        self.accounts = AccountStore(self.engine, self.box)
        self.store = ScheduleStore(self.engine)
        self.queue = JobQueue(self.engine)
        self.fake = Fake()
        self.words = SAID
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'calendar-alarm-fixture-%'"))
            for key in (self.owner, self.quiet):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Calendar alarm fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})
        await self.accounts.create(NewAccount(
            person_key=self.owner, kind="caldav", label="Nextcloud",
            config={"url": CALENDAR, "username": "me"}, secret=SECRET,
        ))
        self.state = SimpleNamespace(db=self.engine)
        self.registry = self.registry_for(self.owner)
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    def registry_for(self, owner: str) -> Registry:
        """The reminder tools for one person over their real accounts and schedules."""
        return Registry(reminder_tools(
            ScheduleStore(self.engine), owner=owner, queue=JobQueue(self.engine),
            settings=lambda: identity.person_settings(self.state, owner), turn=uuid4(),
            calendar=caldav.calendar_for(self.engine, self.box, owner,
                                         transport=self.fake.transport()),
            spoken=lambda: self.words,
        ))

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM jobs WHERE owner = ANY(CAST(:keys AS text[]))"),
                {"keys": [self.owner, self.quiet]})
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                {"keys": [self.owner, self.quiet]})

    async def invoke(self, tool: str, arguments: dict, *, owner: str | None = None, approved: bool = False
                     ) -> object:
        executor = self.executor if owner is None else Executor(
            self.registry_for(owner), MemoryLedger(), Approvals(b"fixture-key"))
        context = Context(uuid4(), Actor(owner or self.owner, "adult"), allow_writes=True)
        if approved:
            payload = executor.registry.tools[tool].arguments.model_validate(arguments).model_dump(mode="json")
            token = executor.approvals.issue(action_key(context, tool, payload))
            context = replace(context, confirmation=token)
        return await executor.invoke(tool, arguments, context, Budget())

    async def rows(self, owner: str | None = None):
        return await self.store.list(owner or self.owner, limit=50)

    async def jobs(self, owner: str | None = None):
        return await self.queue.list(owner or self.owner, before=2**63 - 1, limit=50)

    async def test_the_litterbox_becomes_a_weekly_event_with_an_alarm_and_no_job(self):
        decision = await self.invoke("reminders.create", {
            "text": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
        })
        self.assertEqual(decision.status, "applied")
        self.assertIs(decision.verified, True)
        self.assertRegex(decision.data["event_uid"], r"^biflok-[0-9a-f-]{36}@biflok$")
        self.assertEqual(decision.data["outcome"], "created")
        self.assertIs(decision.data["calendar"], True)
        self.assertIn("with an alarm 10 minutes before", decision.data["echo"])

        self.assertEqual(self.fake.methods, ["PUT"])
        request = self.fake.requests[0]
        self.assertTrue(request.url.path.endswith(f"/{decision.data['event_uid']}.ics"))
        self.assertEqual(request.headers["If-None-Match"], "*")
        written, = self.fake.bodies("PUT")
        self.assertIn(f"RRULE:{THURSDAY_RULE}\r\n", written)
        self.assertIn("BEGIN:VALARM\r\n", written)
        self.assertIn("ACTION:DISPLAY\r\n", written)
        self.assertIn("TRIGGER:-PT10M\r\n", written)
        self.assertIn(f"SUMMARY:{LITTERBOX}\r\n", written)

        row, = await self.rows()
        self.assertEqual((row.kind, row.title, row.message), ("calendar_alarm", LITTERBOX, LITTERBOX))
        self.assertEqual(row.rrule, THURSDAY_RULE)
        self.assertEqual(row.external_uid, decision.data["event_uid"])
        self.assertEqual(row.timezone, "Europe/Copenhagen")
        self.assertFalse(row.enabled)
        self.assertEqual(row.dtstart.astimezone(COPENHAGEN).strftime("%A %H:%M"), "Thursday 08:00")
        self.assertEqual(row.next_run_at, row.dtstart)

        # The worker must not also fire a reminder for the same request.
        await expand_due(self.engine, datetime.now(timezone.utc) + timedelta(days=1))
        await expand_due(self.engine, row.next_run_at + timedelta(minutes=1))
        self.assertEqual(await self.jobs(), [])
        self.assertEqual(await self.jobs(self.quiet), [])

    async def test_the_calendar_reminder_is_listed_with_the_event_it_mirrors(self):
        created = await self.invoke("reminders.create", {
            "text": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
        })
        decision = await self.invoke("reminders.list", {})
        self.assertEqual(decision.status, "read")
        entry, = decision.data["reminders"]
        self.assertEqual((entry["kind"], entry["external_uid"], entry["rrule"]),
                         ("calendar_alarm", created.data["event_uid"], THURSDAY_RULE))
        self.assertEqual((entry["repeats"], entry["enabled"]), ("every Thursday at 08:00", False))
        # "tomorrow" or "Thursday" depends on the day the suite runs; the moment does not.
        self.assertEqual(datetime.fromisoformat(entry["next_run_at"]).strftime("%A %H:%M"),
                         "Thursday 08:00")
        self.assertIn("at 08:00", entry["when"])

    async def test_cancelling_the_reminder_removes_the_event_from_the_calendar(self):
        created = await self.invoke("reminders.create", {
            "text": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
        })
        arguments = {"id": created.data["schedule_id"]}
        refused = await self.invoke("reminders.cancel", arguments)
        self.assertEqual(refused.reason, "confirmation_required")
        self.assertEqual(self.fake.methods, ["PUT"])
        decision = await self.invoke("reminders.cancel", arguments, approved=True)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["outcome"], "cancelled")
        self.assertTrue(decision.data["event_deleted"])
        self.assertEqual(decision.data["external_uid"], created.data["event_uid"])
        self.assertIn("removed it from the calendar", decision.data["echo"])
        self.assertEqual(self.fake.methods, ["PUT", "PROPFIND", "DELETE"])
        deleted = self.fake.requests[-1]
        self.assertTrue(deleted.url.path.endswith(f"/{created.data['event_uid']}.ics"))
        self.assertEqual(deleted.headers["If-Match"], '"1-etag"')

        row, = await self.rows()
        self.assertIsNone(row.external_uid)
        self.assertFalse(row.enabled)
        self.assertEqual((await self.invoke("reminders.list", {})).data["reminders"], [])

    async def test_without_the_word_calendar_the_reminder_stays_a_reminder(self):
        self.words = "Remind me tomorrow morning to create that VM"
        decision = await self.invoke("reminders.create", {
            "text": "Create the VM", "when": "tomorrow morning",
        })
        self.assertEqual(decision.status, "applied")
        self.assertNotIn("event_uid", decision.data)
        self.assertEqual(self.fake.methods, [])
        row, = await self.rows()
        self.assertEqual((row.kind, row.external_uid), ("reminder", None))
        self.assertTrue(row.enabled)
        await expand_due(self.engine, row.next_run_at)
        self.assertEqual([job.message for job in await self.jobs()], ["Create the VM"])

    async def test_the_model_may_ask_for_the_calendar_in_so_many_words(self):
        self.words = "Remind me on Thursday morning to change the litterbox"
        decision = await self.invoke("reminders.create", {
            "text": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
            "calendar": True,
        })
        self.assertIs(decision.data["calendar"], True)
        self.assertEqual(self.fake.methods, ["PUT"])
        row, = await self.rows()
        self.assertEqual(row.kind, "calendar_alarm")

    async def test_a_calendar_word_with_no_account_keeps_the_plain_reminder(self):
        decision = await self.invoke("reminders.create", {
            "text": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
        }, owner=self.quiet)
        self.assertEqual(decision.status, "applied")
        self.assertNotIn("event_uid", decision.data)
        self.assertEqual(self.fake.methods, [])
        row, = await self.rows(self.quiet)
        self.assertEqual((row.kind, row.external_uid), ("reminder", None))

    async def test_a_calendar_that_refuses_the_event_says_so_and_keeps_no_row(self):
        self.fake.status = 500
        decision = await self.invoke("reminders.create", {
            "text": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
        })
        self.assertEqual(decision.status, "unverified")
        self.assertEqual((decision.data["outcome"], decision.verified), ("calendar_unavailable", False))
        self.assertIn("answered 500", decision.data["message"])
        self.assertEqual(await self.rows(), [])
        self.assertEqual(await self.jobs(), [])

    async def test_cancelling_a_plain_reminder_leaves_the_calendar_alone(self):
        self.words = "Remind me tomorrow morning to create that VM"
        plain = await self.invoke("reminders.create", {
            "text": "Create the VM", "when": "tomorrow morning",
        })
        cancelled = await self.invoke("reminders.cancel", {"id": plain.data["schedule_id"]})
        self.assertEqual(cancelled.data["outcome"], "cancelled")
        self.assertEqual(self.fake.methods, [])
        self.assertFalse((await self.rows())[0].enabled)
