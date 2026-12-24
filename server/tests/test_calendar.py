"""The calendar tools against a fake CalDAV server: reports, writes and refusals.

C3 of the personal-assistant plan. Every request here goes through an
``httpx.MockTransport``, so no calendar anywhere is contacted: the fake records the method,
the headers and the body it was sent and answers with the multistatus or the status a real
server would. A few tests need the disposable database, because the account they read is a
real ``person_accounts`` row with its secret sealed by the deployment's box.
"""

import asyncio
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
import os
import re
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import caldav, recurrence
from biflok.accounts import AccountChange, AccountStore, NewAccount
from biflok.caldav import CalendarAccount, CalendarClient
from biflok.db import database_url
from biflok.settings_store import SecretBox
from biflok.tools.calendar import calendar_tools, spoken_event
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context, action_key
from biflok.tools.registry import PreparedConfirmation, Registry

CALENDAR = "https://cloud.example/remote.php/dav/calendars/me/personal"
SECRET = "fixture-calendar-password"
COPENHAGEN = ZoneInfo("Europe/Copenhagen")
MISSING = object()
TIME_RANGE = re.compile(rb'start="(\d{8}T\d{6}Z)" end="(\d{8}T\d{6}Z)"')
LITTERBOX = "Change the litterbox"
THURSDAY_RULE = "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0"


def icalendar(*, uid: str, summary: str, start: str, end: str, rrule: str | None = None,
              location: str | None = None, stale: bool = False) -> str:
    """One stored event, as a calendar server hands it back inside a report."""
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Nextcloud//Calendar//EN",
        "BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", f"DTSTART:{start}",
        f"DTEND:{end}", f"SUMMARY:{summary}",
    ]
    if rrule:
        lines.append(f"RRULE:{rrule}")
    if location:
        lines.append(f"LOCATION:{location}")
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    return "\r\n".join(lines) + "\r\n"


def multistatus(*resources: tuple[str, str]) -> str:
    """The report body a server answers with, one readable resource per pair."""
    body = "".join(
        "<d:response>"
        f"<d:href>{href}</d:href>"
        "<d:propstat><d:prop>"
        f'<d:getetag>"{index + 1}-etag"</d:getetag>'
        f"<c:calendar-data>{escaped(data)}</c:calendar-data>"
        "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        "</d:response>"
        for index, (href, data) in enumerate(resources)
    )
    return ("<?xml version=\"1.0\" encoding=\"utf-8\"?>"
            "<d:multistatus xmlns:d=\"DAV:\" xmlns:c=\"urn:ietf:params:xml:ns:caldav\">"
            f"{body}</d:multistatus>")


