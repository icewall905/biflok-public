"""Live routing follows saved revisions and keeps follow-up context per conversation."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from biflok import conversation
from biflok.bridge import BridgeCache, EntityState
from biflok.conversation import Turn, TurnTrace, conversation_key
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router, RouteResult, RoutingInput
from biflok.routing.live import LiveRouting, RecentTurns, StaticRouting


class FakeConnection:
    def __init__(self, store, settings):
        self.store = store
        self.settings = settings

    async def scalar(self, statement, params=None):
        if "max(id)" in str(statement):
            return max(self.store, default=0)
        if "settings" in str(statement):
            return self.settings.get(params["key"])
        return self.store[params["id"]]


class FakeEngine:
    def __init__(self):
        self.store: dict[int, dict] = {}
        self.settings: dict[str, dict] = {}
        self.queries = 0

    @asynccontextmanager
    async def connect(self):
        self.queries += 1
        yield FakeConnection(self.store, self.settings)


class LiveRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.catalog = Catalog()
        self.engine = FakeEngine()
        self.live = LiveRouting(self.engine, Router(self.catalog), lambda config: None, ttl=60)

    async def test_seed_applies_until_a_revision_is_saved(self):
        revision, router = await self.live.router()
        self.assertEqual(revision, 0)
        self.assertIs(router.catalog.config, self.catalog.config)

    async def test_saved_revision_reaches_live_routing_after_invalidation(self):
        await self.live.router()
        definition = self.catalog.config.model_dump()
        definition["capabilities"]["media"]["keyword_phrases"] = ["crank it"]
        self.engine.store[3] = definition

        cached, _ = await self.live.router()
        self.assertEqual(cached, 0, "the TTL keeps the cached router")
        self.live.invalidate()
        revision, router = await self.live.router()
        self.assertEqual(revision, 3)
        self.assertEqual(router.catalog.config.capabilities["media"].keyword_phrases, ["crank it"])
        self.assertIn("media", router.keyword_hits("crank it"))

    async def test_saved_voice_thresholds_reach_the_live_router(self):
        _, router = await self.live.router()
        self.assertEqual((router.limits.classifier_min_confidence, router.limits.addressed_threshold),
                         (.55, .5))
        self.engine.settings["conversation"] = {"classifier_min_confidence": .8, "addressed_threshold": .7}
        cached, _ = await self.live.router()
        self.assertEqual(cached, 0, "the TTL keeps the cached thresholds too")
        self.assertEqual(router.limits.classifier_min_confidence, .55)
        self.live.invalidate()
        _, raised = await self.live.router()
        self.assertEqual((raised.limits.classifier_min_confidence, raised.limits.addressed_threshold), (.8, .7))

    async def test_bad_revision_keeps_the_previous_router(self):
        self.engine.store[4] = {"experts": {}}
        revision, router = await self.live.router()
        self.assertEqual(revision, 0)
        self.assertIs(router.catalog.config, self.catalog.config)


class RecentTurnTests(unittest.TestCase):
    def test_key_prefers_conversation_then_device(self):
        self.assertEqual(conversation_key(Turn(text="hi", conversation_id="c1")), "biflok:c:c1")
        self.assertEqual(conversation_key(Turn(text="hi", satellite_id="assist.office")), "biflok:d:assist.office")
        self.assertIsNone(conversation_key(Turn(text="hi")))

    def test_remembers_route_and_reply_and_skips_silence(self):
        recent = RecentTurns()
        recent.remember("k", RouteResult(lane="tier1", expert="organize", capabilities=["timers"], reason="keyword"))
        recent.reply("k", "How long should the timer run?")
        recent.remember("quiet", RouteResult(lane="silent", reason="noise"))
        item = recent.get("k")
        self.assertEqual((item.expert, item.capabilities, item.reply),
                         ("organize", ("timers",), "How long should the timer run?"))
        self.assertIsNone(recent.get("quiet"))

    def test_entries_expire_and_are_bounded(self):
        recent = RecentTurns(limit=2, max_age=10)
        for key in "abc":
            recent.remember(key, RouteResult(lane="tier1", expert="chat", reason="keyword"))
        self.assertIsNone(recent.get("a"))
        with patch("biflok.routing.live.monotonic", return_value=10**9):
            self.assertIsNone(recent.get("c"))


class VoiceFollowupTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_answer_to_a_question_inherits_the_previous_expert(self):
        from biflok.routing.engine import RoutingInput
        router = Router(Catalog())
        fresh = await router.route(RoutingInput(
            text="yes", previous_expert="organize", previous_capabilities=["timers"],
            previous_reply="Should I set it for ten minutes?", previous_turn_age_seconds=20,
        ))
        stale = await router.route(RoutingInput(
            text="yes", previous_expert="organize", previous_capabilities=["timers"],
            previous_reply="Should I set it for ten minutes?", previous_turn_age_seconds=600,
        ))
        self.assertEqual((fresh.followup, fresh.expert, fresh.capabilities), ("fresh", "organize", ["timers"]))
        self.assertEqual((stale.lane, stale.reason), ("silent", "stale_followup"))


def messages(turn):
    return [{"role": "system", "content": "Fixture."}, {"role": "user", "content": turn.text}]


class LiveMediaTests(unittest.IsolatedAsyncioTestCase):
    """The live router is told what the room is playing, not only the shadow one."""

    def state(self, playback: dict[str, str]) -> SimpleNamespace:
        self.options: dict = {}

        async def route(request, **options):
            self.options.update(options)
            return RouteResult(lane="tier1", expert="chat", reason="fallback")

        router = Router(Catalog())
        router.route = route
        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (
            object(), {key: EntityState(state=value) for key, value in playback.items()},
        )
        return SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                               live_routing=StaticRouting(router), recent_turns=RecentTurns(),
                               bridge=bridge)

    async def test_the_room_that_is_playing_reaches_the_live_route(self):
        turn = Turn(text="turn it down", satellite_id="assist_satellite.office", bridge_id="fixture")
        silent = await conversation.route_turn(
            turn, self.state({"media_player.living_room_tv": "playing"}), messages(turn), TurnTrace(), None,
        )
        self.assertFalse(silent)
        self.assertEqual(self.options["playback_states"], {"media_player.living_room_tv": "playing"})

    async def test_a_turn_without_a_bridge_reports_nothing_playing(self):
        turn = Turn(text="turn it down", satellite_id="assist_satellite.office")
        await conversation.route_turn(turn, self.state({}), messages(turn), TurnTrace(), None)
        self.assertEqual(self.options["playback_states"], {})
        # routing/ambient.py has not landed, so the media context stays null and unwired.
        self.assertNotIn("media", self.options)


class TurnChannelTests(unittest.IsolatedAsyncioTestCase):
    """Only a satellite is a voice turn; a phone companion types like any other caller."""

    async def trace(self, turn) -> TurnTrace:
        state = SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                                live_routing=StaticRouting(Router(Catalog())),
                                recent_turns=RecentTurns(), bridge=BridgeCache())
        trace = TurnTrace(True)
        await conversation.route_turn(turn, state, messages(turn), trace, None)
        return trace

    @staticmethod
    def lane(trace: TurnTrace) -> str:
        return next(item for item in trace.diagnostics if item["stage"] == "route.conversation")["lane"]

    async def test_a_phone_companion_turn_is_not_noise_gated(self):
        self.assertNotEqual(self.lane(await self.trace(Turn(text="banana", device_id="phone-hugo"))), "silent")

    async def test_the_same_words_at_a_satellite_are_gated(self):
        self.assertEqual(self.lane(await self.trace(Turn(text="banana", satellite_id="assist_satellite.office"))),
                         "silent")


class RouteTimeoutTests(unittest.IsolatedAsyncioTestCase):
    """A route that runs out of time decides nothing: an unaddressed voice turn goes quiet."""

    def state(self) -> SimpleNamespace:
        async def route(request, **options):
            raise TimeoutError

        router = Router(Catalog())
        router.route = route
        return SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                               live_routing=StaticRouting(router), recent_turns=RecentTurns(),
                               bridge=BridgeCache())

    async def silent(self, text: str) -> bool:
        turn = Turn(text=text, satellite_id="assist_satellite.office")
        return await conversation.route_turn(turn, self.state(), messages(turn), TurnTrace(), None)

    async def test_a_voice_turn_nobody_addressed_goes_silent_when_the_route_times_out(self):
        self.assertTrue(await self.silent("Under or they're gonna get healed?"))

    async def test_a_voice_turn_that_named_the_assistant_still_gets_an_answer(self):
        self.assertFalse(await self.silent("Mycroft, what's the weather like?"))


class SignalDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    """Every voice turn records what the gate read and what the router made of it."""

    def state(self, playback: dict[str, str]) -> SimpleNamespace:
        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (
            object(), {key: EntityState(state=value) for key, value in playback.items()},
        )
        return SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                               live_routing=StaticRouting(Router(Catalog())),
                               recent_turns=RecentTurns(), bridge=bridge)

    async def test_a_voice_turn_records_the_signals_and_the_verdict(self):
        turn = Turn(text="Under or they're gonna get healed?", satellite_id="assist_satellite.living_room",
                    bridge_id="fixture")
        trace = TurnTrace(True)
        await conversation.route_turn(turn, self.state({"media_player.living_room_tv": "playing"}),
                                      messages(turn), trace, None)
        signals = next(item for item in trace.diagnostics if item["stage"] == "route.signals")
        self.assertEqual((signals["addressed"], signals["media_active"], signals["has_question_mark"]),
                         (False, True, True))
        verdict = next(item for item in trace.diagnostics if item["stage"] == "route.conversation")
        self.assertIn("lane", verdict)
        self.assertIn("addressed_to_assistant", verdict)

    async def test_a_typed_turn_records_no_gate_signals(self):
        turn = Turn(text="Under or they're gonna get healed?", device_id="phone-hugo")
        trace = TurnTrace(True)
        await conversation.route_turn(turn, self.state({}), messages(turn), trace, None)
        self.assertNotIn("route.signals", [item["stage"] for item in trace.diagnostics])


class ReopenedWindowTests(unittest.IsolatedAsyncioTestCase):
    """A window the assistant reopened after a question belongs to that answer."""

    async def route(self, text: str, question: str = "Which room did you mean?", age: float = 10):
        return await Router(Catalog()).route(RoutingInput(
            text=text, voice=True, previous_reply=question, previous_turn_age_seconds=age,
        ))

    async def test_chatter_in_the_window_goes_silent(self):
        result = await self.route("Under or they're gonna get healed")
        self.assertEqual((result.lane, result.reason), ("silent", "offtopic_followup"))

    async def test_a_follow_up_that_names_what_was_asked_stays(self):
        result = await self.route("set it to ten minutes", "What should I set the timer to?")
        self.assertEqual(result.lane, "tier1")

    async def test_a_request_of_its_own_stays(self):
        self.assertNotEqual((await self.route("turn off the light")).lane, "silent")

    async def test_a_window_that_has_closed_is_not_gated_for_it(self):
        result = await self.route("Under or they're gonna get healed", age=900)
        self.assertNotEqual(result.reason, "offtopic_followup")


class SpeakingOverTelevisionTests(unittest.IsolatedAsyncioTestCase):
    """A guess at a voice in a room with the television on is no evidence of who speaks."""

    def state(self, playback: str) -> SimpleNamespace:
        self.request = None

        async def route(request, **options):
            self.request = request
            return RouteResult(lane="tier1", expert="chat", reason="fallback")

        router = Router(Catalog())
        router.route = route
        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (
            object(), {"media_player.living_room_tv": EntityState(state=playback)},
        )
        return SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                               live_routing=StaticRouting(router), recent_turns=RecentTurns(),
                               bridge=bridge)

    async def speaker(self, playback: str, status: str) -> str | None:
        turn = Turn(text="Is it raining?", satellite_id="assist_satellite.living_room", bridge_id="fixture",
                    speaker={"status": status, "id": "lena"})
        await conversation.route_turn(turn, self.state(playback), messages(turn), TurnTrace(), None)
        return self.request.speaker_status

    async def test_a_probable_voice_over_the_television_is_nobody(self):
        self.assertEqual(await self.speaker("playing", "probable"), "unknown")

    async def test_a_recognised_voice_over_the_television_is_still_that_person(self):
        self.assertEqual(await self.speaker("playing", "recognized"), "recognized")

    async def test_a_probable_voice_in_a_quiet_room_is_that_person(self):
        self.assertEqual(await self.speaker("idle", "probable"), "probable")


SATELLITE = "assist_satellite.home_assistant_voice_09ecd1_assist_satellite"
REPLY_1431 = ("The top pick is Assetto Corsa — the modding scene and first-person cockpits make it the "
              "classic VR racer, with Automobilista two and Dirt Rally two point zero as strong alternatives "
              "depending on whether you want circuits or rally dirt.")
REPLY_1435 = ("Yes — Dirt Rally 2.0 is on Steam and has proper SteamVR support, so it drops straight into "
              "your headset with a full cockpit view.")


def household_turn(text: str) -> Turn:
    from biflok.identity import Principal

    turn = Turn(text=text, satellite_id=SATELLITE, area_id="living_room", conversation_id="01MA58CENVV6NR533KJAN0WGD0")
    turn._principal = Principal(None, "household", "satellite", ("no mapped identity",), shared=True)
    return turn


class HouseholdMemoryTests(unittest.IsolatedAsyncioTestCase):
    """A household satellite nobody is recognised at remembers what it just said."""

    def test_a_household_satellite_has_a_conversation_key(self):
        from biflok.identity import Principal

        turn = household_turn("What if I want rally dirt?")
        self.assertEqual(conversation_key(turn), "biflok:c:01MA58CENVV6NR533KJAN0WGD0")
        bare = Turn(text="hi", satellite_id=SATELLITE)
        bare._principal = turn._principal
        self.assertEqual(conversation_key(bare), f"biflok:d:{SATELLITE}")
        # A recognised voice at the same satellite keeps a conversation of its own.
        known = turn.model_copy()
        known._principal = Principal("hugo", "recognized", "speaker_id", kind="adult", shared=True)
        self.assertNotEqual(conversation_key(known), conversation_key(turn))
        # A group chat without a person stays unkeyed.
        room = Turn(text="hi", conversation_id="!room:matrix")
        room._principal = Principal(None, "verified", "matrix", shared=True)
        self.assertIsNone(conversation_key(room))

    def state(self, classify) -> SimpleNamespace:
        return SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                               live_routing=StaticRouting(Router(Catalog(), classifier=classify)),
                               recent_turns=RecentTurns(), bridge=BridgeCache())

    @staticmethod
    def found(trace: TurnTrace, stage: str) -> dict:
        return next(item for item in trace.diagnostics if item["stage"] == stage)

    async def answered(self, state, text: str, reply: str) -> None:
        turn = household_turn(text)
        self.assertFalse(await conversation.route_turn(turn, state, messages(turn), TurnTrace(True), None))
        state.recent_turns.reply(conversation_key(turn), reply)

    def age(self, state, seconds: float) -> None:
        from dataclasses import replace

        key = conversation_key(household_turn("x"))
        state.recent_turns.items[key] = replace(state.recent_turns.items[key],
                                                at=state.recent_turns.items[key].at - seconds)

    async def test_turns_1432_and_1433_the_room_follows_up_and_repeats_itself(self):
        from biflok.routing.engine import ModelRoute

        verdicts = {"what is a good, uh, car driving vr game?": ModelRoute(
            expert="research", capabilities=["research"], confidence=.9, reason="request")}
        contexts = []

        async def classify(text, hints, context):
            contexts.append(context)
            return verdicts.get(text, ModelRoute(expert="research", capabilities=["research"], confidence=.8,
                                                 ignore=True, reason="followup"))

        state = self.state(classify)
        await self.answered(state, "What is a good, uh, car driving VR game?", REPLY_1431)
        self.age(state, 26)
        trace = TurnTrace(True)
        turn = household_turn("What if I want rally dirt?")
        self.assertFalse(await conversation.route_turn(turn, state, messages(turn), trace, None))
        signals = self.found(trace, "route.signals")
        self.assertIsNotNone(signals["seconds_since_reply"])
        self.assertTrue(signals["continues_reply"])
        self.assertEqual(contexts[-1].previous_expert, "research")
        # The same words nine seconds later are somebody trying to be heard.
        trace = TurnTrace(True)
        self.assertFalse(await conversation.route_turn(turn, state, messages(turn), trace, None))
        self.assertTrue(self.found(trace, "route.signals")["addressed"])

    async def test_turn_1436_a_remark_on_the_reply_survives_a_missing_classifier(self):
        async def unavailable(*_):
            return None

        state = self.state(unavailable)
        await self.answered(state, "Can I play Dirt Rally 2.0 on my VR headset from Steam?", REPLY_1435)
        self.age(state, 127)
        turn = household_turn("Dirt Rally 2.0 is not Steam Frame compatible.")
        trace = TurnTrace(True)
        self.assertFalse(await conversation.route_turn(turn, state, messages(turn), trace, None))
        self.assertEqual(self.found(trace, "route.conversation")["reason"], "reply_topic")
        # Ten minutes on it is the room again, and the missing classifier leaves it silent.
        self.age(state, 600 - 127)
        state.recent_turns.words.clear()  # not a repeat: the room said it once, ten minutes on
        self.assertTrue(await conversation.route_turn(turn, state, messages(turn), TurnTrace(True), None))


class DeviceCommandRouteTests(unittest.IsolatedAsyncioTestCase):
    """Turn 2169: a device command the house lookup read is the home expert's, not a guess."""

    async def test_a_parsed_device_command_skips_the_classifier(self):
        from biflok import home_control

        asked = []

        async def classify(*args):
            asked.append(args)
            return None

        from biflok.identity import Principal

        state = SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                                live_routing=StaticRouting(Router(Catalog(), classifier=classify)),
                                recent_turns=RecentTurns(), bridge=BridgeCache())
        unresolved = home_control.Unresolved("No light named kids room ceiling was found.")
        # A person the room recognised, and a typed turn, are plainly meant for us.
        recognised = household_turn("Turn off the kids room ceiling though")
        recognised._principal = Principal("hugo", "recognized", "speaker_id", kind="adult", shared=True)
        typed = Turn(text="Turn off the kids room ceiling though", conversation_id="console-1")
        typed._principal = Principal("hugo", "verified", "console_user", kind="adult")
        for turn in (recognised, typed):
            trace = TurnTrace(True)
            self.assertFalse(await conversation.route_turn(turn, state, messages(turn), trace, unresolved))
            self.assertEqual(asked, [])
            self.assertTrue(trace.device_command)
            self.assertEqual((trace.route.expert, trace.route.reason, trace.route.capabilities),
                             ("home", "device_command", ["lights"]))
            self.assertFalse(conversation.unsure_route(trace))

    async def test_an_unaddressed_or_referred_command_still_goes_through_the_router(self):
        from biflok import home_control
        from biflok.identity import Principal
        from biflok.routing.engine import ModelRoute

        asked = []

        async def classify(text, *args):
            asked.append(text)
            return ModelRoute(expert="home", capabilities=["lights"], confidence=.9, ignore=True,
                              reason="overheard_media")

        state = SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                                live_routing=StaticRouting(Router(Catalog(), classifier=classify)),
                                recent_turns=RecentTurns(), bridge=BridgeCache())
        # TV audio: "Turn off the light!" nobody in the room addressed to us.
        turn = household_turn("Turn off the light!")
        trace = TurnTrace(True)
        await conversation.route_turn(turn, state, messages(turn), trace,
                                      home_control.Unresolved("More than one light matches."))
        # The router decides it (deterministically or with the classifier), never device_command.
        self.assertNotEqual(trace.route.reason, "device_command")
        self.assertFalse(trace.device_command)
        # A command read out of an earlier line is no reason to skip the gates, even typed.
        typed = Turn(text="turn it off", conversation_id="console-1")
        typed._principal = Principal("hugo", "verified", "console_user", kind="adult")
        trace = TurnTrace(True)
        await conversation.route_turn(typed, state, messages(typed), trace, home_control.Unresolved(
            "No light named play some jazz was found.", referred=True))
        self.assertNotEqual(trace.route.reason, "device_command")
        self.assertFalse(trace.device_command)

    async def test_a_house_command_route_marks_the_turn(self):
        async def unavailable(*_):
            return None

        state = SimpleNamespace(settings=SimpleNamespace(conversation_routing=True),
                                live_routing=StaticRouting(Router(Catalog(), classifier=unavailable)),
                                recent_turns=RecentTurns(), bridge=BridgeCache())
        turn = household_turn("Please turn it off then.")
        trace = TurnTrace(True)
        self.assertFalse(await conversation.route_turn(turn, state, messages(turn), trace, None))
        self.assertEqual((trace.route.expert, trace.route.reason), ("home", "house_command"))
        self.assertTrue(trace.device_command)
        self.assertFalse(conversation.unsure_route(trace))
