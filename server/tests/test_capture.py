"""Sentences a person says about themselves are kept as rules, in one line."""

import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import capture, fast_path
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.db import database_url
from biflok.identity import Principal
from biflok.rules import PersonRule
from biflok.tools.personal import ProfileRule, personal_tools

requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)
# One row per phrasing the plan asks for: what was said, and what Biflok keeps.
PHRASINGS = [
    ("from now on water the plants", "do", "water the plants",
     "Okay, I'll remember to water the plants.", None),
    ("From now on, take the bins out on Thursday.", "do", "take the bins out on Thursday",
     "Okay, I'll remember to take the bins out on Thursday.", None),
    ("from now on keep answers short", "style", "Answer briefly",
     "Okay, I'll keep my answers short.", None),
    ("i like jazz", "like", "jazz", "Okay, I'll remember that you like jazz.", None),
    ("I love the smell of rain", "like", "the smell of rain",
     "Okay, I'll remember that you like the smell of rain.", None),
    ("I really like strong coffee.", "like", "strong coffee",
     "Okay, I'll remember that you like strong coffee.", None),
    ("i hate anise", "dislike", "anise", "Okay, I'll remember that you don't like anise.", None),
    ("I don\u2019t like being called early", "dislike", "being called early",
     "Okay, I'll remember that you don't like being called early.", None),
    ("i dont like loud music", "dislike", "loud music",
     "Okay, I'll remember that you don't like loud music.", None),
    ("I do not like liquorice.", "dislike", "liquorice",
     "Okay, I'll remember that you don't like liquorice.", None),
    ("don't ever slam the door", "dont", "slam the door",
     "Okay, I'll remember not to slam the door.", None),
    ("Never use my toothbrush.", "dont", "use my toothbrush",
     "Okay, I'll remember not to use my toothbrush.", None),
    ("call me Henke", "fact_about_me", "Call me Henke", "Okay, I'll call you Henke.", None),
    ("Answer shorter.", "style", "Answer briefly", "Okay, I'll keep my answers short.", None),
    ("keep answers short", "style", "Answer briefly", "Okay, I'll keep my answers short.", None),
    ("answer in Danish", "style", "Answer in Danish", "Okay, I'll answer in Danish.", None),
    ("reply in Danish please", "style", "Answer in Danish", "Okay, I'll answer in Danish.", None),
    ("without emojis", "style", "Do not use emojis", "Okay, I won't use emojis.", False),
    ("no emojis", "style", "Do not use emojis", "Okay, I won't use emojis.", False),
    ("answer without emojis", "style", "Do not use emojis", "Okay, I won't use emojis.", False),
]
NOT_RULES = [
    "never mind",
    "never mind that",
    "Never mind, what's the weather like",
    "what is the weather like today",
    "turn off the office light",
    "i like",
    "set a timer for five minutes",
    "i like " + "x" * 300,
]


def yours_verified(key="capture-person", **change):
    return Principal(key, "verified", "ha_user", kind="adult", **change)


NOBODY = object()


def turn_for(text, principal=NOBODY):
    """A turn as the pipeline hands it over, with the identity it resolved to."""
    turn = Turn(text=text)
    turn._principal = yours_verified() if principal is NOBODY else principal
    return turn


def spans(record):
    return [(call.args[0], call.args[2]) for call in record.call_args_list]


class People:
    """Two people in the disposable database and an engine to read them back through."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.own = f"capture-own-{uuid4().hex[:8]}"
        self.other = f"capture-other-{uuid4().hex[:8]}"

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key in (self.own, self.other):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind) VALUES (:key, 'Capture fixture', 'adult')
                """), {"key": key})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": [self.own, self.other]})
        await self.engine.dispose()

    def state(self):
        return SimpleNamespace(db=self.engine, settings=Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
            fast_path_mode="active",
        ))

    async def rows(self, key):
        async with self.engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT kind, text, source, confidence, status FROM person_rules
                WHERE person_key = :key ORDER BY id
            """), {"key": key})).mappings()
            return [dict(row) for row in rows]

    async def preference(self, key, name="emoji"):
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT value FROM person_preferences WHERE person_key = :key AND key = :name
            """), {"key": key, "name": name})