def escaped(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def etag_report(value: str = '"1-etag"') -> str:
    return ("<?xml version=\"1.0\" encoding=\"utf-8\"?>"
            "<d:multistatus xmlns:d=\"DAV:\"><d:response>"
            f"<d:propstat><d:prop><d:getetag>{escaped(value)}</d:getetag></d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
            "</d:response></d:multistatus>")


class Fake:
    """A CalDAV server that records what it was asked and answers as told."""

    def __init__(self, answer=None) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: dict[str, str] = {}
        self.answer = answer or (lambda request: httpx.Response(207, text=multistatus()))

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            self.bodies[request.method] = request.content.decode()
            return self.answer(request)

        return httpx.MockTransport(handle)

    @property
    def methods(self) -> list[str]:
        return [request.method for request in self.requests]

    def headers_of(self, method: str) -> httpx.Headers:
        return next(request.headers for request in self.requests if request.method == method)


def client_for(fake: Fake) -> CalendarClient:
    return CalendarClient(CalendarAccount(CALENDAR, "me", SECRET), transport=fake.transport())


def profile(**preferences: object) -> SimpleNamespace:
    return SimpleNamespace(timezone="Europe/Copenhagen", language="da", preferences=preferences)


def loading(person):
    async def loader():
        return person

    return loader


def adult(role: str = "adult") -> Context:
    return Context(uuid4(), Actor("resident", role), allow_writes=True)


def local_midnight(days: int = 0) -> datetime:
    local = datetime.now(timezone.utc).astimezone(COPENHAGEN)
    return datetime.combine(local.date() + timedelta(days=days), time(0, 0), tzinfo=COPENHAGEN)


class ReportTests(unittest.IsolatedAsyncioTestCase):
    """The agenda: the report it sends and the events it reads back."""

    async def test_the_report_asks_for_the_week_and_the_events_are_read(self):
        start = local_midnight()
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(
            ("/remote.php/dav/calendars/me/personal/litterbox.ics", icalendar(
                uid="biflok-abc@biflok", summary="Change the litterbox",
                start="20260108T070000Z", end="20260108T073000Z", rrule=THURSDAY_RULE,
                location="Utility room",
            )),
            ("/remote.php/dav/calendars/me/personal/dentist.ics", icalendar(
                uid="dentist@example", summary="Dentist, half an hour",
                start="20260109T090000Z", end="20260109T093000Z",
            )),
        )))
        events = await client_for(fake).agenda(start, start + timedelta(days=7))
        self.assertEqual(fake.methods, ["REPORT"])
        request = fake.requests[0]
        self.assertEqual((request.headers["Depth"], request.headers["Content-Type"]),
                         ("1", "application/xml; charset=utf-8"))
        self.assertEqual(request.url.path, "/remote.php/dav/calendars/me/personal")
        asked = TIME_RANGE.search(request.content)
        self.assertEqual((asked[1].decode(), asked[2].decode()), (
            start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            (start + timedelta(days=7)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        ))
        # The fake ignored the expand request, so the weekly master is expanded here into
        # this week's one Thursday.
        litterbox, dentist = sorted(events, key=lambda event: event["summary"])
        thursday = (start + timedelta(days=(3 - start.weekday()) % 7)).date()
        self.assertEqual(litterbox, {
            "uid": "biflok-abc@biflok",
            "href": "/remote.php/dav/calendars/me/personal/litterbox.ics",
            "summary": LITTERBOX,
            "start": f"{thursday}T08:00:00+00:00",
            "end": f"{thursday}T08:30:00+00:00",
            "all_day": False,
            "rrule": THURSDAY_RULE,
            "recurring": True,
            "location": "Utility room",
            "description": None,
        })
        self.assertEqual((dentist["summary"], dentist["start"], dentist["rrule"]),
                         ("Dentist, half an hour", "2026-01-09T09:00:00+00:00", None))
        self.assertIn(b"<c:expand ", request.content)

    async def test_a_whole_calendar_report_carries_no_time_range(self):
        fake = Fake()
        self.assertEqual(await client_for(fake).agenda(), [])
        self.assertNotIn(b"time-range", fake.requests[0].content)

    async def test_a_resource_the_server_could_not_read_is_left_out(self):
        answer = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:response><d:href>/kept.ics</d:href><d:propstat><d:prop>'
            f'<c:calendar-data>{escaped(icalendar(uid="kept", summary="Kept", start="20260108T070000Z", end="20260108T073000Z"))}</c:calendar-data>'
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            '<d:response><d:href>/lost.ics</d:href><d:status>HTTP/1.1 404 Not Found</d:status>'
            "</d:response></d:multistatus>"
        )
        events = await client_for(Fake(lambda request: httpx.Response(207, text=answer))).agenda()
        self.assertEqual([event["uid"] for event in events], ["kept"])

    async def test_a_repeating_event_keeps_its_rule_and_a_date_start_is_a_day(self):
        body = icalendar(uid="all-day", summary="Bin day", start="20260108", end="20260109",
                         rrule="RRULE:FREQ=WEEKLY;BYDAY=TH")
        events = await client_for(Fake(
            lambda request: httpx.Response(207, text=multistatus(("/bin.ics", body))))).agenda()
        self.assertEqual((events[0]["start"], events[0]["end"], events[0]["rrule"],
                          events[0]["all_day"]),
                         ("2026-01-08", "2026-01-09", "FREQ=WEEKLY;BYDAY=TH", True))

    async def test_a_missing_calendar_and_a_rejected_password_say_so(self):
        for status, words in ((404, "not at that address"), (401, "rejected those credentials"),
                              (500, "answered 500")):
            with self.assertRaises(LookupError) as raised:
                await client_for(Fake(lambda request, status=status: httpx.Response(status))).agenda()
            self.assertIn(words, str(raised.exception))

    async def test_xml_biflok_cannot_read_is_refused(self):
        for answer in ("<d:multistatus", "<html><body>Not a report</body></html>"):
            with self.assertRaises(LookupError) as raised:
                await client_for(Fake(lambda request, answer=answer: httpx.Response(207, text=answer))).agenda()
            self.assertIsNotNone(raised.exception)


