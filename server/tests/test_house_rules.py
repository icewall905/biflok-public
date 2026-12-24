"""House rules and routines without a database: what fires, what does not, what is a routine."""

from datetime import date, datetime, timedelta, timezone
import random
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from biflok.hive.runner import select_tools
from biflok.hive.schema import HaStateTrigger, TriggerSpec, is_reserved_trigger
from biflok.house import triggers
from biflok.house.messages import render, spoken_name
from biflok.house.patterns import Change, find
from biflok.house.triggers import Event, Known, Waiting, advance, in_window, on_event, on_time, replay

DOOR = "binary_sensor.main_door_sensor_opening"
START = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
ZONE = ZoneInfo("Europe/Copenhagen")


def rule(**values) -> HaStateTrigger:
    return HaStateTrigger(**{"entity_id": DOOR, "to": "on", **values})


def door(seconds: float, new: str, old: str | None = None) -> Event:
    return Event(DOOR, old or ("off" if new == "on" else "on"), new, START + timedelta(seconds=seconds))


def times(spec, events, until=7200):
    return [(item.at - START).total_seconds() for item in replay(spec, events, START + timedelta(seconds=until))]


def test_a_plain_change_fires_once_and_the_cooldown_holds_the_next():
    assert times(rule(), [door(0, "on"), door(5, "off"), door(60, "on")]) == [0]
    assert times(rule(cooldown_seconds=60), [door(0, "on"), door(5, "off"), door(60, "on")]) == [0, 60]


def test_a_door_must_stay_open_for_the_whole_time():
    spec = rule(for_seconds=600)
    assert times(spec, [door(0, "on"), door(599, "off")]) == []
    assert times(spec, [door(0, "on"), door(599, "off"), door(601, "on")]) == [1201]
    assert times(spec, [door(0, "on")]) == [600]


def test_a_door_opened_again_and_left_open_is_reported_when_the_cooldown_ends():
    again = [door(0, "on"), door(720, "off"), door(900, "on")]
    spec = rule(for_seconds=600, cooldown_seconds=1800)
    assert times(spec, again, until=86_400) == [600, 2400]
    assert times(spec, [*again, door(2000, "off")], until=86_400) == [600]


def test_a_sensor_can_be_reported_as_gone_for_a_while():
    spec = rule(to="unavailable", for_seconds=600)
    gone = [door(-60, "on"), door(0, "unavailable", "on")]
    assert times(spec, gone) == [600]
    assert replay(spec, gone, START + timedelta(hours=1))[0].state == "unavailable"
    assert times(spec, [*gone, door(300, "on", "unavailable")]) == []


def test_a_long_history_with_a_waiting_rule_is_looked_at_once_a_minute(monkeypatch):
    looks = []
    monkeypatch.setattr(triggers, "on_time", lambda spec, waiting, states, now: looks.append(now) or (waiting, None))
    power = "sensor.washer_power"
    events = [Event(power, "50", "2", START), *(
        Event(power, "2", "2.1", START + timedelta(seconds=30 * step + 7)) for step in range(1, 2000))]
    spec = HaStateTrigger(entity_id=power, below=10, for_seconds=300)
    replay(spec, events, START + timedelta(seconds=60_000))
    assert looks == sorted(set(looks)) and len(looks) == 60_000 // 60 - 5 + 1


def test_a_sensor_that_drops_out_neither_fires_nor_forgets():
    lost = [door(0, "on"), door(100, "unavailable", "on"), door(200, "on", "unavailable")]
    assert times(rule(for_seconds=600), lost) == [600]
    assert times(rule(), [door(0, "unavailable", "off"), door(5, "on", "unavailable")]) == []
    assert times(rule(to="unavailable"), [door(0, "unavailable", "off")]) == [0]
    # Still gone when the time is up: wait for word from the sensor instead of guessing.
    assert times(rule(for_seconds=60), [door(0, "on"), door(30, "unavailable", "on")]) == []


def test_a_rule_waits_for_its_window_while_the_door_stays_open():
    # 13:00 in Copenhagen; the window opens an hour later.
    spec = rule(for_seconds=120, between=("14:00", "06:00"))
    assert times(spec, [door(0, "on")]) == [3600]
    assert times(spec, [door(0, "on"), door(3000, "off")]) == []
    assert times(rule(between=("14:00", "06:00")), [door(0, "on")]) == []


@pytest.mark.parametrize(("clock", "inside"), [("22:00", True), ("05:59", True), ("06:00", False), ("12:00", False)])
def test_a_window_may_cross_midnight(clock, inside):
    hour, minute = map(int, clock.split(":"))
    assert in_window(rule(between=("22:00", "06:00")), datetime(2026, 7, 1, hour, minute, tzinfo=ZONE)) is inside


def test_conditions_need_a_known_matching_state():
    spec = rule(for_seconds=60, conditions=[{"entity_id": "binary_sensor.anyone_home", "state": "off"}])
    left = Event("binary_sensor.anyone_home", "on", "off", START + timedelta(seconds=300))
    assert times(spec, [door(0, "on")]) == []
    assert times(spec, [door(0, "on"), left]) == [300]


