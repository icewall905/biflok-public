"""Replay protected routing boundaries without any assistant or device calls."""

import asyncio
import json
import os
import pathlib
import re
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from biflok.config import Backend, Settings
from biflok.routing.catalog import (
    CATCHPHRASE_PHRASES, NAME_ALIASES, NOT_FOR_ME_PHRASES, REACTION_WORDS, STANDALONE_WORDS,
    CapabilityConfig, Catalog, ExpertConfig, GateWordLists, NameAlias, RoutingConfig,
)
from biflok.routing.classifier import build_classifier
from biflok.routing.engine import ModelRoute, RouteLimits, Router, RoutingInput, intake


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_nearest_neighbor_can_route_without_keywords(self):
        async def semantic(_):
            return {"media": .72, "weather": .15}

        result = await Router(Catalog(), semantic).route(RoutingInput(text="Put something jazzy on"))
        self.assertEqual((result.lane, result.expert, result.reason), ("tier1", "media", "semantic"))

    async def test_the_margin_is_the_lead_over_the_next_expert_not_a_constant(self):
        router = Router(Catalog())
        keyword = await router.route(RoutingInput(text="Is it raining outside?"))
        self.assertEqual((keyword.reason, keyword.margin), ("keyword", .82))
        fallback = await router.route(RoutingInput(text="Tell me a story", voice=False))
        self.assertEqual((fallback.reason, fallback.margin), ("fallback", None))
        two = await router.route(RoutingInput(text="What is the thermostat reading and what is the weather?"))
        self.assertEqual((two.reason, two.margin), ("keyword", 0.0))

    async def test_unaddressed_voice_checks_for_background_speech_after_semantic_match(self):
        async def semantic(_):
            return {"chitchat": .76}

        calls = []

        async def classify(text, *_):
            calls.append(text)
            return ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.9, ignore=True)

        router = Router(Catalog(), semantic=semantic, classifier=classify)
        voice = await router.route(RoutingInput(text="That was so good"))
        typed = await router.route(RoutingInput(text="That was so good", voice=False))
        addressed = await router.route(RoutingInput(text="Mycroft, that was so good"))
        self.assertEqual((voice.lane, voice.reason), ("silent", "classifier_ignore"))
        self.assertEqual((typed.lane, addressed.lane), ("tier1", "tier1"))
        self.assertEqual(calls, ["that was so good"])

    async def test_turn_993_a_word_that_names_a_song_is_not_a_media_request(self):
        router = Router(Catalog())
        for text in ("What is a swan song?", "What does swan song mean?"):
            result = await router.route(RoutingInput(text=text, voice=False))
            self.assertNotEqual(result.expert, "media", text)
        for text in ("Play a song", "What is a good song for running?", "What's the volume?"):
            result = await router.route(RoutingInput(text=text, voice=False))
            self.assertIn("media", result.capabilities, text)

    async def test_turn_903_someone_checking_the_assistant_is_answered(self):
        async def classify(*_):
            return ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.9, ignore=True,
                              reason="greeting")

        router = Router(Catalog(), classifier=classify)
        for text in ("This is just me saying hi. Please confirm you're working.", "Are you there?",
                     "Can you hear me?"):
            result = await router.route(RoutingInput(text=text, satellite_id="assist_satellite.office"))
            self.assertNotEqual(result.lane, "silent", text)
        chatter = await router.route(RoutingInput(text="Thank you.", satellite_id="assist_satellite.office"))
        self.assertEqual(chatter.lane, "silent")

    async def test_classification_merges_decisive_keywords(self):
        def respond(request):
            self.assertIn(b'"json_schema"', request.content)
            self.assertIn(b'"strict":true', request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"media","capabilities":["media"],"confidence":0.8,"room":null,"ignore":false}'
            }}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            result = await Router(Catalog(), classifier=classify).route(
                RoutingInput(text="What's on the calendar and what songs are in the playlist?")
            )
        self.assertEqual((result.lane, result.expert), ("tier2", "media"))
        self.assertEqual(result.capabilities, ["calendar", "media"])

    async def test_classifier_cannot_swallow_decisive_keyword(self):
        async def classify(*_):
            return ModelRoute(expert="generalist", capabilities=[], confidence=.9, ignore=True)

        result = await Router(Catalog(), classifier=classify).route(
            RoutingInput(text="What's on the calendar and what songs are in the playlist?")
        )
        self.assertEqual(result.lane, "tier1")
        self.assertEqual(result.classifier, "rescued")
        self.assertEqual(set(result.capabilities), {"calendar", "media"})

    async def test_background_topic_does_not_override_silence(self):
        classify = AsyncMock(return_value=ModelRoute(
            expert="home", capabilities=["climate"], confidence=.9, ignore=True,
        ))
        router = Router(Catalog(), classifier=classify)
        observation = await router.route(RoutingInput(text="The thermostat was on earlier"))
        self.assertEqual((observation.lane, observation.reason), ("silent", "classifier_ignore"))
        self.assertIn("climate", classify.await_args.args[1])
        addressed = await router.route(RoutingInput(text="Mycroft, the thermostat was on earlier"))
        self.assertEqual(addressed.expert, "home")

    async def test_chat_classification_requires_intent_only_in_voice_mode(self):
        async def classify(*_):
            return ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.9)

        router = Router(Catalog(), classifier=classify)
        utterance = "That was quite a surprise"
        self.assertEqual((await router.route(RoutingInput(text=utterance))).lane, "silent")
        typed = await router.route(RoutingInput(text=utterance, voice=False))
        question = await router.route(RoutingInput(text="Can you tell me a joke"))
        self.assertEqual((typed.expert, question.expert), ("chat", "chat"))

    async def test_an_unavailable_classifier_leaves_an_unaddressed_voice_turn_silent(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[]))) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            router = Router(Catalog(), classifier=classify)
            voice = await router.route(RoutingInput(text="It was gone, so it was he."))
            typed = await router.route(RoutingInput(text="It was gone, so it was he.", voice=False))
            asked = await router.route(RoutingInput(text="Mycroft, what do you think about it?"))
        self.assertEqual((voice.lane, voice.reason, voice.classifier),
                         ("silent", "classifier_unavailable", "unavailable"))
        self.assertEqual((typed.lane, typed.expert), ("tier1", "generalist"))
        self.assertEqual(asked.lane, "tier1")

    async def test_a_late_classifier_never_silences_a_question_in_a_quiet_room(self):
        async def classify(*_):
            raise TimeoutError

        router = Router(Catalog(), classifier=classify)
        for text in ("And tomorrow?", "Anything else?", "Another one.", "What are Danish coins made from?",
                     "In horsepower terms, what would BHP stand for?", "Uh, how much is 10% of 2500?",
                     "If it is four twenty now, what time is it in New York?", "How was that funny?"):
            with self.subTest(text=text):
                self.assertEqual((await router.route(RoutingInput(text=text))).lane, "tier1")
                playing = await router.route(RoutingInput(text=text), playback_states={"media_player.tv": "playing"})
                window = await router.route(RoutingInput(text=text, unprompted=True))
                if text in ("And tomorrow?", "Another one."):
                    self.assertEqual((playing.lane, window.lane), ("silent", "silent"))
        for text in ("Letitia Gore herself.", "To him.", "And then he went home.", "It will choke you."):
            with self.subTest(text=text):
                self.assertEqual((await router.route(RoutingInput(text=text))).lane, "silent")

    async def test_a_classifier_that_runs_out_of_time_leaves_the_turn_silent(self):
        async def classify(*_):
            raise TimeoutError

        router = Router(Catalog(), classifier=classify)
        silent = await router.route(RoutingInput(text="It was gone, so it was he."))
        self.assertEqual((silent.lane, silent.reason, silent.classifier),
                         ("silent", "classifier_unavailable", "timeout"))
        command = await router.route(RoutingInput(text="Turn the lights off"))
        self.assertEqual((command.lane, command.expert), ("tier1", "home"))

    async def test_brightness_requires_a_known_target(self):
        catalog = Catalog()
        catalog.areas["hall"] = "light.fixture"
        result = await Router(catalog).route(RoutingInput(text="Dim the lights to 45 percent", area="hall"))
        self.assertIsNotNone(result.candidate)
        self.assertEqual(result.candidate.target, "light.fixture")
        self.assertEqual(result.candidate.parameters, {"percent": 45})
        unknown = await Router(catalog).route(RoutingInput(text="Dim the lights to 45 percent"))
        self.assertIsNone(unknown.candidate)

    async def test_revision_keeps_keyword_and_classifier_catalogs_in_sync(self):
        baseline = Catalog()
        config = baseline.config.model_copy(deep=True)
        config.experts["archives"] = ExpertConfig(description="Find archived material", max_iterations=4)
        config.capabilities["archive_search"] = CapabilityConfig(
            expert="archives", keyword_phrases=["archive (print)"], examples=["Find an old issue"],
        )
        catalog = baseline.with_config(config)
        direct = await Router(catalog).route(RoutingInput(text="Find the archive (print)"))
        self.assertEqual(direct.expert, "archives")
        for current in (baseline, catalog):
            untouched = await Router(current).route(RoutingInput(text="Find the archive print"))
            self.assertNotIn("archive_search", untouched.capabilities)

        def respond(request):
            payload = json.loads(request.content)
            schema = payload["response_format"]["json_schema"]["schema"]["properties"]
            self.assertIn("archives", schema["expert"]["enum"])
            self.assertIn("archive_search", schema["capabilities"]["items"]["enum"])
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"archives","capabilities":["archive_search"],"confidence":0.8,"room":null,"ignore":false}'
            }}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"), config)
            result = await Router(catalog, classifier=classify).route(RoutingInput(text="Find an old issue"))
        self.assertEqual((result.lane, result.expert, result.capabilities), ("tier2", "archives", ["archive_search"]))
        config.experts.pop("archives")
        with self.assertRaisesRegex(ValueError, "existing expert"):
            RoutingConfig.model_validate(config.model_dump())

    async def test_whole_house_script_requires_whole_house_scope(self):
        catalog = Catalog()
        catalog.scripts = [(re.compile(r"maximum brightness"), "script.all_lights_max_brightness", "turn_on", False)]
        catalog.entities["desk lamp"] = "light.fixture"
        router = Router(catalog)
        for text in ("Maximum brightness", "Set all lights in the bathroom to maximum brightness",
                     "Set all lights except one to maximum brightness",
                     "I set all the lights to maximum brightness",
                     "Set all lights and the desk lamp to maximum brightness"):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text))
                self.assertIsNone(result.candidate)
        result = await router.route(RoutingInput(text="Set all lights to maximum brightness"))
        self.assertEqual(result.candidate.target, "script.all_lights_max_brightness")

    async def test_device_targets_resolve_with_exact_aliases_and_room_fallback(self):
        catalog = Catalog()
        catalog.areas = {"office": "light.office", "hallway": "light.hall"}
        catalog.room_aliases = {"study": "office"}
        catalog.entities = {"desk lamp": "light.desk", "hall fan": "fan.hall", "vacuum": "vacuum.fixture"}
        router = Router(catalog)
        for text, operation, target, parameters in (
            ("Turn the lights off", "light.turn_off", "light.hall", {}),
            ("Could you switch off the lights in the study, please?", "light.turn_off", "light.office", {}),
            ("Dim the desk lamp to forty percent", "light.brightness", "light.desk", {"percent": 40}),
            ("Stop the hall fan", "fan.turn_off", "fan.hall", {}),
            ("Turn the vacuum off", "vacuum.return_to_base", "vacuum.fixture", {}),
            ("Stop the vacuum", "vacuum.stop", "vacuum.fixture", {}),
            ("Clean the house", "vacuum.start", "vacuum.fixture", {}),
        ):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, area="hallway"))
                self.assertEqual((result.candidate.operation, result.candidate.target, result.candidate.parameters),
                                 (operation, target, parameters))
        for text in ("Turn off the missing lamp", "I asked her to turn off the desk lamp",
                     "Turn off the desk lamp and start the vacuum", "Turn off the TV in the study"):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, area="hallway"))
                self.assertIsNone(result.candidate)

    async def test_media_uses_named_rooms_and_configured_players_only(self):
        catalog = Catalog()
        catalog.speakers = {"living_room": "media_player.front", "office": "media_player.study"}
        catalog.room_aliases = {"study": "office"}
        catalog.group_player = "media_player.group"
        catalog.cinema_player = "media_player.cinema"
        router = Router(catalog)
        states = {
            "media_player.front": "idle", "media_player.study": "playing",
            "media_player.group": "playing", "media_player.unconfigured": "playing",
        }
        cases = (
            ("Pause", states, "media.pause", "media_player.group", {}),
            ("Pause in the study", states, "media.pause", "media_player.study", {}),
            ("Pause in the study", {"media_player.group": "playing"}, "media.pause", None, {}),
            ("Pause everywhere", None, "media.pause", "media_player.group", {}),
            ("Skip to the next track", None, "media.next", "media_player.front", {}),
            ("Play the album Blue", states, None, None, None),
            ("I wondered if we should go back", states, None, None, None),
            ("Pause the movie", {"media_player.cinema": "paused"}, "media.pause", "media_player.cinema", {}),
            ("Pause the movie in the study", states, "media.pause", None, {}),
            ("Pause the music", {"media_player.cinema": "playing"}, "media.pause", None, {}),
            ("Set the volume to thirty-five percent in the study", states, "media.volume_set",
             "media_player.study", {"level": .35}),
            ("Unmute in the study", states, "media.mute", "media_player.study", {"muted": False}),
            ("Unmute", {"media_player.unconfigured": "playing"}, "media.mute", None, {"muted": False}),
            ("Volume at 101 percent", states, None, None, None),
        )
        for text, snapshot, operation, target, parameters in cases:
            with self.subTest(text=text, snapshot=snapshot):
                result = await router.route(RoutingInput(text=text), playback_states=snapshot)
                if operation is None:
                    self.assertIsNone(result.candidate)
                else:
                    self.assertEqual((result.candidate.operation, result.candidate.target, result.candidate.parameters),
                                     (operation, target, parameters))

    async def test_door_requests_are_terminal_when_identity_cannot_be_verified(self):
        async def classify(*_):
            self.fail("A protected door request reached the classifier")

        catalog = Catalog()
        catalog.people = {"fixture-one": "one", "fixture-two": "two"}
        catalog.door_people = frozenset({"one"})
        catalog.door_targets = {"unlock": "script.fixture_unlock"}
        router = Router(catalog, classifier=classify)
        request = RoutingInput(text="Could you please unlock the front door?", user_id="fixture-one")
        for principal in (None, "fixture-two", "unknown"):
            result = await router.route(request, trusted_user_id=principal)
            self.assertEqual(result.reason, "identity_required")
            self.assertIsNone(result.candidate)
        result = await router.route(request, trusted_user_id="fixture-one")
        self.assertEqual(result.candidate.target, "script.fixture_unlock")
        repeated_space = await router.route(RoutingInput(text="Unlock  the   front door, please"))
        self.assertEqual(repeated_space.reason, "identity_required")
        self.assertIsNone(repeated_space.candidate)
        for text in ("Unlock the garage door", "Unlock the front door and turn on the lights"):
            result = await router.route(RoutingInput(text=text), trusted_user_id="fixture-one")
            self.assertEqual(result.reason, "target_unresolved")
            self.assertIsNone(result.candidate)

    async def test_personal_drafts_preserve_text_and_target_only_the_resolved_person(self):
        catalog = Catalog()
        catalog.people = {"fixture-id": "owner"}
        catalog.notebooks = {"owner": "fixture"}
        catalog.recipients = {"alex": "alex"}
        router = Router(catalog)
        note = RoutingInput(text="Hey Mycroft, Idea: What if NASA called?", user_id="fixture-id")
        result = await router.route(note)
        self.assertEqual(result.reason, "identity_required")
        result = await router.route(note, trusted_user_id="fixture-id")
        self.assertEqual(result.candidate.target, "ideas.fixture")
        self.assertEqual(result.candidate.parameters, {"text": "What if NASA called?"})
        message = await router.route(RoutingInput(text="Text Alex. NASA called."))
        self.assertEqual(message.candidate.target, "person.alex")
        self.assertEqual(message.candidate.parameters, {"text": "NASA called."})
        retracted = await router.route(RoutingInput(text="Text Alex: NASA called. Actually, never mind."))
        self.assertIsNone(retracted.candidate)
        self.assertEqual(retracted.reason, "message_retracted")
        ordinary = await router.route(RoutingInput(text="Tell me a story"))
        self.assertIsNone(ordinary.candidate)
        self.assertNotEqual(ordinary.reason, "target_unresolved")


