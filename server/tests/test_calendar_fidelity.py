"""The calendar read and changed faithfully: occurrences, local times, all-day events,
search and a change that keeps what Biflok did not touch.

Every request goes to an ``httpx.MockTransport``; no calendar anywhere is contacted.
"""

from datetime import datetime, timedelta, timezone
import re
import unittest
from zoneinfo import ZoneInfo

import httpx
from icalendar import Calendar

from biflok import caldav
from tests.test_calendar import (
    CALENDAR, Fake, ToolHarness, client_for, multistatus,
)

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
JANUARY = datetime(2026, 1, 5, tzinfo=COPENHAGEN)  # a Monday
WEEK = (JANUARY, JANUARY + timedelta(days=7))


def resource(*events: str, timezone_block: str = "") -> str:
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Fixture//EN\r\n" + timezone_block
            + "".join(events) + "END:VCALENDAR\r\n")


def vevent(*lines: str) -> str:
    return "BEGIN:VEVENT\r\n" + "".join(f"{line}\r\n" for line in lines) + "END:VEVENT\r\n"


def report(*resources: tuple[str, str]):
    return lambda request: httpx.Response(207, text=multistatus(*resources))


class ExpansionTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_range_asks_the_server_to_expand_and_reads_its_occurrences(self):
        # What Nextcloud answers to <c:expand>: one VEVENT per occurrence, in UTC, each
        # with a RECURRENCE-ID and no RRULE.
        body = resource(*(
            vevent("UID:swim", f"RECURRENCE-ID:202601{day:02d}T160000Z",
                   f"DTSTART:202601{day:02d}T160000Z", f"DTEND:202601{day:02d}T170000Z",
                   "SUMMARY:Swimming")
            for day in (6, 8)
        ))
        fake = Fake(report(("/swim.ics", body)))
        events = await client_for(fake).agenda(*WEEK, "Europe/Copenhagen")
        query = fake.requests[0].content.decode()
        self.assertRegex(query, r'<c:calendar-data><c:expand start="20260104T230000Z" '
                                r'end="20260111T230000Z"/></c:calendar-data>')
        self.assertEqual([event["start"] for event in events],
                         ["2026-01-06T17:00:00+01:00", "2026-01-08T17:00:00+01:00"])
        self.assertTrue(all(event["recurring"] for event in events))

    async def test_an_unexpanded_master_is_expanded_here_with_exdates_and_overrides(self):
        body = resource(
            vevent("UID:standup", "DTSTART;TZID=Europe/Copenhagen:20251201T090000",
                   "DTEND;TZID=Europe/Copenhagen:20251201T091500", "SUMMARY:Standup",
                   "RRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR",
                   "EXDATE;TZID=Europe/Copenhagen:20260107T090000"),
            vevent("UID:standup", "RECURRENCE-ID;TZID=Europe/Copenhagen:20260108T090000",
                   "DTSTART;TZID=Europe/Copenhagen:20260108T100000",
                   "DTEND;TZID=Europe/Copenhagen:20260108T101500", "SUMMARY:Standup (late)"),
        )
        events = await client_for(Fake(report(("/standup.ics", body)))).agenda(
            *WEEK, "Europe/Copenhagen")
        said = sorted((event["start"], event["summary"]) for event in events)
        self.assertEqual(said, [
            ("2026-01-05T09:00:00+01:00", "Standup"),
            ("2026-01-06T09:00:00+01:00", "Standup"),
            ("2026-01-08T10:00:00+01:00", "Standup (late)"),
            ("2026-01-09T09:00:00+01:00", "Standup"),
        ])
        self.assertTrue(all(event["end"] > event["start"] for event in events))

    async def test_cancelled_instances_are_hidden_with_or_without_server_expansion(self):
        cancelled = vevent("UID:clinic", "RECURRENCE-ID:20260106T100000Z", "STATUS:CANCELLED")
        master = vevent("UID:clinic", "DTSTART:20260105T100000Z", "DTEND:20260105T103000Z",
                        "SUMMARY:Clinic", "RRULE:FREQ=DAILY;COUNT=3")
        body = resource(master, cancelled)
        events = await client_for(Fake(report(("/clinic.ics", body)))).agenda(*WEEK)
        self.assertEqual([event["start"] for event in events],
                         ["2026-01-05T10:00:00+00:00", "2026-01-07T10:00:00+00:00"])
        expanded = await client_for(Fake(report(("/clinic.ics", resource(cancelled))))).agenda(*WEEK)
        self.assertEqual(expanded, [])

    async def test_additional_dates_deduplicate_and_respect_exclusions_and_periods(self):
        body = resource(vevent(
            "UID:pool", "DTSTART:20260105T100000Z", "DTEND:20260105T103000Z", "SUMMARY:Pool",
            "RRULE:FREQ=DAILY;COUNT=2", "RDATE:20260106T100000Z,20260107T100000Z",
            "RDATE;VALUE=PERIOD:20260108T100000Z/PT2H,20260109T100000Z/20260109T111500Z",
            "EXDATE:20260107T100000Z",
        ))
        events = await client_for(Fake(report(("/pool.ics", body)))).agenda(*WEEK)
        self.assertEqual([(event["start"], event["end"]) for event in events], [
            ("2026-01-05T10:00:00+00:00", "2026-01-05T10:30:00+00:00"),
            ("2026-01-06T10:00:00+00:00", "2026-01-06T10:30:00+00:00"),
            ("2026-01-08T10:00:00+00:00", "2026-01-08T12:00:00+00:00"),
            ("2026-01-09T10:00:00+00:00", "2026-01-09T11:15:00+00:00"),
        ])

    async def test_rdate_only_all_day_series_keeps_dtstart_and_excludes_other_days(self):
        body = resource(vevent("UID:bins", "DTSTART;VALUE=DATE:20260105",
                               "DTEND;VALUE=DATE:20260106", "SUMMARY:Bin day",
                               "RDATE;VALUE=DATE:20260108,20260109", "EXDATE;VALUE=DATE:20260108"))
        events = await client_for(Fake(report(("/bins.ics", body)))).agenda(*WEEK, "Europe/Copenhagen")
        self.assertEqual([(event["start"], event["end"]) for event in events],
                         [("2026-01-05", "2026-01-06"), ("2026-01-09", "2026-01-10")])

    async def test_a_repeating_all_day_event_expands_into_dates(self):
        body = resource(vevent("UID:bins", "DTSTART;VALUE=DATE:20251204",
                               "DTEND;VALUE=DATE:20251205", "SUMMARY:Bin day",
                               "RRULE:FREQ=WEEKLY;BYDAY=TH"))
        events = await client_for(Fake(report(("/bins.ics", body)))).agenda(
            *WEEK, "Europe/Copenhagen")
        self.assertEqual([(event["start"], event["end"], event["all_day"]) for event in events],
                         [("2026-01-08", "2026-01-09", True)])

    async def test_without_a_range_the_master_comes_back_once(self):
        body = resource(vevent("UID:standup", "DTSTART:20251201T080000Z",
                               "DTEND:20251201T081500Z", "SUMMARY:Standup", "RRULE:FREQ=DAILY"))
        fake = Fake(report(("/standup.ics", body)))
        events = await client_for(fake).agenda()
        self.assertEqual(len(events), 1)
        self.assertNotIn(b"expand", fake.requests[0].content)


class LocalTimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_times_are_said_in_the_persons_zone_with_notes_trimmed(self):
        notes = "Bring the forms. " * 40
        body = resource(vevent("UID:dentist", "DTSTART:20260109T090000Z",
                               "DTEND:20260109T093000Z", "SUMMARY:Dentist",
                               "LOCATION:Main street 4", f"DESCRIPTION:{notes}"))
        decision = await ToolHarness(Fake(report(("/dentist.ics", body)))).invoke(
            "calendar.agenda", {"from": "2026-01-09", "to": "2026-01-09"})
        event = decision.data["events"][0]
        self.assertEqual((event["start"], event["end"]),
                         ("2026-01-09T10:00:00+01:00", "2026-01-09T10:30:00+01:00"))
        self.assertEqual(event["location"], "Main street 4")
        self.assertLessEqual(len(event["description"]), caldav.DESCRIPTION_CHARS)
        self.assertTrue(event["description"].startswith("Bring the forms."))
        self.assertEqual(decision.data["range"], "custom")

    async def test_from_and_to_cover_whole_local_days(self):
        fake = Fake()
        harness = ToolHarness(fake)
        decision = await harness.invoke("calendar.agenda", {"from": "2026-01-09", "to": "2026-01-10"})
        self.assertEqual((decision.data["from"], decision.data["to"]),
                         ("2026-01-08T23:00:00+00:00", "2026-01-10T23:00:00+00:00"))
        asked = re.search(rb'<c:time-range start="(\w+)" end="(\w+)"', fake.requests[0].content)
        self.assertEqual(asked.groups(), (b"20260108T230000Z", b"20260110T230000Z"))

    async def test_a_spoken_day_is_its_whole_day_and_a_backwards_range_is_refused(self):
        fake = Fake()
        harness = ToolHarness(fake)
        decision = await harness.invoke("calendar.agenda", {"from": "tomorrow", "to": "tomorrow"})
        first = datetime.fromisoformat(decision.data["from"]).astimezone(COPENHAGEN)
        last = datetime.fromisoformat(decision.data["to"]).astimezone(COPENHAGEN)
        self.assertEqual((first.hour, first.minute, (last - first).days), (0, 0, 1))
        self.assertEqual(first.date(), datetime.now(COPENHAGEN).date() + timedelta(days=1))
        refused = await harness.invoke("calendar.agenda", {"from": "2026-01-10", "to": "2026-01-09"})
        self.assertEqual(refused.data["outcome"], "invalid_range")
        self.assertEqual(len(fake.requests), 1)

    async def test_an_unreadable_bound_is_refused_before_anything_is_sent(self):
        fake = Fake()
        decision = await ToolHarness(fake).invoke("calendar.agenda", {"from": "sometime soon"})
        self.assertEqual((decision.status, decision.reason), ("denied", "invalid_arguments"))
        self.assertEqual(fake.requests, [])


class AllDayTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_date_event_is_all_day_with_dates_only(self):
        body = resource(vevent("UID:holiday", "DTSTART;VALUE=DATE:20260109",
                               "DTEND;VALUE=DATE:20260110", "SUMMARY:Holiday"))
        events = await client_for(Fake(report(("/holiday.ics", body)))).agenda(
            *WEEK, "Europe/Copenhagen")
        self.assertEqual((events[0]["start"], events[0]["end"], events[0]["all_day"]),
                         ("2026-01-09", "2026-01-10", True))

    async def test_create_writes_an_all_day_event_with_place_and_notes(self):
        fake = Fake(lambda request: httpx.Response(201))
        decision = await ToolHarness(fake).invoke("calendar.create", {
            "title": "Holiday", "when": "2026-12-24", "all_day": True,
            "location": "Grandma's", "description": "Bring the presents",
        })
        self.assertEqual(decision.status, "applied")
        body = fake.bodies["PUT"]
        self.assertIn("DTSTART;VALUE=DATE:20261224\r\n", body)
        self.assertIn("DTEND;VALUE=DATE:20261225\r\n", body)
        self.assertIn("LOCATION:Grandma's\r\n", body)
        self.assertIn("DESCRIPTION:Bring the presents\r\n", body)
        self.assertNotIn("BEGIN:VALARM", body)
        self.assertEqual((decision.data["start"], decision.data["all_day"]), ("2026-12-24", True))
        self.assertIn("all day", decision.data["echo"])


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def fake(self) -> Fake:
        return Fake(report(
            ("/dentist.ics", resource(vevent(
                "UID:dentist", "DTSTART:20260109T090000Z", "DTEND:20260109T093000Z",
                "SUMMARY:Check-up", "LOCATION:Smile dental clinic")),),
            ("/school.ics", resource(vevent(
                "UID:school", "DTSTART:20260110T090000Z", "DTEND:20260110T093000Z",
                "SUMMARY:Parents' evening", "DESCRIPTION:Talk to the teacher about reading")),),
            ("/swim.ics", resource(vevent(
                "UID:swim", "DTSTART:20260111T090000Z", "DTEND:20260111T093000Z",
                "SUMMARY:Swimming")),),
        ))

    async def test_search_matches_title_place_and_notes(self):
        harness = ToolHarness(self.fake())
        for words, uid in (("dental", "dentist"), ("teacher reading", "school"),
                           ("swimming", "swim")):
            decision = await harness.invoke("calendar.search", {"text": words})
            self.assertEqual(decision.status, "read")
            self.assertEqual([event["uid"] for event in decision.data["events"]], [uid], words)
        nothing = await harness.invoke("calendar.search", {"text": "football"})
        self.assertEqual(nothing.data["count"], 0)

    async def test_search_covers_a_month_back_and_a_year_ahead_or_the_given_span(self):
        fake = self.fake()
        harness = ToolHarness(fake)
        decision = await harness.invoke("calendar.search", {"text": "swim"})
        first = datetime.fromisoformat(decision.data["from"])
        last = datetime.fromisoformat(decision.data["to"])
        self.assertEqual((last - first).days, 395)
        await harness.invoke("calendar.search", {"text": "swim", "from": "2026-01-01",
                                                 "to": "2026-01-31"})
        self.assertIn(b'start="20251231T230000Z" end="20260131T230000Z"', fake.requests[-1].content)