class WriteTests(unittest.IsolatedAsyncioTestCase):
    """Creating, changing and removing one event, and the conditional headers they send."""

    async def test_create_writes_one_valid_event_with_its_rule_and_alarm(self):
        fake = Fake(lambda request: httpx.Response(201))
        start = datetime(2026, 1, 8, 7, 0, tzinfo=timezone.utc)
        created = await client_for(fake).create_event(
            title=LITTERBOX, start=start, end=start + timedelta(minutes=30),
            rrule=THURSDAY_RULE, alarm_minutes=10,
        )
        self.assertEqual(fake.methods, ["PUT"])
        self.assertRegex(created["uid"], r"^biflok-[0-9a-f-]{36}@biflok$")
        self.assertEqual(created["href"], f"{CALENDAR}/{created['uid']}.ics")
        request = fake.requests[0]
        self.assertEqual(request.url.path,
                         f"/remote.php/dav/calendars/me/personal/{created['uid']}.ics")
        self.assertEqual((request.headers["If-None-Match"], request.headers["Content-Type"]),
                         ("*", "text/calendar; charset=utf-8"))
        body = fake.bodies["PUT"]
        self.assertRegex(body, r"\r\nDTSTAMP:[0-9]{8}T[0-9]{6}Z\r\n")
        for line in ("BEGIN:VCALENDAR", "BEGIN:VEVENT", f"UID:{created['uid']}",
                     "DTSTART:20260108T070000Z", "DTEND:20260108T073000Z",
                     f"SUMMARY:{LITTERBOX}", f"RRULE:{THURSDAY_RULE}", "BEGIN:VALARM",
                     "ACTION:DISPLAY", "TRIGGER:-PT10M", "END:VALARM", "END:VEVENT",
                     "END:VCALENDAR"):
            self.assertIn(f"{line}\r\n", body)
        self.assertEqual(body.count("BEGIN:VEVENT"), 1)
        self.assertEqual(body.count("BEGIN:VALARM"), 1)
        # What Biflok writes, it can read back.
        self.assertEqual(caldav.parse_multistatus(multistatus(("/x.ics", body)))[0]["rrule"],
                         THURSDAY_RULE)

    async def test_a_title_with_separators_is_escaped_and_read_back(self):
        fake = Fake(lambda request: httpx.Response(201))
        start = datetime(2026, 1, 8, 7, 0, tzinfo=timezone.utc)
        await client_for(fake).create_event(
            title="Bins; recycling, and the cat", start=start, end=start + timedelta(minutes=30))
        self.assertIn("SUMMARY:Bins\\; recycling\\, and the cat", fake.bodies["PUT"])

    async def test_a_new_event_is_refused_when_the_server_already_has_it(self):
        with self.assertRaises(LookupError):
            await client_for(Fake(lambda request: httpx.Response(412))).create_event(
                title=LITTERBOX, start=datetime.now(timezone.utc),
                end=datetime.now(timezone.utc) + timedelta(minutes=30))

    async def test_an_unreadable_event_is_written_whole_with_if_match(self):
        fake = Fake(lambda request: httpx.Response(200, text=etag_report())
                    if request.method == "PROPFIND" else httpx.Response(204))
        start = datetime(2026, 1, 8, 7, 0, tzinfo=timezone.utc)
        updated = await client_for(fake).update_event(
            "/remote.php/dav/calendars/me/personal/litterbox.ics", uid="biflok-abc@biflok",
            title=LITTERBOX, start=start, end=start + timedelta(minutes=30),
            rrule=THURSDAY_RULE, alarm_minutes=10,
        )
        self.assertEqual(fake.methods, ["GET", "PROPFIND", "PUT"])
        self.assertEqual((fake.requests[1].headers["Depth"], "getetag" in fake.bodies["PROPFIND"]),
                         ("0", True))
        self.assertEqual(fake.headers_of("PUT")["If-Match"], '"1-etag"')
        self.assertIn("BEGIN:VALARM", fake.bodies["PUT"])
        self.assertEqual(updated, {"uid": "biflok-abc@biflok",
                                   "href": f"{CALENDAR}/litterbox.ics"})

    async def test_a_change_on_the_calendar_at_the_same_time_is_refused(self):
        fake = Fake(lambda request: httpx.Response(200, text=etag_report())
                    if request.method == "PROPFIND" else httpx.Response(412))
        start = datetime.now(timezone.utc)
        with self.assertRaises(LookupError) as raised:
            await client_for(fake).update_event(
                "/remote.php/dav/calendars/me/personal/litterbox.ics", uid="x",
                title=LITTERBOX, start=start, end=start + timedelta(minutes=30))
        self.assertIn("changed on the calendar", str(raised.exception))

    async def test_delete_asks_for_the_etag_then_deletes_with_if_match(self):
        fake = Fake(lambda request: httpx.Response(200, text=etag_report())
                    if request.method == "PROPFIND" else httpx.Response(204))
        removed = await client_for(fake).delete_event("/remote.php/dav/calendars/me/personal/x.ics")
        self.assertEqual(fake.methods, ["PROPFIND", "DELETE"])
        self.assertEqual(fake.headers_of("DELETE")["If-Match"], '"1-etag"')
        self.assertTrue(removed["deleted"])

    async def test_an_event_the_server_no_longer_holds_is_already_gone(self):
        fake = Fake(lambda request: httpx.Response(200, text=etag_report())
                    if request.method == "PROPFIND" else httpx.Response(404))
        removed = await client_for(fake).delete_event("/remote.php/dav/calendars/me/personal/x.ics")
        self.assertFalse(removed["deleted"])

    async def test_a_known_etag_is_used_without_asking_again(self):
        fake = Fake(lambda request: httpx.Response(204))
        await client_for(fake).delete_event("/x.ics", etag='"known"')
        self.assertEqual(fake.methods, ["DELETE"])
        self.assertEqual(fake.headers_of("DELETE")["If-Match"], '"known"')