class ClassifierLogReplayTests(unittest.IsolatedAsyncioTestCase):
    """The lines from the December logs, against a classifier that is unsure of them."""

    @staticmethod
    def router(verdict: ModelRoute) -> Router:
        async def classify(*_):
            return verdict

        return Router(Catalog(), classifier=classify)

    async def test_turn_440_is_silent_even_though_the_classifier_is_unsure(self):
        # The television, transcribed with a question mark, and a classifier that leans
        # towards ignoring it without being sure.
        router = self.router(ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.4, ignore=True,
                                        addressed_to_assistant=.2, reason="overheard_media"))
        result = await router.route(RoutingInput(
            text="Under or they're gonna get healed?", speaker_status="probable",
            playback_states={"media_player.tv": "playing"}))
        self.assertEqual((result.lane, result.reason, result.classifier_reason),
                         ("silent", "classifier_ignore_low", "overheard_media"))

    async def test_an_unsure_ignore_still_answers_the_household(self):
        # The same unsure classifier, but the words are a command from a known speaker.
        router = self.router(ModelRoute(expert="home", capabilities=["lights"], confidence=.4, ignore=True))
        for text in ("Set the kitchen to maximum brightness.", "Skip this track."):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, speaker_status="recognized"))
                self.assertNotEqual(result.lane, "silent", result.reason)


