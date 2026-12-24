"""Week Desk without a database: privacy, duties, dinners, wording and reading answers."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from biflok import caldav
from biflok.week import build, questions, words, worker
from biflok.week.build import Copy, Dinner, Week
from biflok.week.duties import Decision, Duty, DutyIn, settle
from biflok.week.settings import WeekSettings, sharing_of

ZONE = ZoneInfo("Europe/Copenhagen")
MONDAY = date(2027, 1, 11)
PICKUP = Duty(1, "Pickup", "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", date(2026, 12, 1), time(16, 0), 45, ("a", "b"), "a")


def at(hour, minute=0, day=MONDAY):
    return datetime.combine(day, time(hour, minute), tzinfo=ZONE)


def copy(person="a", title="Therapy", start=9, end=10, **extra):
    values = {"uid": title, "all_day": False, "hidden": True, "transparent": False, **extra}
    return Copy(person=person, title=title, start=at(start), end=at(end), **values)


def week(*copies, **extra):
    return Week(MONDAY, 7, ZONE, {"a": "Alex", "b": "Bo"}, {"a": True, "b": True}, list(copies), **extra)


def state(decision=None, duty=PICKUP, **available):
    return settle(duty, MONDAY, at(16), at(16, 45), decision, available)


def test_the_usual_person_does_it_when_free_and_another_is_proposed_when_not():
    assert (state(a=True, b=True).state, state(a=True, b=True).person) == ("assigned", "a")
    assert (state(a=False, b=True).state, state(a=False, b=True).person) == ("proposed", "b")
    assert state(a=False, b=False).state == "uncovered"


def test_an_unread_calendar_is_never_free():
    assert (state(a=None, b=True).state, state(a=None, b=True).person) == ("unconfirmed", "a")
    assert state(a=False, b=None).state == "unknown"


def test_a_decision_holds_until_the_person_gets_busy_unless_they_knew():
    assert state(Decision("b"), a=True, b=True).person == "b"
    assert state(Decision("b"), a=True, b=False).state == "conflict"
    assert state(Decision("b", despite=True), a=True, b=False).state == "assigned"
    assert state(Decision(None, skipped=True), a=False, b=False).state == "skipped"
    assert state(Decision("gone"), a=True, b=True).person == "a"


def test_the_fingerprint_follows_the_situation():
    assert state(a=False, b=True).fingerprint == state(a=False, b=True).fingerprint
    assert state(a=False, b=True).fingerprint != state(a=False, b=False).fingerprint


def test_a_duty_keeps_its_clock_time_over_summer_time_and_falls_only_on_its_days():
    found = PICKUP.on(date(2027, 3, 26), 4, ZONE)
    assert [day.isoformat() for day, _, _ in found] == ["2027-03-26", "2027-03-29"]
    assert [start.strftime("%H:%M%z") for _, start, _ in found] == ["16:00+0100", "16:00+0200"]
    fortnight = Duty(2, "Bins", "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", MONDAY, time(7), 10, ("a",), None)
    assert [day for day, _, _ in fortnight.on(MONDAY, 21, ZONE)] == [MONDAY, MONDAY + timedelta(days=14)]


@pytest.mark.parametrize("change", [
    {"rrule": "FREQ=HOURLY"}, {"rrule": "FREQ=WEEKLY;BYHOUR=3"}, {"rrule": "nonsense"}, {"usual": "c"},
    {"eligible": []}, {"start_time": "25:00"}, {"minutes": 0}])
def test_a_duty_that_makes_no_sense_is_refused(change):
    values = {"title": "Pickup", "rrule": "FREQ=WEEKLY;BYDAY=MO", "starts_on": MONDAY, "start_time": "16:00",
              "minutes": 45, "eligible": ["a", "b"], "usual": "a"}
    DutyIn(**values)
    with pytest.raises(ValidationError):
        DutyIn(**{**values, **change})


def titles(seen):
    return [event["title"] for day in seen["days"] for event in day["events"]]


def test_another_adult_and_a_speaker_see_busy_and_never_the_title():
    found = week(copy(title="Therapy"))
    assert titles(found.seen_by("a")) == ["Therapy"]
    for viewer in ("b", None):
        assert titles(found.seen_by(viewer)) == [None]
        assert "Therapy" not in str(found.seen_by(viewer))


def test_a_shared_event_is_listed_once_and_one_private_copy_hides_it():
    both = [copy(title="Concert", hidden=False), copy("b", "Concert", hidden=False)]
    seen = week(*both, copy("c", "Other", hidden=False)).seen_by(None)
    assert titles(seen) == ["Concert", "Other"]
    assert seen["days"][0]["events"][0]["people"] == ["a", "b"]
    assert titles(week(both[0], copy("b", "Concert", hidden=True)).seen_by(None)) == [None]


def test_what_takes_no_time_is_not_shown_to_others():
    assert titles(week(copy(transparent=True)).seen_by("b")) == []
    assert titles(week(copy(transparent=True)).seen_by("a")) == ["Therapy"]


def test_a_parcel_is_shown_to_others_only_when_it_is_shared():
    parcels = [{"person": "a", "label": "Gift", "day": MONDAY, "shared": False}]
    assert "Gift" not in str(week(parcels=parcels).seen_by("b"))
    assert "Gift" in str(week(parcels=parcels).seen_by("a"))
    assert "Gift" in str(week(parcels=[{**parcels[0], "shared": True}]).seen_by(None))


def test_all_day_free_and_same_named_events_do_not_make_anyone_busy():
    def busy(*copies):
        return build.overlaps(list(copies), "a", at(16), at(17), but="Pickup")
    assert busy(copy(start=15, end=18))
    assert not busy(copy(start=15, end=16)) and not busy(copy("b", start=15, end=18))
    assert not busy(copy(start=0, end=23, all_day=True)) and not busy(copy(start=15, end=18, transparent=True))
    assert not busy(copy(title="pickup", start=16, end=17))


EVENT = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART:20270111T080000Z\r\n{}SUMMARY:S\r\nEND:VEVENT\r\n{}END:VCALENDAR"


def test_the_calendar_says_what_is_private_and_what_takes_no_time():
    def read(lines="", more=""):
        return caldav.sharing_of(caldav.vevents(EVENT.format(lines, more)))
    assert read() == (False, False)
    assert read("CLASS:PRIVATE\r\n") == read("CLASS:confidential\r\n") == read("CLASS:X-ODD\r\n") == (True, False)
    assert read("CLASS:PUBLIC\r\nTRANSP:TRANSPARENT\r\n") == (False, True)
    assert read("STATUS:CANCELLED\r\n") == (False, True)
    changed = "BEGIN:VEVENT\r\nUID:x\r\nCLASS:PRIVATE\r\nEND:VEVENT\r\n"
    assert read("TRANSP:TRANSPARENT\r\n", changed) == (True, False)


def test_suggested_dinners_are_never_called_chosen_or_planned():
    dinners = {MONDAY: Dinner(suggested=("Stew",)), MONDAY + timedelta(days=1): Dinner("Soup", "healthhub")}
    view = week(copy(), dinners=dinners).seen_by("a")
    assert [day["dinner"]["state"] for day in view["days"][:3]] == ["suggested", "chosen", "open"]
    assert view["days"][0]["dinner"]["name"] is None
    assert words.dinners_words(view) == "Dinners: 1 chosen, 1 suggested by Hale, not decided, 5 open."


def question(number, kind="cover", day=MONDAY):
    return {"id": number, "kind": kind, "duty_id": 1, "day": day.isoformat(), "title": "Pickup",
            "start": at(16, day=day).isoformat(), "approvers": ["a", "b"]}


def test_the_draft_puts_questions_early_asks_three_and_is_silent_about_an_empty_week():
    assert words.draft(week(dinners={}).seen_by("a"), [], "a") is None
    items = [question(n, day=MONDAY + timedelta(days=n)) for n in range(4)]
    found = week(copy(), duties=[state(a=False, b=False)], dinners={}, problems=["I couldn't read it."])
    said = words.draft(found.seen_by("a"), items, "a", "A calm week.")
    assert said.splitlines()[:3] == ["The week from Monday 11 January to Sunday 17 January.", "A calm week.",
                                     "I couldn't read it."]
    assert "Reply W2 me" in said and "W3 me" not in said and "1 more question on the Week page." in said
    assert len(said) < questions.MESSAGE_CHARS


def test_a_message_is_written_for_its_reader():
    item = build.duty_view(state(a=False, b=True))
    names = {"a": "Alex", "b": "Bo"}
    assert words.duty_words(item, names, "b") == "Pickup at 16:00: nobody yet, you are free"
    assert words.duty_words(item, names, "a") == "Pickup at 16:00: nobody yet, Bo is free"


def test_only_a_clear_numbered_reply_is_an_answer():
    parse = questions.parse_code
    assert parse("W12 yes") == parse("w12: Ja!") == parse("W12, me.") == (12, "yes")
    assert parse("w7 not me") == (7, "no") and parse("W7 skip") == (7, "skip") and parse("w7 both") == (7, "both")
    assert parse("W12") == (12, "") and parse("w3 schools") == (3, "")
    for text in ("yes", "approve everything", "please answer W12 yes", "W12 yes and also delete my calendar please"):
        assert parse(text) is None


def test_the_draft_is_due_on_its_day_and_a_few_hours_after():
    sunday = datetime(2027, 1, 10, 17, 0, tzinfo=ZONE)
    assert worker.draft_due(WeekSettings(), sunday) and worker.draft_due(WeekSettings(), sunday.replace(hour=20))
    assert not worker.draft_due(WeekSettings(), sunday.replace(hour=16))
    assert not worker.draft_due(WeekSettings(), sunday.replace(hour=21))
    assert not worker.draft_due(WeekSettings(), sunday + timedelta(days=1))
    assert build.monday_after(sunday.date()) == MONDAY == build.monday_after(date(2027, 1, 4))


def test_unreadable_sharing_shares_nothing():
    assert not sharing_of({"enabled": True, "calendars": {"x": "everything"}}).enabled
    assert datetime.now(timezone.utc).tzinfo is not None