@pytest.mark.parametrize(("said", "kind", "kept", "reply", "emoji"), PHRASINGS)
def test_every_phrasing_is_read_as_the_rule_it_states(said, kind, kept, reply, emoji):
    found = capture.parse(said)
    assert found is not None
    assert (found.kind, found.text, found.reply, found.emoji) == (kind, kept, reply, emoji)


@pytest.mark.parametrize("said", NOT_RULES)
def test_a_sentence_that_is_not_a_rule_is_left_alone(said):
    assert capture.parse(said) is None


def test_reading_keeps_the_speakers_words_and_drops_the_noise():
    assert capture.clean("  I   like\njazz.  ") == "I like jazz."
    assert capture.clean("I don\u2019t like anise") == "I don't like anise"
    assert capture.tidy("  jazz... ") == "jazz"
    assert capture.tidy("take the bins out.") == "take the bins out"
    assert capture.parse("i like " + "x" * 500) is None


@requires_database
def test_each_phrasing_is_stored_and_confirmed_for_its_person():
    async def exercise():
        async with People() as people:
            state, record = people.state(), Mock()
            for said, kind, kept, reply, emoji in PHRASINGS:
                answer = await capture.reply(state, turn_for(said, yours_verified(people.own)),
                                             "active", record, 0.0)
                assert answer == reply, said
                stored = [row for row in await people.rows(people.own)
                          if row["kind"] == kind and row["text"].casefold() == kept.casefold()]
                assert stored == [{
                    "kind": kind, "text": kept, "source": "explicit", "confidence": 1.0,
                    "status": "active",
                }], said
            # Fifteen different rules: the repeats of the same instruction kept one row each.
            assert len(await people.rows(people.own)) == 15
            assert await people.preference(people.own) is False
            assert await people.rows(people.other) == []
            assert ("route.fast.profile", "stored") in spans(record)
    asyncio.run(exercise())


@requires_database
def test_repeating_a_rule_keeps_the_row_already_stored():
    async def exercise():
        async with People() as people:
            state, record = people.state(), Mock()
            first = await capture.reply(state, turn_for("I like jazz", yours_verified(people.own)),
                                        "active", record, 0.0)
            again = await capture.reply(state, turn_for("I LIKE JAZZ", yours_verified(people.own)),
                                        "active", record, 0.0)
            assert (first, again) == ("Okay, I'll remember that you like jazz.",
                                      "Okay, I'll remember that you like jazz.")
            assert await people.rows(people.own) == [{
                "kind": "like", "text": "jazz", "source": "explicit", "confidence": 1.0,
                "status": "active",
            }]
            assert spans(record)[-1] == ("route.fast.profile", "already_stored")
            # The same words from another person are that person's own rule.
            other = await capture.reply(state, turn_for("I like jazz", yours_verified(people.other)),
                                        "active", record, 0.0)
            assert other == "Okay, I'll remember that you like jazz."
            assert [row["text"] for row in await people.rows(people.other)] == ["jazz"]
    asyncio.run(exercise())


@requires_database
def test_a_turn_without_a_person_of_its_own_falls_through():
    async def exercise():
        async with People() as people:
            state = people.state()
            for principal in (None, yours_verified(shared=True),
                              Principal(people.own, "probable", "speaker_id", kind="adult"),
                              Principal(None, "household", "satellite", shared=True),
                              Principal("household", "verified", "ha_user", kind="adult")):
                record = Mock()
                answer = await capture.reply(state, turn_for("i like jazz", principal), "active",
                                             record, 0.0)
                assert answer is None, principal
                assert spans(record) == [("route.fast.profile", "identity_required")]
            assert await people.rows(people.own) == []
    asyncio.run(exercise())


@requires_database
def test_shadow_mode_records_the_match_without_writing():
    async def exercise():
        async with People() as people:
            record = Mock()
            answer = await capture.reply(people.state(), turn_for("i like jazz", yours_verified(people.own)),
                                         "shadow", record, 0.0)
            assert answer is None
            assert spans(record) == [("route.fast.profile", "observed")]
            assert await people.rows(people.own) == []
    asyncio.run(exercise())


