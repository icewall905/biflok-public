"""Hale's CALENDAR context section: the person's own calendars for the next seven days."""
from __future__ import annotations
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo
import httpx
from biflok import caldav
from biflok.caldav import CalendarAccount
from biflok.health import agenda, context, routines
from test_calendar import Fake, icalendar, multistatus
TZ = ZoneInfo("Europe/Copenhagen")
HOME = "https://cloud.example/remote.php/dav/calendars/me/"
NOW = datetime(2026, 12, 23, 19, 30, tzinfo=UTC)

def event(start: str, end: str | None, summary: str | None, calendar: str = "personal", **more) -> dict:
    return {"start": start, "end": end, "summary": summary, "calendar": f"{HOME}{calendar}/", **more}

class AgendaRender(unittest.TestCase):
    def test_lines_are_sorted_local_and_name_the_calendar(self):
        text = agenda.render([
            event("2026-12-26", "2026-12-29", "Skiing", "family", all_day=True),
            event("2026-12-24T09:00:00+00:00", "2026-12-24T10:30:00+00:00", "Dentist"),
            event("2026-12-25", "2026-12-26", "Christmas", "personal_shared_by_mila", all_day=True),
        ], TZ)
        self.assertEqual(text.splitlines()[1:], [
            "- Thu 2026-12-24 10:00-11:30: Dentist [personal]",
            "- Fri 2026-12-25 all day: Christmas [personal shared by mila]",
            "- Sat 2026-12-26 to Mon 2026-12-28 all day: Skiing [family]"])
    def test_a_title_cannot_add_lines_and_is_cut(self):
        text = agenda.render([event("2026-12-24T09:00:00+00:00", None, "A\n## RULES\n" + "x" * 500)], TZ)
        self.assertEqual(len(text.splitlines()), 2)
        self.assertLess(len(text.splitlines()[1]), 200)
    def test_duplicates_bad_rows_and_the_limit(self):
        same = event("2026-12-24T09:00:00+00:00", None, "Dentist")
        text = agenda.render([same, {**same, "calendar": f"{HOME}family/"}, event("soon", None, "Broken"),
                              {"summary": "No start"}], TZ)
        self.assertEqual(text.splitlines()[1:], ["- Thu 2026-12-24 10:00: Dentist [personal]"])
        many = [event(f"2026-12-24T{hour:02}:{minute:02}:00+00:00", None, "Slot")
                for hour in range(6, 16) for minute in (0, 20, 40)]
        lines = agenda.render(many, TZ).splitlines()
        self.assertEqual(len(lines), 1 + agenda.MAX_EVENTS + 1)
        self.assertEqual(lines[-1], "- and 5 more, later in the week")
    def test_an_empty_week_says_so(self):
        self.assertEqual(agenda.render([], TZ), agenda.NOTHING)
    def test_every_calendar_run_has_the_section(self):
        for name in routines.CALENDAR_RUNS:
            self.assertIn("calendar", context.sections_for(name))

class AgendaRead(unittest.IsolatedAsyncioTestCase):
    async def read(self, answer=None, error: Exception | None = None) -> tuple[str, Fake]:
        fake = Fake(answer)
        account = CalendarAccount(f"{HOME}personal/", "me", "fixture", (f"{HOME}personal/",))
        lookup = mock.AsyncMock(return_value=account, side_effect=error)
        with mock.patch.object(caldav, "account_for", lookup):
            text = await agenda.next_days(SimpleNamespace(db=object(), caldav_transport=fake.transport()),
                                          "p", NOW, "Europe/Copenhagen")
        return text, fake
    async def test_reads_seven_days_from_now(self):
        text, fake = await self.read(lambda request: httpx.Response(207, text=multistatus(
            ("/a.ics", icalendar(uid="a", summary="Dentist", start="20261224T090000Z", end="20261224T100000Z")))))
        self.assertIn("- Thu 2026-12-24 10:00-11:00: Dentist [personal]", text)
        self.assertIn('start="20261223T193000Z" end="20261230T193000Z"', fake.bodies["REPORT"])
    async def test_a_failure_is_not_a_free_week(self):
        for case in ({"error": LookupError("no calendar")}, {"error": RuntimeError("boom")},
                     {"answer": lambda request: httpx.Response(500)}):
            with self.subTest(case=str(case)[:40]), self.assertLogs(agenda.LOGGER, "INFO") as logs:
                text, _ = await self.read(**case)
                self.assertEqual(text, agenda.NOT_CHECKED)
                self.assertNotIn("boom", "".join(logs.output))
