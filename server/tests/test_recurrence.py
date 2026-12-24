"""Recurrence rules stay on the person's clock across daylight saving."""

from datetime import datetime, timezone

import pytest
from zoneinfo import ZoneInfo

from biflok.recurrence import describe, from_phrase, next_after

COPENHAGEN = ZoneInfo("Europe/Copenhagen")


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def local(*parts):
    return datetime(*parts, tzinfo=COPENHAGEN)


@pytest.mark.parametrize(("rrule", "dtstart", "after", "expected"), [
    # A weekly Thursday 08:00 crosses the spring change: 07:00 UTC before, 06:00 UTC after.
    ("FREQ=WEEKLY;BYDAY=TH", local(2027, 3, 4, 8, 0), utc(2027, 3, 24, 12, 0), utc(2027, 3, 25, 7, 0)),
    ("FREQ=WEEKLY;BYDAY=TH", local(2027, 3, 4, 8, 0), utc(2027, 3, 25, 12, 0), utc(2027, 4, 1, 6, 0)),
    # A daily 08:00 lands on the transition Sunday itself and keeps its wall clock.
    ("FREQ=DAILY", local(2027, 3, 25, 8, 0), utc(2027, 3, 27, 12, 0), utc(2027, 3, 28, 6, 0)),
    ("FREQ=DAILY", local(2026, 10, 23, 8, 0), utc(2026, 10, 24, 12, 0), utc(2026, 10, 25, 7, 0)),
    # A rule that already stores its own hour is used as written.
    ("FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0", local(2027, 3, 4), utc(2027, 3, 25, 12, 0),
     utc(2027, 4, 1, 6, 0)),
    # The next occurrence is strictly after the moment given.
    ("RRULE:FREQ=HOURLY", local(2026, 10, 20, 9, 0), utc(2026, 10, 20, 10, 0), utc(2026, 10, 20, 11, 0)),
])
def test_next_occurrence_keeps_the_local_hour(rrule, dtstart, after, expected):
    assert next_after(rrule, dtstart, COPENHAGEN, after) == expected


def test_fall_back_hour_never_returns_an_occurrence_in_the_past():
    start = local(2026, 10, 24, 2, 30)
    assert next_after("FREQ=HOURLY", start, COPENHAGEN, utc(2026, 10, 25, 1, 15)) == utc(2026, 10, 25, 2, 30)
    assert next_after("FREQ=DAILY", start, COPENHAGEN, utc(2026, 10, 25, 1, 15)) == utc(2026, 10, 26, 1, 30)


def test_second_fold_start_respects_the_requested_offset_and_fires_once():
    start = local(2026, 10, 25, 2, 30).replace(fold=1)
    assert next_after("FREQ=DAILY", start, COPENHAGEN, utc(2026, 10, 25, 0, 45)) == utc(2026, 10, 25, 1, 30)
    assert next_after("FREQ=DAILY", start, COPENHAGEN, utc(2026, 10, 25, 1, 30)) == utc(2026, 10, 26, 1, 30)


@pytest.mark.parametrize(("rrule", "after", "expected"), [
    ("FREQ=DAILY;COUNT=2", utc(2026, 10, 20, 0, 0), utc(2026, 10, 20, 6, 0)),
    ("FREQ=DAILY;COUNT=2", utc(2026, 10, 21, 12, 0), None),
])
def test_next_occurrence_stops_when_the_rule_ends(rrule, after, expected):
    assert next_after(rrule, local(2026, 10, 20, 8, 0), COPENHAGEN, after) == expected


@pytest.mark.parametrize(("rrule", "english"), [
    ("FREQ=HOURLY", "every hour"),
    ("FREQ=HOURLY;INTERVAL=3", "every 3 hours"),
    ("FREQ=DAILY", "every day"),
    ("FREQ=DAILY;INTERVAL=2", "every 2 days"),
    ("FREQ=WEEKLY", "every week"),
    ("FREQ=WEEKLY;INTERVAL=2", "every 2 weeks"),
    ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "weekdays"),
    ("FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0", "every Thursday at 08:00"),
    ("FREQ=WEEKLY;BYDAY=MO,TH", "every Monday and Thursday"),
    ("FREQ=MONTHLY;BYMONTHDAY=1", "first of the month"),
    ("FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=8;BYMINUTE=0", "first of the month at 08:00"),
    ("FREQ=MONTHLY;BYMONTHDAY=15;BYHOUR=19;BYMINUTE=30", "the 15th of the month at 19:30"),
])
def test_describes_a_rule_in_plain_english(rrule, english):
    assert describe(rrule) == english


@pytest.mark.parametrize(("phrase", "prefs", "rrule"), [
    ("every day", None, "FREQ=DAILY"),
    ("weekdays", None, "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
    ("every Thursday morning", None, "FREQ=WEEKLY;BYDAY=TH;BYHOUR=8;BYMINUTE=0"),
    ("every 2 weeks", None, "FREQ=WEEKLY;INTERVAL=2"),
    ("first of the month", None, "FREQ=MONTHLY;BYMONTHDAY=1"),
    ("every hour", None, "FREQ=HOURLY"),
    ("every evening", None, "FREQ=DAILY;BYHOUR=19;BYMINUTE=0"),
    ("every Thursday evening", {"evening_time": "20:15"}, "FREQ=WEEKLY;BYDAY=TH;BYHOUR=20;BYMINUTE=15"),
])
def test_builds_a_rule_from_a_spoken_phrase(phrase, prefs, rrule):
    assert from_phrase(phrase, prefs) == rrule


def test_a_built_rule_reads_back_in_plain_english():
    rule = from_phrase("every Thursday morning")
    assert describe(rule) == "every Thursday at 08:00"
    assert next_after(rule, local(2027, 3, 4), COPENHAGEN, utc(2027, 3, 25, 12, 0)) == utc(2027, 4, 1, 6, 0)


def test_an_unknown_phrase_is_rejected():
    with pytest.raises(ValueError, match="could not tell"):
        from_phrase("whenever the mood strikes")