class ToolHarness:
    """The calendar tools over one fake server and one person's settings."""

    def __init__(self, fake: Fake | None = None, *, person=MISSING) -> None:
        self.fake = fake if fake is not None else Fake()
        self.client = client_for(self.fake)
        self.person = profile() if person is MISSING else person
        self.connected = True
        self.registry = Registry(calendar_tools(
            self.open_calendar, owner="resident", settings=loading(self.person),
        ))
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def open_calendar(self) -> CalendarClient | None:
        return self.client if self.connected else None

    async def invoke(self, tool: str, arguments: dict | None = None, *,
                     context: Context | None = None, approved: bool = False):
        context = context or adult()
        if approved:
            payload = self.registry.tools[tool].arguments.model_validate(arguments).model_dump(mode="json")
            token = self.executor.approvals.issue(action_key(context, tool, payload))
            context = replace(context, confirmation=token)
        return await self.executor.invoke(tool, arguments or {}, context, Budget())

    def confirming(self, on_prepare=None) -> list[str | None]:
        """Ask for confirmation as a spoken turn does, keeping the label it was given."""
        labels: list[str | None] = []

        def request(tool: str, arguments: dict, context: Context, fingerprint: str,
                    label: str | None = None) -> str:
            if on_prepare is not None:
                on_prepare(label, replace(context, confirmation=self.executor.approvals.issue(fingerprint)))
            spoken = label.label if isinstance(label, PreparedConfirmation) else label
            labels.append(spoken)
            return f"Delete {spoken}? Say yes, delete it, within 45 seconds." if spoken else "Delete it?"

        self.executor.request_confirmation = request
        return labels


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_agenda_reports_the_week_in_the_persons_own_zone(self):
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(
            ("/remote.php/dav/calendars/me/personal/dentist.ics", icalendar(
                uid="dentist@example", summary="Dentist", start="20260109T090000Z",
                end="20260109T093000Z")),
        )))
        harness = ToolHarness(fake)
        decision = await harness.invoke("calendar.agenda", {})
        self.assertEqual(decision.status, "read")
        self.assertEqual(decision.target, "resident")
        self.assertEqual((decision.data["range"], decision.data["timezone"], decision.data["count"]),
                         ("week", "Europe/Copenhagen", 1))
        self.assertEqual(decision.data["events"][0]["summary"], "Dentist")
        asked = TIME_RANGE.search(fake.requests[0].content)
        self.assertEqual(asked[1].decode(),
                         local_midnight().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))

    async def test_today_is_the_local_calendar_day(self):
        fake = Fake()
        await ToolHarness(fake).invoke("calendar.agenda", {"range": "today"})
        asked = TIME_RANGE.search(fake.requests[0].content)
        self.assertEqual((asked[1].decode(), asked[2].decode()), (
            local_midnight().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            local_midnight(1).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        ))

    async def test_everything_on_the_calendar_asks_for_no_range(self):
        fake = Fake()
        await ToolHarness(fake).invoke("calendar.agenda", {"range": "all"})
        self.assertNotIn(b"time-range", fake.requests[0].content)

    async def test_create_turns_the_spoken_time_and_repetition_into_an_event(self):
        fake = Fake(lambda request: httpx.Response(201))
        harness = ToolHarness(fake)
        decision = await harness.invoke("calendar.create", {
            "title": LITTERBOX, "when": "thursday morning", "repeat": "every Thursday morning",
        })
        self.assertEqual(decision.status, "applied")
        body = fake.bodies["PUT"]
        self.assertIn(f"RRULE:{THURSDAY_RULE}\r\n", body)
        self.assertIn("BEGIN:VTIMEZONE", body)
        self.assertRegex(body, r"DTSTART;TZID=Europe/Copenhagen:\d{8}T080000")
        self.assertIn("BEGIN:VALARM", body)
        self.assertIn("TRIGGER:-PT10M", body)
        self.assertEqual(decision.data["rrule"], THURSDAY_RULE)
        self.assertEqual(decision.data["repeats"], "every Thursday at 08:00")
        self.assertEqual(decision.data["alarm_minutes"], 10)
        self.assertEqual(decision.data["duration_minutes"], 30)
        self.assertEqual(datetime.fromisoformat(decision.data["start"]).astimezone(
            COPENHAGEN).strftime("%A %H:%M"), "Thursday 08:00")
        self.assertIn("with a reminder 10 minutes before", decision.data["echo"])
        self.assertEqual(fake.headers_of("PUT")["If-None-Match"], "*")

    async def test_create_takes_a_length_and_an_alarm_of_its_own(self):
        fake = Fake(lambda request: httpx.Response(201))
        decision = await ToolHarness(fake).invoke("calendar.create", {
            "title": "Dentist", "when": "tomorrow at 09:00", "duration": 45, "alarm": 120,
        })
        self.assertEqual((decision.data["duration_minutes"], decision.data["alarm_minutes"]), (45, 120))
        self.assertIn("TRIGGER:-PT120M", fake.bodies["PUT"])
        self.assertIn("DTSTART:", fake.bodies["PUT"])

    async def test_update_moves_an_event_named_by_words_and_keeps_its_length(self):
        stored = icalendar(uid="biflok-abc@biflok", summary=LITTERBOX,
                           start="20260108T070000Z", end="20260108T073000Z", rrule=THURSDAY_RULE)

        def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "REPORT":
                return httpx.Response(207, text=multistatus(("/litterbox.ics", stored)))
            if request.method == "GET":
                return httpx.Response(200, text=stored, headers={"ETag": '"1-etag"'})
            return httpx.Response(204)

        fake = Fake(answer)
        decision = await ToolHarness(fake).invoke(
            "calendar.update", {"title": "litterbox", "when": "tomorrow at 10:00"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual((decision.data["uid"], decision.data["duration_minutes"]),
                         ("biflok-abc@biflok", 30))
        self.assertEqual(fake.methods, ["REPORT", "GET", "PUT"])
        self.assertEqual(fake.headers_of("PUT")["If-Match"], '"1-etag"')
        written = re.search(r"\r\nRRULE:([^\r]+)\r\n", fake.bodies["PUT"])[1]
        self.assertEqual(recurrence.parse(written), recurrence.parse(THURSDAY_RULE))
        self.assertIn(f"UID:biflok-abc@biflok\r\n", fake.bodies["PUT"])

    async def test_two_matching_events_are_reported_rather_than_guessed(self):
        first = icalendar(uid="one", summary="Bins out", start="20260108T070000Z", end="20260108T073000Z")
        second = icalendar(uid="two", summary="Bins in", start="20260109T070000Z",
                           end="20260109T073000Z")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(
            ("/one.ics", first), ("/two.ics", second))))
        decision = await ToolHarness(fake).invoke(
            "calendar.update", {"title": "bins", "when": "tomorrow at 10:00"})
        self.assertEqual(decision.data["outcome"], "ambiguous")
        self.assertIs(decision.verified, False)
        self.assertEqual({candidate["uid"] for candidate in decision.data["candidates"]},
                         {"one", "two"})
        self.assertEqual(fake.methods, ["REPORT"])

    async def test_delete_refuses_until_the_person_confirms(self):
        fake = Fake()
        harness = ToolHarness(fake)
        refused = await harness.invoke("calendar.delete", {"title": "litterbox"})
        self.assertEqual(refused.reason, "confirmation_required")
        self.assertEqual(fake.requests, [])
        filtered = await harness.invoke("calendar.delete", {"title": "litterbox", "confirm": True})
        self.assertEqual(filtered.reason, "confirmation_required")
        self.assertEqual(fake.requests, [])

    async def test_a_confirmed_delete_removes_the_event(self):
        stored = icalendar(uid="biflok-abc@biflok", summary=LITTERBOX,
                           start="20260108T070000Z", end="20260108T073000Z")

        def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "REPORT":
                return httpx.Response(207, text=multistatus(("/litterbox.ics", stored)))
            if request.method == "PROPFIND":
                return httpx.Response(207, text=etag_report())
            return httpx.Response(204)

        fake = Fake(answer)
        decision = await ToolHarness(fake).invoke(
            "calendar.delete", {"uid": "biflok-abc@biflok"}, approved=True)
        self.assertEqual(decision.status, "applied")
        self.assertEqual(decision.data["outcome"], "deleted")
        self.assertTrue(decision.data["deleted"])
        self.assertEqual(fake.methods, ["REPORT", "PROPFIND", "DELETE"])
        self.assertIn("Removed", decision.data["echo"])

    async def test_the_confirmation_names_the_event_and_never_its_uid(self):
        stored = icalendar(uid="biflok-e8ef5b20-d85d-477c-8677-3889d7de210b@biflok",
                           summary="Test", start="20261209T070000Z", end="20261209T073000Z")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/test.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        refused = await harness.invoke(
            "calendar.delete", {"uid": "biflok-e8ef5b20-d85d-477c-8677-3889d7de210b@biflok"})
        self.assertEqual(refused.reason, "confirmation_required")
        self.assertEqual(labels, ['the calendar event "Test" on Wednesday 9 December at 08:00'])
        self.assertNotIn("biflok-e8ef5b20", labels[0])

    async def test_a_delete_named_by_words_is_confirmed_by_its_title(self):
        """Turn 356: the same sentence as turn 354, but named by title, was refused."""
        stored = icalendar(uid="biflok-689747cc@biflok", summary="Biflok disposable series 689747cc",
                           start="20261209T070000Z", end="20261209T073000Z")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/series.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        refused = await harness.invoke("calendar.delete", {"title": "Biflok disposable series 689747cc"})
        self.assertEqual(refused.reason, "confirmation_required")
        self.assertEqual(labels, ['the calendar event "Biflok disposable series 689747cc" '
                                  'on Wednesday 9 December at 08:00'])
        self.assertNotIn("biflok-689747cc", labels[0])
        self.assertNotIn("DELETE", fake.methods)

    async def test_a_series_named_by_words_is_one_candidate_for_a_delete(self):
        stored = icalendar(uid="biflok-689747cc@biflok", summary="Biflok disposable series 689747cc",
                           start="20261209T070000Z", end="20261209T073000Z", rrule="FREQ=WEEKLY;BYDAY=MO")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/series.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        await harness.invoke("calendar.delete", {"title": "Biflok disposable series 689747cc"})
        self.assertEqual(len(labels), 1)
        self.assertTrue(labels[0].startswith("every occurrence of "), labels[0])

    async def test_confirming_a_delete_named_by_words_removes_the_resolved_event(self):
        stored = icalendar(uid="biflok-689747cc@biflok", summary="Biflok disposable series 689747cc",
                           start="20261209T070000Z", end="20261209T073000Z")

        def serve(request):
            if request.method == "REPORT":
                return httpx.Response(207, text=multistatus(("/series.ics", stored)))
            if request.method == "PROPFIND":
                return httpx.Response(207, text=etag_report())
            return httpx.Response(204)

        fake = Fake(serve)
        harness = ToolHarness(fake)
        prepared = []
        harness.confirming(lambda action, context: prepared.append((action, context)))
        args = {"title": "Biflok disposable series 689747cc"}
        await harness.invoke("calendar.delete", args)
        action, context = prepared.pop()
        decision = await harness.executor.invoke("calendar.delete", args, context, Budget(), prepared=action)
        self.assertEqual(decision.status, "applied")
        self.assertTrue(decision.data["deleted"])
        # One read resolves the words to a uid, one read fetches the resource it deletes.
        self.assertEqual(fake.methods, ["REPORT", "REPORT", "DELETE"])

    async def test_an_all_day_event_is_named_as_all_day(self):
        stored = icalendar(uid="bins@biflok", summary="Test", start="20261209", end="20261210")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/bins.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        await harness.invoke("calendar.delete", {"uid": "bins@biflok"})
        self.assertEqual(labels, ['the calendar event "Test" on Wednesday 9 December, all day'])

    async def test_a_long_title_is_clipped_in_the_confirmation(self):
        title = "a" * 70
        stored = icalendar(uid="long@biflok", summary=title,
                           start="20261209T070000Z", end="20261209T073000Z")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/long.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        await harness.invoke("calendar.delete", {"uid": "long@biflok"})
        self.assertEqual(labels, [f'the calendar event "{title[:60]}" on Wednesday 9 December at 08:00'])

    async def test_a_repeating_event_is_announced_as_the_series_it_removes(self):
        stored = icalendar(uid="weekly@biflok", summary="Test", start="20261209T070000Z",
                           end="20261209T073000Z", rrule="FREQ=WEEKLY;BYDAY=WE")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/test.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        await harness.invoke("calendar.delete", {"uid": "weekly@biflok"})
        self.assertEqual(labels, ['every occurrence of the calendar event "Test" starting Wednesday 9 December at 08:00'])

    async def test_an_event_in_another_year_says_which_year(self):
        stored = icalendar(uid="next-year@biflok", summary="Test", start="20271209T070000Z",
                           end="20271209T073000Z")
        fake = Fake(lambda request: httpx.Response(207, text=multistatus(("/test.ics", stored))))
        harness = ToolHarness(fake)
        labels = harness.confirming()
        await harness.invoke("calendar.delete", {"uid": "next-year@biflok"})
        self.assertEqual(labels, ['the calendar event "Test" on Thursday 9 December 2027 at 08:00'])

    async def test_an_unreadable_zone_still_names_the_event(self):
        label = spoken_event({"summary": "Test", "start": "20261209T070000Z", "all_day": False},
                             "Not/AZone")
        # Without a readable zone the words fall back to the stored instant, UTC here.
        self.assertEqual(label, 'the calendar event "Test" on Wednesday 9 December at 07:00')

    async def test_a_confirmation_that_cannot_name_the_event_is_refused(self):
        missing = ToolHarness(Fake())
        missing.connected = False
        labels = missing.confirming()
        refused = await missing.invoke("calendar.delete", {"uid": "x"})
        self.assertIn("Nothing was deleted", refused.data["confirmation_prompt"])
        self.assertEqual(labels, [])
        first = icalendar(uid="one", summary="Bins", start="20261209T070000Z", end="20261209T073000Z")
        second = icalendar(uid="two", summary="Bins again", start="20261210T070000Z",
                           end="20261210T073000Z")
        ambiguous = ToolHarness(Fake(lambda request: httpx.Response(207, text=multistatus(
            ("/one.ics", first), ("/two.ics", second)))))
        labels = ambiguous.confirming()
        await ambiguous.invoke("calendar.delete", {"title": "bins"})
        self.assertEqual(labels, [])

    async def test_prepared_delete_uses_the_reported_href_and_original_etag(self):
        stored = icalendar(uid="weekly&id", summary="Test", start="20261209T070000Z",
                           end="20261209T073000Z", rrule="FREQ=WEEKLY")
        for status in (204, 412):
            with self.subTest(status=status):
                def serve(request):
                    if request.method == "REPORT":
                        self.assertIn(b"weekly&amp;id", request.content)
                        return httpx.Response(207, text=multistatus(("/resource-name.ics", stored)))
                    self.assertEqual(request.method, "DELETE")
                    self.assertEqual(request.url.path, "/resource-name.ics")
                    self.assertEqual(request.headers["If-Match"], '"1-etag"')
                    return httpx.Response(status)

                fake = Fake(serve)
                harness = ToolHarness(fake)
                prepared = []
                harness.confirming(lambda action, context: prepared.append((action, context)))
                args = {"uid": "weekly&id"}
                await harness.invoke("calendar.delete", args)
                action, context = prepared.pop()
                decision = await harness.executor.invoke("calendar.delete", args, context, Budget(), prepared=action)
                self.assertEqual(decision.verified, status == 204)
                if status == 412:
                    self.assertIn("event changed", decision.data["echo"])

    async def test_slow_delete_preparation_refuses_without_asking_for_confirmation(self):
        harness = ToolHarness(Fake())
        labels = harness.confirming()

        async def slow(*args):
            await asyncio.sleep(5)

        with patch.object(CalendarClient, "deletion_target", slow), \
                patch("biflok.tools.execution.LABEL_DEADLINE", 0.01):
            refused = await harness.invoke("calendar.delete", {"uid": "weekly"})
        self.assertIn("Nothing was deleted", refused.data["confirmation_prompt"])
        self.assertEqual(labels, [])

    async def test_a_person_without_a_calendar_is_told_to_connect_one(self):
        fake = Fake()
        harness = ToolHarness(fake)
        harness.connected = False
        for tool, arguments in (
            ("calendar.agenda", {}),
            ("calendar.create", {"title": LITTERBOX, "when": "tomorrow morning"}),
            ("calendar.update", {"uid": "x", "when": "tomorrow morning"}),
            ("calendar.delete", {"uid": "x", "confirm": True}),
        ):
            decision = await harness.invoke(tool, arguments, approved=tool == "calendar.delete")
            self.assertEqual(decision.data["outcome"], "calendar_unavailable", tool)
            self.assertEqual(decision.data["message"], caldav.MISSING, tool)
            self.assertIsNot(decision.verified, True, tool)
        self.assertEqual(fake.requests, [])

    async def test_a_server_that_refuses_the_password_is_reported_without_losing_the_ask(self):
        fake = Fake(lambda request: httpx.Response(401))
        decision = await ToolHarness(fake).invoke("calendar.agenda", {})
        self.assertEqual(decision.data["outcome"], "calendar_unavailable")
        self.assertIn("rejected those credentials", decision.data["message"])

    async def test_unusable_arguments_are_refused_before_anything_is_sent(self):
        fake = Fake()
        harness = ToolHarness(fake)
        for tool, arguments in (
            ("calendar.create", {"title": "", "when": "tomorrow morning"}),
            ("calendar.create", {"title": LITTERBOX, "when": "sometime soon"}),
            ("calendar.create", {"title": LITTERBOX, "when": "tomorrow", "repeat": "whenever"}),
            ("calendar.create", {"title": LITTERBOX, "when": "tomorrow", "duration": 0}),
            ("calendar.agenda", {"range": "eventually"}),
            ("calendar.update", {"when": "tomorrow"}),
            ("calendar.update", {"uid": "x"}),
            ("calendar.delete", {}),
        ):
            decision = await harness.invoke(tool, arguments)
            self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"),
                             (tool, arguments))
        self.assertEqual(fake.requests, [])

    async def test_the_group_carries_its_access_roles_and_words(self):
        harness = ToolHarness()
        carried = {tool.id: (tool.access, tool.target_source, tool.keywords)
                   for tool in harness.registry.tools.values()}
        words = ("calendar", "calendars", "agenda", "appointment", "appointments", "meeting",
                 "meetings", "event", "events", "schedule", "busy", "free", "plans", "what's on",
                 "whats on", "what's coming up", "birthday", "birthdays", "anniversary", "deadline",
                 "diary", "itinerary", "invitation", "invite", "rsvp", "what's next")
        self.assertEqual(carried, {
            "calendar.agenda": ("read", "context", words),
            "calendar.create": ("write", "context", words),
            "calendar.update": ("write", "context", words),
            "calendar.delete": ("write", "context", words),
            "calendar.search": ("read", "context", words),
        })
        self.assertTrue(all(tool.roles == frozenset({"adult", "child"})
                            for tool in harness.registry.tools.values()))

    async def test_writes_stay_closed_without_an_explicit_allow(self):
        fake = Fake()
        harness = ToolHarness(fake)
        denied = await harness.invoke(
            "calendar.create", {"title": LITTERBOX, "when": "tomorrow morning"},
            context=Context(uuid4(), Actor("resident", "adult"), allow_writes=False),
        )
        self.assertEqual((denied.status, denied.reason), ("denied", "writes_disabled"))
        self.assertEqual(fake.requests, [])

    async def test_a_child_may_keep_the_household_calendar(self):
        fake = Fake(lambda request: httpx.Response(201))
        decision = await ToolHarness(fake).invoke(
            "calendar.create", {"title": LITTERBOX, "when": "tomorrow morning"}, context=adult("child"))
        self.assertEqual(decision.status, "applied")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test",
                     "requires the disposable test database")
