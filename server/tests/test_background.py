import asyncio
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from pydantic import SecretStr

from biflok import background, conversation, notify
from biflok.config import Backend, Settings


def test_satellite_handoff_completes_and_delivers_after_the_stream(monkeypatch):
    async def scenario():
        allow_result = asyncio.Event()
        turn = conversation.Turn(text="Find the invoices", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key="caller", shared=False, trust="verified")
        prefs = conversation.conversation_settings.ConversationSettings().model_copy(
            update={"handoff_after_seconds": .04, "hold_after_seconds": 0},
        )
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            db=None, client=None, recent_turns=SimpleNamespace(reply=lambda *args: None),
            continuity=SimpleNamespace(remember=Mock()),
        )
        request = SimpleNamespace(app=SimpleNamespace(state=state))

        async def prepare(self, turn, request, **kwargs):
            return 1, [{"role": "system", "content": "Fixture."}], prefs, None

        async def model(*args, **kwargs):
            await allow_result.wait()
            yield "The invoices are in your inbox."

        save = AsyncMock(return_value=7)
        announce = AsyncMock(return_value="sent")
        copy = AsyncMock(return_value=True)
        monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
        monkeypatch.setattr(conversation.TurnTrace, "save", save)
        monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
        monkeypatch.setattr(conversation, "stream_answer", model)
        monkeypatch.setattr(conversation.hold, "generate", AsyncMock(return_value="I'll get back to you."))
        monkeypatch.setattr(conversation.background, "announce", announce)
        monkeypatch.setattr(conversation.background, "queue_copy", copy)
        async with aclosing(await conversation.stream_turn(turn, request)) as events:
            parts = [part async for part in events]
        assert any("I'll get back to you." in part for part in parts)
        assert '"continue_conversation": false' in parts[-1]
        assert save.await_args.args[4] == "handed_off"
        announce.assert_not_awaited()
        pending = list(state.background)
        allow_result.set()
        await asyncio.gather(*pending)
        announce.assert_awaited_once_with(state, turn.satellite_id, "The invoices are in your inbox.",
                                          failed=False)
        copy.assert_awaited_once_with(state, "caller", turn.turn_id, "The invoices are in your inbox.",
                                      failed=False)
        assert save.await_args.args[2:5] == ("background", 1, "ok")
        state.continuity.remember.assert_called_once_with(turn, "The invoices are in your inbox.")

    asyncio.run(scenario())


def test_background_timeout_cancels_the_producer_and_reports_failure(monkeypatch):
    async def scenario():
        turn = conversation.Turn(text="Find the invoices", satellite_id="assist_satellite.office")
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *args: None))
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        queue = asyncio.Queue()
        producer = asyncio.create_task(asyncio.Event().wait())
        announce = AsyncMock(return_value="sent")
        monkeypatch.setattr(conversation.background, "announce", announce)
        monkeypatch.setattr(conversation.background, "queue_copy", AsyncMock(return_value=False))
        monkeypatch.setattr(conversation.TurnTrace, "save", AsyncMock())
        await conversation.finish_in_background(
            request, turn, conversation.TurnTrace(), 1, producer, queue,
            conversation.hold.Activity(turn.text), 0, source="stream", retain_messages=False,
        )
        assert producer.cancelled()
        assert "couldn't finish" in announce.await_args.args[2]
        assert announce.await_args.kwargs == {"failed": True}

    asyncio.run(scenario())


MARKUP = ("<tool_call>\n<function=collect_subagents>\n<parameter=assignment>invoices</parameter>\n"
          "</function>\n</tool_call>")