STORED = resource(vevent(
    "UID:board@example", "DTSTAMP:20260101T000000Z", "SEQUENCE:2",
    "DTSTART;TZID=Europe/Copenhagen:20260112T140000",
    "DTEND;TZID=Europe/Copenhagen:20260112T150000",
    "SUMMARY:Board meeting", "LOCATION:Room 4", "DESCRIPTION:Quarterly numbers",
    "ORGANIZER;CN=Ann:mailto:ann@example.org",
    "ATTENDEE;CN=Bo;PARTSTAT=ACCEPTED:mailto:bo@example.org",
    "CATEGORIES:Work",
    "X-CUSTOM-THING:keep me",
).replace("END:VEVENT\r\n", "BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:Board meeting\r\n"
           "TRIGGER:-PT1H\r\nEND:VALARM\r\nEND:VEVENT\r\n"))


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    def fake(self) -> Fake:
        def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "REPORT":
                return httpx.Response(207, text=multistatus(("/board.ics", STORED)))
            if request.method == "GET":
                return httpx.Response(200, text=STORED, headers={"ETag": '"7-etag"'})
            return httpx.Response(204)

        return Fake(answer)

    def written(self, fake: Fake):
        return Calendar.from_ical(fake.bodies["PUT"]).walk("VEVENT")[0]

    async def test_a_rename_keeps_place_attendees_alarm_and_unknown_properties(self):
        fake = self.fake()
        decision = await ToolHarness(fake).invoke(
            "calendar.update", {"title": "board", "new_title": "Board meeting (moved room)",
                                "location": "Room 7"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(fake.methods, ["REPORT", "GET", "PUT"])
        self.assertEqual(fake.headers_of("PUT")["If-Match"], '"7-etag"')
        event = self.written(fake)
        self.assertEqual(str(event["SUMMARY"]), "Board meeting (moved room)")
        self.assertEqual(str(event["LOCATION"]), "Room 7")
        self.assertEqual(str(event["DESCRIPTION"]), "Quarterly numbers")
        self.assertEqual(str(event["ATTENDEE"]), "mailto:bo@example.org")
        self.assertEqual(event["ATTENDEE"].params["PARTSTAT"], "ACCEPTED")
        self.assertEqual(str(event["ORGANIZER"]), "mailto:ann@example.org")
        self.assertEqual(str(event["X-CUSTOM-THING"]), "keep me")
        self.assertIn("CATEGORIES", event)
        alarms = event.walk("VALARM")
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0].decoded("TRIGGER"), timedelta(hours=-1))
        self.assertEqual(str(alarms[0]["DESCRIPTION"]), "Board meeting (moved room)")
        # The time is untouched and still in its own zone.
        self.assertIn("DTSTART;TZID=Europe/Copenhagen:20260112T140000", fake.bodies["PUT"])
        self.assertEqual(int(event["SEQUENCE"]), 3)
        self.assertTrue(decision.data["alarm_kept"])

    async def test_a_move_keeps_the_zone_and_length_and_only_a_given_alarm_replaces_it(self):
        fake = self.fake()
        decision = await ToolHarness(fake).invoke(
            "calendar.update", {"uid": "board@example", "when": "2026-01-13T09:30", "alarm": 15})
        self.assertEqual(decision.status, "applied")
        body = fake.bodies["PUT"]
        self.assertIn("DTSTART;TZID=Europe/Copenhagen:20260113T093000", body)
        self.assertIn("DTEND;TZID=Europe/Copenhagen:20260113T103000", body)
        self.assertIn("BEGIN:VTIMEZONE", body)
        event = self.written(fake)
        self.assertEqual([alarm.decoded("TRIGGER") for alarm in event.walk("VALARM")],
                         [timedelta(minutes=-15)])
        self.assertEqual(str(event["ATTENDEE"]), "mailto:bo@example.org")
        self.assertEqual(str(event["LOCATION"]), "Room 4")
        self.assertEqual(decision.data["duration_minutes"], 60)

    async def test_clearing_the_notes_removes_only_them(self):
        fake = self.fake()
        await ToolHarness(fake).invoke("calendar.update", {"title": "board", "description": ""})
        event = self.written(fake)
        self.assertNotIn("DESCRIPTION", event)
        self.assertEqual(str(event["LOCATION"]), "Room 4")
        self.assertEqual(len(event.walk("VALARM")), 1)

    async def test_the_client_patch_answers_a_concurrent_change_with_a_refusal(self):
        def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text=STORED, headers={"ETag": '"7-etag"'})
            return httpx.Response(412)

        with self.assertRaises(LookupError) as raised:
            await client_for(Fake(answer)).update_event(f"{CALENDAR}/board.ics", title="New")
        self.assertIn("changed on the calendar", str(raised.exception))

    async def test_a_missing_event_with_nothing_to_rebuild_it_from_is_reported(self):
        with self.assertRaises(LookupError) as raised:
            await client_for(Fake(lambda request: httpx.Response(404))).update_event(
                "/gone.ics", title="New")
        self.assertIn("no event at that address", str(raised.exception))


class RoundTripTests(unittest.TestCase):
    def test_a_long_description_is_folded_and_read_back(self):
        notes = "æøå " * 60
        body = caldav.icalendar(uid="x", title="Notes", start=JANUARY,
                                end=JANUARY + timedelta(hours=1), description=notes)
        self.assertTrue(all(len(line.encode()) <= 75 for line in body.split("\r\n")))
        event = caldav.parse_multistatus(multistatus(("/x.ics", body)))[0]
        self.assertEqual(event["description"], caldav.trimmed(notes))


if __name__ == "__main__":
    unittest.main()