class AccountResolutionTests(unittest.IsolatedAsyncioTestCase):
    """The calendar a person connected is read from their own accounts, never another's."""

    async def asyncSetUp(self):
        self.owner = f"calendar-fixture-{uuid4()}"
        self.other = f"calendar-fixture-{uuid4()}"
        self.key = Fernet.generate_key().decode()
        self.box = SecretBox(self.key)
        self.engine = create_async_engine(database_url())
        self.accounts = AccountStore(self.engine, self.box)
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            for key in (self.owner, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Calendar fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                {"keys": [self.owner, self.other]})

    async def connect(self, person_key: str, secret: str | None = SECRET, *,
                      label: str = "Nextcloud", **config):
        return await self.accounts.create(NewAccount(
            person_key=person_key, kind="caldav", label=label,
            config={"url": CALENDAR, "username": "me", **config}, secret=secret,
        ))

    async def test_the_persons_account_is_found_with_its_secret_decrypted(self):
        await self.connect(self.owner)
        account = await caldav.account_for(self.engine, self.box, self.owner)
        # Collection addresses are kept with one trailing slash, so two spellings are one calendar.
        self.assertEqual(account, caldav.CalendarAccount(CALENDAR + "/", "me", SECRET))
        self.assertEqual((await caldav.calendar_for(self.engine, self.box, self.owner)()).account,
                         account)

    async def test_another_persons_calendar_is_never_used(self):
        await self.connect(self.other)
        with self.assertRaises(LookupError) as raised:
            await caldav.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), caldav.MISSING)
        self.assertIsNone(await caldav.calendar_for(self.engine, self.box, self.owner)())

    async def test_an_account_without_a_secret_or_switched_off_says_connect_one(self):
        bare = await self.connect(self.owner, None, label="No password")
        with self.assertRaises(LookupError) as raised:
            await caldav.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), caldav.MISSING)
        await self.accounts.update(bare.id, AccountChange(label="With password", secret=SECRET))
        self.assertEqual((await caldav.account_for(self.engine, self.box, self.owner)).secret, SECRET)
        await self.accounts.update(bare.id, AccountChange(enabled=False))
        with self.assertRaises(LookupError) as raised:
            await caldav.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), caldav.MISSING)

    async def test_a_secret_the_box_cannot_read_is_not_guessed_at(self):
        await self.connect(self.owner)
        with self.assertRaises(LookupError) as raised:
            await caldav.account_for(self.engine, SecretBox(Fernet.generate_key().decode()), self.owner)
        self.assertEqual(str(raised.exception), caldav.UNREADABLE)
        with self.assertRaises(LookupError) as raised:
            await caldav.account_for(self.engine, None, self.owner)
        self.assertEqual(str(raised.exception), caldav.UNREADABLE)

    async def test_a_mail_account_is_not_a_calendar(self):
        await self.accounts.create(NewAccount(
            person_key=self.owner, kind="imap", label="Mail",
            config={"host": "mail.example", "username": "me"}, secret=SECRET,
        ))
        with self.assertRaises(LookupError) as raised:
            await caldav.account_for(self.engine, self.box, self.owner)
        self.assertEqual(str(raised.exception), caldav.MISSING)


