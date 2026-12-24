"""A correction about how things are here is a household memory, not a fact about the speaker.

Turn 1545: "In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth."
The model saved it with profile.update as Hugo's own fact_about_me, so it was injected as
something "about you" on every later turn of his and nobody else's.
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from biflok import personal_memory
from biflok.conversation import Turn
from biflok.identity import Principal
from biflok.tools.personal import HouseholdFact, personal_tools

CORRECTION = "In Denmark, Christmas is on the twenty-fourth of December, not twenty-fifth."


class Database:
    """Answers the speaker lookup and keeps every memory insert it is asked for."""

    def __init__(self, *, admin: bool):
        self.admin = admin
        self.inserts: list[dict] = []
        self.events: list[dict] = []

    @asynccontextmanager
    async def begin(self):
        yield self

    async def execute(self, statement, parameters=None):
        sql = str(statement)
        if "FROM people p" in sql:
            return SimpleNamespace(first=lambda: SimpleNamespace(timezone="Europe/Copenhagen", admin=self.admin))
        if "INSERT INTO memory_events" in sql:
            self.events.append(dict(parameters))
        return SimpleNamespace(first=lambda: None)

    async def scalar(self, statement, parameters=None):
        sql = str(statement)
        assert "INSERT INTO memories" in sql
        assert "'household', 'fact'" in sql and "'normal'" in sql
        self.inserts.append(dict(parameters))
        return 77


def tools_for(kind: str, database: Database, *, trust: str = "verified", source: str = "console_user"):
    turn = Turn(text=CORRECTION)
    turn._principal = Principal("hugo", trust, source, kind=kind)
    trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
    state = SimpleNamespace(db=database)
    return {tool.id: tool for tool in personal_tools(state, turn, trace)}


def test_an_adult_saves_the_correction_for_the_whole_household():
    database = Database(admin=True)
    remember = tools_for("adult", database)["memory.remember"]
    assert remember.arguments is HouseholdFact
    output = asyncio.run(remember.handler(HouseholdFact(
        content="In Denmark Christmas is celebrated on Christmas Eve, 24 December.", scope="household")))
    assert output.verified
    assert output.data["message"] == personal_memory.HOUSEHOLD_REMEMBERED
    (row,) = database.inserts
    assert row["household"] == "household" and row["status"] == "active"
    assert row["content"].startswith("In Denmark Christmas")
    (event,) = database.events
    assert event["person"] == "household" and '"by":"hugo"' in event["detail"]


def test_an_adult_who_is_not_an_administrator_waits_for_confirmation():
    database = Database(admin=False)
    remember = tools_for("adult", database)["memory.remember"]
    output = asyncio.run(remember.handler(HouseholdFact(content="We eat at six.", scope="household")))
    assert output.data["message"] == personal_memory.HOUSEHOLD_PENDING
    assert database.inserts[0]["status"] == "pending"


def test_an_administrators_recognized_voice_waits_for_confirmation():
    """Voice recognition is not a console sign-in: an admin's recognized voice saves pending."""
    database = Database(admin=True)
    remember = tools_for("adult", database, trust="recognized", source="speaker_id")["memory.remember"]
    output = asyncio.run(remember.handler(HouseholdFact(content="We eat at six.", scope="household")))
    assert output.data["message"] == personal_memory.HOUSEHOLD_PENDING
    assert database.inserts[0]["status"] == "pending"


def test_a_child_is_never_offered_the_household_scope():
    database = Database(admin=True)
    remember = tools_for("child", database)["memory.remember"]
    assert "scope" not in remember.arguments.model_fields
    with pytest.raises(ValidationError):
        remember.arguments.model_validate({"content": "Christmas is on the 24th.", "scope": "household"})


def test_a_child_cannot_write_a_household_memory_even_when_asked_directly():
    database = Database(admin=True)
    turn = Turn(text=CORRECTION)
    turn._principal = Principal("mia", "verified", "ha_user", kind="child")
    trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
    answer = asyncio.run(personal_memory.remember_household(
        turn, SimpleNamespace(db=database), trace, "Christmas is on the 24th."))
    assert answer == personal_memory.HOUSEHOLD_REFUSED
    assert database.inserts == []


def test_an_unidentified_voice_cannot_write_a_household_memory():
    database = Database(admin=True)
    turn = Turn(text=CORRECTION)
    turn._principal = Principal("hugo", "probable", "speaker_id", kind="adult")
    trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
    answer = asyncio.run(personal_memory.remember_household(
        turn, SimpleNamespace(db=database), trace, "Christmas is on the 24th."))
    assert "who's speaking" in answer
    assert database.inserts == []


def test_the_default_scope_is_still_the_speakers_own():
    assert HouseholdFact(content="I take my coffee black.").scope == "person"


def test_the_tools_tell_a_world_fact_from_a_fact_about_the_speaker():
    tools = tools_for("adult", Database(admin=True))
    profile = tools["profile.update"].description
    assert "fact about the speaker themselves" in profile
    assert "never a general, cultural or world fact" in profile
    assert "memory.remember" in profile
    assert "household" in tools["memory.remember"].description
    assert "celebrated" in HouseholdFact.model_fields["scope"].description
