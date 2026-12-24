"""Who the house thinks is speaking, and what that lets a turn do."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.exc import OperationalError

from biflok import conversation, identity, pipeline
from biflok.config import Backend, Settings
from biflok.conversation import SpeakerContext, Turn, TurnTrace
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal
from biflok.tools import policy
from biflok.tools.policy import Actor, Context, denial
from biflok.tools.replay import ReplayRequest, actor_for, replay
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

SATELLITE = "assist_satellite.kitchen"


class Rows:
    """One canned result row, read the way ``presume`` reads it."""

    def __init__(self, row) -> None:
        self.row = row

    def mappings(self):
        return self

    def first(self):
        return self.row


class Session:
    """The shape ``presume`` takes from a database connection."""

    def __init__(self, row=None, error: Exception | None = None) -> None:
        self.row = row
        self.error = error
        self.queries: list[tuple[str, dict]] = []

    def connect(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exception) -> bool:
        return False

    async def execute(self, statement, parameters):
        if self.error is not None:
            raise self.error
        self.queries.append((" ".join(str(statement).split()), parameters))
        return Rows(self.row)


def state(session) -> SimpleNamespace:
    return SimpleNamespace(db=session)


def heard(*, satellite=SATELLITE, status="unknown", text="turn it up") -> Turn:
    return Turn(text=text, satellite_id=satellite, speaker=SpeakerContext(status=status))


def household() -> Principal:
    return Principal(None, "household", "satellite", ("no mapped identity",), shared=True)


class PresumedIdentityTests(unittest.IsolatedAsyncioTestCase):
    """A recognition that drops keeps the voice the room heard a moment ago."""

    async def test_a_voice_heard_here_a_moment_ago_stands_in_for_the_speaker(self):
        session = Session({"person_key": "hugo", "kind": "adult"})
        presumed = await identity.presume(state(session), household(), heard(), seconds=90)
        self.assertEqual((presumed.person_key, presumed.trust, presumed.kind), ("hugo", "probable", "adult"))
        self.assertEqual((presumed.sticky, presumed.shared), (True, True))
        self.assertIn("the voice heard here within 90 s", presumed.reasons)
        # It asks the transcript of this satellite, and only for a voice it heard by name.
        self.assertEqual(len(session.queries), 1)
        statement, parameters = session.queries[0]
        self.assertEqual(parameters, {"satellite": SATELLITE, "seconds": 90})
        self.assertIn("t.trust IN ('recognized', 'verified')", statement)

    async def test_a_guessed_voice_runs_the_house_and_keeps_out_of_private_things(self):
        said = heard(text="skip this track")
        presumed = await identity.presume(state(Session({"person_key": "hugo", "kind": "adult"})),
                                          household(), said, seconds=90)
        self.assertTrue(pipeline.may_control_house(presumed, said))
        # The house is not private: the lights and the speakers are anybody's at a satellite.
        self.assertFalse(presumed.allows("memory"))
        self.assertFalse(presumed.allows("schedule"))

    async def test_a_voice_the_satellite_named_is_left_alone(self):
        session = Session({"person_key": "hugo", "kind": "adult"})
        named = Principal("mila", "recognized", "speaker_id", (), "child", True)
        self.assertIs(await identity.presume(state(session), named, heard(), seconds=90), named)
        self.assertEqual(session.queries, [])

    async def test_a_speaker_the_satellite_is_only_unsure_of_inherits_nothing(self):
        session = Session({"person_key": "hugo", "kind": "adult"})
        who = household()
        for status in ("recognized", "probable"):
            with self.subTest(status):
                self.assertIs(await identity.presume(state(session), who, heard(status=status), seconds=90), who)
        self.assertEqual(session.queries, [])

    async def test_a_turn_away_from_a_satellite_or_with_the_switch_off_inherits_nothing(self):
        session = Session({"person_key": "hugo", "kind": "adult"})
        who = household()
        without_satellite = Turn(text="turn it up", speaker=SpeakerContext(status="unknown"))
        self.assertIs(await identity.presume(state(session), who, without_satellite, seconds=90), who)
        for seconds in (0, -5):
            with self.subTest(seconds):
                self.assertIs(await identity.presume(state(session), who, heard(), seconds=seconds), who)
        self.assertEqual(session.queries, [])

    async def test_nothing_heard_here_leaves_the_household_voice_as_it_was(self):
        who = household()
        self.assertIs(await identity.presume(state(Session(None)), who, heard(), seconds=90), who)

    async def test_a_read_that_fails_keeps_the_identity_the_turn_resolved(self):
        who = household()
        error = OperationalError("SELECT 1", {}, Exception("connection lost"))
        with self.assertLogs("biflok.identity", level="WARNING"):
            self.assertIs(await identity.presume(state(Session(error=error)), who, heard(), seconds=90), who)


class PresumedPrepareTests(unittest.IsolatedAsyncioTestCase):
    """The turn speaks as the voice the room heard, and the trace says so."""

    def asked(self, *, status="unknown") -> tuple[Turn, SimpleNamespace]:
        said = Turn(text="turn it up", satellite_id=SATELLITE, speaker=SpeakerContext(status=status))
        state_ = SimpleNamespace(
            db=None, memory_encoder=None, client=None,
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )
        return said, SimpleNamespace(app=SimpleNamespace(state=state_))

    def presumed(self) -> Principal:
        return Principal("hugo", "probable", "satellite", (), "adult", True, sticky=True)

    async def test_prepare_keeps_the_voice_heard_here_and_logs_the_presumption(self):
        said, request = self.asked()
        trace = TurnTrace(retain_messages=True)
        with patch.object(conversation.db, "active_config",
                          return_value={"id": 1, "assistant_name": "Mycroft", "system_prompt": "Fixture."}), \
                patch.object(conversation.conversation_settings, "get",
                             return_value=(ConversationSettings(presumed_identity_seconds=90), None)), \
                patch.object(identity, "presume", return_value=self.presumed()) as presume:
            await trace.prepare(said, request, authenticated_ha=True)
        self.assertEqual((said._principal.person_key, said._principal.trust), ("hugo", "probable"))
        presume.assert_awaited_once()
        self.assertEqual(presume.await_args.kwargs["seconds"], 90)
        self.assertIn({"stage": "identity.presumed", "person": "hugo", "trust": "presumed",
                       "satellite": SATELLITE, "seconds": 90}, trace.diagnostics)

    async def test_the_switch_off_leaves_the_identity_alone(self):
        said, request = self.asked()
        with patch.object(conversation.db, "active_config",
                          return_value={"id": 1, "assistant_name": "Mycroft", "system_prompt": "Fixture."}), \
                patch.object(conversation.conversation_settings, "get",
                             return_value=(ConversationSettings(presumed_identity_seconds=0), None)), \
                patch.object(identity, "presume") as presume:
            await TurnTrace(retain_messages=True).prepare(said, request, authenticated_ha=True)
        presume.assert_not_awaited()
        self.assertEqual(said._principal.trust, "household")


class HouseControlTests(unittest.IsolatedAsyncioTestCase):
    """The lamps and the speakers in a room answer to whoever is standing in it."""

    def tool(self, name: str, *, roles=frozenset({"adult", "child"})) -> Tool:
        async def handler(arguments):  # pragma: no cover - the policy refuses before this
            return ToolOutput({"state": "ok"}, verified=True)

        return Tool(name, "fixture", ToolArguments, handler, "write", roles, target_source="context")

    def at_satellite(self) -> Context:
        return Context(uuid4(), Actor("household:assist_satellite.kitchen", "anonymous"), allow_writes=True)

    def test_a_media_transport_write_is_not_waiting_for_a_name(self):
        for name in ("media_pause", "ha.media_next", "music.control", "music.play", "ha.media_volume"):
            with self.subTest(name):
                self.assertIsNone(denial(self.tool(name), "household:assist_satellite.kitchen",
                                         self.at_satellite()))
                self.assertTrue(policy.house_control(self.tool(name)))

    def test_a_lamp_in_the_room_is_anybodys_to_switch(self):
        for name in ("light.turn_on", "ha.light_off", "light_control", "ha.light_brightness"):
            with self.subTest(name):
                self.assertIsNone(denial(self.tool(name), "household:assist_satellite.kitchen",
                                         self.at_satellite()))

    def test_a_message_a_delete_or_a_lock_still_needs_a_person(self):
        for name in ("messaging.send", "messaging.dm", "calendar.delete", "reminders.cancel",
                     "ha.lock_change", "ha.cover_close", "notes.append"):
            with self.subTest(name):
                self.assertEqual(denial(self.tool(name), "household:assist_satellite.kitchen",
                                        self.at_satellite()), "identity_required")

    def test_a_child_is_still_held_to_the_tools_their_profile_allows(self):
        """The house is anybody's; an adult's tool is not."""
        child = Context(uuid4(), Actor("mila", "child"), allow_writes=True)
        self.assertEqual(denial(self.tool("ha.lock_change", roles=frozenset({"adult"})),
                                "mila", child), "role_forbidden")


class DeviceWriteOfferTests(unittest.IsolatedAsyncioTestCase):
    """A tool the policy would refuse is never put in front of the model."""

    def state(self, *configured) -> SimpleNamespace:
        from biflok.bridge import BridgeCache
        from biflok.routing.catalog import Catalog
        from biflok.routing.engine import Router
        from biflok.tools.policy import Approvals

        return SimpleNamespace(
            router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=list(configured),
            client=None, approvals=Approvals(b"fixture-key"), secret_box=None,
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )

    def tool(self, name: str, *, keywords=(), house: bool = False) -> Tool:
        async def handler(arguments):  # pragma: no cover - the turn never reaches it
            return ToolOutput({"state": "ok"}, verified=True)

        return Tool(name, "fixture", ToolArguments, handler, "write", frozenset({"adult", "child"}),
                    target_source="context", keywords=keywords, house_control=house)

    def turn(self, principal, text: str = "put milk on the note") -> Turn:
        turn = Turn(text=text, satellite_id=SATELLITE, area_id="kitchen")
        turn._principal = principal
        return turn

    def household(self) -> Principal:
        return Principal(None, "household", "satellite", ("no mapped identity",), shared=True)

    def test_a_personal_write_is_not_offered_to_a_voice_nobody_named(self):
        notes = self.tool("notes.append", keywords=("milk",))
        state = self.state(notes)
        runtime = pipeline.runtime_for(state, self.turn(self.household()), request_text="put milk on the note")
        self.assertNotIn("notes.append", runtime.registry.tools)
        # Which is what the policy would have said anyway.
        context = pipeline.turn_context(state, self.turn(self.household()))
        self.assertEqual(denial(notes, context.actor.id, context), "identity_required")

    def test_the_same_write_is_offered_to_an_adult_at_that_satellite(self):
        notes = self.tool("notes.append", keywords=("milk",))
        runtime = pipeline.runtime_for(self.state(notes), self.turn(
            Principal("hugo", "recognized", "speaker_id", (), "adult", True)), request_text="put milk on the note")
        self.assertIn("notes.append", runtime.registry.tools)

    def test_a_lamp_of_the_house_is_still_offered_to_a_voice_nobody_named(self):
        lamp = self.tool("light.turn_on", keywords=("lamp",))
        runtime = pipeline.runtime_for(self.state(lamp), self.turn(self.household(), "turn on the lamp"),
                                       request_text="turn on the lamp")
        self.assertIn("light.turn_on", runtime.registry.tools)

    def test_a_group_room_is_offered_neither(self):
        notes = self.tool("notes.append", keywords=("milk",))
        lamp = self.tool("light.turn_on", keywords=("lamp",))
        room = Principal("hugo", "verified", "matrix", (), "adult", shared=True)
        runtime = pipeline.runtime_for(self.state(notes, lamp), self.turn(room, "turn on the lamp"),
                                       request_text="turn on the lamp")
        self.assertNotIn("light.turn_on", runtime.registry.tools)


class ChildGuardTests(unittest.IsolatedAsyncioTestCase):
    """A child's turn carries the house's rules for a child, whatever route answers it."""

    def asked(self, kind: str | None) -> tuple[Turn, SimpleNamespace]:
        said = Turn(text="Can I have five more minutes?", satellite_id=SATELLITE,
                    speaker=SpeakerContext(status="recognized", id="mila-voice"))
        said._principal = Principal("mila", "recognized", "speaker_id", (), kind, True)
        state_ = SimpleNamespace(
            db=None, memory_encoder=None, client=None,
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
        )
        return said, SimpleNamespace(app=SimpleNamespace(state=state_))

    async def prepared(self, kind: str | None, *, tools: bool = False):
        said, request = self.asked(kind)
        request.app.state.settings.tools_enabled = tools
        trace = TurnTrace(retain_messages=True)
        with patch.object(conversation.db, "active_config",
                          return_value={"id": 1, "assistant_name": "Mycroft", "system_prompt": "Fixture."}), \
                patch.object(conversation.conversation_settings, "get",
                             return_value=(ConversationSettings(), None)):
            _, messages, _, _ = await trace.prepare(said, request, authenticated_ha=True)
        return messages, trace

    async def test_a_child_is_told_the_parent_hand_over_whatever_the_route(self):
        for tools in (False, True):
            with self.subTest(tools=tools):
                messages, trace = await self.prepared("child", tools=tools)
                self.assertIn(identity.CHILD_SAFETY, messages[-1]["content"])
                self.assertIn({"stage": "identity.child_guard", "person": "mila"}, trace.diagnostics)

    async def test_an_adult_is_not_talked_to_about_parent_calls(self):
        messages, trace = await self.prepared("adult")
        self.assertNotIn(identity.CHILD_SAFETY, messages[-1]["content"])
        self.assertNotIn("identity.child_guard", [span["stage"] for span in trace.diagnostics])

    async def test_a_voice_nobody_recognised_carries_no_guard(self):
        messages, trace = await self.prepared(None)
        self.assertNotIn(identity.CHILD_SAFETY, messages[-1]["content"])


class HouseholdActorReplayTests(unittest.IsolatedAsyncioTestCase):
    """The offline fixture names the actor the way the live pipeline does.

    ``pipeline.actor_id`` hands an unnamed voice at a satellite ``household:<satellite>``, so
    a room's own lamp or speaker write has somebody to attribute it to. The replay fixture
    used to build an id-less actor, and the executor's ``assert`` turned that into an
    ``AssertionError`` instead of a decision.
    """

    async def test_an_unnamed_voice_at_a_satellite_works_the_lights(self):
        result = await replay(ReplayRequest(utterance="Turn off the lights", allow_writes=True,
                                            satellite="assist_satellite.fixture"))
        self.assertEqual(result.proposed_tool, "ha.light_off")
        self.assertEqual([(decision.status, decision.target) for decision in result.decisions],
                         [("applied", "light.biflok_fixture")])
        self.assertEqual(result.provider_writes, 1)

    async def test_an_unnamed_voice_at_a_satellite_pauses_the_music(self):
        result = await replay(ReplayRequest(utterance="Pause the music", allow_writes=True,
                                            satellite="assist_satellite.fixture"))
        self.assertEqual(result.proposed_tool, "ha.media_pause")
        self.assertEqual([decision.status for decision in result.decisions], ["applied"])
        self.assertEqual(result.provider_writes, 1)

    async def test_without_a_satellite_the_same_write_is_denied_rather_than_crashing(self):
        result = await replay(ReplayRequest(utterance="Turn off the lights", allow_writes=True))
        self.assertEqual(result.proposed_tool, "ha.light_off")
        # The policy lets a room's own switch work unnamed; with no room there is no actor,
        # so the executor refuses the change instead of asserting and taking the turn down.
        self.assertEqual([(decision.status, decision.reason) for decision in result.decisions],
                         [("denied", "identity_required")])
        self.assertEqual(result.provider_writes, 0)

    async def test_the_household_switch_off_leaves_the_voice_with_no_actor(self):
        result = await replay(ReplayRequest(utterance="Turn off the lights", allow_writes=True,
                                            satellite="assist_satellite.fixture", household_control=False))
        self.assertEqual([decision.status for decision in result.decisions], ["denied"])
        self.assertEqual(result.provider_writes, 0)

    def test_the_actor_is_the_person_or_the_satellite_they_stand_at(self):
        self.assertEqual(actor_for("fixture-resident", ReplayRequest(utterance="hi")), "fixture-resident")
        self.assertEqual(actor_for(None, ReplayRequest(utterance="hi", satellite="assist_satellite.kitchen")),
                         "household:assist_satellite.kitchen")
        self.assertIsNone(actor_for(None, ReplayRequest(utterance="hi")))
        self.assertIsNone(actor_for(None, ReplayRequest(utterance="hi", satellite="assist_satellite.kitchen",
                                                        household_control=False)))
