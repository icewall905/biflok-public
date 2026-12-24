"""The calendar bee: settings, the words it sends and what one pass queues (no database)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from biflok import calendar_bee
from biflok.calendar_api import ModelUnavailable, analyse

ZONE = ZoneInfo("Europe/Copenhagen")
DAY = date(2027, 1, 5)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def event(summary, start, end, **extra):
    return {"uid": summary, "href": f"/cal/{summary}.ics", "summary": summary, "start": start,
            "end": end, "all_day": False, **extra}


def test_settings_fall_back_to_defaults_and_keep_what_is_readable():
    assert calendar_bee.settings_of(None).model_dump() == calendar_bee.BeeSettings().model_dump()
    mixed = calendar_bee.settings_of({"morning": {"enabled": True, "time": "25:00"},
                                      "before": {"enabled": True, "minutes": 15}})
    assert mixed.morning.enabled is False  # the unreadable part falls back whole
    assert (mixed.before.enabled, mixed.before.minutes) == (True, 15)
    assert calendar_bee.settings_of('{"morning": {"enabled": true, "time": "7:05"}}').morning.time == "07:05"
    assert calendar_bee.settings_of({"morning": {"enabled": True}}).active


def test_morning_time_must_be_a_clock():
    with pytest.raises(ValueError):
        calendar_bee.MorningSettings(time="noon")
    with pytest.raises(ValueError):
        calendar_bee.BeforeSettings(minutes=0)


def test_morning_due_inside_its_window_and_not_on_weekends_when_asked():
    settings = calendar_bee.MorningSettings(enabled=True, time="07:30", weekends=False)
    tuesday = datetime(2027, 1, 5, 7, 45, tzinfo=ZONE)
    assert calendar_bee._morning_due(settings, tuesday)
    assert not calendar_bee._morning_due(settings, tuesday.replace(hour=7, minute=10))
    assert not calendar_bee._morning_due(settings, tuesday.replace(hour=10))
    assert not calendar_bee._morning_due(settings, datetime(2027, 1, 9, 7, 45, tzinfo=ZONE))
    assert not calendar_bee._morning_due(settings.model_copy(update={"enabled": False}), tuesday)


def test_morning_text_lists_the_day_and_what_was_found():
    events = [
        event("Standup", "2027-01-05T09:00:00+01:00", "2027-01-05T09:15:00+01:00"),
        event("Design review", "2027-01-05T10:00:00+01:00", "2027-01-05T11:30:00+01:00", location="Room 3"),
        event("1:1 with Anna", "2027-01-05T11:00:00+01:00", "2027-01-05T11:30:00+01:00"),
        {"uid": "b", "summary": "Mum's birthday", "start": "2027-01-05", "end": "2027-01-06", "all_day": True},
    ]
    found = analyse(events, ZONE, DAY, 1)
    words = calendar_bee.morning_text(events, found, ZONE, DAY, name="Hugo",
                                      summary="A busy morning.", tips=["Leave early"])
    assert words.startswith("Good morning, Hugo! Today, Tuesday 5 January: 3 events.")
    assert "• 10:00–11:30 Design review (Room 3)" in words
    assert "All day: Mum's birthday" in words
    assert "Clash: Design review and 1:1 with Anna overlap by 30 min." in words
    assert "Longest free stretch: 11:30–18:00." in words
    assert "A busy morning.\nTip: Leave early" in words
    assert calendar_bee.morning_text([], analyse([], ZONE, DAY, 1), ZONE, DAY) == (
        "Good morning! Your calendar is clear today (Tuesday 5 January).")


def test_ping_text_says_when_and_where():
    dentist = event("Dentist", "2027-01-05T13:00:00+01:00", "2027-01-05T14:00:00+01:00",
                    location="Nørrebrogade 12", description="Bring the\ninsurance card")
    assert calendar_bee.ping_text(dentist, ZONE, 15) == (
        "In 15 minutes: Dentist at 13:00–14:00. Where: Nørrebrogade 12. "
        "Notes: Bring the insurance card")
    assert calendar_bee.ping_text(dentist, ZONE, 60).startswith("In 1 hour: Dentist")
    assert calendar_bee.ping_text(dentist, ZONE, 15, late=True).startswith("Starting soon: Dentist")


def test_keys_are_stable_per_day_and_occurrence():
    dentist = event("Dentist", "2027-01-05T13:00:00+01:00", "2027-01-05T14:00:00+01:00")
    assert calendar_bee.morning_key("hugo", DAY) == calendar_bee.morning_key("hugo", DAY)
    assert calendar_bee.morning_key("hugo", DAY) != calendar_bee.morning_key("mila", DAY)
    assert calendar_bee.ping_key("hugo", dentist, 10) != calendar_bee.ping_key("hugo", dentist, 15)
    moved = {**dentist, "start": "2027-01-12T13:00:00+01:00"}
    assert calendar_bee.ping_key("hugo", dentist, 10) != calendar_bee.ping_key("hugo", moved, 10)


@pytest.fixture
def world(monkeypatch):
    jobs: dict = {}
    events: list = []

    async def profile_of(state, person):
        return ZONE, {}, "Hugo"

    async def client(state, person):
        return object() if state.calendar else None

    async def agenda(client, first, last, zone):
        return [item for item in events
                if item.get("all_day") or (datetime.fromisoformat(item["start"]) < last
                                           and datetime.fromisoformat(item["end"]) > first)]

    async def queued(engine, person, key):
        return key in jobs

    async def queue(engine, person, key, message, due_at):
        if key in jobs:
            return False
        jobs[key] = (message, due_at)
        return True

    async def model_json(state, system, user_text, **kwargs):
        if state.model is None:
            raise ModelUnavailable
        state.prompts.append(user_text)
        return state.model

    monkeypatch.setattr(calendar_bee, "profile_of", profile_of)
    monkeypatch.setattr(calendar_bee, "_client", client)
    monkeypatch.setattr(calendar_bee, "_agenda", agenda)
    monkeypatch.setattr(calendar_bee, "queued", queued)
    monkeypatch.setattr(calendar_bee, "queue", queue)
    monkeypatch.setattr(calendar_bee, "model_json", model_json)
    state = SimpleNamespace(db=None, calendar=True, model=None, prompts=[])
    return SimpleNamespace(state=state, jobs=jobs, events=events)


def _settings(**parts):
    return calendar_bee.BeeSettings.model_validate(parts)


@pytest.mark.anyio
async def test_one_morning_note_per_day_with_the_models_words(world):
    world.events.append(event("Standup", "2027-01-05T09:00:00+01:00", "2027-01-05T09:15:00+01:00"))
    world.state.model = {"summary": "One short meeting, then a free day.", "tips": ["Plan the afternoon"]}
    settings = _settings(morning={"enabled": True, "time": "07:30"})
    now = datetime(2027, 1, 5, 6, 40, tzinfo=timezone.utc)  # 07:40 in Copenhagen
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now) == 1
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now + timedelta(minutes=2)) == 0
    (message, due), = world.jobs.values()
    assert due == now
    assert "• 09:00–09:15 Standup" in message and "One short meeting" in message
    assert "Tip: Plan the afternoon" in message
    assert '"Standup"' in world.state.prompts[0]


@pytest.mark.anyio
async def test_morning_note_is_plain_without_a_model_and_skipped_when_empty_if_asked(world):
    settings = _settings(morning={"enabled": True, "time": "07:30", "skip_empty": True})
    now = datetime(2027, 1, 5, 6, 40, tzinfo=timezone.utc)
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now) == 0
    world.events.append(event("Standup", "2027-01-05T09:00:00+01:00", "2027-01-05T09:15:00+01:00"))
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now) == 1
    (message, _), = world.jobs.values()
    assert "Tip:" not in message


@pytest.mark.anyio
async def test_no_calendar_sends_nothing(world):
    world.state.calendar = False
    settings = _settings(morning={"enabled": True, "time": "07:30"}, before={"enabled": True})
    assert await calendar_bee.tick_person(
        world.state, "hugo", settings, datetime(2027, 1, 5, 6, 40, tzinfo=timezone.utc)) == 0


@pytest.mark.anyio
async def test_pings_are_queued_ahead_once_and_skip_all_day_and_started_events(world):
    world.events.extend([
        event("Dentist", "2027-01-05T13:00:00+01:00", "2027-01-05T14:00:00+01:00"),
        event("Started", "2027-01-05T12:30:00+01:00", "2027-01-05T13:30:00+01:00"),
        event("Later", "2027-01-05T15:00:00+01:00", "2027-01-05T16:00:00+01:00"),
        {"uid": "trip", "summary": "Trip", "start": "2027-01-05", "end": "2027-01-06", "all_day": True},
    ])
    settings = _settings(before={"enabled": True, "minutes": 15})
    now = datetime(2027, 1, 5, 11, 35, tzinfo=timezone.utc)  # 12:35 local
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now) == 1
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now + timedelta(minutes=2)) == 0
    (message, due), = world.jobs.values()
    assert message.startswith("In 15 minutes: Dentist at 13:00–14:00.")
    assert due == datetime(2027, 1, 5, 11, 45, tzinfo=timezone.utc)


@pytest.mark.anyio
async def test_a_ping_whose_time_has_passed_says_starting_soon_and_goes_now(world):
    world.events.append(event("Dentist", "2027-01-05T13:00:00+01:00", "2027-01-05T14:00:00+01:00"))
    settings = _settings(before={"enabled": True, "minutes": 30})
    now = datetime(2027, 1, 5, 11, 55, tzinfo=timezone.utc)  # 12:55 local, 5 min before
    assert await calendar_bee.tick_person(world.state, "hugo", settings, now) == 1
    (message, due), = world.jobs.values()
    assert message.startswith("Starting soon: Dentist")
    assert due == now