class PipelineWiringTests(unittest.TestCase):
    """The group joins a registered speaker's tools and answers to the calendar words."""

    def state(self) -> SimpleNamespace:
        from biflok import pipeline
        from biflok.bridge import BridgeCache
        from biflok.config import Backend, Settings
        from biflok.routing.catalog import Catalog
        from biflok.routing.engine import Router

        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            settings=Settings(api_key="fixture",
                              primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def speaker(self, key: str = "resident"):
        from biflok.conversation import Turn
        from biflok.identity import Principal

        turn = Turn(text="what is on my calendar", user_id="ha-user-1")
        turn._principal = Principal(key, "verified", "ha_user", kind="adult")
        return turn

    def test_a_registered_speaker_is_offered_the_calendar_tools(self):
        from biflok import pipeline

        registry = pipeline.turn_registry(self.state(), self.speaker())
        self.assertTrue({"calendar.agenda", "calendar.create", "calendar.update",
                         "calendar.delete"} <= registry.tools.keys())

    def test_the_calendar_words_keep_the_group_for_a_spoken_request(self):
        from biflok import pipeline

        registry = pipeline.turn_registry(self.state(), self.speaker())
        for phrase in ("what is on my calendar today", "any appointments tomorrow",
                       "do I have a meeting on Thursday", "read me the agenda"):
            kept = {tool.id for tool in pipeline.matching_tools(registry.tools.values(), phrase)}
            self.assertIn("calendar.agenda", kept, phrase)
        kept = {tool.id for tool in pipeline.matching_tools(
            registry.tools.values(), "turn off the kitchen light")}
        self.assertNotIn("calendar.agenda", kept)


DAV_ROOT = "https://cloud.example/remote.php/dav"


def dav_multistatus(*responses: str) -> str:
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
            'xmlns:cal="urn:ietf:params:xml:ns:caldav">' + "".join(responses) + "</d:multistatus>")