@requires_database
def test_the_fast_path_answers_a_rule_before_it_asks_the_router():
    async def exercise():
        async with People() as people:
            record = Mock()
            with patch("biflok.fast_path.match_intent") as route:
                answer = await fast_path.respond(people.state(),
                                                 turn_for("no emojis", yours_verified(people.own)), record)
            assert answer == "Okay, I won't use emojis."
            route.assert_not_called()
            assert [row["text"] for row in await people.rows(people.own)] == ["Do not use emojis"]
            assert await people.preference(people.own) is False
    asyncio.run(exercise())


def test_the_profile_tool_writes_a_rule_for_the_calling_person_only():
    class FakeStore:
        """Stand-in for RuleStore, so the tool's own behaviour is all that is tested."""

        def __init__(self, engine):
            self.engine = engine

        async def create(self, data):
            FakeStore.created.append(data)
            now = datetime.now(timezone.utc)
            return PersonRule(id=41, person_key=data.person_key, kind=data.kind, text=data.text,
                              source=data.source, confidence=data.confidence, status=data.status,
                              source_turn_id=data.source_turn_id, created_at=now, updated_at=now)

    async def exercise():
        FakeStore.created = []
        turn = turn_for("From now on answer in Danish")
        state = SimpleNamespace(db=object())
        trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
        with patch("biflok.tools.personal.RuleStore", FakeStore):
            tools = {tool.id: tool for tool in personal_tools(state, turn, trace)}
            tool = tools["profile.update"]
            assert (tool.access, tool.target_source) == ("write", "context")
            assert tool.roles == frozenset({"adult", "child"})
            output = await tool.handler(ProfileRule(kind="style", text=" Answer in Danish "))
        assert output.verified is True
        assert output.data["rule"]["id"] == 41
        assert output.data["rule"]["kind"] == "style"
        assert output.data["message"] == "Okay, I'll remember that you want me to answer in Danish."
        # The owner is the turn's principal, whatever the model would have liked to say.
        assert [(rule.person_key, rule.kind, rule.text, rule.source, rule.status, rule.confidence,
                 rule.source_turn_id) for rule in FakeStore.created] == [
            ("capture-person", "style", "Answer in Danish", "explicit", "active", 1, None)]

        with pytest.raises(ValidationError):
            ProfileRule(kind="style", text="Answer in Danish", person_key="someone-else")
        with pytest.raises(ValidationError):
            ProfileRule(kind="sulk", text="Answer in Danish")
        with pytest.raises(ValidationError):
            ProfileRule(kind="style", text="x" * 501)

        # A guest has no profile tools at all, and a remembered rule needs the trace.
        guest = turn_for("i like jazz", Principal("capture-guest", "verified", "ha_user", kind="guest"))
        assert personal_tools(state, guest, trace) == []
    asyncio.run(exercise())


def test_the_profile_tool_gives_a_passing_fact_its_end():
    created = []

    class FakeStore:
        def __init__(self, engine):
            pass

        async def create(self, data):
            created.append(data)
            now = datetime.now(timezone.utc)
            return PersonRule(id=42, person_key=data.person_key, kind=data.kind, text=data.text,
                              source=data.source, confidence=data.confidence, status=data.status,
                              valid_until=data.valid_until, created_at=now, updated_at=now)

    async def settings(state, key):
        return SimpleNamespace(timezone="Europe/Copenhagen")

    async def exercise():
        turn = turn_for("I have no shifts until January")
        trace = SimpleNamespace(record=Mock(), diagnostic=Mock())
        with patch("biflok.tools.personal.RuleStore", FakeStore), \
                patch("biflok.tools.personal.identity.person_settings", settings):
            tool = {tool.id: tool for tool in personal_tools(SimpleNamespace(db=object()), turn, trace)}[
                "profile.update"]
            worded = await tool.handler(ProfileRule(kind="fact_about_me", text="No shifts until January"))
            named = await tool.handler(ProfileRule(kind="fact_about_me", text="No shifts", until="2027-01-05"))
        assert created[0].valid_until.astimezone(ZoneInfo("Europe/Copenhagen")).date().isoformat()[5:] == "01-01"
        assert created[1].valid_until == datetime(2027, 1, 5, 23, tzinfo=timezone.utc)
        assert "That holds through 31 December" in worded.data["message"]
        assert named.data["message"].endswith("That holds through 5 January 2027.")

    asyncio.run(exercise())
