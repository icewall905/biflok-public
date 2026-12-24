"""Table-driven resolution of what a person said about a time."""

from datetime import datetime, timezone

import pytest

from biflok.timeparse import resolve_when

COPENHAGEN = "Europe/Copenhagen"
# Friday before the spring change on 28 March 2027 and before the autumn change on
# 25 October 2026, so each table straddles a daylight saving transition.
SPRING = datetime(2027, 3, 26, 9, 0, tzinfo=timezone.utc)
AUTUMN = datetime(2026, 10, 23, 9, 0, tzinfo=timezone.utc)

CASES = [
    # Wall clock 08:00 in Copenhagen is UTC+1 before the switch and UTC+2 after it.
    (SPRING, "tomorrow", None, datetime(2027, 3, 27, 7, 0, tzinfo=timezone.utc), "tomorrow at 08:00"),
    (SPRING, "sunday", None, datetime(2027, 3, 28, 6, 0, tzinfo=timezone.utc), "Sunday at 08:00"),
    (SPRING, "monday", None, datetime(2027, 3, 29, 6, 0, tzinfo=timezone.utc), "Monday at 08:00"),
    (SPRING, "tomorrow evening", None, datetime(2027, 3, 27, 18, 0, tzinfo=timezone.utc), "tomorrow at 19:00"),
    (SPRING, "sunday night", None, datetime(2027, 3, 28, 19, 30, tzinfo=timezone.utc), "Sunday at 21:30"),
    (SPRING, "friday", None, datetime(2027, 4, 2, 6, 0, tzinfo=timezone.utc), "Friday 2 April at 08:00"),
    (SPRING, "in 90 minutes", None, datetime(2027, 3, 26, 10, 30, tzinfo=timezone.utc), "in 90 minutes"),
    (SPRING, "at 07:15", None, datetime(2027, 3, 27, 6, 15, tzinfo=timezone.utc), "tomorrow at 07:15"),
    (SPRING, "2027-03-28T08:00", None, datetime(2027, 3, 28, 6, 0, tzinfo=timezone.utc), "Sunday at 08:00"),
    (SPRING, "2027-03-30", None, datetime(2027, 3, 30, 6, 0, tzinfo=timezone.utc), "Tuesday at 08:00"),
    (SPRING, "2027-03-28T06:00:00Z", None, datetime(2027, 3, 28, 6, 0, tzinfo=timezone.utc), "Sunday at 08:00"),
    (AUTUMN, "tomorrow", None, datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc), "tomorrow at 08:00"),
    (AUTUMN, "tonight", None, datetime(2026, 10, 23, 19, 30, tzinfo=timezone.utc), "today at 21:30"),
    (AUTUMN, "sunday", None, datetime(2026, 10, 25, 7, 0, tzinfo=timezone.utc), "Sunday at 08:00"),
    (AUTUMN, "next week", None, datetime(2026, 10, 26, 7, 0, tzinfo=timezone.utc), "Monday at 08:00"),
    (AUTUMN, "morning", None, datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc), "tomorrow at 08:00"),
    (AUTUMN, "evening", None, datetime(2026, 10, 23, 17, 0, tzinfo=timezone.utc), "today at 19:00"),
    (SPRING, "tomorrow", {"morning_time": "06:30"}, datetime(2027, 3, 27, 5, 30, tzinfo=timezone.utc),
     "tomorrow at 06:30"),
    (SPRING, "night", {"night_time": "22:00"}, datetime(2027, 3, 26, 21, 0, tzinfo=timezone.utc),
     "today at 22:00"),
]


@pytest.mark.parametrize(("now", "text", "prefs", "expected", "echo"), CASES)
def test_resolves_against_the_persons_clock(now, text, prefs, expected, echo):
    when = resolve_when(text, COPENHAGEN, now=now, prefs=prefs)
    assert when.at == expected
    assert when.at.tzinfo == timezone.utc
    assert when.echo == echo


