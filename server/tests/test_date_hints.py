"""Computed weekday and day-count facts for a turn that names a holiday or a date.

Turn 1589, Saturday 19 December 2026: the model said the Danish Christmas was "the 24th
tomorrow". 24 December 2026 is a Thursday, five days away; the 25th is Friday, six away.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from biflok import date_hints
from biflok.config import Backend, Settings
from biflok.conversation import HistoryMessage, Turn, TurnTrace
from biflok.identity import Principal
from biflok.api import create_app

# Saturday 19 December 2026, 14:13 in Copenhagen.
NOW = datetime(2026, 12, 19, 13, 13, tzinfo=UTC)
TODAY = date(2026, 12, 19)


def hint(text, history=(), **kwargs):
    return date_hints.line(text, history, "Europe/Copenhagen", now=NOW, **kwargs)


def test_how_long_until_christmas_names_both_danish_christmas_days():
    line = hint("how long until Christmas")
    assert "Thursday 24 December 2026 (juleaften) is in 5 days" in line
    assert "Friday 25 December 2026 (juledag) is in 6 days" in line
    assert "Saturday 19 December 2026" in line


def test_the_correction_of_turn_1545_is_dated_too():
    line = hint("In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth.")
    assert "24 December" in line and "in 5 days" in line
    assert "Friday 25 December" in line and "in 6 days" in line


def test_a_turn_that_names_no_date_follows_the_conversation_before_it():
    # Turn 1589 itself said nothing about dates; the Christmas talk was in its history.
    history = ["In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth.",
               "Sorry, I couldn't finish looking into it."]
    line = hint("strange. I'll have to look into that", history)
    assert "Thursday 24 December 2026 (juleaften) is in 5 days" in line


def test_only_the_last_few_messages_count():
    history = ["When is Easter?"] + ["Fine, thanks."] * date_hints.HISTORY_MESSAGES
    assert hint("ok", history) == ""


def test_nothing_is_added_without_a_date():
    for text in ("turn on the kitchen light", "add 2.5 kg flour and 3/4 cup sugar", "may I ask something",
                 "what's on in July"):
        assert hint(text) == "", text


def test_the_danish_holidays():
    cases = {
        "christmas eve": "Thursday 24 December 2026 (juleaften) is in 5 days",
        "christmas day": "Friday 25 December 2026 (juledag) is in 6 days",
        "2. juledag": "Saturday 26 December 2026 (2. juledag) is in 7 days",
        "nytårsaften": "Thursday 31 December 2026 (nytårsaften) is in 12 days",
        "new year's day": "Friday 1 January 2027 (nytårsdag) is in 13 days",
        "fastelavn": "Sunday 7 February 2027 (fastelavn) is in 50 days",
        "langfredag": "Friday 26 March 2027 (langfredag) is in 97 days",
        "easter": "Sunday 28 March 2027 (påskedag) is in 99 days",
        "easter monday": "Monday 29 March 2027 (2. påskedag) is in 100 days",
        "sankt hans": "Wednesday 23 June 2027 (sankthansaften) is in 186 days",
    }
    for text, expected in cases.items():
        assert expected in hint(text), text
    assert "juledag)" not in hint("2. juledag").replace("(2. juledag)", "")


def test_easter_follows_the_gregorian_computus():
    assert date_hints.easter(2026) == date(2026, 4, 5)
    assert date_hints.easter(2027) == date(2027, 3, 28)
    assert date_hints.easter(2038) == date(2038, 4, 25)


def test_explicit_dates_in_many_spellings():
    for text in ("24 December", "December 24th", "the 24th of December", "24. december", "2026-12-24",
                 "24/12/2026", "24.12.2026"):
        assert "Thursday 24 December 2026 is in 5 days" in hint(text), text
    assert "Wednesday 3 March 2027 is in 74 days" in hint("on 3 March")
    assert "Friday 18 December 2026 was yesterday" in hint("2026-12-18")
    assert "Sunday 20 December 2026 is tomorrow" in hint("20 December")


def test_another_country_hears_only_the_dates_it_names():
    assert hint("how long until Christmas", region="en-GB") == ""
    assert "Thursday 24 December 2026 is in 5 days" in hint("24 December", region="en-GB")


def test_the_day_is_the_households_own():
    # 23:30 UTC on the 19th is already the 20th in Copenhagen.
    late = datetime(2026, 12, 19, 23, 30, tzinfo=UTC)
    assert "is in 4 days" in date_hints.line("christmas eve", (), "Europe/Copenhagen", now=late)


class PromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_date_facts_reach_the_turn_context(self):
        app = create_app()
        state = app.state
        state.db = None
        state.client = None
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                  tools_enabled=True)
        turn = Turn(text="how long until Christmas",
                    history=[HistoryMessage(role="assistant", content="Hello.")])
        turn._principal = Principal("hugo", "verified", "console_user", kind="adult")
        trace = TurnTrace()
        with patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}), \
                patch.object(date_hints, "datetime", SimpleNamespace(now=lambda tz=None: NOW)):
            _, messages, _, _ = await trace.prepare(turn, SimpleNamespace(app=app), authenticated_ha=False)
        content = messages[-1]["content"]
        context = content[content.index("<turn_context>"):content.index("</turn_context>")]
        assert "Thursday 24 December 2026 (juleaften) is in 5 days" in context
        assert "Friday 25 December 2026 (juledag) is in 6 days" in context
        assert "never count days yourself" in messages[0]["content"]