def dav_response(href: str, *props: str) -> str:
    return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{''.join(props)}"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")


def nextcloud(request: httpx.Request) -> httpx.Response:
    """A Nextcloud-shaped server: root -> principal -> home -> two calendars and an inbox."""
    path, depth = request.url.path, request.headers.get("depth")
    if path == "/remote.php/dav":
        return httpx.Response(207, text=dav_multistatus(dav_response(
            "/remote.php/dav/", "<d:resourcetype><d:collection/></d:resourcetype>",
            "<d:current-user-principal><d:href>/remote.php/dav/principals/users/me/</d:href>"
            "</d:current-user-principal>")))
    if path == "/remote.php/dav/principals/users/me/":
        return httpx.Response(207, text=dav_multistatus(dav_response(
            path, "<cal:calendar-home-set><d:href>/remote.php/dav/calendars/me/</d:href>"
                  "</cal:calendar-home-set>")))
    if path == "/remote.php/dav/calendars/me/" and depth == "0":
        return httpx.Response(207, text=dav_multistatus(dav_response(
            path, "<d:resourcetype><d:collection/></d:resourcetype>",
            "<d:current-user-principal><d:href>/remote.php/dav/principals/users/me/</d:href>"
            "</d:current-user-principal>")))
    if path == "/remote.php/dav/calendars/me/" and depth == "1":
        calendar = "<d:resourcetype><d:collection/><cal:calendar/></d:resourcetype>"
        return httpx.Response(207, text=dav_multistatus(
            dav_response(path, "<d:resourcetype><d:collection/></d:resourcetype>"),
            dav_response(path + "family/", calendar, "<d:displayname>Family</d:displayname>"),
            dav_response(path + "personal/", calendar, "<d:displayname>Personal</d:displayname>"),
            dav_response(path + "inbox/", "<d:resourcetype><d:collection/>"
                                          "<cal:schedule-inbox/></d:resourcetype>"),
        ))
    if path.startswith("/remote.php/dav/calendars/me/") and path != "/remote.php/dav/calendars/me/":
        return httpx.Response(207, text=dav_multistatus(dav_response(
            path, "<d:resourcetype><d:collection/><cal:calendar/></d:resourcetype>")))
    return httpx.Response(404)