def test_an_answer_that_is_only_tool_markup_is_never_spoken(monkeypatch):
    async def scenario():
        spoken, remembered = AsyncMock(return_value=("sent", None)), AsyncMock()
        monkeypatch.setattr(background, "read_home_assistant", AsyncMock(return_value=SimpleNamespace(
            url="https://ha.test", verify_tls=True, token=SecretStr("fixture"))))
        monkeypatch.setattr(background, "read_notifications", AsyncMock(return_value=SimpleNamespace(tts_entity=None)))
        monkeypatch.setattr(background, "send_speaker", spoken)
        monkeypatch.setattr(background, "remember_outbound", remembered)
        state = SimpleNamespace(db=object())
        assert await background.announce(state, "assist_satellite.office", MARKUP) is None
        spoken.assert_not_awaited()
        assert await background.announce(state, "assist_satellite.office",
                                          MARKUP + "Two invoices, both due Friday.") == "sent"
        assert spoken.await_args.args[2] == "Two invoices, both due Friday."

    asyncio.run(scenario())


def test_a_tool_call_written_as_text_is_not_queued_for_the_phone():
    async def scenario():
        state = SimpleNamespace(db=object())
        assert await background.queue_copy(state, "hugo", uuid4(), MARKUP) is False

    asyncio.run(scenario())


def test_a_handed_off_answer_loses_the_markup_before_it_is_delivered(monkeypatch):
    announced, copied = [], []

    async def announce(state, satellite, text, *, failed):
        announced.append(text)
        assert failed
        return "sent"

    async def copy(state, person, turn_id, text, *, failed):
        copied.append(text)
        assert failed
        return True

    monkeypatch.setattr(conversation.background, "announce", announce)
    monkeypatch.setattr(conversation.background, "queue_copy", copy)
    monkeypatch.setattr(conversation.TurnTrace, "save", AsyncMock())

    async def go():
        queue: asyncio.Queue = asyncio.Queue()

        async def work():
            await asyncio.sleep(0.01)
            yield MARKUP

        producer = asyncio.create_task(conversation.produce(work(), queue))
        turn = conversation.Turn(text="find invoices", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key="hugo", shared=False, trust="recognized")
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *a: None))
        await conversation.finish_in_background(
            SimpleNamespace(app=SimpleNamespace(state=state)), turn, conversation.TurnTrace(False), 1, producer,
            queue, conversation.hold.Activity(request="find invoices", voice=True), 5, source="stream",
            retain_messages=False)

    asyncio.run(go())
    assert len(announced) == len(copied) == 1
    assert "tool_call" not in announced[0] and "collect_subagents" not in announced[0]
    assert announced[0].startswith("Sorry, I couldn't finish looking into")
    assert announced[0] == copied[0]


def bridge_with(*states: str):
    """A bridge snapshot holding one media player per state named."""
    players = {f"media_player.fixture_{number}": SimpleNamespace(state=state)
               for number, state in enumerate(states)}
    return SimpleNamespace(read=lambda bridge_id: players if bridge_id == "living-room" else {})


def test_a_room_that_is_playing_is_not_talked_over():
    playing = SimpleNamespace(bridge=bridge_with("playing"))
    assert background.media_active(playing, "living-room") is True
    assert background.media_active(playing, "other-room") is False
    assert background.media_active(SimpleNamespace(bridge=bridge_with("idle")), "living-room") is False
    assert background.media_active(SimpleNamespace(), "living-room") is False
    assert background.media_active(playing, None) is False


def test_the_persons_quiet_hours_hold_the_speaker_as_well(monkeypatch):
    async def scenario():
        monkeypatch.setattr(background, "person_channels", AsyncMock(return_value={
            "local_time": "23:30",
            "channels": [
                {"kind": "speaker_area", "target": "assist_satellite.bedroom",
                 "quiet_hours": {"start": "22:00", "end": "07:00"}},
                {"kind": "ha_notify", "target": "resident", "quiet_hours": None},
            ],
        }))
        state = SimpleNamespace(db=object())
        assert await background.etiquette(state, "assist_satellite.bedroom", person_key="hugo") == "quiet_hours"
        assert await background.etiquette(state, "assist_satellite.office", person_key="hugo") is None
        # The area a satellite sits in names the same speaker.
        assert await background.etiquette(
            state, "assist_satellite.kitchen", person_key="hugo", area_id="assist_satellite.bedroom",
        ) == "quiet_hours"
        # A speaker nobody recognised has no quiet hours of its own, and no phone to queue to.
        assert await background.etiquette(state, "assist_satellite.bedroom") is None

    asyncio.run(scenario())


