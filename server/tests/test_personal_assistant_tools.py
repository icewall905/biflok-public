"""Regression coverage for deterministic reminders and the new read tools."""

import asyncio
from unittest import IsolatedAsyncioTestCase
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest

from biflok import pipeline, tool_confirmation
from biflok.conversation import HistoryMessage, Turn
from biflok.fast_path import reminder_arguments
from biflok.identity import Principal
from biflok.learning import RuleCandidate, rule_proposal
from biflok.tools.calendar import read_ha_events
from biflok.tools.date_math import date_math
from biflok.tools.ha_inspect import history
from biflok.tools.health import health_tools
from biflok.tools.news import headlines
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.media import Account
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput
from biflok.tools.units import unit_conversion
from biflok.tools.sources import McpDefinition
from fixtures.fake_healthhub import FakeHealthHub


@pytest.mark.parametrize(("phrase", "when"), [
    ("remind me tomorrow morning to create that VM", "tomorrow morning"),
    ("remind me to check the build tomorrow morning", "tomorrow morning"),
    ("remind me tomorrow afternoon to water the plants", "tomorrow afternoon"),
    ("remind me to change the litterbox every Thursday morning", "thursday morning"),
    ("remind me every Thursday morning to change the litterbox", "thursday morning"),
    ("remind me to check the oven in twenty minutes", "in 20 minutes"),
    ("remind me in 20 minutes to check the oven", "in 20 minutes"),
    ("remind me in an hour to call Alex", "in 1 hour"),
    ("remind me tonight to put the bins out", "tonight"),
    ("remind me to call Alex tonight at 20:30", "tonight at 20:30"),
    ("remind me at 08:15 to open the shop", "at 08:15"),
    ("remind me to call Alex at 3 pm", "at 3 pm"),
    ("remind me to fill the feeder on Thursday", "on thursday"),
    ("remind me next week to check the permit", "next week"),
    ("remind me Friday evening to put out the recycling", "friday evening"),
])
def test_spoken_reminder_phrases(phrase, when):
    arguments = reminder_arguments(phrase)
    assert arguments["when"] == when
    assert bool(arguments.get("repeat")) == ("every" in phrase)


async def pending_delete(uid: str = "fixture-event") -> SimpleNamespace:
    """The state one denied calendar delete on the office satellite leaves behind."""
    changes = []

    class Delete(ToolArguments):
        uid: str

    async def delete(arguments):
        changes.append(arguments.uid)
        return ToolOutput({"echo": "Deleted."}, verified=True)

    state = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
    asked = Turn(text="Delete my appointment", satellite_id="assist_satellite.office",
                 conversation_id="office-conversation")
    asked._principal = Principal("fixture", "recognized", "speaker_id", kind="adult")
    registry = Registry([Tool("calendar.delete", "Delete an event", Delete, delete, "write",
                              target_source="context", confirmation=True)])
    executor = Executor(registry, MemoryLedger(), state.approvals,
                        request_confirmation=tool_confirmation.proposal(state, asked))
    context = Context(asked.turn_id, Actor("fixture", "adult"), allow_writes=True)
    denied = await executor.invoke("calendar.delete", {"uid": uid}, context, Budget())
    assert denied.reason == "confirmation_required"
    assert denied.data["confirmation_prompt"] == (
        "Delete that calendar event? Say yes, delete it, within 45 seconds.")
    return SimpleNamespace(state=state, asked=asked, executor=executor, context=context, changes=changes,
                           prompt=denied.data["confirmation_prompt"])


def confirmation_reply(fixture, text="Yes", **changes):
    values = {"text": text, "satellite_id": fixture.asked.satellite_id,
              "conversation_id": fixture.asked.conversation_id, "previous_assistant_reply": fixture.prompt}
    turn = Turn(**(values | changes))
    turn._principal = fixture.asked._principal
    return turn


def remembered_runtime(executor, context):
    return patch.multiple(
        pipeline,
        runtime_for=Mock(return_value=SimpleNamespace(executor=executor)),
        turn_context=Mock(return_value=Context(uuid4(), context.actor, allow_writes=True)),
    )


