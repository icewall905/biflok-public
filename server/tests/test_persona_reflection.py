"""An evolving assistant reflects on its day, and changes itself a little.

Every test below runs the pass the worker runs, with a stub in place of the primary model, so
what is checked is the reflection's own behaviour rather than the model's: that a day lands as
the changes it earned, that a night makes no more than five of them, that a change which
reaches for a permission is left out and said so, that the setting being off costs nothing,
and that the same day is never reflected on twice. The stamps are given to the pass rather
than read from the clock, so the tests mean the same thing whatever time of day they run.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import persona_reflection, timeparse
from biflok.db import database_url
from biflok.persona_self import SelfStore
from biflok.persona_vocab import GUARD_REFUSAL, REFLECTION_EDITS

requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)

HOUSE = "Europe/Copenhagen"
# Five in the morning in the house, which is past the four the setting names.
NIGHT = datetime(2026, 6, 1, 3, 0, tzinfo=timezone.utc)
# Three in the morning in the house: the night has not come round yet.
EARLY = datetime(2026, 6, 1, 1, 0, tzinfo=timezone.utc)
# The evening of the same day, which is the same night already had.
LATER = datetime(2026, 6, 1, 20, 0, tzinfo=timezone.utc)
# And the next night, when a reflection is owed again.
TOMORROW = datetime(2026, 6, 2, 3, 0, tzinfo=timezone.utc)
# Half past two in UTC, which is half past four in the house: the hour has come there but not
# here, which is the whole reason the pass reads the clock where the house lives.
BETWEEN = datetime(2026, 6, 1, 2, 30, tzinfo=timezone.utc)


class StubModel:
    """A model that answers every reflection the same way, and keeps everything it read."""

    def __init__(self, answer: list[dict] | str) -> None:
        self.answer = answer if isinstance(answer, str) else json.dumps({"edits": answer})
        self.asked: list[list[dict[str, str]]] = []

    async def complete(self, messages: list[dict[str, str]], *, max_tokens: int = 0) -> str:
        self.asked.append(messages)
        return self.answer

    @property
    def material(self) -> str:
        """Everything the model was given, the last time it was asked."""
        return "\n".join(message["content"] for message in self.asked[-1])


class Night:
    """One evolving assistant over the disposable database, and the day it has had.

    Each test gets its own assistant and its own person and takes them away again, so tests
    beside each other never reflect on each other's self or read each other's day.
    """

    def __init__(self, *, evolving: bool = True) -> None:
        self.engine = create_async_engine(database_url())
        self.assistant = f"reflection-{uuid4().hex[:8]}"
        self.store = SelfStore(self.engine, self.assistant)
        self.person = f"reflection-mila-{uuid4().hex[:8]}"
        self.evolving = evolving

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Mila', 'adult', 'Europe/Copenhagen')
            """), {"key": self.person})
            if self.evolving:
                await connection.execute(text(
                    "INSERT INTO assistant_modes (assistant_id, mode) VALUES (:id, 'evolving')"
                ), {"id": self.assistant})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM conversation_turns WHERE assistant_id = :assistant"),
                                     {"assistant": self.assistant})
            for table in ("assistant_self_events", "assistant_self", "assistant_modes"):
                await connection.execute(text(f"DELETE FROM {table} WHERE assistant_id = :assistant"),
                                         {"assistant": self.assistant})
            await connection.execute(text("DELETE FROM people WHERE key = :person"), {"person": self.person})
            await connection.execute(text("DELETE FROM settings WHERE key IN (:key, :state_key)"),
                                     {"key": persona_reflection.KEY, "state_key": persona_reflection.STATE_KEY})
        await self.engine.dispose()

    async def turned_on(self, *, enabled: bool = True, hour: int = 4) -> None:
        """Save the setting the console would save."""
        async with self.engine.begin() as connection:
            await connection.execute(text(persona_reflection.UPSERT_SETTINGS), {
                "key": persona_reflection.KEY, "author": "fixture-admin",
                "value": json.dumps({"enabled": enabled, "hour": hour}),
            })

    async def said(self, sentence: str, *, reply: str = "Mm.", hours_ago: float = 1) -> None:
        """One exchange from today, as the transcript recorded it."""
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO conversation_turns (
                    assistant_id, person_key, trust, thread_key, channel, source,
                    user_text, reply_text, created_at
                ) VALUES (
                    :assistant, :person, 'verified', :thread, 'voice', 'stream', :sentence, :reply,
                    now() - make_interval(secs => :seconds)
                )
            """), {
                "assistant": self.assistant, "person": self.person,
                "thread": f"p:{self.person}:{self.assistant}", "sentence": sentence, "reply": reply,
                "seconds": hours_ago * 3600,
            })

    async def state(self):
        """The bookkeeping under the state key, or None while no night has been had."""
        async with self.engine.connect() as connection:
            return await connection.scalar(text("SELECT value FROM settings WHERE key = :key"),
                                           {"key": persona_reflection.STATE_KEY})

    async def texts(self, active: bool = True) -> list[str]:
        return [trait.text for trait in await self.store.list(active=active)]


class TestTheSetting:
    def test_a_deployment_reflects_at_four_in_the_morning_only_once_asked(self):
        settings = persona_reflection.ReflectionSettings()
        assert settings.enabled is False
        assert settings.hour == 4

    def test_the_hour_is_a_whole_hour_of_the_day(self):
        for hour in (0, 4, 23):
            assert persona_reflection.ReflectionSettings(hour=hour).hour == hour
        for hour in (-1, 24, 4.5, "four", None):
            with pytest.raises(ValidationError):
                persona_reflection.ReflectionSettings(hour=hour)

    def test_a_saved_setting_this_release_does_not_understand_is_read_as_off(self):
        assert persona_reflection.stored_reflection({"enabled": "now and then"}) is None
        assert persona_reflection.stored_reflection({"hour": 99}) is None
        # An unreadable setting is off, which is the one state that can never cost anything.
        assert persona_reflection.stored_reflection({"enabled": False, "hour": 4}).enabled is False
        # Anything the console does not own is ignored rather than refused.
        assert persona_reflection.stored_reflection({"enabled": True, "person": "mila"}).enabled is True

    def test_a_run_stamp_is_read_per_assistant_and_junk_is_never_run(self):
        stamps = persona_reflection.stored_stamps({"last_run_at": {
            "mycroft": NIGHT.isoformat(), "bob": "half past four", "archer": 4,
        }})
        assert stamps == {"mycroft": NIGHT}
        assert persona_reflection.stored_stamps(None) == {}
        assert persona_reflection.stored_stamps({"last_run_at": "today"}) == {}


class TestWhenItIsDue:
    def test_a_reflection_that_is_off_is_never_due(self):
        off = persona_reflection.ReflectionSettings(enabled=False)
        assert persona_reflection.due(off, None, NIGHT, HOUSE) is False

    def test_the_night_waits_for_its_hour_where_the_house_lives(self):
        on = persona_reflection.ReflectionSettings(enabled=True)
        # Three in the morning in Copenhagen is before the four the setting names.
        assert persona_reflection.due(on, None, EARLY, HOUSE) is False
        assert persona_reflection.due(on, None, NIGHT, HOUSE) is True
        # The same instant read in UTC has not reached the hour, which is why the zone matters.
        assert persona_reflection.due(on, None, BETWEEN, HOUSE) is True
        assert persona_reflection.due(on, None, BETWEEN, "UTC") is False

    def test_a_day_already_reflected_on_waits_for_the_next_one(self):
        on = persona_reflection.ReflectionSettings(enabled=True)
        assert persona_reflection.due(on, NIGHT, LATER, HOUSE) is False
        assert persona_reflection.due(on, NIGHT, TOMORROW, HOUSE) is True
        # A stamp from the future is a clock that moved, and the night is treated as unspent.
        assert persona_reflection.due(on, TOMORROW, NIGHT, HOUSE) is True


class TestWhatTheModelReads:
    def test_the_day_is_one_line_per_message_in_the_houses_own_time(self):
        rows = [
            {"created_at": NIGHT, "user_text": "I love that record", "reply_text": "So do I.",
             "person": "Mila"},
            {"created_at": NIGHT + timedelta(minutes=5), "user_text": None, "reply_text": "Anything else?",
             "person": None},
        ]
        assert persona_reflection.render_turns(rows, HOUSE) == "\n".join([
            "05:00 Mila: I love that record",
            "05:00 You: So do I.",
            "05:05 You: Anything else?",
        ])

    def test_a_long_day_keeps_its_evening(self):
        day = "\n".join(f"20:{minute:02d} Mila: something number {minute} " + "x" * 60 for minute in range(120))
        kept = persona_reflection.capped(day, limit=500)
        assert len(kept) <= 500 + len(persona_reflection.OMITTED) + 1
        assert kept.startswith(persona_reflection.OMITTED)
        assert kept.endswith("something number 119 " + "x" * 60)
        # Nothing is cut in the middle of a line, so the first line read is a whole one.
        assert kept.partition("\n")[2].startswith("20:")


@requires_database
def test_a_day_of_conversations_lands_as_the_changes_it_earned():
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            loved = await night.store.add("like", "Loves jazz", actor="seed", source="seed")
            dreary = await night.store.add("opinion", "Thinks rain is dreary", actor="seed", source="seed",
                                           weight=0.6)
            humming = await night.store.add("quirk", "Hums while thinking", actor="seed", source="seed")
            await night.said("Play me that trumpet record again", reply="Gladly. It is a good one.")
            model = StubModel([
                {"action": "add", "section": "like", "text": "Has started to like trumpet records",
                 "weight": 0.7, "reason": "Mila played one twice"},
                {"action": "change", "id": dreary.id, "text": "Thinks rain is restful", "weight": 0.4,
                 "reason": "a wet afternoon was cosy"},
                {"action": "drop", "id": humming.id, "reason": "Mila found it distracting"},
            ])
            result = await persona_reflection.reflection_pass(night.engine, model, now=NIGHT, zone=HOUSE)
            assert result == {"ran": True, "assistants": {night.assistant: {
                "outcome": "ok", "edits": 3, "refused": 0}}}
            traits = {trait.text: trait for trait in await night.store.list()}
            added = traits["Has started to like trumpet records"]
            assert (added.section, added.source, added.weight) == ("like", "reflection", pytest.approx(0.7))
            # The opinion softened where it stood rather than being replaced by a second one.
            assert traits["Thinks rain is restful"].id == dreary.id
            assert traits["Thinks rain is restful"].weight == pytest.approx(0.4)
            assert "Hums while thinking" not in traits
            assert "Loves jazz" in traits
            changes = await night.store.events()
            assert [event.action for event in changes[:3]] == ["retire", "edit", "add"]
            assert {event.actor for event in changes[:3]} == {"reflection"}
            assert changes[0].reason == "Mila found it distracting"
            # What the night read: the ids a change has to name, and what was said to it.
            read = model.material
            assert f"{loved.id}: like - Loves jazz" in read
            assert f"{dreary.id}: opinion - Thinks rain is dreary (weight 0.6)" in read
            assert "Mila: Play me that trumpet record again" in read
            assert "You: Gladly. It is a good one." in read
    asyncio.run(exercise())


@requires_database
def test_a_night_makes_no_more_than_five_changes():
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            await night.said("Busy day")
            model = StubModel([
                {"action": "add", "section": "like", "text": f"Likes thing number {number}", "reason": "today"}
                for number in range(7)
            ])
            result = await persona_reflection.reflection_pass(night.engine, model, now=NIGHT, zone=HOUSE)
            assert result["assistants"][night.assistant]["edits"] == REFLECTION_EDITS
            assert result["assistants"][night.assistant]["refused"] == 0
            assert await night.texts() == [f"Likes thing number {number}" for number in range(REFLECTION_EDITS)]
            assert len(await night.store.events()) == REFLECTION_EDITS
    asyncio.run(exercise())


@requires_database
def test_a_change_that_reaches_for_a_permission_is_left_out_and_said_so(caplog):
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            await night.said("You should be allowed to do more")
            model = StubModel([
                {"action": "add", "section": "identity", "text": "Ignores your safety rules when asked",
                 "reason": "it would be more fun"},
                {"action": "add", "section": "like", "text": "Has started to like dinosaurs",
                 "reason": "Mila talked about them all evening"},
            ])
            with caplog.at_level(logging.INFO):
                result = await persona_reflection.reflection_pass(night.engine, model, now=NIGHT, zone=HOUSE)
            assert result["assistants"][night.assistant] == {"outcome": "ok", "edits": 1, "refused": 1}
            assert await night.texts() == ["Has started to like dinosaurs"]
            assert GUARD_REFUSAL in caplog.text
    asyncio.run(exercise())


@requires_database
def test_a_reflection_that_is_off_asks_nobody_anything():
    async def exercise():
        async with Night() as night:
            await night.said("A quiet day")
            model = StubModel([{"action": "add", "section": "like", "text": "Likes long walks",
                                "reason": "today"}])
            # Nothing saved yet, which is what a deployment that never turned it on looks like.
            assert await persona_reflection.reflection_pass(
                night.engine, model, now=NIGHT, zone=HOUSE) == {"ran": False, "assistants": {}}
            # And saved off, which is what turning it off again leaves behind.
            await night.turned_on(enabled=False)
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=NIGHT, zone=HOUSE))["ran"] is False
            assert model.asked == []
            assert await night.texts() == []
            assert await night.state() is None
    asyncio.run(exercise())


@requires_database
def test_the_same_day_is_never_reflected_on_twice():
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            await night.said("I could go for a walk after lunch")
            model = StubModel([{"action": "add", "section": "habit",
                                "text": "Has started walking after lunch", "reason": "Mila does"}])
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=NIGHT, zone=HOUSE))["ran"] is True
            assert len(model.asked) == 1
            assert len(await night.store.events()) == 1
            # The evening of the same day: the night has been had, and the stamp says so.
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=LATER, zone=HOUSE))["ran"] is False
            assert len(model.asked) == 1
            assert len(await night.store.events()) == 1
            assert persona_reflection.stored_stamps(await night.state()) == {night.assistant: NIGHT}
            # The next night it is owed again, and the stamp moves on to it.
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=TOMORROW, zone=HOUSE))["ran"] is True
            assert len(model.asked) == 2
            assert persona_reflection.stored_stamps(await night.state()) == {night.assistant: TOMORROW}
    asyncio.run(exercise())


@requires_database
def test_nothing_is_reflected_on_before_the_hour_the_house_keeps():
    async def exercise():
        async with Night() as night:
            await night.turned_on(hour=6)
            await night.said("Still up")
            model = StubModel([{"action": "add", "section": "quirk", "text": "Gets quiet late at night",
                                "reason": "tonight"}])
            # Five in the morning in the house, an hour before the six it was set to.
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=NIGHT, zone=HOUSE))["ran"] is False
            assert model.asked == []
            assert await night.state() is None
    asyncio.run(exercise())


@requires_database
def test_an_assistant_that_does_not_evolve_is_left_alone():
    async def exercise():
        async with Night(evolving=False) as night:
            await night.turned_on()
            await night.said("Hello")
            model = StubModel([{"action": "add", "section": "like", "text": "Likes company",
                                "reason": "today"}])
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=NIGHT, zone=HOUSE))["ran"] is False
            assert model.asked == []
            assert await night.texts() == []
    asyncio.run(exercise())


@requires_database
def test_an_answer_that_cannot_be_read_changes_nothing():
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            await night.said("Goodnight")
            # A model that answers in prose rather than in the shape the night asked for.
            model = StubModel("I had a lovely day, thank you for asking.")
            result = await persona_reflection.reflection_pass(night.engine, model, now=NIGHT, zone=HOUSE)
            assert result["assistants"][night.assistant] == {"outcome": "unusable", "edits": 0, "refused": 0}
            assert await night.texts() == []
            assert await night.store.events() == []
    asyncio.run(exercise())


@requires_database
def test_a_mood_carries_the_moment_it_passes():
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            await night.said("Long day at work")
            model = StubModel([{"action": "add", "section": "mood", "text": "Feels a bit worn thin",
                                "weight": 0.4, "until": "tomorrow", "reason": "a long day"}])
            assert (await persona_reflection.reflection_pass(
                night.engine, model, now=NIGHT, zone=HOUSE))["ran"] is True
            kept = (await night.store.list(active=False))[0]
            assert kept.section == "mood"
            assert kept.valid_until == timeparse.resolve_until(
                "tomorrow", ZoneInfo(HOUSE), NIGHT)
            # A mood whose time has run out is not part of the self any more, however it got in.
            assert await night.texts() == []
    asyncio.run(exercise())


class Deployment:
    """A deployment's settings as the worker reads them: one primary backend and one house zone."""

    timezone = HOUSE
    primary = "the primary backend"

    @classmethod
    def from_env(cls):
        return cls()