class GateWordListsTests(unittest.IsolatedAsyncioTestCase):
    """The words the gate reads belong to the routing revision; the defaults stay in the catalog."""

    @staticmethod
    def configured(**words) -> Catalog:
        catalog = Catalog()
        return catalog.with_config(catalog.config.model_copy(update={"words": GateWordLists(**words)}))

    @staticmethod
    def read(catalog: Catalog, text: str):
        from biflok.routing.gate import signals

        request = RoutingInput(text=text)
        return signals(request, intake(request, catalog), "none", catalog)

    async def test_a_saved_revision_extends_the_word_lists(self):
        catalog = self.configured(standalone=["kerfuffle"], reactions=["blimey"], not_for_me=["shove off"],
                                  catchphrases=["this episode is sponsored by"],
                                  aliases=[NameAlias(heard="hendrix", spoken="hugo")])
        router = Router(catalog)
        self.assertNotEqual((await router.route(RoutingInput(text="kerfuffle"))).reason, "isolated_word")
        self.assertEqual((await router.route(RoutingInput(text="blimey"))).reason, "reaction")
        self.assertEqual((await router.route(RoutingInput(text="shove off"))).reason, "not_for_me")
        self.assertTrue(self.read(catalog, "this episode is sponsored by our host").media_catchphrase)
        self.assertEqual(intake(RoutingInput(text="Hendrix is home"), catalog).text, "hugo is home")

    async def test_one_saved_word_still_matches_every_built_in_word(self):
        catalog = self.configured(standalone=["kerfuffle"], reactions=["blimey"], not_for_me=["shove off"],
                                  catchphrases=["this episode is sponsored by"],
                                  aliases=[NameAlias(heard="hendrix", spoken="hugo")])
        router = Router(catalog)
        self.assertNotEqual((await router.route(RoutingInput(text="Pause"))).reason, "isolated_word")
        self.assertEqual((await router.route(RoutingInput(text="Never mind"))).reason, "not_for_me")
        self.assertEqual((await router.route(RoutingInput(text="Wow"))).reason, "reaction")
        self.assertTrue(self.read(catalog, "Previously on The Crown").media_catchphrase)
        self.assertEqual(intake(RoutingInput(text="Lord Hugo said so"), catalog).text, "hugo said so")

    def test_a_revision_saved_before_the_word_lists_keeps_the_built_in_ones(self):
        catalog = Catalog()
        stored = catalog.config.model_dump()
        stored.pop("words")
        revision = RoutingConfig.model_validate(stored)
        self.assertEqual(revision.words, GateWordLists())
        configured = catalog.with_config(revision)
        self.assertIs(configured.standalone, catalog.standalone)
        for current, text in ((configured.standalone, "pause"), (configured.not_for_me, "never mind"),
                              (configured.catchphrases, "previously on the crown")):
            with self.subTest(text=text):
                self.assertTrue(current.match(text))
        self.assertTrue(configured.exclamations.match("wow"))
        self.assertEqual(intake(RoutingInput(text="Hugo"), configured).text, "hugo")

    def test_the_word_lists_round_trip_through_a_saved_revision(self):
        catalog = Catalog()
        edited = catalog.config.model_copy(update={"words": GateWordLists(
            standalone=["kerfuffle"], catchphrases=["brought to you by our friends at"],
            aliases=[NameAlias(heard="hendrix", spoken="hugo")])})
        stored = json.loads(json.dumps(edited.model_dump(mode="json")))
        self.assertEqual(RoutingConfig.model_validate(stored).words, edited.words)
        self.assertEqual(stored["words"]["standalone"], ["kerfuffle"])
        self.assertEqual(stored["words"]["reactions"], [])
        self.assertEqual(stored["words"]["aliases"], [{"heard": "hendrix", "spoken": "hugo"}])