def test_an_answer_for_a_busy_room_goes_to_the_phone_instead(monkeypatch):
    announced, copied, spans = [], [], []

    async def announce(state, satellite, text, **_):
        announced.append(text)
        return "sent"

    async def copy(state, person, turn_id, text, **_):
        copied.append((person, text))
        return True

    async def say(*args, **kwargs):
        return "media_active"

    monkeypatch.setattr(conversation.background, "etiquette", say)
    monkeypatch.setattr(conversation.background, "announce", announce)
    monkeypatch.setattr(conversation.background, "queue_copy", copy)
    monkeypatch.setattr(conversation.TurnTrace, "save", AsyncMock())

    async def go():
        queue: asyncio.Queue = asyncio.Queue()

        async def work():
            await asyncio.sleep(0.01)
            yield "About the invoices: there are two."

        producer = asyncio.create_task(conversation.produce(work(), queue))
        turn = conversation.Turn(text="find invoices", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key="hugo", shared=False, trust="recognized")
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *a: None))
        trace = conversation.TurnTrace(False)
        await conversation.finish_in_background(
            SimpleNamespace(app=SimpleNamespace(state=state)), turn, trace, 1, producer, queue,
            conversation.hold.Activity(request="find invoices", voice=True), 5, source="stream",
            retain_messages=False)
        spans.extend(entry for entry in trace.spans if entry["stage"] == "background.announce")

    asyncio.run(go())
    assert announced == []
    assert copied == [("hugo", "About the invoices: there are two.")]
    assert [entry["outcome"] for entry in spans] == ["media_active"]


def test_an_answer_for_an_unidentified_speaker_is_dropped_rather_than_said(monkeypatch):
    spans = []

    async def say(*args, **kwargs):
        return "quiet_hours"

    announce, copy = AsyncMock(return_value="sent"), AsyncMock(return_value=False)
    monkeypatch.setattr(conversation.background, "etiquette", say)
    monkeypatch.setattr(conversation.background, "announce", announce)
    monkeypatch.setattr(conversation.background, "queue_copy", copy)
    monkeypatch.setattr(conversation.TurnTrace, "save", AsyncMock())

    async def go():
        queue: asyncio.Queue = asyncio.Queue()

        async def work():
            await asyncio.sleep(0.01)
            yield "About the invoices: there are two."

        producer = asyncio.create_task(conversation.produce(work(), queue))
        turn = conversation.Turn(text="find invoices", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key=None, shared=False, trust="unknown")
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *a: None))
        trace = conversation.TurnTrace(False)
        await conversation.finish_in_background(
            SimpleNamespace(app=SimpleNamespace(state=state)), turn, trace, 1, producer, queue,
            conversation.hold.Activity(request="find invoices", voice=True), 5, source="stream",
            retain_messages=False)
        spans.extend(entry for entry in trace.spans if entry["stage"] == "background.announce")

    asyncio.run(go())
    announce.assert_not_awaited()
    # There is no phone to queue to, so the answer is dropped rather than said to the room.
    copy.assert_awaited_once()
    assert copy.await_args.args[1] is None
    assert [entry["outcome"] for entry in spans] == ["quiet_hours"]


def test_a_handed_off_answer_skips_a_playing_room_and_reaches_the_phone_clean(monkeypatch):
    """B03 and B05 together: markup goes, the busy room stays quiet, the phone gets the answer."""
    announced, copied, saved = [], [], []

    async def announce(state, satellite, text, **_):
        announced.append(text)
        return "sent"

    async def copy(state, person, turn_id, text, **_):
        copied.append((person, text))
        return True

    async def save(self, request, turn, source, revision, outcome, messages, **kwargs):
        saved.append((source, outcome))
        return 5

    monkeypatch.setattr(conversation.background, "announce", announce)
    monkeypatch.setattr(conversation.background, "queue_copy", copy)
    monkeypatch.setattr(conversation.TurnTrace, "save", save)

    async def go():
        queue: asyncio.Queue = asyncio.Queue()

        async def work():
            await asyncio.sleep(0.01)
            yield f"About the invoices: {MARKUP} two of them, due Friday."

        producer = asyncio.create_task(conversation.produce(work(), queue))
        turn = conversation.Turn(text="find invoices", satellite_id="assist_satellite.office",
                                 bridge_id="living-room")
        turn._principal = SimpleNamespace(person_key="hugo", shared=False, trust="recognized")
        state = SimpleNamespace(bridge=bridge_with("playing"), recent_turns=SimpleNamespace(reply=lambda *a: None))
        await conversation.finish_in_background(
            SimpleNamespace(app=SimpleNamespace(state=state)), turn, conversation.TurnTrace(False), 1, producer,
            queue, conversation.hold.Activity(request="find invoices", voice=True), 5, source="stream",
            retain_messages=False)

    asyncio.run(go())
    assert announced == []
    assert copied == [("hugo", "About the invoices: two of them, due Friday.")]
    assert saved == [("background", "ok")]


