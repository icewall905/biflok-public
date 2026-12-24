"""A voice satellite's hold update: silent when quick, spoken once when slow, never over the reply."""

import asyncio
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from biflok import conversation, hold, pipeline
from biflok.config import Backend
from biflok.tools.execution import Budget


def run(coro):
    return asyncio.run(coro)


async def collect(parts, *, deadline_seconds: float = 5, **kwargs):
    return [item async for item in conversation.held_parts(parts, deadline_seconds=deadline_seconds, **kwargs)]


async def reply_after(seconds: float, text: str = "Here it is."):
    await asyncio.sleep(seconds)
    yield text


def writer(text: str | None, delay: float = 0.0, calls: list | None = None):
    async def make():
        if calls is not None:
            calls.append(1)
        await asyncio.sleep(delay)
        return text
    return make


def test_the_time_line_names_the_coming_weekend(monkeypatch):
    from datetime import datetime as real
    for day, weekend in ((22, "Saturday 26 December and Sunday 27 December"),
                         (26, "Saturday 26 December and Sunday 27 December"),
                         (27, "Saturday 26 December and Sunday 27 December"),
                         (28, "Saturday 2 January and Sunday 3 January")):
        class Clock(real):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, day, 12, tzinfo=tz)
        monkeypatch.setattr(conversation, "datetime", Clock)
        assert weekend in conversation.local_time_line("Europe/Copenhagen")


def test_a_quick_reply_gets_no_hold():
    calls: list = []
    activity = hold.Activity(request="what's on today")
    items = run(collect(reply_after(0.05), hold_after=0.2, make_hold=writer("x" * 70, calls=calls),
                        activity=activity))
    assert items == ["Here it is."]
    assert calls == [] and activity.spoken == []


def test_a_slow_reply_hears_one_hold_first():
    activity = hold.Activity(request="find the dentist appointment")
    text = "Still looking through your calendar for the dentist appointment, hang on a moment."
    items = run(collect(reply_after(0.12), hold_after=0.05, make_hold=writer(text), activity=activity))
    assert [type(item) for item in items] == [pipeline.Progress, str]
    assert items[0].hold and items[0].text == text
    assert activity.spoken == [text]
    assert activity.log[0]["played"] is True


def test_a_reply_that_beats_the_hold_drops_it():
    activity = hold.Activity(request="x")
    items = run(collect(reply_after(0.1), hold_after=0.05, make_hold=writer("y" * 70, delay=0.5),
                        activity=activity))
    assert items == ["Here it is."]
    assert activity.spoken == []
    assert activity.log[0]["dropped_reason"] == "reply_first"


def test_zero_means_never():
    calls: list = []
    items = run(collect(reply_after(0.1), hold_after=0, make_hold=writer("z" * 70, calls=calls),
                        activity=hold.Activity(request="x")))
    assert items == ["Here it is."] and calls == []


def test_a_failed_hold_says_nothing():
    activity = hold.Activity(request="x")
    items = run(collect(reply_after(0.2), hold_after=0.05, make_hold=writer(None), activity=activity))
    assert items == ["Here it is."]
    assert activity.log[0]["dropped_reason"] == "no_text"


def test_updates_come_further_apart_each_time():
    assert hold.next_gap(4, 1, None, False) == 8
    assert hold.next_gap(4, 2, None, False) == 12
    # A long spoken update holds the next one back until it has been said.
    assert hold.next_gap(1, 1, "x" * 140, True) == 140 / hold.SPOKEN_CHARS_PER_SECOND + hold.SPOKEN_GAP_SECONDS


def test_the_schedule_is_t_3t_6t():
    times: list[float] = []

    async def go():
        loop = asyncio.get_running_loop()
        began = loop.time()

        async def make():
            times.append(round(loop.time() - began, 2))
            return "Still at it."

        async def slow():
            await asyncio.sleep(0.67)
            yield "done"

        return [item async for item in conversation.held_parts(
            slow(), hold_after=0.1, make_hold=make, activity=hold.Activity(request="x"), deadline_seconds=5)]

    items = run(go())
    assert items[-1] == "done"
    assert [round(value, 1) for value in times] == [0.1, 0.3, 0.6]


def test_a_voice_turn_still_working_hands_off_and_stops():
    activity = hold.Activity(request="find the invoices", voice=True)

    async def handoff():
        return "This is taking a while, so I'll keep at it and tell you when I'm done with it."

    async def go():
        return [item async for item in conversation.held_parts(
            reply_after(1.0), hold_after=0, make_hold=None, activity=activity, deadline_seconds=5,
            handoff_after=0.05, make_handoff=handoff)]

    items = run(go())
    assert len(items) == 1 and isinstance(items[0], conversation.HandOff)
    assert activity.handed_off
    note = activity.note()
    assert "get back to them" in note and "There we go" not in note