class PunctuationTests(unittest.IsolatedAsyncioTestCase):
    """A question mark is the transcription's guess, so it never routes a turn on its own."""

    async def test_the_same_words_route_the_same_way_with_and_without_a_question_mark(self):
        async def classify(*_):
            return ModelRoute(expert="home", capabilities=["climate"], confidence=.8, ignore=True)

        router = Router(Catalog(), classifier=classify)
        for line in ("Oh, there's a guy on the stairs", "The thermostat was on earlier",
                     "and then we went back"):
            with self.subTest(line=line):
                asked = await router.route(RoutingInput(text=f"{line}?"))
                plain = await router.route(RoutingInput(text=line))
                self.assertEqual((asked.lane, asked.reason), (plain.lane, plain.reason))
                self.assertEqual(asked.lane, "silent")

    async def test_a_request_does_not_need_its_question_mark(self):
        router = Router(Catalog())
        for line in ("Is it raining outside", "How do I uncrystallize my honey"):
            with self.subTest(line=line):
                asked = await router.route(RoutingInput(text=f"{line}?"))
                plain = await router.route(RoutingInput(text=line))
                self.assertEqual((asked.lane, asked.expert), (plain.lane, plain.expert))
                self.assertNotEqual(asked.lane, "silent")


class NameAliasTests(unittest.TestCase):
    """The names the transcription mangles, and what the household actually says."""

    def test_a_mangled_name_comes_out_as_the_person_it_named(self):
        from biflok.routing.engine import intake

        catalog = Catalog()
        for spoken, corrected in (("Hey Mycroft, is Hugo home", "is hugo home"),
                                  ("Lord Hugo, are you there?", "hugo, are you there?"),
                                  ("Hugo's lamp is on", "hugo's lamp is on"),
                                  ("Hugo said so", "hugo said so")):
            with self.subTest(spoken=spoken):
                self.assertEqual(intake(RoutingInput(text=spoken), catalog).text, corrected)

    def test_a_saved_seed_extends_the_names_rather_than_replacing_them(self):
        import tempfile

        from biflok.routing.engine import intake

        seed = {
            "version": 1,
            "experts": {},
            "intake_bob": {"WAKE_RE": {"pattern": "^bob\\b", "flags": "i"}},
            "intake": {
                "WAKE_RE": {"pattern": "^mycroft\\b", "flags": "i"},
                "STANDALONE": {"pattern": "^(?:play)$", "flags": "i"},
                "PERSON_BY_ID": {},
                "aliasCorrections": [[{"pattern": "\\baminna\\b", "flags": "gi"}, "amina"]],
            },
            "followup": {"acknowledgements": {"pattern": "^(?:yes)$", "flags": "i"},
                         "quantityTokens": {"pattern": "^(?:\\d+)$", "flags": "i"},
                         "challenge": {"pattern": "^(?:really)$", "flags": "i"}},
            "followup_windows": {"short_reply_seconds": 120, "challenge_seconds": 300},
            "fast": {"entityAliases": {}, "areaLightMap": {}, "speakerRoomAliases": {},
                     "scriptOverrides": []},
            "route": {"KW": []},
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(seed, handle)
        catalog = Catalog(pathlib.Path(handle.name))
        normalized = intake(RoutingInput(text="Aminna said Hugo was here"), catalog)
        self.assertEqual(normalized.text, "amina said hugo was here")


class TelevisionTests(unittest.IsolatedAsyncioTestCase):
    """A room with the television on: what it hears is either the television or a request."""

    def setUp(self):
        self.catalog = Catalog()
        self.catalog.speakers = {"living_room": "media_player.front"}
        self.catalog.cinema_player = "media_player.cinema"
        self.playing = {"media_player.cinema": "playing", "media_player.front": "playing"}

    async def test_the_televisions_own_sentences_are_silent(self):
        async def classify(*_):
            return ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.8, ignore=True,
                              addressed_to_assistant=.1, reason="overheard_media")

        router = Router(self.catalog, classifier=classify)
        result = await router.route(RoutingInput(text="Oh, there's a guy on the stairs.", area="living_room"),
                                    playback_states=self.playing)
        self.assertEqual((result.lane, result.reason), ("silent", "classifier_ignore"))

    async def test_pausing_the_television_is_a_media_command(self):
        result = await Router(self.catalog).route(RoutingInput(text="Mycroft, pause the TV", area="living_room"),
                                                  playback_states=self.playing)
        self.assertEqual((result.lane, result.expert, result.capabilities), ("tier0", "media", ["media"]))
        self.assertEqual((result.candidate.operation, result.candidate.target),
                         ("media.pause", "media_player.cinema"))


class RoutingPromptTests(unittest.TestCase):
    """What the classifier is told, which is the cheapest place to stop a wrong answer."""

    def test_the_prompt_prefers_ignore_and_names_what_it_hears(self):
        from biflok.routing.classifier import ROUTING_INSTRUCTIONS as prompt

        self.assertLess(len(prompt.encode()), 1700)
        for phrase in ("prefer ignore", "talking to each other", "song lyrics", "third-person",
                       "not evidence", "under or they're gonna get healed?",
                       "how'd you get rid of them? i didn't.", "oh, there's a guy on the stairs.",
                       "so i'm using my time to portion and buy a great material.",
                       "pete, where the fuck is your belt?", "when it comes up, it's."):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prompt)


class UnsureRoutingKeepsRequestsTests(unittest.IsolatedAsyncioTestCase):
    """A real question is answered even when routing cannot make up its mind."""

    @staticmethod
    def router(classifier) -> Router:
        return Router(Catalog(), classifier=classifier)

    async def test_a_request_the_words_or_the_speaker_vouch_for_is_still_answered(self):
        async def time_out(*_):
            raise TimeoutError

        router = self.router(time_out)
        for text, status, kept_by in (("How do I uncrystallize my honey?", "unknown", "request"),
                                      ("What's 432 plus 144?", "recognized", "speaker"),
                                      ("Good morning", "recognized", "speaker")):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, speaker_status=status))
                self.assertEqual(result.lane, "tier1")
                self.assertEqual(result.addressed_by, kept_by)
                self.assertEqual(result.model_dump(exclude_none=True)["addressed_by"], kept_by)

    async def test_the_room_talking_is_still_silent_without_a_classifier(self):
        async def time_out(*_):
            raise TimeoutError

        router = self.router(time_out)
        for text, status, states in (
                ("Under or they're gonna get healed?", "probable", {"media_player.tv": "playing"}),
                ("Oh, there's a guy on the stairs.", "unknown", None)):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, speaker_status=status),
                                            playback_states=states)
                self.assertEqual((result.lane, result.reason), ("silent", "classifier_unavailable"))

    async def test_an_unsure_verdict_answers_a_request_and_still_ignores_the_room(self):
        async def unsure(*_):
            return ModelRoute(expert="generalist", capabilities=[], confidence=.45, ignore=False)

        router = self.router(unsure)
        asked = await router.route(RoutingInput(text="How do I uncrystallize my honey?", speaker_status="unknown"))
        self.assertEqual(asked.lane, "tier1")
        overheard = await router.route(RoutingInput(text="It was gone, so it was he.", speaker_status="unknown"))
        self.assertEqual((overheard.lane, overheard.reason), ("silent", "low_confidence_chat"))


class VerdictCacheTests(unittest.TestCase):
    def test_a_verdict_is_kept_for_a_minute_and_then_forgotten(self):
        from biflok.routing.classifier import VerdictCache

        verdict = ModelRoute(expert="chat", capabilities=[], confidence=.9, ignore=True)
        with patch("biflok.routing.classifier.monotonic", return_value=100.0):
            cache = VerdictCache()
            cache.put("assist.tv|oh, there's a guy", verdict)
        with patch("biflok.routing.classifier.monotonic", return_value=159.0):
            self.assertIs(cache.get("assist.tv|oh, there's a guy"), verdict)
        with patch("biflok.routing.classifier.monotonic", return_value=161.0):
            self.assertIsNone(cache.get("assist.tv|oh, there's a guy"))

    def test_the_cache_forgets_the_oldest_verdict_rather_than_grow(self):
        from biflok.routing.classifier import VerdictCache

        verdict = ModelRoute(expert="chat", capabilities=[], confidence=.9, ignore=True)
        cache = VerdictCache(size=2)
        for key in ("a", "b", "c"):
            cache.put(key, verdict)
        self.assertEqual(list(cache.verdicts), ["b", "c"])


