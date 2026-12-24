"""A reply the person talked over is known to the next turn in that room."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from biflok import conversation, cutoff
from biflok.config import Backend, Settings

ROOM = "assist_satellite.office"
LONG = " ".join(f"word{n}" for n in range(100))  # about 50 seconds aloud


def kept(monkeypatch, *, began=0.0, now=0.0, reply=LONG, dropped=False):
    spoken = cutoff.LastSpoken()
    clock = SimpleNamespace(now=now)
    monkeypatch.setattr(cutoff, "monotonic", lambda: clock.now)
    spoken.remember(ROOM, "Tell me about bees", reply, began, dropped=dropped)
    return spoken, clock


def test_a_long_reply_talked_over_is_split_where_it_stopped(monkeypatch):
    spoken, clock = kept(monkeypatch)
    clock.now = 15.0
    cut = spoken.take(ROOM, "no, wasps")
    assert cut and not cut.unfinished
    assert f"{cut.heard} {cut.unheard}" == LONG
    assert 120 < len(cut.heard) < 190
    # Judged once: the turn after this one interrupted nothing.
    assert spoken.take(ROOM, "and hornets") is None


def test_a_reply_heard_to_the_end_was_not_cut_off(monkeypatch):
    spoken, clock = kept(monkeypatch)
    clock.now = len(LONG) / cutoff.CHARS_PER_SECOND + 3
    assert spoken.take(ROOM, "and wasps?") is None


def test_a_quick_follow_up_to_a_short_reply_is_not_an_interruption(monkeypatch):
    spoken, clock = kept(monkeypatch, reply="It is ten past seven.")
    clock.now = 3.0
    assert spoken.take(ROOM, "and in Tokyo?") is None


def test_another_room_and_an_old_cut_are_left_alone(monkeypatch):
    spoken, clock = kept(monkeypatch, now=5.0, dropped=True)
    assert spoken.take("assist_satellite.kitchen", "no") is None
    clock.now = 5.0 + cutoff.MAX_AGE + 1
    assert spoken.take(ROOM, "no") is None


def test_a_dropped_reply_says_its_work_finishes_by_itself(monkeypatch):
    spoken, clock = kept(monkeypatch, now=2.0, reply="Turning on the lamp", dropped=True)
    clock.now = 5.0
    cut = spoken.take(ROOM, "no, the other one")
    assert cut and cut.unfinished
    assert "Don't start it again" in cut.line()
    assert "Tell me about bees" in cut.line()


def test_stop_after_an_interruption_is_answered_in_a_word():
    state = SimpleNamespace()
    turn = conversation.Turn(text="stop", satellite_id=ROOM)
    assert not conversation.stop_command(state, turn)
    turn._cut = cutoff.Cut("Tell me about bees", "Bees", "are insects", False)
    assert conversation.stop_command(state, turn)


def test_a_turn_over_a_reply_being_written_knows_what_was_said(monkeypatch):
    async def scenario():
        prefs = conversation.conversation_settings.ConversationSettings().model_copy(
            update={"hold_after_seconds": 30, "handoff_after_seconds": 30})
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            db=None, client=None, recent_turns=SimpleNamespace(reply=lambda *args: None))
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        said, seen = asyncio.Event(), []

        async def prepare(self, turn, request, **kwargs):
            seen.append(turn._cut)
            return 1, [{"role": "system", "content": "Fixture."}], prefs, None

        async def model(*args, **kwargs):
            yield "Once upon a time there was a bee. "
            said.set()
            await asyncio.sleep(.05)
            yield "The end."

        monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
        monkeypatch.setattr(conversation.TurnTrace, "save", AsyncMock(return_value=7))
        monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
        monkeypatch.setattr(conversation, "stream_answer", model)

        def turn(text):
            made = conversation.Turn(text=text, satellite_id=ROOM)
            made._principal = SimpleNamespace(person_key="caller", shared=False, trust="verified")
            return made

        events = await conversation.stream_turn(turn("Tell me a story about a bee"), request)
        first = await anext(events)
        assert "Once upon" in first
        consumer = asyncio.create_task(anext(events))
        await asyncio.sleep(.01)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        await events.aclose()
        after = await conversation.stream_turn(turn("No, about a wasp"), request)
        async for _ in after:
            pass
        await asyncio.gather(*list(state.background))
        assert seen[0] is None
        assert seen[1].question == "Tell me a story about a bee"
        assert "Once upon a time" in f"{seen[1].heard} {seen[1].unheard}"
        assert seen[1].unfinished

    asyncio.run(scenario())
