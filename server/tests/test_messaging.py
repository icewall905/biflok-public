"""The house announcement against a fake Home Assistant: who hears it, and who is asking.

Every request here goes through an ``httpx.MockTransport`` the tool is handed as
``state.broadcast_transport``, so no Home Assistant anywhere is contacted: the fake records
the satellites it was asked to speak through and the sentence it was given, and answers the
way a real instance would.
"""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from pydantic import ValidationError

from biflok import conversation, fast_path, identity, pipeline
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.routing.catalog import Catalog
from biflok.routing.devices import IntentCandidate
from biflok.routing.engine import Router
from biflok.settings_store import HomeAssistantSettings
from biflok.tools.execution import Budget, Decision, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.messaging import BroadcastArguments, broadcast_tool, spoken
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

HA = "https://ha.example"
STATES = [
    {"entity_id": "assist_satellite.office", "state": "idle"},
    {"entity_id": "assist_satellite.kitchen", "state": "idle"},
    {"entity_id": "assist_satellite.bathroom", "state": "unavailable"},
    {"entity_id": "light.kitchen", "state": "on"},
]
MESSAGE = "is everyone ready for dinner"


class Fake:
    """A Home Assistant that lists the house's satellites and answers each announcement."""

    def __init__(self, *, states=None, answer=None) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []
        self.states = STATES if states is None else states
        self.answer = answer or (lambda request: httpx.Response(200, json=[]))

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if request.url.path == "/api/states":
                return httpx.Response(200, json=self.states)
            self.bodies.append(json.loads(request.content or b"{}"))
            return self.answer(request)

        return httpx.MockTransport(handle)

    @property
    def announced(self) -> list[str]:
        return [body["entity_id"] for body in self.bodies]

    @property
    def spoken(self) -> list[str]:
        return [body["message"] for body in self.bodies]


def connection(name: str | None = "Dad"):
    async def loader() -> HomeAssistantSettings:
        return HomeAssistantSettings(url=HA, token="fixture-token")

    return loader


def speaker(name: str | None = "Dad"):
    async def lookup() -> str | None:
        return name

    return lookup


def missing():
    async def loader() -> HomeAssistantSettings:
        raise LookupError("Save a Home Assistant connection in the console first.")

    return loader


def resident(role: str = "adult") -> Context:
    return Context(uuid4(), Actor("hugo", role), allow_writes=True)


class Harness:
    """The announcement over one fake Home Assistant and one person's name."""

    def __init__(self, fake: Fake | None = None, *, name: str | None = "Dad",
                 connect=None, origin: str | None = None) -> None:
        self.fake = fake if fake is not None else Fake()
        self.state = SimpleNamespace(db=None, secret_box=None, broadcast_transport=self.fake.transport())
        self.registry = Registry([broadcast_tool(
            self.state, speaker=speaker(name),
            connection=connect if connect is not None else connection(), origin=origin,
        )])
        self.executor = Executor(self.registry, MemoryLedger(), Approvals(b"fixture-key"))

    async def invoke(self, arguments: dict | None = None, *, context: Context | None = None):
        return await self.executor.invoke(
            "messaging.broadcast", arguments or {"text": MESSAGE}, context or resident(), Budget(),
        )


class FanOutTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_usable_satellite_hears_the_house(self):
        harness = Harness()
        decision = await harness.invoke()
        self.assertEqual(decision.status, "applied")
        self.assertEqual(harness.fake.announced, ["assist_satellite.kitchen", "assist_satellite.office"])
        self.assertEqual(decision.data["speakers_reached"], 2)
        self.assertEqual(decision.data["speakers_failed"], 0)

    async def test_the_whole_house_hears_who_is_asking(self):
        harness = Harness()
        await harness.invoke()
        self.assertEqual(set(harness.fake.spoken), {f"Dad says: {MESSAGE}"})

    async def test_only_a_question_asks_and_quotes_are_not_read_out(self):
        harness = Harness()
        await harness.invoke({"text": "'Lily is at school.'"})
        await harness.invoke({"text": "Is everyone ready for dinner?"})
        self.assertEqual(harness.fake.spoken[:2], ["Dad says: Lily is at school."] * 2)
        self.assertEqual(harness.fake.spoken[2:], ["Dad asks: Is everyone ready for dinner?"] * 2)

    async def test_the_room_that_asked_hears_it_in_the_reply_not_an_announcement(self):
        # An announcement on the asking satellite cut its own pipeline off mid-turn: the room
        # heard "Dad asks." and Home Assistant dropped the turn.
        harness = Harness(origin="assist_satellite.office")
        decision = await harness.invoke({"text": "Lily is home"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(harness.fake.announced, ["assist_satellite.kitchen"])
        self.assertTrue(decision.data["asked_here"])
        self.assertEqual(decision.data["echo"], "Dad says: Lily is home")

    async def test_a_house_with_only_the_asking_speaker_says_it_in_the_reply(self):
        fake = Fake(states=[{"entity_id": "assist_satellite.office", "state": "idle"}])
        harness = Harness(fake, origin="assist_satellite.office")
        decision = await harness.invoke({"text": "Lily is home"})
        self.assertEqual(decision.status, "applied")
        self.assertEqual(harness.fake.announced, [])
        self.assertEqual(decision.data["echo"], "Dad says: Lily is home")

    async def test_an_unidentified_speaker_announces_without_a_name(self):
        harness = Harness(name=None)
        decision = await harness.invoke()
        self.assertEqual(decision.status, "applied")
        self.assertEqual(set(harness.fake.spoken), {MESSAGE})

    async def test_a_satellite_that_refuses_makes_the_announcement_partial(self):
        def answer(request):
            if request.url.path == "/api/states":
                return httpx.Response(200, json=STATES)
            return httpx.Response(500 if "office" in request.content.decode() else 200, json=[])

        harness = Harness(Fake(answer=answer))
        decision = await harness.invoke()
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "partial")
        self.assertEqual(decision.data["speakers_reached"], 1)
        self.assertEqual(decision.data["echo"], "Reached 1 of 2 speakers. 1 speaker did not confirm delivery.")

    async def test_a_silent_satellite_is_not_counted_as_reached(self):
        def answer(request):
            if request.url.path == "/api/states":
                return httpx.Response(200, json=STATES)
            raise httpx.ReadTimeout("no answer", request=request)

        harness = Harness(Fake(answer=answer))
        decision = await harness.invoke()
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["speakers_failed"], 2)
        self.assertEqual(decision.data["outcome"], "nobody")
        self.assertEqual(decision.data["echo"], "Reached 0 of 2 speakers. 2 speakers did not confirm delivery.")

    async def test_blocked_speakers_are_not_contacted_or_counted(self):
        harness = Harness()
        harness.state.db = object()
        with patch("biflok.tools.messaging.public_home_assistant_sections",
                   return_value=({}, {"blocklist": ["assist_satellite.office"]})):
            result = await harness.invoke()
        self.assertEqual(harness.fake.announced, ["assist_satellite.kitchen"])
        self.assertEqual((result.status, result.data["speakers"]), ("applied", 1))

    async def test_a_definite_refusal_is_distinct_from_unconfirmed_delivery(self):
        harness = Harness(Fake(answer=lambda _: httpx.Response(403)))
        result = await harness.invoke()
        self.assertEqual(result.data["speakers_unconfirmed"], 0)
        self.assertEqual(result.data["echo"], "No speaker took the announcement.")

    async def test_a_house_with_no_satellite_says_nothing(self):
        harness = Harness(Fake(states=[{"entity_id": "light.kitchen", "state": "on"}]))
        decision = await harness.invoke()
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "no_speakers")
        self.assertEqual(harness.fake.bodies, [])

    async def test_a_house_past_the_cap_is_reported_as_part_of_it(self):
        crowded = [{"entity_id": f"assist_satellite.room{index}", "state": "idle"} for index in range(34)]
        harness = Harness(Fake(states=crowded))
        decision = await harness.invoke()
        self.assertEqual(len(harness.fake.announced), 32)
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "partial")
        self.assertEqual(decision.data["skipped"], 2)
        self.assertEqual(decision.data["speakers"], 34)
        self.assertEqual(decision.data["echo"], "Reached 32 of 34 speakers. 2 speakers missed it.")

    async def test_an_unexpected_provider_error_leaves_the_house_uncertain(self):
        def answer(request):
            if request.url.path == "/api/states":
                return httpx.Response(200, json=STATES)
            raise RuntimeError("the client went away")

        harness = Harness(Fake(answer=answer))
        decision = await harness.invoke()
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "nobody")
        self.assertEqual({item["status"] for item in decision.data["details"]}, {"uncertain"})

    async def test_a_missing_connection_does_not_reach_home_assistant(self):
        harness = Harness(connect=missing())
        decision = await harness.invoke()
        self.assertEqual(decision.status, "unverified")
        self.assertEqual(decision.data["outcome"], "unavailable")
        self.assertEqual(harness.fake.requests, [])


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_child_may_call_the_house(self):
        decision = await Harness().invoke(context=resident("child"))
        self.assertEqual(decision.status, "applied")

    async def test_nobody_needs_to_confirm_a_house_announcement(self):
        harness = Harness()
        first = await harness.invoke()
        self.assertEqual(first.status, "applied")
        self.assertEqual(first.reason, None)

    async def test_an_unrecognised_voice_at_a_satellite_may_announce(self):
        decision = await Harness().invoke(context=Context(
            uuid4(), Actor("household:assist_satellite.kitchen"), allow_writes=True))
        self.assertNotEqual(decision.reason, "identity_required")
        self.assertNotEqual(decision.status, "denied")

    async def test_an_actor_with_no_id_at_all_still_cannot_announce(self):
        decision = await Harness().invoke(context=Context(uuid4(), Actor(None), allow_writes=True))
        self.assertEqual(decision.status, "denied")

    async def test_a_write_disabled_turn_cannot_use_the_house(self):
        context = Context(uuid4(), Actor("hugo", "adult"))
        decision = await Harness().invoke(context=context)
        self.assertEqual(decision.reason, "writes_disabled")

    async def test_the_person_asking_is_the_policy_target(self):
        decision = await Harness().invoke()
        self.assertEqual(decision.target, "hugo")


class ArgumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_sentence_too_short_or_too_long_is_refused(self):
        for text in ("a", "x" * 501):
            with self.assertRaises(ValidationError):
                BroadcastArguments(text=text)

    async def test_the_sentence_is_stripped(self):
        self.assertEqual(BroadcastArguments(text="  dinner is ready  ").text, "dinner is ready")

    async def test_an_empty_sentence_never_reaches_the_house(self):
        harness = Harness()
        decision = await harness.invoke({"text": ""})
        self.assertEqual(decision.reason, "invalid_arguments")
        self.assertEqual(harness.fake.bodies, [])

    def test_a_nameless_announcement_is_the_sentence_alone(self):
        self.assertEqual(spoken("dinner is ready", None), "dinner is ready")
        self.assertEqual(spoken("dinner is ready", "  "), "dinner is ready")
        self.assertEqual(spoken("dinner is ready", "Dad"), "Dad says: dinner is ready")
        self.assertEqual(spoken("dinner ready?", "Dad"), "Dad asks: dinner ready?")


class NameTests(unittest.IsolatedAsyncioTestCase):
    def turn(self, *, name: str | None = None, kind: str = "adult") -> SimpleNamespace:
        principal = identity.Principal("hugo", "verified", "ha_user", (), kind)
        return SimpleNamespace(_principal=principal, speaker=SimpleNamespace(name=name) if name else None)

    async def test_the_alias_saved_in_the_profile_wins(self):
        person = identity.PersonSettings("Hugo", "Europe/Copenhagen", "en",
                                         {"announce_name": "Dad"}, ())
        with patch.object(identity, "person_settings", AsyncMock(return_value=person)):
            self.assertEqual(await identity.announce_name(None, self.turn()), "Dad")

    async def test_the_registry_name_is_used_without_an_alias(self):
        person = identity.PersonSettings("Hugo", "Europe/Copenhagen", "en", {}, ())
        with patch.object(identity, "person_settings", AsyncMock(return_value=person)):
            self.assertEqual(await identity.announce_name(None, self.turn()), "Hugo")

    async def test_an_unreadable_profile_falls_back_to_the_voice(self):
        with patch.object(identity, "person_settings", AsyncMock(return_value=None)):
            self.assertEqual(await identity.announce_name(None, self.turn(name="Hugo")), "Hugo")

    async def test_an_unidentified_voice_has_no_name(self):
        turn = SimpleNamespace(_principal=identity.Principal(None, "unknown", "speaker", (), "anonymous"),
                               speaker=SimpleNamespace(name="Someone"))
        with patch.object(identity, "person_settings", AsyncMock()) as settings:
            self.assertEqual(await identity.announce_name(None, turn), None)
        settings.assert_not_awaited()

    async def test_a_probable_match_is_never_named_to_the_house(self):
        turn = SimpleNamespace(_principal=identity.Principal("hugo", "probable", "speaker", (), "adult"),
                               speaker=SimpleNamespace(name="Hugo"))
        with patch.object(identity, "person_settings", AsyncMock()) as settings:
            self.assertEqual(await identity.announce_name(None, turn), None)
        settings.assert_not_awaited()