async def pending_health(tool_id: str, values: dict, *, fake=None, handler=None) -> SimpleNamespace:
    """One denied health write through the real proposal, leaving a standing question."""
    fake = fake or FakeHealthHub()

    async def open_account():
        return Account("https://health.example", "healthhub-fixture-token", None)

    principal = Principal("fixture", "recognized", "speaker_id", kind="adult")
    tools = health_tools(object(), None, principal, open_account=open_account,
                         transport=httpx.MockTransport(handler or fake.handler), writes=True)
    state = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
    asked = Turn(text="Change my health data", satellite_id="assist_satellite.office",
                 conversation_id="office-conversation")
    asked._principal = principal
    executor = Executor(Registry(tools), MemoryLedger(), state.approvals,
                        request_confirmation=tool_confirmation.proposal(state, asked))
    context = Context(asked.turn_id, Actor(principal.person_key, "adult"), allow_writes=True)
    denied = await executor.invoke(tool_id, values, context, Budget())
    assert (denied.status, denied.reason) == ("denied", "confirmation_required")
    assert fake.calls == []
    assert state.tool_confirmations
    return SimpleNamespace(state=state, asked=asked, executor=executor, context=context,
                           fake=fake, prompt=denied.data["confirmation_prompt"])


def unhearing_runtime(executor):
    """A runtime whose turn context knows nobody, as a satellite that failed to name a voice."""
    return patch.multiple(
        pipeline,
        runtime_for=Mock(return_value=SimpleNamespace(executor=executor)),
        turn_context=Mock(return_value=Context(uuid4(), Actor("household:assist_satellite.office"),
                                               allow_writes=True)),
    )


def unidentified(fixture, text="Yes, delete it"):
    reply = confirmation_reply(fixture, text)
    reply._principal = Principal(None, "household", "satellite", ("no mapped identity",), shared=True)
    return reply


