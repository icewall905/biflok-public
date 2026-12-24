"""Cue detection for recall: does a turn point back, to when, and about what."""

from datetime import datetime, timezone

import pytest

from biflok.recall_cues import Cues, analyze

# Thursday 10 December 2026, 05:45 UTC: 06:45 in Copenhagen, still winter time (UTC+1).
WINTER = datetime(2026, 12, 10, 5, 45, tzinfo=timezone.utc)
# Tuesday 15 June 2027, 09:00 UTC: 11:00 in Copenhagen, summer time (UTC+2).
SUMMER = datetime(2027, 6, 15, 9, 0, tzinfo=timezone.utc)
# Monday 26 October 2026, the morning after the clocks went back.
AFTER_CHANGE = datetime(2026, 10, 26, 9, 0, tzinfo=timezone.utc)


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


REFERENTIAL_CASES = [
    # English, the turn points back at something.
    ("Do you remember the name of that restaurant?", True),
    ("What was that film we watched?", True),
    ("You told me about a Danish bakery.", True),
    ("We talked about Druk last time.", True),
    ("We discussed the bouncy castle already.", True),
    ("Can we have that recipe again?", True),
    ("Earlier you mentioned a song.", True),
    ("I forgot. What was it called?", True),
    ("Last week we went to Lagkagehuset.", True),
    ("That guy from the party.", True),
    ("Remind me of the plan for Saturday.", True),
    ("You said you would book the bouncy castle.", True),
    # English, the turn stands on its own.
    ("Turn on the kitchen lights.", False),
    ("Set a timer for 10 minutes.", False),
    ("Play some music in the office.", False),
    ("Add milk to the shopping list.", False),
    ("How are you?", False),
    ("What time is it?", False),
    ("Book the bouncy castle for Saturday the 19th.", False),
    ("What's the weather like today?", False),
    ("Ok, thanks.", False),
    ("Skip this track.", False),
    # Danish, the turn points back at something.
    ("Husker du filmen vi snakkede om?", True),
    ("Kan du huske opskriften?", True),
    ("Du sagde du ville købe billetter.", True),
    ("Du fortalte mig om den bager.", True),
    ("Vi snakkede om det sidst.", True),
    ("Vi talte om det forleden.", True),
    ("Hvad var det nu den film hed?", True),
    ("Hvad lavede vi i torsdags?", True),
    ("Den der sang fra festen.", True),
    ("Det var i går, ikke?", True),
    ("Husker du hvad vi spiste i sidste uge?", True),
    # Danish, the turn stands on its own.
    ("Tænd lyset i køkkenet.", False),
    ("Sæt en timer på ti minutter.", False),
    ("Spil noget musik.", False),
    ("Hvordan har du det?", False),
    ("Har du købt ind til på mandag?", False),
    ("Hvad er vejret i dag?", False),
    ("Tak, det virkede.", False),
]


@pytest.mark.parametrize(("text", "expected"), REFERENTIAL_CASES)
def test_referential_turns_point_back_at_something(text, expected):
    assert analyze(text, now=WINTER).referential is expected


TEMPORAL_CASES = [
    # A Thursday, so "yesterday", the weekdays and the weeks all land apart.
    (WINTER, "yesterday", "2026-12-08T23:00+00:00", "2026-12-09T23:00+00:00"),
    (WINTER, "i går", "2026-12-08T23:00+00:00", "2026-12-09T23:00+00:00"),
    (WINTER, "Det var i går, ikke?", "2026-12-08T23:00+00:00", "2026-12-09T23:00+00:00"),
    (WINTER, "today", "2026-12-09T23:00+00:00", "2026-12-10T23:00+00:00"),
    (WINTER, "Hvad er vejret i dag?", "2026-12-09T23:00+00:00", "2026-12-10T23:00+00:00"),
    (WINTER, "last week", "2026-11-29T23:00+00:00", "2026-12-06T23:00+00:00"),
    (WINTER, "i sidste uge", "2026-11-29T23:00+00:00", "2026-12-06T23:00+00:00"),
    (WINTER, "Husker du hvad vi spiste i sidste uge?",
     "2026-11-29T23:00+00:00", "2026-12-06T23:00+00:00"),
    (WINTER, "last month", "2026-10-31T23:00+00:00", "2026-11-30T23:00+00:00"),
    (WINTER, "this morning", "2026-12-09T23:00+00:00", "2026-12-10T11:00+00:00"),
    (WINTER, "i morges", "2026-12-09T23:00+00:00", "2026-12-10T11:00+00:00"),
    (WINTER, "last night", "2026-12-09T17:00+00:00", "2026-12-10T05:00+00:00"),
    (WINTER, "i aftes", "2026-12-09T17:00+00:00", "2026-12-10T05:00+00:00"),
    (WINTER, "i går aftes", "2026-12-09T17:00+00:00", "2026-12-10T05:00+00:00"),
    (WINTER, "on monday", "2026-12-06T23:00+00:00", "2026-12-07T23:00+00:00"),
    (WINTER, "last monday", "2026-12-06T23:00+00:00", "2026-12-07T23:00+00:00"),
    (WINTER, "mandag", "2026-12-06T23:00+00:00", "2026-12-07T23:00+00:00"),
    (WINTER, "i mandags", "2026-12-06T23:00+00:00", "2026-12-07T23:00+00:00"),
    (WINTER, "Kan du huske hvad vi lavede i mandags?",
     "2026-12-06T23:00+00:00", "2026-12-07T23:00+00:00"),
    (WINTER, "What did we do on Sunday?", "2026-12-05T23:00+00:00", "2026-12-06T23:00+00:00"),
    (WINTER, "Vi så den i fredags.", "2026-12-03T23:00+00:00", "2026-12-04T23:00+00:00"),
    # "i torsdags" is the Thursday that has passed, even on a Thursday.
    (WINTER, "Hvad lavede vi i torsdags?", "2026-12-02T23:00+00:00", "2026-12-03T23:00+00:00"),
    # The same phrases in summer time, an hour further from UTC.
    (SUMMER, "yesterday", "2027-06-13T22:00+00:00", "2027-06-14T22:00+00:00"),
    (SUMMER, "this morning", "2027-06-14T22:00+00:00", "2027-06-15T10:00+00:00"),
    (SUMMER, "on monday", "2027-06-13T22:00+00:00", "2027-06-14T22:00+00:00"),
    # The Sunday the clocks went back was twenty-five hours long.
    (AFTER_CHANGE, "yesterday", "2026-10-24T22:00+00:00", "2026-10-25T23:00+00:00"),
]