class ConnectionCheckTests(unittest.IsolatedAsyncioTestCase):
    """The account test accepts one calendar collection and refuses a DAV root."""

    async def check(self, url: str, answer=nextcloud) -> dict:
        from biflok.accounts import check_connection

        return await check_connection("caldav", {"url": url, "username": "me"}, SECRET,
                                      transport=httpx.MockTransport(answer))

    async def test_a_calendar_collection_passes(self):
        result = await self.check(f"{DAV_ROOT}/calendars/me/family/")
        self.assertTrue(result["ok"], result)

    async def test_a_dav_root_is_refused_with_the_calendars_found(self):
        result = await self.check(DAV_ROOT)
        self.assertFalse(result["ok"])
        self.assertIn("not a calendar", result["message"])
        self.assertIn(f"Family: {DAV_ROOT}/calendars/me/family/", result["message"])
        self.assertIn(f"Personal: {DAV_ROOT}/calendars/me/personal/", result["message"])
        self.assertNotIn("inbox", result["message"])
        self.assertNotIn(SECRET, result["message"])

    async def test_a_calendar_home_is_refused_too(self):
        result = await self.check(f"{DAV_ROOT}/calendars/me/")
        self.assertFalse(result["ok"])
        self.assertIn("not a calendar", result["message"])

    async def test_no_principal_still_says_what_to_set(self):
        result = await self.check(DAV_ROOT, lambda request: httpx.Response(
            207, text=dav_multistatus(dav_response("/", "<d:resourcetype><d:collection/></d:resourcetype>"))))
        self.assertFalse(result["ok"])
        self.assertIn("calendars/<user>/<calendar>", result["message"])

    async def test_rejected_credentials_are_still_said(self):
        result = await self.check(DAV_ROOT, lambda request: httpx.Response(401))
        self.assertFalse(result["ok"])
        self.assertIn("rejected", result["message"])