class ReadToolTests(IsolatedAsyncioTestCase):
    async def test_confirmation_requires_the_same_speaker_and_consumes_one_approval(self):
        changes = []

        class Delete(ToolArguments):
            uid: str

        async def delete(arguments):
            changes.append(arguments.uid)
            return ToolOutput({"echo": "Deleted."}, verified=True)

        state = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
        first = Turn(text="Delete my appointment", satellite_id="assist_satellite.office",
                 conversation_id="office-conversation")
        first._principal = Principal("fixture", "recognized", "speaker_id", kind="adult")
        context = Context(first.turn_id, Actor("fixture", "adult"), allow_writes=True)
        registry = Registry([Tool("calendar.delete", "Delete an event", Delete, delete, "write",
                                  target_source="context", confirmation=True)])
        executor = Executor(registry, MemoryLedger(), state.approvals,
                            request_confirmation=tool_confirmation.proposal(state, first))
        denied = await executor.invoke("calendar.delete", {"uid": "fixture-event"}, context, Budget())
        assert denied.reason == "confirmation_required"
        assert denied.data["confirmation_prompt"] == (
            "Delete that calendar event? Say yes, delete it, within 45 seconds.")
        second = Turn(text="Yes", satellite_id=first.satellite_id, conversation_id=first.conversation_id,
                      previous_assistant_reply=denied.data["confirmation_prompt"])
        second._principal = Principal("other", "recognized", "speaker_id", kind="adult")
        # Someone else's yes deletes nothing, and says so rather than reaching the model.
        assert await tool_confirmation.respond(state, second) == tool_confirmation.REPEAT
        assert changes == []
        second._principal = first._principal
        with patch.object(pipeline, "runtime_for", return_value=SimpleNamespace(executor=executor)), \
                patch.object(pipeline, "turn_context", return_value=Context(
                    uuid4(), context.actor, allow_writes=True,
                )):
            assert await tool_confirmation.respond(state, second) == "Deleted."
            # The approval is spent: a second yes deletes nothing more.
            assert await tool_confirmation.respond(state, second) == tool_confirmation.REPEAT
        assert changes == ["fixture-event"]

    async def test_an_unidentified_yes_names_the_missing_speaker_and_leaves_the_prompt_standing(self):
        """Turn 314: with same-place confirmation switched off, a "yes" nobody could be
        identified for must not cancel the question."""
        fixture = await pending_delete()
        unclear = confirmation_reply(fixture)
        unclear._principal = Principal(None, "household", "satellite", shared=True)
        unclear._confirm_same_place = False
        assert await tool_confirmation.respond(fixture.state, unclear) == tool_confirmation.IDENTITY_REQUIRED
        assert fixture.state.tool_confirmations
        assert fixture.changes == []
        with remembered_runtime(fixture.executor, fixture.context):
            assert await tool_confirmation.respond(fixture.state, confirmation_reply(fixture)) == "Deleted."
        assert fixture.changes == ["fixture-event"]

    async def test_a_yes_at_the_same_satellite_confirms_although_the_voice_was_not_named(self):
        """Turns 366 and 367: the question was asked here, so a bare "yes" here answers it."""
        fixture = await pending_delete()
        # Turn 372's own words: the speaker went unrecognised on "Yes, please delete it."
        agreed = unidentified(fixture, "Yes, please delete it.")
        with unhearing_runtime(fixture.executor):
            assert await tool_confirmation.respond(fixture.state, agreed) == "Deleted."
        # It ran as the person whose question it was, not as the voice that happened to answer.
        assert fixture.changes == ["fixture-event"]
        assert fixture.state.tool_confirmations == {}

    async def test_an_unidentified_no_at_the_same_satellite_deletes_nothing_and_says_so(self):
        fixture = await pending_delete()
        with unhearing_runtime(fixture.executor):
            assert await tool_confirmation.respond(fixture.state, unidentified(fixture, "No.")) == (
                "Okay, I haven't deleted anything.")
        assert fixture.changes == []
        assert fixture.state.tool_confirmations == {}

    async def test_a_voice_the_satellite_heard_a_moment_ago_answers_with_the_same_yes(self):
        """Turns 366 and 367 together: the question was asked here, and the room just heard
        who is standing in it."""
        fixture = await pending_delete()
        agreed = unidentified(fixture)
        agreed._principal = Principal("fixture", "probable", "satellite", (), "adult", True, sticky=True)
        with unhearing_runtime(fixture.executor):
            assert await tool_confirmation.respond(fixture.state, agreed) == "Deleted."
        assert fixture.changes == ["fixture-event"]

    async def test_two_questions_waiting_at_one_satellite_are_not_told_apart_by_a_bare_yes(self):
        fixture = await pending_delete()
        person = Turn(text="Delete my appointment", satellite_id=fixture.asked.satellite_id,
                      conversation_id=fixture.asked.conversation_id)
        person._principal = Principal("other", "recognized", "speaker_id", kind="adult")
        remember = tool_confirmation.proposal(fixture.state, person)
        assert remember("calendar.delete", {"uid": "other-event"},
                        Context(person.turn_id, Actor("other", "adult"), allow_writes=True),
                        "other-fingerprint") is not None
        assert await tool_confirmation.respond(fixture.state, unidentified(fixture)) == (
            tool_confirmation.IDENTITY_REQUIRED)
        assert fixture.changes == []
        assert len(fixture.state.tool_confirmations) == 2

    async def test_an_unidentified_yes_elsewhere_is_not_told_about_another_satellite(self):
        fixture = await pending_delete()
        elsewhere = Turn(text="Yes", satellite_id="assist_satellite.kitchen")
        elsewhere._principal = Principal(None, "household", "satellite", shared=True)
        assert await tool_confirmation.respond(fixture.state, elsewhere) is None
        assert fixture.state.tool_confirmations
        console = Turn(text="Yes", satellite_id=fixture.asked.satellite_id)
        console._principal = Principal("hugo", "verified", "console_lab", kind="adult")
        assert await tool_confirmation.respond(fixture.state, console) is None
        assert fixture.state.tool_confirmations
        assert fixture.changes == []

    async def test_a_caller_answer_in_plain_words_confirms_without_reaching_the_model(self):
        for said in ("Yes please.", "Yes, do it.", "yes go ahead", "Ja"):
            with self.subTest(said=said):
                fixture = await pending_delete()
                agreed = confirmation_reply(fixture, said)
                with remembered_runtime(fixture.executor, fixture.context):
                    assert await tool_confirmation.respond(fixture.state, agreed) == "Deleted."
                assert fixture.changes == ["fixture-event"]

    async def test_the_prompt_asks_for_more_than_a_bare_yes(self):
        """A bare "yes" is too short for the satellite to identify the speaker (turn 367)."""
        fixture = await pending_delete()
        self.assertEqual(fixture.prompt,
                         "Delete that calendar event? Say yes, delete it, within 45 seconds.")
        agreed = confirmation_reply(fixture, "Yes, delete it")
        with remembered_runtime(fixture.executor, fixture.context):
            assert await tool_confirmation.respond(fixture.state, agreed) == "Deleted."
        assert fixture.changes == ["fixture-event"]

    async def test_a_longer_yes_is_still_a_yes(self):
        for said in ("Yes, delete it", "yes delete it please", "Yes, delete it, please."):
            self.assertEqual(tool_confirmation.intent(said), "yes", said)
        self.assertIsNone(tool_confirmation.intent("delete it"))

    async def test_an_acknowledgement_is_not_a_confirmation(self):
        for said in ("yeah, thanks", "Yes thanks.", "yes, thank you", "thanks", "yes then"):
            with self.subTest(said=said):
                fixture = await pending_delete()
                acknowledgement = Turn(text=said, satellite_id=fixture.asked.satellite_id)
                acknowledgement._principal = fixture.asked._principal
                assert await tool_confirmation.respond(fixture.state, acknowledgement) is None
                assert fixture.state.tool_confirmations == {}
                assert fixture.changes == []

    async def test_a_qualified_yes_is_left_to_the_model(self):
        fixture = await pending_delete()
        qualified = Turn(text="Yes, but not that one", satellite_id=fixture.asked.satellite_id)
        qualified._principal = fixture.asked._principal
        assert await tool_confirmation.respond(fixture.state, qualified) is None
        assert fixture.state.tool_confirmations == {}
        assert fixture.changes == []

    async def test_a_non_answer_from_the_caller_disarms_the_prompt(self):
        fixture = await pending_delete()
        hesitation = confirmation_reply(fixture, "Hmm")
        assert await tool_confirmation.respond(fixture.state, hesitation) is None
        assert fixture.state.tool_confirmations == {}
        assert await tool_confirmation.respond(fixture.state, confirmation_reply(fixture)) == tool_confirmation.REPEAT
        assert fixture.changes == []

    async def test_a_yes_with_no_echo_still_confirms(self):
        """Turns 355 and 358: a yes that arrives before the prompt settles has no echo."""
        fixture = await pending_delete()
        agreed = confirmation_reply(fixture, previous_assistant_reply=None)
        agreed.history = [HistoryMessage(role="assistant", content=fixture.prompt)]
        with remembered_runtime(fixture.executor, fixture.context):
            assert await tool_confirmation.respond(fixture.state, agreed) == "Deleted."
        assert fixture.changes == ["fixture-event"]

    async def test_a_reopened_conversation_still_confirms(self):
        """Home Assistant closes and reopens a conversation between the prompt and the yes."""
        fixture = await pending_delete()
        agreed = confirmation_reply(fixture, conversation_id="unrelated")
        with remembered_runtime(fixture.executor, fixture.context):
            assert await tool_confirmation.respond(fixture.state, agreed) == "Deleted."
        assert fixture.changes == ["fixture-event"]

    async def test_a_stale_echo_refuses_and_leaves_the_question_standing(self):
        fixture = await pending_delete()
        agreed = confirmation_reply(fixture, previous_assistant_reply="Is it raining?")
        agreed.history = [HistoryMessage(role="assistant", content=fixture.prompt)]
        assert await tool_confirmation.respond(fixture.state, agreed) == tool_confirmation.REPEAT
        assert fixture.state.tool_confirmations
        assert fixture.changes == []
        with remembered_runtime(fixture.executor, fixture.context):
            assert await tool_confirmation.respond(fixture.state, confirmation_reply(fixture)) == "Deleted."
        assert fixture.changes == ["fixture-event"]

    async def test_no_from_the_caller_consumes_the_pending_confirmation(self):
        fixture = await pending_delete()
        refusal = confirmation_reply(fixture, "No.")
        assert await tool_confirmation.respond(fixture.state, refusal) == (
            "Okay, I haven't deleted anything.")
        assert fixture.state.tool_confirmations == {}
        assert await tool_confirmation.respond(fixture.state, refusal) is None
        assert fixture.changes == []

    async def test_an_expired_confirmation_does_not_answer_an_unrelated_turn(self):
        fixture = await pending_delete()
        for key, entry in list(fixture.state.tool_confirmations.items()):
            fixture.state.tool_confirmations[key] = replace(entry, expires=0)
        weather = Turn(text="What is the weather today?", satellite_id=fixture.asked.satellite_id)
        weather._principal = fixture.asked._principal
        assert await tool_confirmation.respond(fixture.state, weather) is None
        assert fixture.state.tool_confirmations == {}
        assert fixture.changes == []

    async def test_an_expired_confirmation_is_removed_and_says_so(self):
        fixture = await pending_delete()
        for key, entry in list(fixture.state.tool_confirmations.items()):
            fixture.state.tool_confirmations[key] = replace(entry, expires=0)
        late = Turn(text="Yes", satellite_id=fixture.asked.satellite_id)
        late._principal = fixture.asked._principal
        assert await tool_confirmation.respond(fixture.state, late) == (
            "That confirmation has expired, so nothing was deleted.")
        assert fixture.state.tool_confirmations == {}
        assert fixture.changes == []

    async def test_a_slow_label_is_dropped_rather_than_delaying_the_question(self):
        class Delete(ToolArguments):
            uid: str

        async def delete(arguments):
            return ToolOutput({"echo": "Deleted."}, verified=True)

        async def slow(arguments):
            await asyncio.sleep(5)
            return "the dentist"

        state = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
        asked = Turn(text="Delete my appointment", satellite_id="assist_satellite.office")
        asked._principal = Principal("fixture", "recognized", "speaker_id", kind="adult")
        registry = Registry([Tool("calendar.delete", "Delete an event", Delete, delete, "write",
                                  target_source="context", confirmation=True, confirmation_label=slow)])
        executor = Executor(registry, MemoryLedger(), state.approvals,
                            request_confirmation=tool_confirmation.proposal(state, asked))
        context = Context(asked.turn_id, Actor("fixture", "adult"), allow_writes=True)
        with patch("biflok.tools.execution.LABEL_DEADLINE", 0.05):
            denied = await executor.invoke("calendar.delete", {"uid": "slow@biflok"}, context, Budget())
        assert denied.data["confirmation_prompt"] == "Delete that calendar event? Say yes, delete it, within 45 seconds."

    def test_the_prompt_says_the_label_the_tool_gave_it(self):
        asked = Turn(text="Delete my appointment", satellite_id="assist_satellite.office")
        asked._principal = Principal("fixture", "recognized", "speaker_id", kind="adult")
        context = Context(asked.turn_id, Actor("fixture", "adult"), allow_writes=True)
        state = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
        remember = tool_confirmation.proposal(state, asked)
        prompt = remember("calendar.delete", {"uid": "abc@biflok"}, context, "fingerprint",
                          "the dentist on Tuesday")
        assert prompt == "Delete the dentist on Tuesday? Say yes, delete it, within 45 seconds."
        unnamed = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
        remember = tool_confirmation.proposal(unnamed, asked)
        unnamed_prompt = remember("calendar.delete", {"uid": "abc@biflok"}, context, "fingerprint")
        assert unnamed_prompt == "Delete that calendar event? Say yes, delete it, within 45 seconds."
        assert "abc@biflok" not in unnamed_prompt

    async def test_home_assistant_read_adapters_use_specific_entities(self):
        requested = []

        def serve(request):
            requested.append(request.url)
            if request.url.path.startswith("/api/calendars/"):
                return httpx.Response(200, json=[{
                    "summary": "All day", "start": {"date": "2026-12-09"}, "end": {"date": "2026-12-10"},
                }])
            return httpx.Response(200, json=[[{"state": "on", "last_changed": "2026-12-09T08:00:00Z"}]])

        moment = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        async with httpx.AsyncClient(base_url="http://ha.test", transport=httpx.MockTransport(serve)) as client:
            agenda = await read_ha_events(client, "calendar.family", moment, moment.replace(hour=13))
            changes = await history(client, "binary_sensor.door", moment, 4)
        assert agenda[0]["start"] == "2026-12-09"
        assert requested[0].path == "/api/calendars/calendar.family"
        assert requested[1].params["filter_entity_id"] == "binary_sensor.door"
        assert changes == [{"at": "2026-12-09T08:00:00Z", "state": "on"}]

    async def test_dates_and_unit_conversion_validate_their_inputs(self):
        calculate = date_math()
        result = await calculate.handler(calculate.arguments.model_validate({
            "day": "2026-12-09", "until": "2026-12-12", "timezone": "Europe/Copenhagen",
        }))
        assert (result.data["weekday"], result.data["days_until"]) == ("Wednesday", 3)
        convert = unit_conversion()
        result = await convert.handler(convert.arguments.model_validate({
            "value": 32, "from_unit": "fahrenheit", "to_unit": "celsius",
        }))
        assert result.data == {"value": 0.0, "unit": "celsius"}


    async def test_headlines_request_the_news_category(self):
        def serve(request):
            assert request.url.params["categories"] == "news"
            assert request.url.params["q"] == "astronomy"
            return httpx.Response(200, json={"results": [
                {"title": "New telescope image", "url": "https://news.test/image"},
            ]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            tool = headlines(client, "https://search.test")
            result = await tool.handler(tool.arguments.model_validate({"topics": ["astronomy"]}))
        assert result.data["headlines"][0]["title"] == "New telescope image"


class HealthConfirmationTests(IsolatedAsyncioTestCase):
    async def test_each_health_delete_or_clear_names_its_target_and_reports_success(self):
        cases = [
            ("health.food_delete", {"entry_id": 3}, "DELETE", "/food-log/3",
             "Delete food log entry 3? Say yes, delete it, within 45 seconds.",
             "Deleted food log entry 3."),
            ("health.saved_food_delete", {"name": "Contract Porridge"}, "DELETE",
             "/saved-foods/Contract Porridge",
             "Delete the saved food Contract Porridge? Say yes, delete it, within 45 seconds.",
             "Deleted the saved food Contract Porridge."),
            ("health.workout_delete", {"workout_id": 1}, "DELETE", "/workouts/1",
             "Delete workout 1? Say yes, delete it, within 45 seconds.",
             "Deleted workout 1."),
            ("health.dinner_clear", {"day": "2026-02-04"}, "DELETE", "/dinners/2026-02-04",
             "Delete the family dinner on 2026-02-04? Say yes, delete it, within 45 seconds.",
             "Cleared the family dinner on 2026-02-04."),
        ]
        for tool_id, values, method, path, prompt, message in cases:
            with self.subTest(tool_id=tool_id):
                fixture = await pending_health(tool_id, values)
                self.assertEqual(fixture.prompt, prompt)
                with remembered_runtime(fixture.executor, fixture.context):
                    reply = await tool_confirmation.respond(
                        fixture.state, confirmation_reply(fixture))
                self.assertEqual(reply, message)
                self.assertEqual(fixture.state.tool_confirmations, {})
                self.assertEqual(
                    [(call["method"], call["path"]) for call in fixture.fake.calls],
                    [(method, path)])
                # The approval was spent: a second yes changes nothing more.
                self.assertEqual(
                    await tool_confirmation.respond(fixture.state, confirmation_reply(fixture)),
                    tool_confirmation.REPEAT)
                self.assertEqual(len(fixture.fake.calls), 1)

    async def test_dinner_set_asks_before_replacing_the_shared_dinner(self):
        values = {"day": "2026-02-05", "name": "Contract roast", "set_by": "Alice Test"}
        fixture = await pending_health("health.dinner_set", values)
        self.assertEqual(
            fixture.prompt,
            "Replace the family dinner on 2026-02-05 with Contract roast? "
            "Say yes, do it, within 45 seconds.")
        unclear = confirmation_reply(fixture)
        unclear._principal = Principal(None, "household", "satellite", shared=True)
        unclear._confirm_same_place = False
        self.assertEqual(await tool_confirmation.respond(fixture.state, unclear),
                         tool_confirmation.DINNER_IDENTITY_REQUIRED)
        self.assertTrue(fixture.state.tool_confirmations)
        with remembered_runtime(fixture.executor, fixture.context):
            reply = await tool_confirmation.respond(
                fixture.state, confirmation_reply(fixture, "Yes, do it."))
        self.assertEqual(reply, "Set the family dinner on 2026-02-05 to Contract roast.")
        self.assertEqual(fixture.state.tool_confirmations, {})
        call, = fixture.fake.calls
        self.assertEqual((call["method"], call["path"]), ("PUT", "/dinners/2026-02-05"))
        self.assertEqual(call["body"]["name"], "Contract roast")
        self.assertEqual(call["body"]["set_by"], "Alice Test")
        self.assertEqual(
            await tool_confirmation.respond(fixture.state, confirmation_reply(fixture)),
            tool_confirmation.DINNER_RETRY)

    async def test_health_confirmation_cancel_expiry_and_retry_paths(self):
        fixture = await pending_health("health.food_delete", {"entry_id": 3})
        self.assertEqual(
            await tool_confirmation.respond(fixture.state, confirmation_reply(fixture, "No.")),
            tool_confirmation.CANCELLED)
        self.assertEqual(fixture.fake.calls, [])
        self.assertEqual(fixture.state.tool_confirmations, {})

        fixture = await pending_health("health.dinner_set",
                                       {"day": "2026-02-05", "name": "Contract roast",
                                        "set_by": "Alice Test"})
        for key, entry in list(fixture.state.tool_confirmations.items()):
            fixture.state.tool_confirmations[key] = replace(entry, expires=0)
        late = Turn(text="Yes", satellite_id=fixture.asked.satellite_id)
        late._principal = fixture.asked._principal
        self.assertEqual(await tool_confirmation.respond(fixture.state, late),
                         tool_confirmation.DINNER_EXPIRED)
        self.assertEqual(fixture.fake.calls, [])

        fixture = await pending_health("health.food_delete", {"entry_id": 3})
        stale = confirmation_reply(fixture, previous_assistant_reply="Is it raining?")
        self.assertEqual(await tool_confirmation.respond(fixture.state, stale),
                         tool_confirmation.REPEAT)
        self.assertEqual(fixture.fake.calls, [])
        self.assertTrue(fixture.state.tool_confirmations)
        with remembered_runtime(fixture.executor, fixture.context):
            self.assertEqual(
                await tool_confirmation.respond(fixture.state, confirmation_reply(fixture)),
                "Deleted food log entry 3.")
        self.assertEqual(len(fixture.fake.calls), 1)

        fixture = await pending_health("health.dinner_set",
                                       {"day": "2026-02-05", "name": "Contract roast",
                                        "set_by": "Alice Test"})
        stale = confirmation_reply(fixture, previous_assistant_reply="Is it raining?")
        self.assertEqual(await tool_confirmation.respond(fixture.state, stale),
                         tool_confirmation.DINNER_RETRY)
        self.assertTrue(fixture.state.tool_confirmations)
        self.assertEqual(fixture.fake.calls, [])

        fixture = await pending_health("health.dinner_set",
                                       {"day": "2026-02-05", "name": "Contract roast",
                                        "set_by": "Alice Test"})
        refusal = confirmation_reply(fixture, "No.")
        self.assertEqual(await tool_confirmation.respond(fixture.state, refusal),
                         tool_confirmation.DINNER_CANCELLED)
        self.assertEqual(fixture.state.tool_confirmations, {})
        self.assertEqual(fixture.fake.calls, [])

    async def test_a_health_result_without_a_success_marker_does_not_claim_success(self):
        def empty_delete(request):
            return httpx.Response(200, json={})

        fixture = await pending_health("health.food_delete", {"entry_id": 3},
                                       handler=empty_delete)
        with remembered_runtime(fixture.executor, fixture.context):
            reply = await tool_confirmation.respond(
                fixture.state, confirmation_reply(fixture))
        self.assertEqual(reply, "I couldn't confirm that anything was deleted.")
        self.assertEqual(fixture.state.tool_confirmations, {})

        def failing(request):
            return httpx.Response(500, json={"error": {"code": "unavailable", "message": "down"}})

        fixture = await pending_health("health.dinner_set",
                                       {"day": "2026-02-05", "name": "Contract roast",
                                        "set_by": "Alice Test"}, handler=failing)
        with remembered_runtime(fixture.executor, fixture.context):
            reply = await tool_confirmation.respond(
                fixture.state, confirmation_reply(fixture))
        self.assertEqual(reply, "I couldn't confirm the family dinner was changed.")
        self.assertEqual(fixture.state.tool_confirmations, {})


def test_mcp_per_tool_roles_cannot_widen_source_roles():
    values = {"kind": "mcp", "server": "homelab", "tools": ["lookup"], "roles": ["adult"]}
    with pytest.raises(ValueError, match="must narrow"):
        McpDefinition.model_validate({**values, "tool_roles": {"lookup": ["child"]}})
    configured = McpDefinition.model_validate({
        **values, "roles": ["adult", "child"], "tool_roles": {"lookup": ["adult"]},
    })
    assert configured.tool_roles == {"lookup": ["adult"]}


def test_inferred_rules_wait_for_person_review():
    candidate = RuleCandidate(kind="dislike", text="jazz", confidence=0.95)
    job = {"person_key": "fixture", "trust": "recognized", "utterance": "I don't like jazz"}
    assert rule_proposal(job, candidate, None).status == "active"
    assert rule_proposal({**job, "trust": "probable"}, candidate, None).status == "pending"
    assert rule_proposal({**job, "utterance": "What's playing?"}, candidate, None).status == "pending"