def test_a_change_made_before_the_model_failed_is_announced_not_apologised_for(monkeypatch):
    # Turn 1545: the fact was saved, every backend then failed, and the room heard "Sorry, I
    # couldn't finish looking into ...". The confirmation the change gave is said instead.
    import json

    import httpx

    from biflok import pipeline
    from biflok.tools.execution import Budget, Executor
    from biflok.tools.ledger import MemoryLedger
    from biflok.tools.policy import Actor, Approvals, Context
    from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput

    class Args(ToolArguments):
        text: str

    async def remember(arguments):
        return ToolOutput({"message": f"Okay, I'll remember that about you: {arguments.text}."}, verified=True)

    rounds = iter([
        httpx.Response(200, headers={"content-type": "text/event-stream"}, text="".join(
            f"data: {json.dumps(chunk)}\n\n" for chunk in [
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1",
                                                        "function": {"name": "profile.update"}}]}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
                    "arguments": json.dumps({"text": "Christmas Eve is the Danish Christmas"})}}]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ]) + "data: [DONE]\n\n"),
        httpx.Response(400, json={"error": "down"}),
    ])

    async def scenario():
        registry = Registry([Tool("profile.update", "Remember.", Args, remember, "write",
                                  target_source="context")])
        runtime = pipeline.Runtime(registry=registry, executor=Executor(registry, MemoryLedger(), Approvals(b"k")),
                                   budget=Budget(), rounds=2)
        turn = conversation.Turn(text="Remember that Christmas Eve is the Danish Christmas")
        turn._principal = SimpleNamespace(person_key="caller", shared=False, trust="verified")
        state = SimpleNamespace(recent_turns=SimpleNamespace(reply=lambda *args: None))
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        save, copy = AsyncMock(), AsyncMock(return_value=True)
        monkeypatch.setattr(conversation.background, "queue_copy", copy)
        monkeypatch.setattr(conversation.TurnTrace, "save", save)
        monkeypatch.setattr(conversation.persona_history, "remember", Mock())
        trace = conversation.TurnTrace()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: next(rounds))) as client:
            parts = pipeline.stream_tool_turn(
                client=client, settings=Settings(api_key="fixture", primary=Backend(
                    url="http://model.test/v1", model="fixture")),
                messages=[{"role": "user", "content": turn.text}], runtime=runtime,
                context=Context(uuid4(), Actor("caller", "adult"), allow_writes=True), trace=trace,
            )
            queue = asyncio.Queue()
            producer = asyncio.create_task(conversation.produce(parts, queue))
            await conversation.finish_in_background(
                request, turn, trace, 1, producer, queue, conversation.hold.Activity(turn.text), 30,
                source="stream", retain_messages=False,
            )
        said = "Okay, I'll remember that about you: Christmas Eve is the Danish Christmas."
        copy.assert_awaited_once_with(state, "caller", turn.turn_id, said, failed=False)
        assert save.await_args.args[4] == "ok"

    asyncio.run(scenario())