@pytest.mark.parametrize(("now", "text", "start", "end"), TEMPORAL_CASES)
def test_a_time_phrase_becomes_a_window_in_copenhagen(now, text, start, end):
    window = analyze(text, now=now).temporal
    assert window is not None
    assert window.start == at(start)
    assert window.end == at(end)
    assert window.start.tzinfo == timezone.utc
    assert window.end.tzinfo == timezone.utc
    assert window.start < window.end


NO_WINDOW_CASES = [
    "Turn on the kitchen lights.",
    "Set a timer for 10 minutes.",
    "Tell me a joke.",
    # The weekday points forward, so recall has nothing to look for.
    "Vi ses på mandag.",
    "Hvad skal vi lave på lørdag?",
    "Book the bouncy castle for Saturday the 19th.",
    "Remind me of the plan for Saturday.",
    "Vi skal huske at ringe i morgen.",
]


@pytest.mark.parametrize("text", NO_WINDOW_CASES)
def test_a_turn_without_a_past_phrase_has_no_window(text):
    assert analyze(text, now=WINTER).temporal is None


KEYWORD_CASES = [
    ("Do you remember the name of that restaurant?", ["restaurant"]),
    ("What was that Danish film we talked about?", ["danish", "film"]),
    ("You told me about a Danish bakery.", ["danish", "bakery"]),
    ("We talked about Druk last time.", ["druk"]),
    ("What did Will say about Druk?", ["will", "druk"]),
    ("What about the other day at Lagkagehuset?", ["lagkagehuset"]),
    ("Book the bouncy castle for Saturday the 19th.", ["book", "bouncy", "castle", "19th"]),
    ("That was 3 apples and 2 pears", ["3", "apples", "2", "pears"]),
    ("Druk, Druk, Druk", ["druk"]),
    ("Turn on the kitchen lights.", ["kitchen", "lights"]),
    ("Husker du filmen vi snakkede om?", ["filmen"]),
    ("Hvad var det nu den film hed?", ["film"]),
    ("Du sagde du ville købe billetter.", ["købe", "billetter"]),
    ("Den der sang fra festen.", ["sang", "festen"]),
    ("Kan du huske hvad vi lavede i mandags?", []),
    ("Blåbærsyltetøj og rødgrød", ["blåbærsyltetøj", "rødgrød"]),
    ("Skip this track.", ["track"]),
    ("Hello", []),
    ("Ok, thanks.", []),
    ("Tak, det virkede.", ["virkede"]),
]


@pytest.mark.parametrize(("text", "expected"), KEYWORD_CASES)
def test_keywords_keep_content_words_names_and_numbers(text, expected):
    assert analyze(text, now=WINTER).keywords == expected


def test_keywords_stop_at_eight():
    text = ("Mila wants a chocolate cake with raspberries, cream, vanilla, caramel, "
            "sprinkles and candles for the party")
    assert analyze(text, now=WINTER).keywords == [
        "mila", "chocolate", "cake", "raspberries", "cream", "vanilla", "caramel", "sprinkles"]


def test_an_empty_turn_has_no_cues():
    assert analyze("", now=WINTER) == Cues(referential=False, temporal=None, keywords=[])
    assert analyze("   ", now=WINTER) == Cues(referential=False, temporal=None, keywords=[])


def test_a_reference_and_a_window_come_from_the_same_turn():
    cues = analyze("Husker du hvad vi spiste i sidste uge?", now=WINTER)
    assert cues.referential is True
    assert (cues.temporal.start, cues.temporal.end) == (
        at("2026-11-29T23:00+00:00"), at("2026-12-06T23:00+00:00"))
    assert cues.keywords == ["spiste"]


def test_a_naive_now_is_read_as_utc():
    naive = datetime(2026, 12, 10, 5, 45)
    assert analyze("i går", now=naive).temporal == analyze("i går", now=WINTER).temporal


def test_the_current_time_is_used_when_no_now_is_given():
    cues = analyze("Husker du den film vi snakkede om?")
    assert cues.referential is True
    assert cues.keywords == ["film"]