def test_a_reply_before_the_handoff_is_written_wins():
    async def handoff():
        await asyncio.sleep(0.3)
        return "x"

    async def go():
        return [item async for item in conversation.held_parts(
            reply_after(0.1), hold_after=0, make_hold=None, activity=hold.Activity(request="x", voice=True),
            deadline_seconds=5, handoff_after=0.05, make_handoff=handoff)]

    assert run(go()) == ["Here it is."]


def test_a_chat_update_is_not_padded():
    assert hold.cleaned("Checking your mail", voice=False) == "Checking your mail."


def test_the_spoken_update_is_long_enough_for_assist_to_start_speaking():
    short = hold.spoken("OK")
    assert len(short) >= hold.MIN_SPOKEN and "patience" not in short.casefold()
    assert hold.cleaned('"Update: still on it, hang on"', voice=False) == "still on it, hang on."
    assert hold.spoken("   ") is None
    assert len(hold.spoken("word " * 80)) <= hold.MAX_SPOKEN + 1


def test_the_pool_names_the_work_in_twenty_lines_that_can_all_be_spoken():
    lines = [text for _, text in hold.SPOKEN_LINES]
    assert len(lines) == 20 and len(set(lines)) == 20
    for text in lines:
        assert len(text) >= hold.MIN_SPOKEN and text.endswith("."), text
        assert "patience" not in text.casefold(), text


def test_a_short_update_becomes_a_line_about_this_request():
    activity = hold.Activity(request="what's the weather like tomorrow")
    assert hold.cleaned("OK", voice=True, activity=activity) == hold.spoken_line(activity)
    assert "forecast" in hold.spoken_line(activity)
    # With nothing in the request to name, the general lines take turns.
    general = hold.Activity(request="hm")
    assert "moment" in hold.spoken_line(general, 1)
    assert hold.spoken_line(general) != hold.spoken_line(general, 1)


def test_the_next_round_is_told_once_what_was_said():
    activity = hold.Activity(request="x")
    assert activity.note() is None
    activity.spoken.append("Still searching your inbox for that invoice, hang on a second.")
    activity.log.append({"played": True, "noted": False})
    note = activity.note()
    assert "Still searching your inbox" in note and "There we go" in note
    assert activity.log[0]["noted"] is True
    assert activity.note() is None


def test_the_prompt_names_the_work_in_flight():
    activity = hold.Activity(request="any mail from Bob?")
    activity.working_on([SimpleNamespace(function=SimpleNamespace(name="mail.search",
                                                                  arguments='{"from": "Bob"}'))])
    activity.failed.append("calendar.search")
    content = hold.prompt(activity, "en", ["Looking now."])[1]["content"]
    assert "mail.search" in content and "Bob" in content and "calendar.search" in content
    assert "Looking now." in content


def test_the_hold_names_the_tool_the_turn_is_running(monkeypatch):
    activity = hold.Activity(request="any mail from Bob?", voice=True)
    activity.working_on([SimpleNamespace(function=SimpleNamespace(name="mail.search", arguments="{}"))])
    recorded: list[tuple] = []

    async def no_model(*args, **kwargs):
        raise AssertionError("no model round while the tool call names the work")

    monkeypatch.setattr(hold.llm, "complete", no_model)
    text = run(hold.generate(SimpleNamespace(client=None), SimpleNamespace(primary=None), activity, "en",
                             lambda *args: recorded.append(args)))
    assert text == hold.tool_line(activity) and "mail" in text.casefold()
    assert len(text) >= hold.MIN_SPOKEN
    assert [(stage, outcome) for stage, _, outcome in recorded] == [("progress.tool", "ok")]

    # The same tool for a second update: the model writes the different line.
    async def model(*args, **kwargs):
        return "Reading the two mails from Bob now, hang on just a moment please."

    monkeypatch.setattr(hold.llm, "complete", model)
    activity.spoken.append(text)
    backend = Backend(url="http://hold.test/v1", model="p", max_streams=6)
    assert run(hold.generate(SimpleNamespace(client=None), SimpleNamespace(primary=backend), activity, "en",
                             lambda *args: None)).startswith("Reading the two mails")

    # A turn running no tool still asks the model.
    activity.working_on([])
    assert activity.tools == [] and hold.tool_line(activity) is None