class RoutingBackendTests(unittest.TestCase):
    """A small fast model may answer routing without queueing behind the conversation."""

    ENV = {"BIFLOK_API_KEY": "fixture-key", "BIFLOK_PRIMARY_URL": "http://primary.test/v1",
           "BIFLOK_PRIMARY_MODEL": "big"}

    def test_the_primary_backend_answers_routing_unless_one_is_configured(self):
        with patch.dict(os.environ, self.ENV, clear=True):
            settings = Settings.from_env()
        self.assertIsNone(settings.routing)
        self.assertEqual((str(settings.routing_backend().url), settings.routing_backend().model),
                         ("http://primary.test/v1", "big"))

    def test_a_separate_routing_backend_carries_its_own_model_and_slots(self):
        env = {**self.ENV, "BIFLOK_ROUTING_URL": "http://fast.test/v1", "BIFLOK_ROUTING_MODEL": "small",
               "BIFLOK_ROUTING_MAX_STREAMS": "3"}
        with patch.dict(os.environ, env, clear=True):
            settings = Settings.from_env()
        routing = settings.routing_backend()
        self.assertEqual((str(routing.url), routing.model, routing.max_streams), ("http://fast.test/v1", "small", 3))
        self.assertEqual(settings.primary.model, "big")


class LightStateRoutingTests(unittest.IsolatedAsyncioTestCase):
    """The way the house phrases a light request, and the state each one asks for."""

    def catalog(self) -> Catalog:
        catalog = Catalog()
        catalog.areas = {"living_room": "light.living_room", "bathroom": "light.bathroom",
                         "office": "light.office"}
        catalog.entities = {"desk lamp": "light.desk"}
        return catalog

    async def test_each_phrase_becomes_the_state_it_asks_for(self):
        router = Router(self.catalog())
        for text, operation, target, parameters in (
            ("Make the living room cosier", "light.set", "light.living_room", {"level": "cosy"}),
            ("Make the living room cozy", "light.set", "light.living_room", {"level": "cosy"}),
            ("The living room is too bright", "light.set", "light.living_room", {"relative": "too_bright"}),
            ("Turn the bathroom down a bit", "light.set", "light.bathroom", {"relative": "a_little_down"}),
            ("Turn the bathroom up", "light.set", "light.bathroom", {"relative": "up"}),
            ("Take the office light to minimum", "light.set", "light.office", {"level": "min"}),
            ("Set the bathroom light to nightlight", "light.set", "light.bathroom", {"level": "night"}),
            ("Make the bathroom warmer", "light.set", "light.bathroom", {"warmth_step": "warmer"}),
            ("The office is too warm", "light.set", "light.office", {"warmth_step": "cooler"}),
            ("Set the office light to warm white", "light.set", "light.office", {"warmth": "warm"}),
            ("Set the office light to daylight", "light.set", "light.office", {"warmth": "coolest"}),
            ("Turn the office light red", "light.set", "light.office", {"color": "red"}),
            ("Dim the desk lamp to 40 percent", "light.brightness", "light.desk", {"percent": 40}),
            ("Turn on the office light at max brightness", "light.set", "light.office", {"level": "max"}),
            ("Take the bathroom down to minimum", "light.set", "light.bathroom", {"level": "min"}),
            ("Turn the living room light to 40 percent", "light.set", "light.living_room", {"percent": 40}),
            ("Turn the lights down to thirty percent", "light.set", "light.office", {"percent": 30}),
            ("Set the office light to 50%", "light.brightness", "light.office", {"percent": 50}),
            ("Set the lights to 30", "light.brightness", "light.office", {"percent": 30}),
            ("Dim the lights", "light.set", "light.office", {"relative": "down"}),
            ("Brighten the bathroom a little", "light.set", "light.bathroom", {"relative": "a_little_up"}),
            ("Turn the bathroom up by 20 percent", "light.set", "light.bathroom", {"step": 20}),
            ("Brighten the office by 15%", "light.set", "light.office", {"step": 15}),
            ("Make the living room 10 percent dimmer", "light.set", "light.living_room", {"step": -10}),
            ("Set the office to reading", "light.set", "light.office", {"level": "read"}),
            ("Set the office to candlelight", "light.set", "light.office", {"warmth": "warmest"}),
            ("Set the office to concentration", "light.set", "light.office", {"level": "focus"}),
            ("Turn on the office light at 50 percent", "light.set", "light.office", {"percent": 50}),
        ):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, area="office"))
                self.assertEqual((result.lane, result.expert, result.capabilities), ("tier0", "home", ["lights"]))
                self.assertEqual((result.candidate.operation, result.candidate.target, result.candidate.parameters),
                                 (operation, target, parameters))

    async def test_a_room_nobody_has_is_not_a_light_request(self):
        router = Router(self.catalog())
        for text in ("Make the sauna cosier", "The conservatory is too bright", "Turn the attic down"):
            with self.subTest(text=text):
                result = await router.route(RoutingInput(text=text, area="office"))
                self.assertIsNone(result.candidate)

    async def test_the_area_stands_in_for_a_bare_light(self):
        result = await Router(self.catalog()).route(RoutingInput(text="Dim the lights to 45 percent", area="office"))
        self.assertEqual((result.candidate.target, result.candidate.parameters), ("light.office", {"percent": 45}))