class OfferingTests(unittest.IsolatedAsyncioTestCase):
    """What a turn is offered, and which words bring the house into a conversation."""

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[],
            client=None, approvals=Approvals(b"fixture-key"), secret_box=None,
            settings=Settings(api_key="fixture",
                              primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def speaker(self, *, trust: str = "verified", kind: str = "adult",
                key: str | None = "hugo") -> Turn:
        turn = Turn(text="broadcast that dinner is ready", user_id="ha-user-1",
                    satellite_id="assist_satellite.office")
        turn._principal = identity.Principal(key, trust, "ha_user", (), kind)
        return turn

    def test_an_identified_adult_and_child_are_offered_the_house(self):
        for kind in ("adult", "child"):
            runtime = pipeline.runtime_for(self.state(), self.speaker(kind=kind),
                                          request_text="broadcast that dinner is ready")
            self.assertIn("messaging.broadcast", runtime.registry.tools, kind)

    def test_a_shared_room_is_offered_nothing_to_act_on(self):
        turn = self.speaker()
        turn._principal = identity.Principal("hugo", "verified", "matrix", (), "adult", True)
        runtime = pipeline.runtime_for(self.state(), turn, request_text="tell everyone dinner is ready")
        self.assertNotIn("messaging.broadcast", runtime.registry.tools)

    def test_an_unknown_voice_at_a_satellite_is_offered_the_house(self):
        runtime = pipeline.runtime_for(self.state(), self.speaker(trust="household", kind=None, key=None),
                                       request_text="broadcast dinner is ready")
        self.assertIn("messaging.broadcast", runtime.registry.tools)

    def test_an_unknown_voice_off_a_satellite_is_not_offered_the_house(self):
        turn = self.speaker(trust="unknown", kind=None, key=None)
        turn.satellite_id = None
        runtime = pipeline.runtime_for(self.state(), turn, request_text="broadcast dinner is ready")
        self.assertNotIn("messaging.broadcast", runtime.registry.tools)

    def test_household_control_switched_off_offers_an_unknown_voice_nothing(self):
        turn = self.speaker(trust="household", kind=None, key=None)
        turn._household_control = False
        runtime = pipeline.runtime_for(self.state(), turn, request_text="broadcast dinner is ready")
        self.assertNotIn("messaging.broadcast", runtime.registry.tools)

    async def test_an_unknown_voice_is_announced_by_its_room(self):
        turn = self.speaker(trust="household", kind=None, key=None)
        turn.area_id = "kitchen"
        self.assertEqual(await pipeline.announcer(self.state(), turn), "Someone in the kitchen")

    def test_the_ordinary_light_request_is_not_offered_the_house(self):
        kept = list(pipeline.matching_tools(
            pipeline.runtime_for(self.state(), self.speaker(),
                                 request_text="turn off the kitchen light").registry.tools.values(),
            "turn off the kitchen light",
        ))
        self.assertNotIn("messaging.broadcast", {tool.id for tool in kept})


class FastPathTests(unittest.IsolatedAsyncioTestCase):
    def test_the_spoken_request_becomes_the_house_announcement(self):
        candidate = IntentCandidate(operation="broadcast.request", capability="messaging",
                                    parameters={"text": MESSAGE})
        self.assertEqual(fast_path.tool_call(candidate), ("messaging.broadcast", {"text": MESSAGE}))

    def test_a_reminder_for_everyone_with_no_time_is_announced(self):
        # Turn 751: "remind everyone" was refused as a reminder for someone else.
        from biflok.routing.catalog import Catalog
        from biflok.routing.personal import personal_candidate
        found = personal_candidate("Please remind everyone to make their lunches.", Catalog(), "fixture-adult")
        self.assertEqual((found.candidate.operation, found.candidate.parameters["text"]),
                         ("broadcast.request", "Remember to make your lunches."))
        for text in ("Remind everyone to take the bins out at 7pm", "Remind Mila to make her lunch"):
            with self.subTest(text=text):
                self.assertIsNone(personal_candidate(text, Catalog(), "fixture-adult"))

    def test_an_empty_request_asks_what_to_say(self):
        candidate = IntentCandidate(operation="broadcast.request", capability="messaging",
                                    parameters={"text": "  "})
        self.assertEqual(fast_path.tool_call(candidate), "What should I announce?")

    def test_the_reply_counts_the_speakers_that_took_it(self):
        decision = Decision(status="applied", tool="messaging.broadcast", target="hugo",
                            data={"echo": "Announced it through 2 speakers."})
        self.assertEqual(fast_path.response_text("messaging.broadcast", decision),
                         "Announced it through 2 speakers.")

    def test_a_refusal_says_whose_house_it_is(self):
        decision = Decision(status="denied", reason="identity_required", tool="messaging.broadcast")
        self.assertIn("who is asking", fast_path.response_text("messaging.broadcast", decision))


if __name__ == "__main__":
    unittest.main()


class HouseControlPolicyTests(unittest.TestCase):
    """Only tools that act on the house skip the identity check."""

    def tool(self, house: bool):
        from biflok.tools.registry import Tool, ToolArguments

        async def handler(arguments):  # pragma: no cover - never called
            return None

        return Tool("fixture.write", "fixture", ToolArguments, handler, "write",
                    frozenset({"adult", "child", "anonymous"}), target_source="context", house_control=house)

    def test_a_personal_write_still_needs_a_person(self):
        from biflok.tools.policy import denial
        context = Context(uuid4(), Actor("household:assist_satellite.kitchen"), allow_writes=True)
        self.assertEqual(denial(self.tool(False), "household:assist_satellite.kitchen", context),
                         "identity_required")
        self.assertIsNone(denial(self.tool(True), "household:assist_satellite.kitchen", context))

    def test_a_guest_voice_at_a_satellite_gets_music_and_announcements(self):
        turn = Turn(text="skip this track", satellite_id="assist_satellite.kitchen")
        turn._principal = identity.Principal("guest-1", "recognized", "speaker_id", (), "guest", True)
        self.assertTrue(pipeline.may_control_house(turn._principal, turn))
        self.assertEqual(pipeline.actor_id(turn._principal, turn), "household:assist_satellite.kitchen")

class RetractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_retractions_stop_at_the_conversation_entry_point(self):
        state = SimpleNamespace(router=Router(Catalog()))
        for text in ("Announce dinner is ready. Actually, never mind.",
                     "Mycroft, text Alex: dinner is ready. Actually, don't send it."):
            with self.subTest(text=text):
                turn = Turn(text=text)
                trace = SimpleNamespace(record=unittest.mock.Mock())
                current, prefix, reply = await conversation.split_reply(
                    turn, state, trace, True, SimpleNamespace(mixed_home_control=True), [],
                )
                self.assertIs(current, turn)
                self.assertEqual(prefix, "")
                self.assertEqual(reply, "Okay, I won't send it.")
                self.assertEqual(trace.record.call_args.args[2], "retracted")