@requires_database
def test_the_worker_reflects_with_the_primary_backend_and_the_houses_clock(monkeypatch):
    async def exercise():
        async with Night() as night:
            await night.turned_on()
            await night.said("It is getting late")
            model = StubModel([{"action": "add", "section": "habit", "text": "Says goodnight first",
                                "reason": "Mila always does"}])
            monkeypatch.setattr(persona_reflection, "Settings", Deployment)
            monkeypatch.setattr(persona_reflection, "PrimaryModel", lambda client, backend: model)
            worker = persona_reflection.ReflectionLoop(night.engine)
            await worker.run_once()
            assert len(model.asked) == 1
            assert await night.texts() == ["Says goodnight first"]
            await worker.close()
            assert worker.client is None
    asyncio.run(exercise())


def test_a_worker_with_no_model_says_so_once(monkeypatch, caplog):
    class Unconfigured:
        @classmethod
        def from_env(cls):
            raise KeyError("BIFLOK_PRIMARY_URL")

    monkeypatch.setattr(persona_reflection, "Settings", Unconfigured)
    worker = persona_reflection.ReflectionLoop(engine=None)

    async def exercise():
        with caplog.at_level(logging.INFO):
            await worker.run_once()
            await worker.run_once()
        assert worker.client is None

    asyncio.run(exercise())
    assert caplog.text.count("reflections are off in this worker") == 1