def test_a_naive_now_is_read_as_utc():
    naive = datetime(2026, 10, 23, 9, 0)
    assert resolve_when("tomorrow", COPENHAGEN, now=naive).at == datetime(
        2026, 10, 24, 6, 0, tzinfo=timezone.utc)


def test_an_unknown_phrase_is_rejected():
    with pytest.raises(ValueError, match="could not tell"):
        resolve_when("whenever the mood strikes", COPENHAGEN, now=SPRING)


# --- How long a stated fact holds ---------------------------------------------------------
from datetime import timedelta  # noqa: E402

from biflok.timeparse import derive_until, resolve_until  # noqa: E402

# Friday 11 December 2026, 08:16 in Copenhagen: the morning of turn 536.
TURN_536 = datetime(2026, 12, 11, 7, 16, tzinfo=timezone.utc)


def MIDNIGHT(year, month, day):
    """Copenhagen midnight in winter, in UTC: 23:00 the day before."""
    return datetime(year, month, day, tzinfo=timezone.utc) - timedelta(hours=1)

UNTIL_CASES = [
    ("January", False, MIDNIGHT(2027, 1, 1)),
    ("December", False, MIDNIGHT(2027, 12, 1)),      # said in December: next year's
    ("December", True, MIDNIGHT(2027, 1, 1)),        # through this December
    ("end of January", False, MIDNIGHT(2027, 2, 1)),
    ("15 January", False, MIDNIGHT(2027, 1, 16)),
    ("January 15th", False, MIDNIGHT(2027, 1, 16)),
    ("2027-01-05", False, MIDNIGHT(2027, 1, 6)),
    ("Friday", False, MIDNIGHT(2026, 12, 12)),       # today is Friday: the whole of today
    ("Monday", False, MIDNIGHT(2026, 12, 15)),
    ("tomorrow", False, MIDNIGHT(2026, 12, 12)),
    ("next week", False, MIDNIGHT(2026, 12, 14)),
    ("next month", False, MIDNIGHT(2027, 1, 1)),
    ("Christmas", False, MIDNIGHT(2026, 12, 24)),
    ("new year", False, MIDNIGHT(2027, 1, 1)),
    ("in 3 days", False, MIDNIGHT(2026, 12, 14)),
    ("the month", True, MIDNIGHT(2027, 1, 1)),
    ("further notice", False, None),
]


@pytest.mark.parametrize("phrase,through,expected", UNTIL_CASES)
def test_until_phrases(phrase, through, expected):
    assert resolve_until(phrase, COPENHAGEN, TURN_536, through=through) == expected


DERIVE_CASES = [
    # Turn 536, rule #6 word for word.
    ("Mila works at the bakery; she has no bakery shifts during the Christmas vacation, which runs "
     "until January (early this year)", MIDNIGHT(2027, 1, 1)),
    ("Mila usually wakes at 5:45, but 4:45 on mornings she has a shift at the bakery", None),
    ("Hugo likes pizza", None),
    ("away until 15 January", MIDNIGHT(2027, 1, 16)),
    ("on a diet through January", MIDNIGHT(2027, 2, 1)),
    ("off sugar for two weeks", MIDNIGHT(2026, 12, 25)),
    ("working late this week", MIDNIGHT(2026, 12, 14)),
    ("no gym until the end of the month", MIDNIGHT(2027, 1, 1)),
    ("busy until Friday when she is back", MIDNIGHT(2026, 12, 12)),
]


@pytest.mark.parametrize("sentence,expected", DERIVE_CASES)
def test_a_fact_names_its_own_end(sentence, expected):
    assert derive_until(sentence, COPENHAGEN, TURN_536) == expected


def test_a_tool_refuses_an_end_it_cannot_read():
    from pydantic import ValidationError

    from biflok.tools.personal import Fact, ProfileRule

    assert ProfileRule(kind="fact_about_me", text="No shifts", until="January").until == "January"
    with pytest.raises(ValidationError, match="2027-01-05"):
        ProfileRule(kind="fact_about_me", text="No shifts", until="whenever")
    with pytest.raises(ValidationError):
        Fact(content="parking pass", until="sometime")
