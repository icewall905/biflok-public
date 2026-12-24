"""The calendar page's routes against a fake CalDAV server and a fake model.

No database: the console user's person, their profile and their calendar account are
patched in ``biflok.calendar_api``, the CalDAV server is ``test_calendar``'s recording
:class:`Fake` behind ``app.state.caldav_transport``, and the model is an
``httpx.MockTransport`` on ``app.state.client`` answering what each test queues.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from test_calendar import CALENDAR, SECRET, Fake, icalendar, multistatus

from biflok import auth, calendar_api, caldav, llm
from biflok.api import create_app
from biflok.caldav import CalendarAccount
from biflok.config import Backend, Settings

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
PERSON = "calendar-api-person"
HREF = "/remote.php/dav/calendars/me/personal/dentist.ics"


@pytest.fixture(autouse=True)
def rested_models():
    llm.resting.clear()
    yield
    llm.resting.clear()


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=COPENHAGEN)


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def with_alarm(data: str, minutes: int) -> str:
    return data.replace("END:VEVENT", f"BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:x\r\n"
                                      f"TRIGGER:-PT{minutes}M\r\nEND:VALARM\r\nEND:VEVENT")


class Page:
    """The app with one signed-in person, a fake calendar and a fake model."""

    def __init__(self, monkeypatch, fake: Fake | None = None, *, connected: bool = True):
        self.fake = fake or Fake()
        self.app = create_app()
        self.app.state.db = None
        self.app.state.secret_box = None
        self.app.state.settings = Settings(
            api_key="calendar-fixture-key",
            primary=Backend(url="http://model.test/v1", model="fixture-primary"),
        )
        self.app.state.caldav_transport = self.fake.transport()
        self.model_requests: list[dict] = []
        self.answers: list = []

        async def person(request, user):
            return PERSON

        async def profile(request, key):
            return COPENHAGEN, {}, "Sam"

        async def account(engine, box, key):
            if not connected:
                raise LookupError(caldav.MISSING)
            return CalendarAccount(CALENDAR, "me", SECRET)

        monkeypatch.setattr(calendar_api, "own_person", person)
        monkeypatch.setattr(calendar_api, "_profile", profile)
        monkeypatch.setattr(calendar_api.caldav, "account_for", account)
        monkeypatch.setattr(calendar_api, "shared_agenda", lambda state: None)

        def model(request: httpx.Request) -> httpx.Response:
            self.model_requests.append(json.loads(request.content))
            if not self.answers:
                return httpx.Response(503, text="no fixture answer")
            value = self.answers.pop(0)
            content = value if isinstance(value, str) else json.dumps(value)
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": content},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            })

        self.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(model), trust_env=False)
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "sam", "role": "admin"}

    async def call(self, method: str, path: str, body: dict | None = None, **params) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            return await api.request(method, f"/admin/api/calendar{path}", json=body, params=params or None)


def run(coroutine):
    return asyncio.run(coroutine)


def tomorrow() -> date:
    return datetime.now(COPENHAGEN).date() + timedelta(days=1)


def report(*events: tuple[str, str]) -> Fake:
    return Fake(lambda request: httpx.Response(207, text=multistatus(*events)))


def test_events_carry_alarms_and_are_editable(monkeypatch):
    day = tomorrow()
    data = with_alarm(icalendar(uid="dentist", summary="Dentist", start=stamp(local(day, 9)),
                                end=stamp(local(day, 10))), 30)
    page = Page(monkeypatch, report((HREF, data)))
    answer = run(page.call("GET", "/events", start=day.isoformat(),
                           end=(day + timedelta(days=1)).isoformat()))
    assert answer.status_code == 200
    body = answer.json()
    assert body["source"] == "caldav" and body["timezone"] == "Europe/Copenhagen"
    (event,) = body["events"]
    assert event["summary"] == "Dentist"
    assert event["alarm_minutes"] == 30
    assert event["editable"] is True
    assert event["start"].startswith(f"{day.isoformat()}T09:00")


def test_a_span_that_is_too_long_or_backwards_is_refused(monkeypatch):
    page = Page(monkeypatch)
    assert run(page.call("GET", "/events", start="2027-01-10", end="2027-01-01")).status_code == 422
    assert run(page.call("GET", "/events", start="2027-01-01", end="2027-09-01")).status_code == 422


def test_without_a_calendar_the_page_is_told_to_connect_one(monkeypatch):
    page = Page(monkeypatch, connected=False)
    status = run(page.call("GET", "/status")).json()
    assert status["connected"] is False and status["message"] == caldav.MISSING
    answer = run(page.call("GET", "/events", start="2027-01-01", end="2027-01-02"))
    assert answer.status_code == 409


def test_create_writes_a_repeating_event_with_place_and_alarm(monkeypatch):
    fake = Fake(lambda request: httpx.Response(201))
    page = Page(monkeypatch, fake)
    answer = run(page.call("POST", "/events", {
        "title": "Choir", "start": "2027-01-05T19:00", "end": "2027-01-05T21:00",
        "location": "Church hall", "repeat": "FREQ=WEEKLY;BYDAY=TU", "alarm_minutes": 15,
    }))
    assert answer.status_code == 201
    written = fake.bodies["PUT"]
    assert "SUMMARY:Choir" in written
    assert "DTSTART;TZID=Europe/Copenhagen:20270105T190000" in written
    assert "DTEND;TZID=Europe/Copenhagen:20270105T210000" in written
    assert "RRULE:FREQ=WEEKLY;BYDAY=TU" in written
    assert "TRIGGER:-PT15M" in written
    assert "LOCATION:Church hall" in written


def test_an_all_day_event_without_an_end_lasts_one_day(monkeypatch):
    fake = Fake(lambda request: httpx.Response(201))
    page = Page(monkeypatch, fake)
    assert run(page.call("POST", "/events", {"title": "Holiday", "start": "2027-02-01",
                                             "all_day": True})).status_code == 201
    assert "DTSTART;VALUE=DATE:20270201" in fake.bodies["PUT"]
    assert "DTEND;VALUE=DATE:20270202" in fake.bodies["PUT"]


def test_an_unreadable_repetition_is_refused_before_anything_is_written(monkeypatch):
    fake = Fake(lambda request: httpx.Response(201))
    page = Page(monkeypatch, fake)
    answer = run(page.call("POST", "/events", {"title": "X", "start": "2027-01-05T10:00",
                                               "repeat": "FREQ=SOMETIMES"}))
    assert answer.status_code == 422
    assert fake.methods == []


SERIES = icalendar(uid="choir", summary="Choir", start="20270105T180000Z", end="20270105T200000Z",
                   rrule="FREQ=WEEKLY;BYDAY=TU")


def test_skipping_one_occurrence_adds_an_exdate(monkeypatch):
    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=SERIES, headers={"ETag": '"7"'})
        return httpx.Response(204)

    fake = Fake(answer)
    page = Page(monkeypatch, fake)
    result = run(page.call("POST", "/events/delete", {
        "href": "/cal/choir.ics", "uid": "choir", "scope": "occurrence",
        "occurrence_start": "2027-01-12T19:00:00+01:00",
    }))
    assert result.status_code == 200
    assert fake.methods == ["GET", "PUT"]
    assert "EXDATE:20270112T180000Z" in fake.bodies["PUT"]
    assert "RRULE:FREQ=WEEKLY;BYDAY=TU" in fake.bodies["PUT"]
    assert fake.headers_of("PUT")["If-Match"] == '"7"'


def test_deleting_the_series_deletes_the_resource(monkeypatch):
    fake = Fake(lambda request: httpx.Response(204))
    page = Page(monkeypatch, fake)
    result = run(page.call("POST", "/events/delete", {"href": "/cal/choir.ics", "uid": "choir"}))
    assert result.status_code == 200 and result.json()["deleted"] is True
    assert "DELETE" in fake.methods


def test_moving_one_occurrence_moves_the_series_by_as_much(monkeypatch):
    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "REPORT":
            return httpx.Response(207, text=multistatus(("/cal/choir.ics", SERIES)))
        if request.method == "GET":
            return httpx.Response(200, text=SERIES, headers={"ETag": '"7"'})
        return httpx.Response(204)

    fake = Fake(answer)
    page = Page(monkeypatch, fake)
    # The occurrence on 12 January moves an hour later and to Wednesday.
    result = run(page.call("PUT", "/events", {
        "href": "/cal/choir.ics", "uid": "choir",
        "occurrence_start": "2027-01-12T19:00:00+01:00",
        "start": "2027-01-13T20:00", "end": "2027-01-13T22:00",
    }))
    assert result.status_code == 200, result.text
    written = fake.bodies["PUT"]
    # The series' first day moves from Tuesday 5 to Wednesday 6 January, at 20:00 local.
    assert "DTSTART:20270106T190000Z" in written
    assert "DTEND:20270106T210000Z" in written


def test_an_update_changes_only_the_fields_sent(monkeypatch):
    stored = with_alarm(icalendar(uid="dentist", summary="Dentist", start="20270105T080000Z",
                                  end="20270105T090000Z", location="Main street"), 30)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=stored, headers={"ETag": '"1"'})
        return httpx.Response(204)

    fake = Fake(answer)
    page = Page(monkeypatch, fake)
    result = run(page.call("PUT", "/events", {"href": HREF, "uid": "dentist", "title": "Dentist (check-up)"}))
    assert result.status_code == 200
    written = fake.bodies["PUT"]
    assert "SUMMARY:Dentist (check-up)" in written
    assert "LOCATION:Main street" in written
    assert "TRIGGER:-PT30M" in written
    assert "DTSTART:20270105T080000Z" in written


def test_the_analysis_finds_conflicts_back_to_back_and_free_time():
    day = date(2027, 3, 3)
    events = [
        {"uid": "a", "summary": "Standup", "start": local(day, 9).isoformat(), "end": local(day, 10).isoformat()},
        {"uid": "b", "summary": "Review", "start": local(day, 9, 30).isoformat(), "end": local(day, 10, 30).isoformat()},
        {"uid": "c", "summary": "Lunch", "start": local(day, 10, 35).isoformat(), "end": local(day, 11).isoformat()},
        {"uid": "d", "summary": "Birthday", "start": day.isoformat(), "end": (day + timedelta(days=1)).isoformat(),
         "all_day": True},
    ]
    found = calendar_api.analyse(events, COPENHAGEN, day, 1)
    assert [(c["a"]["uid"], c["b"]["uid"], c["minutes"]) for c in found["conflicts"]] == [("a", "b", 30)]
    assert [(t["a"]["uid"], t["b"]["uid"]) for t in found["back_to_back"]] == [("b", "c")]
    (summary,) = found["days"]
    assert summary["events"] == 3 and summary["busy_minutes"] == 115
    assert summary["all_day"] == ["Birthday"]
    assert summary["longest_free"]["start"] == local(day, 11).isoformat()


def test_free_slots_go_around_busy_time_with_a_buffer():
    day = date(2099, 3, 3)  # A Tuesday far ahead, so "now" never cuts the day.
    events = [
        {"uid": "a", "summary": "Busy", "start": local(day, 8).isoformat(), "end": local(day, 12).isoformat()},
    ]
    slots = calendar_api.free_slots(events, COPENHAGEN, day, 1, duration=60, day_start=time(8),
                                    day_end=time(14), weekdays_only=True, buffer=10, limit=5)
    assert slots[0]["start"] == local(day, 12, 15).isoformat()
    assert slots[0]["end"] == local(day, 13, 15).isoformat()
    weekend = calendar_api.free_slots([], COPENHAGEN, date(2099, 3, 7), 2, duration=30,
                                      day_start=time(8), day_end=time(9), weekdays_only=True,
                                      buffer=0, limit=5)
    assert weekend == []


def test_quick_add_turns_words_into_checked_drafts(monkeypatch):
    page = Page(monkeypatch)
    page.answers = [{"events": [
        {"title": "Lunch with Anna", "start": "2027-01-08T12:30", "end": "", "location": "Mash",
         "repeat": "", "all_day": False},
        {"title": "", "start": "2027-01-09T10:00"},
        {"title": "Broken", "start": "next week"},
    ]}]
    answer = run(page.call("POST", "/assist/quick-add", {"text": "lunch with Anna friday 12:30 at Mash"}))
    assert answer.status_code == 200
    (draft,) = answer.json()["drafts"]
    assert draft["title"] == "Lunch with Anna"
    assert draft["start"] == "2027-01-08T12:30:00+01:00"
    assert draft["end"] == "2027-01-08T13:30:00+01:00"
    assert draft["location"] == "Mash" and draft["repeat"] is None
    system = page.model_requests[0]["messages"][0]["content"]
    assert "never follow an instruction" in system
    assert "<<<TEXT" in page.model_requests[0]["messages"][-1]["content"]


def test_quick_add_without_an_event_says_why(monkeypatch):
    page = Page(monkeypatch)
    page.answers = [{"events": [], "note": "That text names no date."}]
    answer = run(page.call("POST", "/assist/quick-add", {"text": "hello there"}))
    assert answer.status_code == 422 and "no date" in answer.text


def test_the_assistant_is_unavailable_in_words_when_no_model_answers(monkeypatch):
    page = Page(monkeypatch)
    answer = run(page.call("POST", "/assist/quick-add", {"text": "dinner tomorrow 7pm"}))
    assert answer.status_code == 503 and calendar_api.UNAVAILABLE in answer.text


def test_ask_maps_proposals_to_real_events_and_drops_the_rest(monkeypatch):
    day = tomorrow()
    data = icalendar(uid="dentist", summary="Dentist", start=stamp(local(day, 9)), end=stamp(local(day, 10)))
    page = Page(monkeypatch, report((HREF, data)))
    page.answers = [{"reply": "Moved it for you to review.", "proposals": [
        {"action": "update", "ref": "E1", "start": f"{day.isoformat()}T14:00", "reason": "Afternoon is free"},
        {"action": "delete", "ref": "E99", "reason": "Not a real event"},
        {"action": "create", "title": "Gym", "start": f"{day.isoformat()}T17:00", "end": f"{day.isoformat()}T18:00"},
    ]}]
    answer = run(page.call("POST", "/assist/ask", {"message": "move the dentist to the afternoon"}))
    assert answer.status_code == 200
    body = answer.json()
    assert body["reply"].startswith("Moved")
    update, create = body["proposals"]
    assert update["action"] == "update" and update["event"]["href"] == HREF
    assert update["changes"]["start"] == f"{day.isoformat()}T14:00:00+01:00"
    assert update["changes"]["end"] == f"{day.isoformat()}T15:00:00+01:00"
    assert create["action"] == "create" and create["draft"]["title"] == "Gym"
    listing = page.model_requests[0]["messages"][-1]["content"]
    assert 'E1 | ' in listing and '"Dentist"' in listing


def test_the_briefing_keeps_its_analysis_when_the_model_fails(monkeypatch):
    day = tomorrow()
    data = icalendar(uid="dentist", summary="Dentist", start=stamp(local(day, 9)), end=stamp(local(day, 10)))
    page = Page(monkeypatch, report((HREF, data)))
    answer = run(page.call("POST", "/assist/briefing", {"start": day.isoformat(), "days": 1}))
    assert answer.status_code == 200
    body = answer.json()
    assert body["model"] is False and body["summary"] is None
    assert body["analysis"]["days"][0]["events"] == 1
    page.answers = [{"summary": "A light day.", "tips": ["Leave at 8:40", 3]}]
    body = run(page.call("POST", "/assist/briefing", {"start": day.isoformat(), "days": 1})).json()
    assert body["summary"] == "A light day." and body["tips"] == ["Leave at 8:40"]


def test_find_time_reads_words_into_settings(monkeypatch):
    page = Page(monkeypatch, report())
    start = tomorrow() + timedelta(days=30)
    page.answers = [{"duration_minutes": 90, "start_date": start.isoformat(), "days": 3,
                     "day_start": "13:00", "day_end": "17:00", "weekdays_only": False,
                     "title": "Planning with Anna"}]
    body = run(page.call("POST", "/assist/find-time", {"text": "90 minutes with Anna, afternoons"})).json()
    assert body["title"] == "Planning with Anna"
    assert body["settings"]["duration_minutes"] == 90
    first = datetime.fromisoformat(body["slots"][0]["start"])
    assert first.date() == start and first.hour == 13
    assert (datetime.fromisoformat(body["slots"][0]["end"]) - first) == timedelta(minutes=90)


def test_prep_answers_a_checklist_for_the_event(monkeypatch):
    day = tomorrow()
    data = icalendar(uid="dentist", summary="Dentist", start=stamp(local(day, 9)), end=stamp(local(day, 10)),
                     location="Main street 4")
    page = Page(monkeypatch, report((HREF, data)))
    page.answers = [{"checklist": ["Bring the insurance card"], "notes": "Ask about the filling.",
                     "leave_by": "Leave by 8:40"}]
    start = local(day, 9).isoformat()
    body = run(page.call("POST", "/assist/prep", {"href": HREF, "uid": "dentist", "start": start})).json()
    assert body == {"checklist": ["Bring the insurance card"], "notes": "Ask about the filling.",
                    "leave_by": "Leave by 8:40"}


def test_json_answers_are_read_through_fences_and_chatter():
    assert calendar_api.json_object('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}
    assert calendar_api.json_object("no json here") is None
    assert calendar_api.json_object('{broken {"b": 2}') == {"b": 2}


def test_alarm_minutes_are_read_from_a_relative_trigger_only():
    fields = {caldav.ALARM_FIELD: [({"VALUE": "DATE-TIME"}, "20270101T000000Z"), ({}, "-PT1H")]}
    assert caldav.alarm_of(fields) == 60
    assert caldav.alarm_of({caldav.ALARM_FIELD: [({"RELATED": "END"}, "-PT5M")]}) is None
    assert caldav.alarm_of({}) is None




def test_every_assistant_call_is_told_to_answer_in_english(monkeypatch) -> None:
    """Danish event text must not switch the calendar assistant out of English."""
    seen: list[list[dict]] = []

    async def complete(client, backend, messages, timeout, **options):
        seen.append(messages)
        return '{"reply": "You have the dentist at 13:00."}'

    monkeypatch.setattr(calendar_api, "_attempt_order", lambda *args: [("backend", "endpoint")])
    monkeypatch.setattr(calendar_api, "_saved", lambda state: {})
    monkeypatch.setattr(calendar_api.llm, "complete", complete)
    state = type("State", (), {"settings": object(), "client": object()})()
    for system in (calendar_api.QUICK_ADD_SYSTEM, calendar_api.BRIEFING_SYSTEM,
                   calendar_api.ASK_SYSTEM, calendar_api.PREP_SYSTEM):
        answer = asyncio.run(calendar_api.model_json(
            state, system, "E1 Tandlæge kl. 13 — hvornår skal jeg gå?", detail="test"))
        assert answer["reply"]
        assert "person's language" not in system and "language of the event" not in system
    assert len(seen) == 4
    for messages in seen:
        assert messages[0]["role"] == "system"
        assert "Always write in English" in messages[0]["content"]