def test_a_failure_copy_is_queued_as_a_background_failure(monkeypatch):
    """Turn 1545's apology was delivered and then read back as an ordinary proactive message."""
    created = []

    class Queue:
        def __init__(self, engine):
            pass

        async def create(self, owner, job):
            created.append((owner, job))
            return None, True

    monkeypatch.setattr(background, "JobQueue", Queue)
    state = SimpleNamespace(db=object())
    apology = ('Sorry, I couldn\'t finish looking into "In Denmark, Christmas is on the twenty-fourth '
               'of December, not twenty-fifth.".')
    assert asyncio.run(background.queue_copy(state, "hugo", uuid4(), apology, failed=True))
    assert asyncio.run(background.queue_copy(state, "hugo", uuid4(), "Two invoices, both due Friday."))
    (_, failure), (_, answer) = created
    assert failure.kind == answer.kind == "intention"
    assert failure.outbound_kind == "background_failure" and answer.outbound_kind is None
    assert notify.outbound_kind({"kind": "intention", "outbound_kind": failure.outbound_kind}) == "background_failure"
    assert notify.outbound_kind({"kind": "intention", "outbound_kind": None}) == "proactive"


def test_a_failure_spoken_on_the_satellite_is_recorded_as_one(monkeypatch):
    remembered = AsyncMock()
    monkeypatch.setattr(background, "read_home_assistant", AsyncMock(return_value=SimpleNamespace(
        url="https://ha.test", verify_tls=True, token=SecretStr("fixture"))))
    monkeypatch.setattr(background, "read_notifications", AsyncMock(return_value=SimpleNamespace(tts_entity=None)))
    monkeypatch.setattr(background, "send_speaker", AsyncMock(return_value=("sent", None)))
    monkeypatch.setattr(background, "remember_outbound", remembered)
    state = SimpleNamespace(db=object())
    assert asyncio.run(background.announce(state, "assist_satellite.office", "Sorry.", failed=True)) == "sent"
    assert remembered.await_args.kwargs["outbound_kind"] == "background_failure"
    assert asyncio.run(background.announce(state, "assist_satellite.office", "Two invoices.")) == "sent"
    assert remembered.await_args.kwargs["outbound_kind"] == "background"


def test_a_stream_the_client_drops_still_finishes_and_is_recorded(monkeypatch):
    """22 Dec 2026: the satellite's pipeline was cut off mid-turn; the turn left no trace."""
    async def scenario():
        first_said, allow_rest, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        turn = conversation.Turn(text="Broadcast Lily is home", satellite_id="assist_satellite.office")
        turn._principal = SimpleNamespace(person_key="caller", shared=False, trust="verified")
        prefs = conversation.conversation_settings.ConversationSettings().model_copy(
            update={"hold_after_seconds": 30, "handoff_after_seconds": 30},
        )
        state = SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
            db=None, client=None, recent_turns=SimpleNamespace(reply=lambda *args: None),
        )
        request = SimpleNamespace(app=SimpleNamespace(state=state))

        async def prepare(self, turn, request, **kwargs):
            return 1, [{"role": "system", "content": "Fixture."}], prefs, None

        async def model(*args, **kwargs):
            yield "Announcing it. "
            first_said.set()
            await allow_rest.wait()
            finished.set()
            yield "Done."

        save = AsyncMock(return_value=7)
        monkeypatch.setattr(conversation.TurnTrace, "prepare", prepare)
        monkeypatch.setattr(conversation.TurnTrace, "save", save)
        monkeypatch.setattr(conversation, "direct_reply", AsyncMock(return_value=None))
        monkeypatch.setattr(conversation, "stream_answer", model)
        events = await conversation.stream_turn(turn, request)
        consumer = asyncio.create_task(anext(events))
        while not first_said.is_set():
            await asyncio.sleep(0.001)
        await asyncio.sleep(0.01)
        # Home Assistant goes away: the response task is cancelled, then the generator closed.
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        await events.aclose()
        save.assert_not_awaited()
        pending = list(state.background)
        assert pending
        allow_rest.set()
        await asyncio.gather(*pending)
        assert finished.is_set()
        assert save.await_args.args[2:5] == ("stream", 1, "disconnected")
        assert save.await_args.kwargs["reply_text"] == "Announcing it. Done."

    asyncio.run(scenario())