def test_the_tool_loop_notes_a_spoken_hold_before_the_next_round(monkeypatch):
    seen: list[str] = []
    rounds = iter([[("calls", [SimpleNamespace(id="c1", function=SimpleNamespace(
        name="mail.search", arguments="{}"))])], [("text", "There we go, two mails.")]])

    async def fake_stream(client, settings, messages, tools, record, *, deadline=None):
        # The note follows the request; the system prompt stays the cacheable prefix.
        assert messages[0]["content"] == "persona"
        seen.append(messages[1]["content"])
        for event in next(rounds):
            yield event

    activity = hold.Activity(request="mail?", voice=True)

    async def fake_execute(calls, **kwargs):
        activity.spoken.append("Still checking your inbox for new mail, it'll just be a moment longer.")
        return [{"role": "tool", "tool_call_id": "c1", "content": "{}"}], "ok"

    monkeypatch.setattr(pipeline, "stream_answer_tools", fake_stream)
    monkeypatch.setattr(pipeline, "execute", fake_execute)
    runtime = pipeline.Runtime(registry=SimpleNamespace(tools={}), rounds=3, executor=None, budget=Budget())
    monkeypatch.setattr(pipeline, "schemas", lambda registry: [])
    messages = [{"role": "system", "content": "persona"}, {"role": "user", "content": "mail?"}]

    async def go():
        return [part async for part in pipeline.stream_tool_turn(
            client=None, settings=None, messages=messages, runtime=runtime, context=None,
            trace=SimpleNamespace(record=lambda *a: None), activity=activity)]

    assert run(go()) == ["There we go, two mails."]
    assert "Still checking your inbox" not in seen[0]
    assert "Still checking your inbox" in seen[1]
    assert activity.tools[0]["name"] == "mail.search"


@pytest.mark.parametrize("value", [-1, 21])
def test_the_threshold_setting_is_bounded(value):
    from pydantic import ValidationError
    from biflok.conversation_settings import ConversationSettings
    assert ConversationSettings().hold_after_seconds == 4.0
    with pytest.raises(ValidationError):
        ConversationSettings(hold_after_seconds=value)


def test_an_update_that_could_not_finish_before_the_handoff_is_skipped():
    activity = hold.Activity(request="find the invoices", voice=True)
    made: list[str] = []

    async def make():
        made.append("x")
        return "Still scanning through your inbox for those invoices, please hold on a moment."

    async def handoff():
        return "This is taking longer than I expected, so I'll keep working on it."

    async def go():
        return [item async for item in conversation.held_parts(
            reply_after(5.0), hold_after=0.05, make_hold=make, activity=activity, deadline_seconds=5,
            handoff_after=0.4, make_handoff=handoff)]

    items = run(go())
    assert [type(item) for item in items] == [pipeline.Progress, conversation.HandOff]
    assert made == ["x"]
    assert [entry["dropped_reason"] for entry in activity.log
            if entry.get("dropped_reason")] == ["handoff_soon"]


def test_updates_keep_coming_when_the_handoff_is_far_away():
    activity = hold.Activity(request="what's the weather")

    async def slow():
        await asyncio.sleep(0.7)
        yield "Here it is."

    async def go():
        return [item async for item in conversation.held_parts(
            slow(), hold_after=0.02, make_hold=writer("Nearly done."), activity=activity,
            deadline_seconds=5, handoff_after=0.5, make_handoff=writer("Taking longer."))]

    items = run(go())
    assert sum(isinstance(item, pipeline.Progress) for item in items) >= 2
    assert isinstance(items[-1], conversation.HandOff)


def test_the_prompt_line_names_the_local_date():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    line = conversation.local_time_line("Europe/Copenhagen")
    now = datetime.now(ZoneInfo("Europe/Copenhagen"))
    assert f"{now:%B %Y}" in line and "Europe/Copenhagen" in line
    assert "(UTC)" in conversation.local_time_line("Not/AZone")


def test_a_handed_off_turn_is_announced_on_its_satellite_and_copied(monkeypatch):
    announced, copied, saved = [], [], []

    async def announce(state, satellite, text, **_):
        announced.append((satellite, text))
        return "sent"

    async def copy(state, person, turn_id, text, **_):
        copied.append((person, text))
        return True

    async def save(self, request, turn, source, revision, outcome, messages, *, learn=False,
                   reply_text=""):
        saved.append((source, outcome))
        return 9

    monkeypatch.setattr(conversation.background, "announce", announce)
    monkeypatch.setattr(conversation.background, "queue_copy", copy)
    monkeypatch.setattr(conversation.TurnTrace, "save", save)

    async def go():
        queue: asyncio.Queue = asyncio.Queue()

        async def work():
            await asyncio.sleep(0.05)
            yield "About the invoices you asked for: "
            yield "there are two."

        producer = asyncio.create_task(conversation.produce(work(), queue))
        turn = conversation.Turn(text="find invoices", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key="hugo", shared=False, trust="recognized")
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *a: None))
        await conversation.finish_in_background(
            SimpleNamespace(app=SimpleNamespace(state=state)), turn, conversation.TurnTrace(False), 1, producer,
            queue, hold.Activity(request="find invoices", voice=True), 5, source="stream", retain_messages=False)

    run(go())
    assert announced == [("assist_satellite.office", "About the invoices you asked for: there are two.")]
    assert copied == [("hugo", "About the invoices you asked for: there are two.")]
    assert saved == [("background", "ok")]