class ClassifierVerdictTests(unittest.IsolatedAsyncioTestCase):
    """What the router does with the verdict the classifier sends back."""

    def router(self, verdict: ModelRoute) -> Router:
        async def classify(*_):
            return verdict

        return Router(Catalog(), classifier=classify)

    async def test_an_ignore_counts_at_any_confidence_for_an_unknown_speaker(self):
        router = self.router(ModelRoute(expert="generalist", capabilities=[], confidence=.4, ignore=True))
        utterance = "Tell me something"
        for status in (None, "probable", "unknown"):
            with self.subTest(status=status):
                result = await router.route(RoutingInput(text=utterance, speaker_status=status))
                self.assertEqual((result.lane, result.reason), ("silent", "classifier_ignore_low"))
        recognized = await router.route(RoutingInput(text=utterance, speaker_status="recognized"))
        self.assertEqual((recognized.lane, recognized.classifier), ("tier1", "rescued"))

    async def test_a_verdict_that_the_words_were_not_addressed_is_silent(self):
        def router(addressed: float) -> Router:
            return self.router(ModelRoute(expert="home", capabilities=["climate"], confidence=.8,
                                          addressed_to_assistant=addressed))

        overheard = await router(.3).route(RoutingInput(text="Tell me something"))
        self.assertEqual((overheard.lane, overheard.reason, overheard.addressed_to_assistant),
                         ("silent", "unaddressed", .3))
        welcome = await router(.9).route(RoutingInput(text="Tell me something"))
        self.assertEqual((welcome.lane, welcome.expert, welcome.addressed_to_assistant), ("tier2", "home", .9))
        # A wake word says it for the classifier.
        named = await router(.1).route(RoutingInput(text="Mycroft, tell me something"))
        self.assertEqual(named.lane, "tier2")

    async def test_the_classifier_is_asked_whether_the_words_were_addressed(self):
        def respond(request):
            payload = json.loads(request.content)
            schema = payload["response_format"]["json_schema"]["schema"]
            self.assertIn("addressed_to_assistant", schema["required"])
            self.assertIn("addressed_to_assistant", schema["properties"])
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"home","capabilities":["climate"],"confidence":0.8,"room":null,"ignore":false,'
                '"addressed_to_assistant":0.2}'}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            result = await Router(Catalog(), classifier=classify).route(RoutingInput(text="Tell me something"))
        self.assertEqual((result.lane, result.addressed_to_assistant), ("silent", .2))

    async def test_a_room_with_the_television_on_asks_for_a_surer_addressing(self):
        router = self.router(ModelRoute(expert="home", capabilities=["climate"], confidence=.8,
                                        addressed_to_assistant=.6))
        television = {"media_player.tv": "playing"}
        quiet = await router.route(RoutingInput(text="Tell me something"))
        self.assertEqual((quiet.lane, quiet.expert), ("tier2", "home"))
        loud = await router.route(RoutingInput(text="Tell me something"), playback_states=television)
        self.assertEqual((loud.lane, loud.reason), ("silent", "media_unaddressed"))
        named = await router.route(RoutingInput(text="Mycroft, tell me something"), playback_states=television)
        self.assertEqual(named.lane, "tier2")
        topic = await router.route(RoutingInput(text="Turn the thermostat down"), playback_states=television)
        self.assertNotEqual(topic.reason, "media_unaddressed")
        saved = await Router(Catalog(), classifier=router.classifier, limits=RouteLimits(
            media_addressed_threshold=.5)).route(RoutingInput(text="Tell me something"), playback_states=television)
        self.assertEqual(saved.lane, "tier2")

    async def test_the_classifier_starts_before_the_embeddings_answer(self):
        seen = {}

        async def semantic(_):
            await asyncio.sleep(0)
            seen["semantic_done"] = True
            return {"chitchat": .76}

        async def classify(*_):
            seen["during_semantic"] = not seen.get("semantic_done", False)
            return ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.9, ignore=True)

        result = await Router(Catalog(), semantic=semantic, classifier=classify).route(
            RoutingInput(text="That was so good"))
        self.assertEqual((result.lane, result.reason), ("silent", "classifier_ignore"))
        self.assertTrue(seen.get("during_semantic"), "the classifier waited for the embeddings")

    async def test_a_verdict_no_longer_needed_is_cancelled(self):
        asked = []

        async def classify(*_):
            asked.append(True)
            await asyncio.sleep(.05)
            return ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.9, ignore=True)

        result = await Router(Catalog(), classifier=classify).route(RoutingInput(text="Set a timer for five minutes"))
        self.assertEqual((result.lane, result.reason), ("tier0", "deterministic"))
        self.assertEqual(asked, [], "a deterministic request never reaches the classifier")

    async def test_the_classifier_sees_the_context_of_the_turn(self):
        asks = []

        def respond(request):
            asks.append(json.loads(json.loads(request.content)["messages"][1]["content"]))
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"home","capabilities":["climate"],"confidence":0.8,"room":null,"ignore":false,'
                '"addressed_to_assistant":0.9,"reason":"request"}'}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            router = Router(Catalog(), classifier=classify)
            await router.route(RoutingInput(
                text="The thermostat was on earlier", area="kitchen", speaker_status="probable",
                previous_reply="I set it to 21 degrees.", previous_turn_age_seconds=2.28,
            ), media_active=True, media_title="Bake Off")
        self.assertEqual(asks[0], {
            "utterance": "the thermostat was on earlier", "keyword_hints": ["climate", "history"],
            "previous_expert": None, "area": "kitchen", "media_active": True, "media_title": "Bake Off",
            "speaker_status": "probable", "seconds_since_last_reply": 2.28,
            "previous_reply": "I set it to 21 degrees.", "addressed_to_wake_word": False, "typed": False,
        })

    async def test_the_classifier_gets_null_media_fields_until_ambient_reports_them(self):
        asks = []

        def respond(request):
            asks.append(json.loads(json.loads(request.content)["messages"][1]["content"]))
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"home","capabilities":["climate"],"confidence":0.8,"room":null,"ignore":false,'
                '"addressed_to_assistant":0.9,"reason":"request"}'}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            await Router(Catalog(), classifier=classify).route(RoutingInput(text="The thermostat was on earlier"))
        self.assertEqual((asks[0]["media_active"], asks[0]["media_title"]), (False, None))
        self.assertIsNone(asks[0]["area"])

    async def test_the_verdict_is_short_and_asks_for_a_room_only_where_it_means_something(self):
        from types import SimpleNamespace

        from biflok.routing.engine import ClassifierContext

        payloads = []

        def respond(request):
            payloads.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"chat","capabilities":["chitchat"],"confidence":0.9,"ignore":true,'
                '"addressed_to_assistant":0.1,"reason":"greeting"}'}}]})

        talk = SimpleNamespace(experts={"chat": SimpleNamespace(description="Small talk")},
                               capabilities={"chitchat": SimpleNamespace(examples=["Good morning"])})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            verdict = await build_classifier(
                client, Backend(url="http://fixture.test/v1", model="fixture"), talk)(
                    "hello", {"chitchat"}, ClassifierContext())
            await build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))(
                "hello", {"chitchat"}, ClassifierContext())
        without = payloads[0]["response_format"]["json_schema"]["schema"]
        with_devices = payloads[1]["response_format"]["json_schema"]["schema"]
        self.assertEqual((payloads[0]["max_tokens"], payloads[1]["max_tokens"]), (160, 160))
        self.assertNotIn("room", without["properties"])
        self.assertNotIn("room", without["required"])
        self.assertIn("room", with_devices["properties"])
        self.assertEqual((verdict.expert, verdict.room), ("chat", None))

    async def test_a_line_heard_twice_at_one_satellite_costs_one_model_call(self):
        asks = []

        def respond(request):
            asks.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"chat","capabilities":["chitchat"],"confidence":0.9,"room":null,"ignore":true,'
                '"addressed_to_assistant":0.1,"reason":"overheard_media"}'}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            router = Router(Catalog(), classifier=classify)
            line = "The thermostat was on earlier"
            first = await router.route(RoutingInput(text=line, satellite_id="assist.tv"))
            repeated = await router.route(RoutingInput(text=line, satellite_id="assist.tv"))
            elsewhere = await router.route(RoutingInput(text=line, satellite_id="assist.kitchen"))
        self.assertEqual(len(asks), 2, "only the second satellite needs its own verdict")
        self.assertEqual((first.lane, repeated.lane, elsewhere.lane), ("silent", "silent", "silent"))
        self.assertEqual((first.reason, repeated.reason, elsewhere.reason),
                         ("classifier_ignore", "classifier_ignore", "classifier_ignore"))

    async def test_the_saved_voice_settings_set_the_gate_thresholds(self):
        verdict = ModelRoute(expert="home", capabilities=["climate"], confidence=.6, addressed_to_assistant=.6)

        def router(**limits) -> Router:
            async def classify(*_):
                return verdict

            return Router(Catalog(), classifier=classify, limits=RouteLimits(**limits))

        accepted = await router().route(RoutingInput(text="Tell me something"))
        self.assertEqual((accepted.lane, accepted.expert), ("tier2", "home"))
        unsure = await router(classifier_min_confidence=.8).route(RoutingInput(text="Tell me something"))
        self.assertEqual((unsure.lane, unsure.classifier), ("tier1", "low_confidence"))
        unaddressed = await router(addressed_threshold=.7).route(RoutingInput(text="Tell me something"))
        self.assertEqual((unaddressed.lane, unaddressed.reason), ("silent", "unaddressed"))

    async def test_the_classifier_says_why_and_the_diagnostics_keep_it(self):
        from biflok.routing.classifier import ROUTE_REASONS

        def respond(request):
            payload = json.loads(request.content)
            enum = payload["response_format"]["json_schema"]["schema"]["properties"]["reason"]["enum"]
            self.assertEqual(tuple(enum[:-1]), ROUTE_REASONS)
            self.assertIsNone(enum[-1])
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"home","capabilities":["climate"],"confidence":0.3,"room":null,"ignore":true,'
                '"addressed_to_assistant":0.1,"reason":"overheard_people"}'}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            result = await Router(Catalog(), classifier=classify).route(
                RoutingInput(text="The thermostat was on earlier"))
        self.assertEqual((result.lane, result.reason, result.classifier_reason),
                         ("silent", "classifier_ignore_low", "overheard_people"))

    async def test_only_evidence_rescues_an_ignore(self):
        router = self.router(ModelRoute(expert="home", capabilities=["climate"], confidence=.9, ignore=True))
        # One row per kind of evidence that the words were meant for the assistant.
        for hints in ({"text": "Mycroft, it is cold in here"},
                      {"text": "Tell me something"},
                      {"text": "What is the thermostat reading and what is the weather?"},
                      {"text": "yes", "previous_reply": "Shall I turn the heating up?",
                       "previous_turn_age_seconds": 20}):
            with self.subTest(hints=hints):
                self.assertEqual((await router.route(RoutingInput(**hints))).classifier, "rescued")
        for hints in ({"text": "The thermostat was on earlier"},
                      {"text": "The thermostat was on earlier", "speaker_status": "recognized"}):
            with self.subTest(hints=hints):
                self.assertEqual((await router.route(RoutingInput(**hints))).lane, "silent")

    async def test_an_unsure_chat_verdict_is_not_researched(self):
        router = self.router(ModelRoute(expert="chat", capabilities=["chitchat"], confidence=.4))
        voice = await router.route(RoutingInput(text="It was gone, so it was he."))
        self.assertEqual((voice.lane, voice.reason), ("silent", "low_confidence_chat"))
        typed = await router.route(RoutingInput(text="It was gone, so it was he.", voice=False))
        self.assertEqual((typed.lane, typed.classifier), ("tier1", "low_confidence"))
        decisive = await router.route(RoutingInput(text="Tell me the weather tomorrow"))
        self.assertNotEqual(decisive.reason, "low_confidence_chat")

    async def test_an_ignore_counts_when_the_words_may_be_overheard(self):
        router = self.router(ModelRoute(expert="home", capabilities=["climate"], confidence=.9, ignore=True))
        result = await router.route(RoutingInput(text="The thermostat was on earlier", speaker_status="recognized"))
        self.assertEqual((result.lane, result.reason), ("silent", "classifier_ignore"))