def test_numbers_fire_on_the_crossing_only():
    power = "sensor.washer_power"
    spec = HaStateTrigger(entity_id=power, below=10, for_seconds=300)
    readings = [(0, "0", "400"), (60, "400", "4"), (120, "4", "3"), (180, "3", "2")]
    events = [Event(power, old, new, START + timedelta(seconds=at)) for at, old, new in readings]
    assert times(spec, events) == [360]
    assert times(spec, [Event(power, "400", "nan", START), Event(power, "400", "n/a", START)]) == []


def test_old_news_starts_nothing():
    event = door(0, "on")
    waiting, firing = on_event(rule(), Waiting(), event, {}, START + timedelta(minutes=6))
    assert firing is None and waiting == Waiting()


def test_a_door_that_closed_and_opened_unseen_does_not_count_as_open_all_along():
    spec = rule(for_seconds=60)
    waiting = Waiting(START, START + timedelta(seconds=60))
    seen = {DOOR: Known("on", "on", START + timedelta(seconds=30))}
    assert on_time(spec, waiting, seen, START + timedelta(seconds=61)) == (Waiting(), None)
    seen = {DOOR: Known("off", "off", START + timedelta(seconds=30))}
    assert on_time(spec, waiting, seen, START + timedelta(seconds=61)) == (Waiting(), None)


def test_the_state_table_keeps_since_through_a_dropout():
    states: dict = {}
    for event in (door(0, "on"), door(10, "unavailable", "on"), door(20, "on", "unavailable")):
        advance(states, event)
    assert states[DOOR] == Known("on", "on", START)


@pytest.mark.parametrize("bad", [
    {"to": None}, {"above": 3}, {"to": None, "above": 9, "below": 3}, {"from_state": "on"},
    {"between": ("22:00", "22:00")}, {"between": ("25:00", "06:00")}, {"message": "{secret}"},
    {"cooldown_seconds": 5}, {"entity_id": "door"}, {"timezone": "Mars/Base"}, {"to": None, "above": float("inf")},
])
def test_a_trigger_that_makes_no_sense_is_refused(bad):
    with pytest.raises(ValidationError):
        rule(**bad)


def test_the_trigger_is_no_longer_reserved_and_survives_storage():
    spec = TriggerSpec.model_validate({"type": "ha_state", "entity_id": DOOR, "to": "on",
                                       "between": ["22:00", "06:00"], "message": "The {name} is open."})
    assert not spec.is_reserved and not is_reserved_trigger("ha_state")
    assert TriggerSpec.model_validate_json(spec.model_dump_json()) == spec


def test_messages_name_the_thing_the_state_and_the_minutes():
    assert spoken_name(DOOR) == "main door"
    spec = rule(message="The {name} has been open for {minutes} minutes.")
    assert render(spec, "on", 640) == "The main door has been open for 10 minutes."
    assert render(spec, "on", 61) == "The main door has been open for 1 minute."
    assert render(rule(), "on", 0) is None


def test_a_run_started_by_the_house_can_only_read():
    chosen = select_tools(["ha.state", "ha.light_on"], ["ha.state", "ha.light_on"],
                          {"ha.state": "read", "ha.light_on": "write"}, trigger_kind="ha_state", owner_is_admin=True)
    assert chosen.effective == ["ha.state"] and "ha.light_on" in chosen.rejected


# Routines -------------------------------------------------------------------

DAYS = [date(2026, 11, 2) + timedelta(days=back) for back in range(28)]


def at(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZONE)


def test_a_light_that_goes_off_every_weeknight_is_a_routine():
    dice = random.Random(1)
    changes = [Change("light.living_room", "off", at(day, 21, 15 + dice.randrange(30)))
               for day in DAYS if day.weekday() < 5]
    found = find(changes, DAYS, ZONE)
    assert [(item.kind, item.detail["days"], item.hits, item.chances) for item in found] == [
        ("time", "weekdays", 20, 20)]
    assert found[0].detail["around"] in {"21:15", "21:30"}
    assert found[0].sentence.startswith("Living room goes off around 21:")


def test_a_routine_around_midnight_is_found():
    changes = [Change("light.hall", "off", at(day, 23, 50) + timedelta(minutes=index % 2 * 20))
               for index, day in enumerate(DAYS)]
    assert any(item.kind == "time" for item in find(changes, DAYS, ZONE))


def test_noise_is_not_a_routine():
    for seed in range(10):
        dice = random.Random(seed)
        changes = [Change(entity, dice.choice(["on", "off"]), at(day, dice.randrange(24), dice.randrange(60)))
                   for day in DAYS for entity in ("light.a", "light.b", "switch.c", "binary_sensor.motion")
                   for _ in range(12)]
        assert find(changes, DAYS, ZONE) == []


def test_one_thing_after_another_is_a_routine():
    changes = []
    for index, day in enumerate(DAYS[:12]):
        moment = at(day, 7 + index, 3)
        changes += [Change("binary_sensor.bathroom_door", "on", moment),
                    Change("light.bathroom", "on", moment + timedelta(seconds=20))]
    found = [item for item in find(changes, DAYS, ZONE) if item.kind == "sequence"]
    assert [item.detail["then_entity"] for item in found] == ["light.bathroom"]
    assert found[0].sentence == "When bathroom door opens, bathroom goes on within five minutes."


def test_too_few_days_say_nothing():
    changes = [Change("light.living_room", "off", at(day, 21, 30)) for day in DAYS[:7]]
    assert find(changes, DAYS[:7], ZONE) == []