def test_a_background_turn_that_runs_out_of_time_apologises(monkeypatch):
    announced = []

    async def announce(state, satellite, text, **_):
        announced.append(text)
        return "sent"

    async def nothing(*args, **kwargs):
        return False

    monkeypatch.setattr(conversation.background, "announce", announce)
    monkeypatch.setattr(conversation.background, "queue_copy", nothing)
    monkeypatch.setattr(conversation.TurnTrace, "save", nothing)

    async def go():
        queue: asyncio.Queue = asyncio.Queue()

        async def stuck():
            await asyncio.Event().wait()
            yield "never"

        producer = asyncio.create_task(conversation.produce(stuck(), queue))
        turn = conversation.Turn(text="find invoices", satellite_id="assist_satellite.office")
        trace = conversation.TurnTrace(False)
        trace.started -= 10  # the turn has already used most of its time
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *a: None))
        await conversation.finish_in_background(
            SimpleNamespace(app=SimpleNamespace(state=state)), turn, trace, 1, producer, queue,
            hold.Activity(request="find invoices", voice=True), 11, source="stream", retain_messages=False)
        assert producer.cancelled() or producer.done()

    run(go())
    assert announced and announced[0].startswith("Sorry, I couldn't finish looking into")


def test_a_cancel_command_is_the_whole_utterance():
    for said in ("never mind", "Never mind.", "nevermind", "stop", "Stop it.", "cancel that", "okay, stop",
                 "Mycroft, stop", "that's enough", "forget it", "never mind then", "no, stop please"):
        assert hold.cancel_command(said), said
    # A request that only carries "stop" or "cancel" names something to act on.
    for said in ("stop the music", "cancel my meeting", "stop the timer", "please stop the music",
                 "never mind the weather", "don't stop", "cancel timer 2", "what time is it", "", None):
        assert not hold.cancel_command(said), said
    assert len(hold.CANCEL_REPLY.split()) <= 3


def test_a_cancel_reaches_only_the_satellite_turns_still_working():
    turns = hold.Turns()
    kitchen = turns.begin("assist_satellite.kitchen", uuid4())
    office = turns.begin("assist_satellite.office", uuid4())
    assert turns.cancel("assist_satellite.kitchen") == [kitchen.turn_id]
    assert kitchen.is_stopped and not office.is_stopped
    turns.end("assist_satellite.kitchen", kitchen.turn_id)
    assert turns.cancel("assist_satellite.kitchen") == []
    assert runs_in(turns) == ["assist_satellite.office"]
    turns.end(None, office.turn_id)
    assert runs_in(turns) == ["assist_satellite.office"]


def runs_in(turns: hold.Turns) -> list[str]:
    return sorted(turns.running)


def test_a_cancel_drops_the_work_behind_the_turn():
    async def go():
        began = asyncio.Event()

        async def work():
            began.set()
            await asyncio.Event().wait()

        turns = hold.Turns()
        running = turns.begin("assist_satellite.kitchen", uuid4())
        running.work = asyncio.create_task(work())
        await began.wait()
        turns.cancel("assist_satellite.kitchen")
        await asyncio.gather(running.work, return_exceptions=True)
        assert running.work.cancelled() and running.is_stopped

    run(go())