class RoutingCatalogWordsTests(unittest.TestCase):
    """The console shows the built-in words a routing revision extends, so it needs them as data."""

    def payload(self) -> dict:
        from types import SimpleNamespace

        from biflok import admin

        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(router=Router(Catalog()))))
        revision = {"id": 0, "created_at": None, "author": "system",
                    "definition": request.app.state.router.catalog.config.model_dump()}
        with patch.object(admin, "get_routing_revision", AsyncMock(return_value=revision)):
            return asyncio.run(admin.routing_catalog(request, {"username": "fixture", "role": "admin"}))

    def test_the_catalog_carries_the_built_in_words_the_catalog_module_holds(self):
        words = self.payload()["words"]
        self.assertEqual(words["standalone"], list(STANDALONE_WORDS))
        self.assertEqual(words["reactions"], list(REACTION_WORDS))
        self.assertEqual(words["not_for_me"], list(NOT_FOR_ME_PHRASES))
        self.assertEqual(words["catchphrases"], list(CATCHPHRASE_PHRASES))
        self.assertEqual(words["aliases"], [{"heard": heard, "spoken": spoken}
                                            for heard, spoken in NAME_ALIASES])

    def test_the_words_arrive_in_the_shape_a_routing_revision_saves(self):
        # A revision adds to these lists, so the payload must be what GateWordLists accepts.
        self.assertEqual(GateWordLists.model_validate(self.payload()["words"]),
                         GateWordLists(standalone=list(STANDALONE_WORDS), reactions=list(REACTION_WORDS),
                                       not_for_me=list(NOT_FOR_ME_PHRASES),
                                       catchphrases=list(CATCHPHRASE_PHRASES),
                                       aliases=[NameAlias(heard=heard, spoken=spoken)
                                                for heard, spoken in NAME_ALIASES]))

    def test_the_built_in_patterns_are_exactly_these_lists(self):
        """The gate compiles its built-in patterns from the constants, never from a second copy."""
        catalog = Catalog()
        self.assertEqual(catalog.standalone.pattern, "^(?:" + "|".join(STANDALONE_WORDS) + ")$")
        self.assertEqual(catalog.exclamations.pattern, "^(?:" + "|".join(REACTION_WORDS) + r")\b")
        self.assertEqual(catalog.catchphrases.pattern, "^(?:" + "|".join(CATCHPHRASE_PHRASES) + r")\b")


# The replies the household satellite gave just before the turns that went silent.
REPLY_1431 = ("The top pick is Assetto Corsa — the modding scene and first-person cockpits make it the "
              "classic VR racer, with Automobilista two and Dirt Rally two point zero as strong alternatives "
              "depending on whether you want circuits or rally dirt.")
REPLY_1435 = ("Yes — Dirt Rally 2.0 is on Steam and has proper SteamVR support, so it drops straight into "
              "your headset with a full cockpit view.")
SATELLITE = "assist_satellite.home_assistant_voice_09ecd1_assist_satellite"