def setting_up(monkeypatch, *, holds: bool, handoff: float):
    """A voice stream that never answers on its own, and a request whose turns are traced."""
    from biflok.config import Backend, Settings
    state = SimpleNamespace(
        settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        db=None, client=None, background=set(),
        recent_turns=SimpleNamespace(reply=lambda *args: None),
        continuity=SimpleNamespace(remember=lambda *args: None),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    prefs = conversation.conversation_settings.ConversationSettings().model_copy(update={
        "hold_after_seconds": .01 if holds else 0, "handoff_after_seconds": handoff,
    })

    async def prepare(self, turn, request, **kwargs):
        return 1, [{"role": "system", "content": "Fixture."}], prefs, None

    async def save(self, *args, **kwargs):
        return 7

    monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
    monkeypatch.setattr(conversation.TurnTrace, "save", save)
    monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
    monkeypatch.setattr(conversation.hold, "generate",
                        AsyncMock(return_value="Searching the web for that now, give me a moment to find it for you."))
    return state, request


def test_a_cancel_at_the_satellite_stops_the_turn_and_answers_in_one_word(monkeypatch):
    async def go():
        turn = conversation.Turn(text="Find the invoices", satellite_id="assist_satellite.office")
        state, request = setting_up(monkeypatch, holds=True, handoff=0)
        working = asyncio.Event()

        async def model(*args, **kwargs):
            await working.wait()
            yield "The invoices are in your inbox."

        monkeypatch.setattr(conversation, "stream_answer", model)
        stream = await conversation.stream_turn(turn, request)
        seen = []
        async for part in stream:
            seen.append(part)
            if '"phase": "progress"' in part:
                break
        assert any("Searching the web" in part for part in seen)

        cancel = conversation.Turn(text="never mind", satellite_id="assist_satellite.office")
        async with aclosing(await conversation.stream_turn(cancel, request)) as events:
            answer = [part async for part in events]
        assert '"text": "Stopped."' in answer[0]
        assert '"continue_conversation": false' in answer[-1]

        # The turn it interrupted says nothing more and hands nothing to the background.
        working.set()
        rest = [part async for part in stream]
        assert len(rest) == 1 and '"silent": true' in rest[0] and "delta" not in rest[0]
        assert state.background == set()
        assert conversation.in_flight(state).running == {}

    asyncio.run(go())


def test_a_request_that_only_carries_stop_is_not_swallowed(monkeypatch):
    async def go():
        turn = conversation.Turn(text="Find the invoices", satellite_id="assist_satellite.office")
        state, request = setting_up(monkeypatch, holds=True, handoff=0)
        working = asyncio.Event()

        async def model(*args, **kwargs):
            await working.wait()
            yield "Playing now."

        monkeypatch.setattr(conversation, "stream_answer", model)
        stream = await conversation.stream_turn(turn, request)
        async for part in stream:
            if '"phase": "progress"' in part:
                break

        music = conversation.Turn(text="Stop the music", satellite_id="assist_satellite.office")
        # Not a cancel command, so the running turn is left alone and this one is answered.
        monkeypatched = conversation.stop_command(state, music)
        assert monkeypatched is False
        assert list(conversation.in_flight(state).running) == ["assist_satellite.office"]
        working.set()
        assert any('"text": "Playing now."' in part for part in [part async for part in stream])

    asyncio.run(go())


def test_a_cancel_after_the_handoff_keeps_the_answer_off_the_speaker(monkeypatch):
    async def go():
        turn = conversation.Turn(text="Find the invoices", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key="caller", shared=False, trust="verified")
        state, request = setting_up(monkeypatch, holds=False, handoff=.02)
        stopped = asyncio.Event()

        async def model(*args, **kwargs):
            await stopped.wait()
            yield "The invoices are in your inbox."

        monkeypatch.setattr(conversation, "stream_answer", model)
        monkeypatch.setattr(conversation.hold, "generate", AsyncMock(return_value="I'll get back to you."))
        announce, copy = AsyncMock(return_value="sent"), AsyncMock(return_value=True)
        monkeypatch.setattr(conversation.background, "announce", announce)
        monkeypatch.setattr(conversation.background, "queue_copy", copy)

        parts = [part async for part in await conversation.stream_turn(turn, request)]
        assert any("I'll get back to you." in part for part in parts)
        await asyncio.sleep(.01)
        assert state.background

        cancel = conversation.Turn(text="stop", satellite_id="assist_satellite.office")
        async with aclosing(await conversation.stream_turn(cancel, request)) as events:
            answer = [part async for part in events]
        assert '"text": "Stopped."' in answer[0]
        # The answer would be ready now, but the person stopped the turn before it arrived.
        stopped.set()
        tasks = list(state.background)
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(.02)
        assert all(task.done() for task in tasks)
        announce.assert_not_awaited()
        copy.assert_not_awaited()

    asyncio.run(go())


def test_a_hold_given_while_a_tool_runs_names_the_tool_in_the_pipeline(monkeypatch):
    """B01 and B02 together, through the tool loop that actually calls the tools."""
    rounds = iter([("calls", [SimpleNamespace(id="c1", function=SimpleNamespace(
        name="mail.search", arguments="{}"))]), ("text", "Two mails from Bob.")])
    running = asyncio.Event()

    async def fake_stream(client, settings, messages, tools, record, *, deadline=None):
        yield next(rounds)

    async def fake_execute(calls, **kwargs):
        await running.wait()
        return [{"role": "tool", "tool_call_id": "c1", "content": "{}"}], "ok"

    monkeypatch.setattr(pipeline, "stream_answer_tools", fake_stream)
    monkeypatch.setattr(pipeline, "execute", fake_execute)
    monkeypatch.setattr(pipeline, "schemas", lambda registry: [])
    activity = hold.Activity(request="any mail from Bob?", voice=True)
    runtime = pipeline.Runtime(registry=SimpleNamespace(tools={}), rounds=3, executor=None,
                               budget=Budget(remaining=3))
    messages = [{"role": "system", "content": "persona"}, {"role": "user", "content": "any mail from Bob?"}]

    async def turn():
        async for part in pipeline.stream_tool_turn(
            client=None, settings=None, messages=messages, runtime=runtime, context=None,
            trace=SimpleNamespace(record=lambda *a: None), activity=activity,
        ):
            yield part

    async def go():
        return [item async for item in conversation.held_parts(
            turn(), hold_after=0.02, make_hold=lambda: hold.generate(None, None, activity, "en", lambda *a: None),
            activity=activity, deadline_seconds=5)]

    async def release():
        await asyncio.sleep(0.1)
        running.set()

    async def both():
        return await asyncio.gather(go(), release())

    items = run(both())[0]
    assert [type(item) for item in items] == [pipeline.Progress, str]
    assert items[0].hold and "mail" in items[0].text.casefold()
    assert len(items[0].text) >= hold.MIN_SPOKEN and "patience" not in items[0].text.casefold()
    assert items[0].text == hold.tool_line(activity)
    assert items[-1] == "Two mails from Bob."


def test_a_failing_backend_gets_a_fixed_line_instead_of_a_model_round(monkeypatch):
    # Turn 610: the update took the fallback's only slot while the answer needed it.
    async def no_model(*args, **kwargs):
        raise AssertionError("no model round while a backend is failing")

    monkeypatch.setattr(hold.llm, "complete", no_model)
    primary = Backend(url="http://hold-primary.test/v1", model="p")
    fallback = Backend(url="http://hold-fallback.test/v1", model="f")
    hold.llm.resting[str(primary.url)] = hold.llm.monotonic() + 30
    try:
        recorded: list[tuple] = []
        activity = hold.Activity(request="turn on the kitchen light", voice=True)
        text = run(hold.generate(SimpleNamespace(client=None), SimpleNamespace(primary=primary, fallback=fallback),
                                 activity, "en", lambda *args: recorded.append(args)))
    finally:
        hold.llm.resting.clear()
    assert len(text) >= hold.MIN_SPOKEN
    assert [(stage, outcome) for stage, _, outcome in recorded] == [("progress.fixed", "ok")]


def test_first_voice_hold_does_not_consult_the_model(monkeypatch):
    def no_backends(*args):
        raise AssertionError("an initial voice cue must not consult the model")

    monkeypatch.setattr(hold.llm, "backends", no_backends)
    for locale, opening in [("en-GB", "I'm working"), ("da-DK", "Jeg er stadig")]:
        activity = hold.Activity(request="a slow question", voice=True)
        text = run(hold.generate(None, None, activity, locale, lambda *args: None))
        assert text.startswith(opening)
        assert len(text) >= hold.MIN_SPOKEN


def test_a_backend_with_every_slot_taken_gets_a_fixed_line(monkeypatch):
    async def no_model(*args, **kwargs):
        raise AssertionError("no model round while every slot is taken")

    monkeypatch.setattr(hold.llm, "complete", no_model)
    primary = Backend(url="http://hold-busy.test/v1", model="p")

    async def ask():
        slots = hold.llm.endpoint_slots(primary)
        await slots.acquire()
        try:
            return await hold.generate(SimpleNamespace(client=None), SimpleNamespace(primary=primary),
                                       hold.Activity(request="what is the weather", voice=False), "en",
                                       lambda *args: None)
        finally:
            slots.release()

    assert run(ask())


# Turn 1974: "What will the weather be like today?" The hold fired at ~7.3 s and the answer
# began at 10.1 s, while the 66-character hold was still being spoken over it.
WEATHER_1974 = "What will the weather be like today?"
HOLD_1974 = "I'm working on that now and will give you an answer in a moment."


def writing_reply(activity: hold.Activity, starts: float, ends: float, text: str = "Cloudy, about 5 degrees."):
    """A final round that starts writing the reply at ``starts`` and hands it over at ``ends``."""
    async def parts():
        await asyncio.sleep(starts)
        activity.reply_writing_since = asyncio.get_running_loop().time()
        await asyncio.sleep(ends - starts)
        yield text
    return parts()


def test_a_hold_waits_while_the_reply_is_being_written_and_the_reply_lands(monkeypatch):
    monkeypatch.setattr(hold, "HOLD_REPLY_GRACE_SECONDS", 0.2)
    calls: list = []
    activity = hold.Activity(request=WEATHER_1974, voice=True)
    items = run(collect(writing_reply(activity, 0.02, 0.1), hold_after=0.05,
                        make_hold=writer(HOLD_1974, calls=calls), activity=activity))
    assert items == ["Cloudy, about 5 degrees."]
    assert calls == [] and activity.spoken == []
    assert [entry.get("dropped_reason") for entry in activity.log] == ["reply_writing"]


def test_a_reply_that_stalls_past_the_grace_still_gets_the_hold(monkeypatch):
    monkeypatch.setattr(hold, "HOLD_REPLY_GRACE_SECONDS", 0.05)
    activity = hold.Activity(request=WEATHER_1974, voice=True)
    items = run(collect(writing_reply(activity, 0.01, 0.4), hold_after=0.03,
                        make_hold=writer(HOLD_1974), activity=activity))
    assert [type(item) for item in items] == [pipeline.Progress, str]
    assert items[0].text == HOLD_1974
    reasons = [entry.get("dropped_reason") for entry in activity.log]
    # Deferred at most twice, then the update is given.
    assert reasons[:2] == ["reply_writing", "reply_writing"] and reasons.count("reply_writing") == 2
    assert activity.log[2]["played"] is True


def test_a_deferred_hold_still_yields_to_the_handoff(monkeypatch):
    monkeypatch.setattr(hold, "HOLD_REPLY_GRACE_SECONDS", 0.05)
    activity = hold.Activity(request=WEATHER_1974, voice=True)
    calls: list = []

    async def handoff():
        return hold.HANDOFF_FALLBACK

    items = run(collect(writing_reply(activity, 0.01, 2.0), hold_after=0.03,
                        make_hold=writer(HOLD_1974, calls=calls), activity=activity,
                        handoff_after=0.08, make_handoff=handoff))
    assert len(items) == 1 and isinstance(items[0], conversation.HandOff)
    assert calls == [] and activity.handed_off
    assert "reply_writing" in [entry.get("dropped_reason") for entry in activity.log]


def test_the_tool_loop_marks_the_reply_being_written_and_clears_it_for_tool_calls(monkeypatch):
    activity = hold.Activity(request=WEATHER_1974, voice=True)
    seen: list = []
    rounds = iter([
        [("text", "Let me check."), ("calls", [SimpleNamespace(id="c1", function=SimpleNamespace(
            name="weather.forecast", arguments="{}"))])],
        [("text", "Cloudy, "), ("text", "about 5 degrees.")],
    ])

    async def fake_stream(client, settings, messages, tools, record, *, deadline=None):
        for kind, payload in next(rounds):
            yield kind, payload
            seen.append((kind, activity.reply_writing_since is not None))

    async def fake_execute(calls, **kwargs):
        # A round that ended in a tool call was not the reply.
        seen.append(("execute", activity.reply_writing_since is not None))
        return [{"role": "tool", "tool_call_id": "c1", "content": "{}"}], "ok"

    monkeypatch.setattr(pipeline, "stream_answer_tools", fake_stream)
    monkeypatch.setattr(pipeline, "execute", fake_execute)
    monkeypatch.setattr(pipeline, "schemas", lambda registry: [])
    runtime = pipeline.Runtime(registry=SimpleNamespace(tools={}), rounds=3, executor=None, budget=Budget())
    messages = [{"role": "system", "content": "persona"}, {"role": "user", "content": WEATHER_1974}]

    async def go():
        return [part async for part in pipeline.stream_tool_turn(
            client=None, settings=None, messages=messages, runtime=runtime, context=None,
            trace=SimpleNamespace(record=lambda *a: None), activity=activity)]

    assert run(go()) == ["Cloudy, ", "about 5 degrees."]
    assert seen == [("text", True), ("calls", True), ("execute", False), ("text", True), ("text", True)]


def test_a_small_backend_never_spends_a_model_round_on_a_hold(monkeypatch):
    # Turn 1591: a second update was written by the model on the same three-stream backend
    # that was writing the answer.
    async def no_model(*args, **kwargs):
        raise AssertionError("no model round for a hold on a small backend")

    monkeypatch.setattr(hold.llm, "complete", no_model)
    activity = hold.Activity(request="What's the weather like right now?")
    activity.spoken.append("Checking the forecast for you now, give me just a second here.")
    recorded: list[tuple] = []
    primary = Backend(url="http://hold-small.test/v1", model="p", max_streams=3)
    text = run(hold.generate(SimpleNamespace(client=None), SimpleNamespace(primary=primary), activity, "en",
                             lambda *args: recorded.append(args)))
    assert text and len(text) >= hold.MIN_SPOKEN
    assert [(stage, outcome) for stage, _, outcome in recorded] == [("progress.fixed", "ok")]


def test_a_device_only_voice_turn_gets_spoken_holds(monkeypatch):
    # Turn 1591 came from Home Assistant with a device_id and no satellite_id.
    async def go():
        turn = conversation.Turn(text="What's the weather like right now?",
                                 device_id="7c7bf0f02189d78f6fd4dee6cce17d2c")
        state, request = setting_up(monkeypatch, holds=True, handoff=20)
        seen: list[bool] = []

        async def generate(state, settings, activity, *args, **kwargs):
            seen.append(activity.voice)
            return "Checking the forecast for you now, give me just a second here."

        monkeypatch.setattr(conversation.hold, "generate", generate)

        async def model(*args, **kwargs):
            await asyncio.sleep(0.1)
            yield "Still 5 degrees and broken clouds."

        monkeypatch.setattr(conversation, "stream_answer", model)
        async with aclosing(await conversation.stream_turn(turn, request)) as events:
            parts = [part async for part in events]
        assert any('"phase": "progress"' in part for part in parts)
        assert seen and all(seen)

    asyncio.run(go())


def said_and_logged(parts, **kwargs):
    """Run held_parts to the end; return what came out and what was logged."""
    activity = hold.Activity(request="x", voice=True)

    async def go():
        async with aclosing(parts()) as source:
            return [part async for part in conversation.held_parts(
                source, hold_after=0, make_hold=None, activity=activity, deadline_seconds=2, **kwargs)]

    return asyncio.run(go()), activity.log


def test_an_acknowledgement_is_said_while_the_answer_is_worked_out():
    async def parts():
        yield conversation.Acknowledgement("Checking the forecast.")
        await asyncio.sleep(.1)
        yield "Rain."

    said, log = said_and_logged(parts, acknowledge_after=.02)
    assert [getattr(part, "text", part) for part in said] == ["Checking the forecast.", "Rain."]
    assert log[0]["kind"] == "acknowledgement" and log[0]["fired_at_ms"] >= 15


def test_a_quick_answer_is_not_preceded_by_an_acknowledgement():
    async def parts():
        yield conversation.Acknowledgement("Checking the forecast.")
        yield "Rain."
        await asyncio.sleep(.05)
        yield " All day."

    said, log = said_and_logged(parts, acknowledge_after=.02)
    assert said == ["Rain.", " All day."] and log == []


def test_only_look_ups_are_acknowledged():
    assert hold.acknowledgement("research", ["weather"], "en-GB") == "Checking the forecast."
    assert hold.acknowledgement("organize", ["calendar"], "da") == "Jeg tjekker lige kalenderen."
    assert hold.acknowledgement("generalist", ["general"], None) == "Let me think about that."
    for expert, capabilities in (("home", ["lights"]), ("media", ["media"]), ("chat", ["chitchat"]),
                                 ("organize", ["lists"]), ("organize", ["calendar", "timers"]), (None, [])):
        assert hold.acknowledgement(expert, capabilities, "en") is None
    assert hold.acknowledgement("research", ["weather"], "de") is None


def test_every_acknowledgement_reaches_the_speaker_at_once():
    for lines in hold.ACKNOWLEDGEMENTS.values():
        for line in lines.values():
            sent = hold.utterance(line)
            assert len(line) >= 20 and len(sent.rstrip("\n")) > 60 and sent.endswith("\n\n")


@pytest.mark.parametrize("silent", [True, False])
def test_a_turn_the_router_rejects_is_never_acknowledged(monkeypatch, silent):
    async def go():
        turn = conversation.Turn(text="What will the weather be?", satellite_id="assist_satellite.office")
        state, request = setting_up(monkeypatch, holds=False, handoff=0)

        async def route(turn, state, messages, trace, direct):
            trace.route = SimpleNamespace(expert="research", capabilities=["weather"], lane="tier1",
                                          classifier=None, reason="keyword")
            return silent

        async def model(client, settings, messages, *args, **kwargs):
            assert "already heard" in str(messages)
            await asyncio.sleep(.8)
            yield "Rain."

        monkeypatch.setattr(conversation, "route_turn", route)
        monkeypatch.setattr(conversation, "unsure_route", lambda trace: False)
        monkeypatch.setattr(conversation, "gate_earcon", AsyncMock(return_value=None))
        monkeypatch.setattr(conversation, "tools_for_turn", lambda *args, **kwargs: None)
        monkeypatch.setattr(conversation, "stream_answer", model)
        monkeypatch.setattr(conversation.lean_weather, "chosen", lambda *args: False)
        async with aclosing(await conversation.stream_turn(turn, request)) as events:
            out = "".join([part async for part in events])
        assert ("Checking the forecast." in out) is not silent
        assert ("Rain." in out) is not silent

    asyncio.run(go())