class FollowupTurnTests(unittest.IsolatedAsyncioTestCase):
    """Turns 1432, 1433 and 1436: words that take up the reply just given are answered."""

    def request(self, text: str, reply: str, age: float | None, **fields) -> RoutingInput:
        return RoutingInput(text=text, satellite_id=SATELLITE, area="living_room", speaker_status="unknown",
                            previous_reply=reply, previous_turn_age_seconds=age,
                            previous_expert="research", previous_capabilities=["research"], **fields)

    def router(self, verdict: ModelRoute | None, asked: list | None = None) -> Router:
        async def classify(text, hints, context):
            if asked is not None:
                asked.append(context)
            return verdict

        return Router(Catalog(), classifier=classify)

    def signals(self, request: RoutingInput):
        from biflok.routing.engine import followup
        from biflok.routing.gate import signals

        catalog = Catalog()
        normalized = intake(request, catalog)
        return signals(request, normalized, followup(request, normalized.text, catalog), catalog)

    def test_the_signal_reads_a_turn_that_takes_up_the_reply(self):
        self.assertTrue(self.signals(self.request("What if I want rally dirt?", REPLY_1431, 26)).continues_reply)
        self.assertTrue(self.signals(self.request("Dirt Rally 2.0 is not Steam Frame compatible.", REPLY_1435,
                                                  127)).continues_reply)

    def test_one_shared_word_or_an_old_reply_is_no_continuation(self):
        # A television line that happens to say "steam" once is still the television.
        self.assertFalse(self.signals(self.request("Let off some steam, captain.", REPLY_1435, 30)).continues_reply)
        self.assertFalse(self.signals(self.request("Dirt Rally 2.0 is not Steam Frame compatible.", REPLY_1435,
                                                   600)).continues_reply)
        self.assertFalse(self.signals(self.request("What if I want rally dirt?", REPLY_1431, None)).continues_reply)

    async def test_turn_1432_a_self_contradicting_ignore_does_not_stand(self):
        verdict = ModelRoute(expert="research", capabilities=["research"], confidence=.8, ignore=True,
                             reason="followup")
        asked: list = []
        result = await self.router(verdict, asked).route(self.request("What if I want rally dirt?", REPLY_1431, 26))
        self.assertNotEqual(result.lane, "silent")
        self.assertEqual(result.expert, "research")
        # The classifier heard which expert gave the reply the words take up.
        self.assertEqual(asked[0].previous_expert, "research")

    async def test_turn_2432_a_question_after_the_clock_was_read_is_answered(self):
        text = "If it's four twenty now in three hours, will it be eighteen twenty?"
        for ignore in (True, False):
            for expert in ("chat", "generalist"):
                with self.subTest(ignore=ignore, expert=expert):
                    verdict = ModelRoute(expert=expert, capabilities=[], confidence=.8, ignore=ignore,
                                         reason="followup", addressed_to_assistant=.85)
                    result = await self.router(verdict).route(
                        self.request(text, "It's four twenty in the afternoon.", 14))
                    self.assertNotEqual(result.lane, "silent")

    async def test_turn_2432_a_fast_answer_keeps_the_conversation_open(self):
        from biflok.routing.live import RecentTurns
        turns = RecentTurns()
        turns.reply("room", "It's four twenty in the afternoon.")
        recent = turns.get("room")
        self.assertEqual((recent.expert, recent.capabilities, recent.reply),
                         (None, (), "It's four twenty in the afternoon."))
        # With the classifier too slow to answer, the question still follows a reply.
        text = "If it's four twenty now in three hours, will it be eighteen twenty?"
        result = await self.router(None).route(RoutingInput(
            text=text, satellite_id=SATELLITE, area="living_room", speaker_status="unknown",
            previous_reply=recent.reply, previous_turn_age_seconds=14))
        self.assertNotEqual(result.lane, "silent")

    async def test_a_reply_older_than_the_challenge_window_names_no_expert(self):
        asked: list = []
        await self.router(None, asked).route(self.request("What if I want rally dirt?", REPLY_1431, 600))
        self.assertIsNone(asked[0].previous_expert)

    async def test_turn_1436_a_missing_classifier_does_not_silence_the_reply_topic(self):
        text = "Dirt Rally 2.0 is not Steam Frame compatible."
        result = await self.router(None).route(self.request(text, REPLY_1435, 127))
        self.assertEqual((result.lane, result.expert, result.reason, result.addressed_by),
                         ("tier1", "research", "reply_topic", "reply_topic"))
        # Ten minutes on, the same words are the room talking again.
        stale = await self.router(None).route(self.request(text, REPLY_1435, 600))
        self.assertEqual((stale.lane, stale.reason), ("silent", "classifier_unavailable"))

    async def test_a_continuation_skips_the_classifiers_addressing_threshold(self):
        verdict = ModelRoute(expert="research", capabilities=["research"], confidence=.8,
                             addressed_to_assistant=.2, reason="request")
        result = await self.router(verdict).route(self.request("What if I want rally dirt?", REPLY_1431, 26))
        self.assertEqual((result.lane, result.expert), ("tier2", "research"))

    async def test_an_overheard_ignore_still_stands_and_says_how_addressed_it_was(self):
        verdict = ModelRoute(expert="chat", capabilities=[], confidence=.9, ignore=True,
                             reason="overheard_media", addressed_to_assistant=.1)
        result = await self.router(verdict).route(RoutingInput(text="I need to get out of here",
                                                               satellite_id=SATELLITE))
        self.assertEqual((result.lane, result.reason, result.addressed_to_assistant),
                         ("silent", "classifier_ignore", .1))

    async def test_turn_1589_a_typed_turn_is_never_overheard(self):
        verdict = ModelRoute(expert="chat", capabilities=[], confidence=.9, ignore=True, reason="overheard_media")
        asked: list = []
        typed = await self.router(verdict, asked).route(RoutingInput(text="strange. I'll have to look into that",
                                                                     voice=False))
        self.assertNotEqual(typed.lane, "silent")
        self.assertNotEqual(typed.classifier, "rescued")
        self.assertIsNone(typed.classifier_reason)
        self.assertFalse(asked[0].voice)
        self.assertTrue(asked[0].cache_key.startswith("typed|"))

    async def test_turn_2170_a_device_command_the_classifier_missed_goes_to_the_home_expert(self):
        result = await self.router(None).route(RoutingInput(text="Please turn it off then.", satellite_id=SATELLITE,
                                                            speaker_status="unknown"))
        self.assertEqual((result.lane, result.expert, result.reason, result.classifier),
                         ("tier1", "home", "house_command", "unavailable"))
        # Lights inherited from the turn before, when there was one.
        after = await self.router(None).route(RoutingInput(
            text="Please turn it off then.", satellite_id=SATELLITE, previous_expert="home",
            previous_capabilities=["lights"], previous_turn_age_seconds=28,
            previous_reply="Kids' room ceiling light is off."))
        self.assertEqual((after.expert, after.capabilities), ("home", ["lights"]))
        # Words that are no command stay where they were.
        question = await self.router(None).route(RoutingInput(text="Tell me something about the ocean",
                                                              satellite_id=SATELLITE))
        self.assertNotEqual(question.reason, "house_command")


class RepeatedVerdictTests(unittest.IsolatedAsyncioTestCase):
    """Turn 1433: the same words nine seconds later are asked again, not answered from memory."""

    async def test_a_remembered_ignore_is_not_replayed_for_a_repeat(self):
        from biflok.routing.engine import ClassifierContext

        calls = []

        def respond(request):
            calls.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"expert":"chat","capabilities":[],"confidence":0.9,"room":null,"ignore":true,'
                '"addressed_to_assistant":0.2,"reason":"overheard_people"}'}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://fixture.test/v1", model="fixture"))
            key = f"{SATELLITE}|what if i want rally dirt?"
            await classify("what if i want rally dirt?", set(), ClassifierContext(cache_key=key))
            await classify("what if i want rally dirt?", set(), ClassifierContext(cache_key=key))
            self.assertEqual(len(calls), 1, "a television line is answered from memory")
            await classify("what if i want rally dirt?", set(), ClassifierContext(cache_key=key, repeated=True))
            self.assertEqual(len(calls), 2, "a person repeating themselves is asked about again")

    async def test_the_router_marks_a_repeat_for_the_classifier(self):
        asked = []

        async def classify(text, hints, context):
            asked.append(context)
            return None

        router = Router(Catalog(), classifier=classify)
        await router.route(RoutingInput(text="What if I want rally dirt?", satellite_id=SATELLITE,
                                        previous_text="what if i want rally dirt?", previous_text_age_seconds=9))
        self.assertTrue(asked[0].repeated)
