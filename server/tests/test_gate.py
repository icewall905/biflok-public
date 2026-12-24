"""What the deterministic noise gate silences, and what it must let through.

The last two tests are the table the plan measures every rule against: the overheard
lines from the logs must go silent, and the requests the household actually made must
still be answered. They run with a classifier that ignores everything, so a rule that
only works because a model was kind to it fails here.
"""

import unittest

from biflok.routing.catalog import STANDALONE_WORDS, Catalog
from biflok.routing.engine import ModelRoute, Router, RoutingInput, intake
from biflok.routing.gate import gate, keyword_hits, signals

STUB_CLASSIFIER = ModelRoute(expert="generalist", capabilities=["general"], confidence=.9, ignore=True)

# The requests the household actually made, quoted from the plan. None of them may ever
# be silenced, whatever else the gate decides.
REAL_REQUESTS = (
    "Is it raining outside?",
    "Set the kitchen to maximum brightness.",
    "Skip this track.",
    "How do I uncrystallize my honey?",
)

# Overheard speech from the logs, with the reason that must silence it: voice turns 440,
# 385, 376, 156, 151, 138, 363, 315, 306, 444 and 171, plus the classifier's own ignore
# examples. A row keeps its reason so a later rule cannot quietly take over another's case.
CHATTER = (
    ("Under or they're gonna get healed?", "classifier_ignore", "turn 440"),
    ("How'd you get rid of them? I didn't.", "dialogue", "turn 385"),
    ("What? What the fuck?", "reaction", "turn 376"),
    ("Is that all? You need a place, animal.", "dialogue", "turn 151"),
    ("When it comes up, it's.", "fragment", "turn 138"),
    ("Is there a hard place to move?", "classifier_ignore", "turn 363"),
    ("So I'm using my time to portion and buy a great material.", "classifier_ignore", "turn 315"),
    ("Pete, where the fuck is your belt?", "reaction", "turn 306"),
    ("The point that I'm going to make is that when you have two holes and there's "
     "something in it, oh.", "fragment", "turn 171"),
    ("Oh, there's a guy on the stairs.", "classifier_ignore", "turn 444"),
    ("Turn on, Lord Hugo. This is a good concept. What did you use to put tension on the films? "
     "Oh, what hell! You don't understand, Ben. Yes, I do. What did you use to put tension on "
     "the films? No, it's not.", "dialogue", "turn 156"),
    ("and then we went back", "classifier_ignore", "classifier example"),
    ("wow that was loud", "reaction", "classifier example"),
    ("det var godt nok mærkeligt", "classifier_ignore", "classifier example"),
)

PARAGRAPH = ("so we were sat in the kitchen and then the man came in and said that the boiler "
             "had stopped working again and he would have to come back on friday morning with a "
             "part")


def read_signals(text: str, *, voice: bool = True, continuation: str = "none", playback_states=None, **hints):
    """The signals the gate reads for one turn, without routing it."""
    catalog = Catalog()
    request = RoutingInput(text=text, voice=voice, **hints)
    return signals(request, intake(request, catalog), continuation, catalog, playback_states)


def stub_router() -> Router:
    """A router whose classifier ignores everything, as in the plan's replay."""
    async def classify(*_):
        return STUB_CLASSIFIER

    return Router(Catalog(), classifier=classify)


class GateTests(unittest.IsolatedAsyncioTestCase):
    """The route a turn gets: silence with a reason, or a lane that answers it."""

    async def route(self, text, **hints):
        return await Router(Catalog()).route(RoutingInput(text=text, **hints))

    async def test_silence_needs_no_words(self):
        for text in ("?! ...", " um, hmm. ", "Hey, Mycroft!"):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertEqual((result.lane, result.reason), ("silent", "noise"))

    async def test_a_lone_word_is_noise_unless_it_means_something(self):
        for text in ("chattering", "flibbertigibbet"):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertEqual((result.lane, result.reason), ("silent", "isolated_word"))
        for text, operation in (("Pause", "media.pause"), ("unpause", "media.resume"),
                                ("unmute", "media.mute"), ("Music", None)):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertNotEqual(result.lane, "silent")
                self.assertEqual(result.candidate.operation if result.candidate else None, operation)

    async def test_a_lone_word_answers_a_question_that_is_still_open(self):
        answered = await self.route("Kitchen.", previous_reply="Which room?", previous_turn_age_seconds=30)
        self.assertNotEqual(answered.reason, "isolated_word")
        for hints in ({}, {"previous_reply": "Which room?", "previous_turn_age_seconds": 600},
                      {"previous_reply": "The kitchen lamp is on.", "previous_turn_age_seconds": 30}):
            with self.subTest(hints=hints):
                result = await self.route("Kitchen.", **hints)
                self.assertEqual((result.lane, result.reason), ("silent", "isolated_word"))

    async def test_the_words_the_catalog_knows_survive_alone(self):
        self.assertGreaterEqual(len(STANDALONE_WORDS), 40)
        for text in ("Yep", "Okay", "Unpause", "Louder", "Morning", "Thank you", "Goodnight."):
            with self.subTest(text=text):
                self.assertNotEqual((await self.route(text)).reason, "isolated_word")

    async def test_an_answer_to_a_forgotten_question_is_dropped(self):
        result = await self.route("yes", previous_reply="Should I set it for ten minutes?",
                                 previous_turn_age_seconds=600)
        self.assertEqual((result.lane, result.reason, result.followup), ("silent", "stale_followup", "stale"))

    async def test_a_reaction_is_silent_without_asking_a_model(self):
        for text in ("What the fuck?", "Oh!", "Wow", "Right.", "Yes, sir.", "wow that was loud"):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertEqual((result.lane, result.reason), ("silent", "reaction"))

    async def test_a_reaction_never_swallows_a_request(self):
        for text in ("Mycroft, what the fuck?", "Turn the fucking lights off", "Yes.",
                     "Yes, delete it.", "Mycroft, oh wow"):
            with self.subTest(text=text):
                self.assertNotEqual((await self.route(text)).reason, "reaction")

    async def test_a_clause_that_stops_early_is_a_fragment(self):
        for text in ("When it comes up, it's.", "The point that I'm going to make is that when you "
                     "have two holes and there's something in it, oh.", "Turn the lights down and",
                     "What's the", "Turn off my"):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertEqual((result.lane, result.reason), ("silent", "fragment"))

    async def test_a_question_that_ends_on_a_small_word_is_still_a_question(self):
        for text in ("What are you up to?", "What is this for?", "What's it made of?", "Who is it?"):
            with self.subTest(text=text):
                self.assertNotEqual((await self.route(text)).reason, "fragment")

    async def test_two_people_talking_to_each_other_are_silent(self):
        for text in ("How'd you get rid of them? I didn't.",
                     "Is that all? You need a place, animal.",
                     "Turn on, Lord Hugo. This is a good concept. What did you use to put tension "
                     "on the films? Oh, what hell! You don't understand, Ben. Yes, I do. What did you "
                     "use to put tension on the films? No, it's not."):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertEqual((result.lane, result.reason), ("silent", "dialogue"))

    async def test_a_request_in_two_sentences_is_not_a_dialogue(self):
        for text in ("Set a timer for ten minutes. I'm cooking.",
                     "What's on my calendar today? And when is my next meeting?",
                     "Set a timer for 12 minutes. 10 minutes.",
                     "Turn on the lights. You know the ones.",
                     "Turn off the kitchen light. No, the bathroom one."):
            with self.subTest(text=text):
                self.assertNotEqual((await self.route(text)).reason, "dialogue")

    async def test_a_turn_that_takes_the_last_one_back_is_silent(self):
        for text in ("Never mind.", "not you", "I wasn't talking to you", "Ignore that",
                     "Sorry, wrong one.", "Mycroft, never mind", "Forget it", "Not you, love"):
            with self.subTest(text=text):
                result = await self.route(text)
                self.assertEqual((result.lane, result.reason), ("silent", "not_for_me"))
        for text in ("never mind the weather", "not you or the kitchen"):
            with self.subTest(text=text):
                self.assertNotEqual((await self.route(text)).reason, "not_for_me")

    async def test_a_transcript_in_another_language_is_silent(self):
        for language in ("fr", "de", "fr-FR"):
            with self.subTest(language=language):
                result = await self.route("Il fait très beau aujourd'hui", language=language)
                self.assertEqual((result.lane, result.reason), ("silent", "not_household_language"))
        for text, language in (("Det var godt nok mærkeligt", "da"),
                               ("Hvordan bliver vejret i morgen?", "da-DK"),
                               ("Is it raining outside?", "en-US"),
                               ("Is it raining outside?", None),
                               ("Mycroft, quelle heure est-il", "fr")):
            with self.subTest(text=text, language=language):
                self.assertNotEqual((await self.route(text, language=language)).reason,
                                    "not_household_language")

    async def test_a_paragraph_needs_the_classifier_and_is_silent_without_one(self):
        self.assertGreater(len(PARAGRAPH.split()), 30)
        self.assertEqual((await self.route(PARAGRAPH)).reason, "overlong_utterance")

        async def classify(*_):
            return ModelRoute(expert="home", capabilities=["climate"], confidence=.8)

        accepted = await Router(Catalog(), classifier=classify).route(RoutingInput(text=PARAGRAPH))
        self.assertEqual((accepted.lane, accepted.expert), ("tier2", "home"))
        self.assertEqual((await stub_router().route(RoutingInput(text=PARAGRAPH))).lane, "silent")
        for text, hints in ((PARAGRAPH, {"voice": False}), (PARAGRAPH + " thermostat", {}),
                            ("Mycroft, " + PARAGRAPH, {})):
            with self.subTest(hints=hints):
                self.assertNotEqual((await self.route(text, **hints)).reason, "overlong_utterance")

    async def test_the_wake_word_may_come_after_a_few_words(self):
        catalog = Catalog()
        for text in ("Okay so Mycroft, turn the lights off", "Mycroft, turn the lights off",
                     "Hey Mycroft, pause the music", "one two three four Mycroft turn it up"):
            with self.subTest(text=text):
                self.assertTrue(intake(RoutingInput(text=text), catalog).addressed, text)
        for text in ("one two three four five Mycroft turn it up", "the kitchen lamp is on"):
            with self.subTest(text=text):
                self.assertFalse(intake(RoutingInput(text=text), catalog).addressed, text)
        addressed = await self.route("Okay so Mycroft, turn the lights off")
        self.assertNotEqual(addressed.lane, "silent")
        self.assertIn("lights", addressed.capabilities)

    async def test_the_gate_is_reachable_without_a_router(self):
        catalog = Catalog()
        request = RoutingInput(text="chattering")
        self.assertEqual(gate(request, intake(request, catalog), "none", catalog).reason, "isolated_word")
        pause = RoutingInput(text="Pause")
        self.assertIsNone(gate(pause, intake(pause, catalog), "none", catalog))

    def test_keyword_hits_stay_with_the_gate(self):
        self.assertEqual(keyword_hits(Catalog(), "is the front door locked"), {"openings"})


class GateSignalTests(unittest.TestCase):
    """One reading of the turn, shared by the gate, the router and diagnostics."""

    def test_signals_describe_a_command(self):
        turn = read_signals("Mycroft, set the kitchen to maximum brightness.")
        self.assertEqual(
            (turn.addressed, turn.request_opening, turn.imperative_verb, turn.word_count, turn.followup),
            (True, True, True, 6, "none"),
        )
        self.assertFalse(turn.has_question_mark)

    def test_signals_describe_an_overheard_question(self):
        turn = read_signals("Under or they're gonna get healed?", playback_states={"media_player.tv": "playing"},
                            speaker_status="probable", previous_turn_age_seconds=2.28)
        self.assertEqual(
            (turn.has_question_mark, turn.request_opening, turn.second_person, turn.imperative_verb),
            (True, False, False, False),
        )
        self.assertEqual((turn.media_active, turn.speaker_status, turn.seconds_since_reply),
                         (True, "probable", 2.28))

    def test_a_paused_television_still_counts_as_media(self):
        self.assertFalse(read_signals("What was that?", playback_states={"media_player.tv": "idle"}).media_active)
        self.assertTrue(read_signals("What was that?", playback_states={"media_player.tv": "paused"}).media_active)

    def test_a_question_mark_is_not_evidence(self):
        overheard = read_signals("Under or they're gonna get healed?")
        self.assertTrue(overheard.has_question_mark)
        self.assertFalse(overheard.request)
        self.assertTrue(overheard.background)
        for text in REAL_REQUESTS:
            with self.subTest(text=text):
                self.assertFalse(read_signals(text).background, text)

    def test_third_person_narration_is_background(self):
        for text in ("Oh, there's a guy on the stairs.", "She said she'd be home by six.",
                     "They went to the market yesterday.", "Pete, where is your belt?"):
            with self.subTest(text=text):
                self.assertTrue(read_signals(text).third_person_narrative, text)
                self.assertTrue(read_signals(text).background, text)

    def test_third_person_narration_outweighs_a_question_to_us(self):
        self.assertTrue(read_signals("Can you believe she said that?").background)
        self.assertFalse(read_signals("Mycroft, can you believe she said that?").background)
        self.assertFalse(read_signals("Can you believe it rained?").background)

    def test_a_television_catch_phrase_is_background(self):
        for text in ("Previously on The Crown", "Coming up next, the weather",
                     "Brought to you by our sponsors", "After the break, the news",
                     "Don't forget to subscribe"):
            with self.subTest(text=text):
                turn = read_signals(text)
                self.assertTrue(turn.media_catchphrase, text)
                self.assertTrue(turn.background, text)

    def test_a_catch_phrase_belongs_to_the_television_even_when_it_names_a_topic(self):
        self.assertTrue(read_signals("Coming up next, the weather").background)
        self.assertFalse(read_signals("Mycroft, what's coming up next?").background)

    def test_somebody_trying_to_be_heard_counts_as_addressed(self):
        for text in ("Are you there?", "Hello?", "Did you hear me", "Still there",
                     "Turn the music down, Mycroft"):
            with self.subTest(text=text):
                turn = read_signals(text)
                self.assertTrue(turn.addressed, text)
                self.assertFalse(turn.background, text)

    def test_the_same_words_again_soon_are_addressed(self):
        repeat = {"previous_text": "flibbertigibbet", "previous_text_age_seconds": 30}
        self.assertTrue(read_signals("Flibbertigibbet", **repeat).addressed)
        for hints in ({"previous_text": "flibbertigibbet", "previous_text_age_seconds": 400},
                      {"previous_text": "something else", "previous_text_age_seconds": 30},
                      {}):
            with self.subTest(hints=hints):
                self.assertFalse(read_signals("flibbertigibbet", **hints).addressed)


class RoutingCorpusTests(unittest.IsolatedAsyncioTestCase):
    """The table: every overheard line silent, every real request answered."""

    async def test_the_requests_the_household_made_are_answered(self):
        for router in (Router(Catalog()), stub_router()):
            for text in REAL_REQUESTS:
                with self.subTest(text=text, classifier=router.classifier is not None):
                    result = await router.route(RoutingInput(text=text))
                    self.assertNotEqual(result.lane, "silent", result.reason)

    async def test_overheard_speech_goes_silent(self):
        router = stub_router()
        for text, reason, source in CHATTER:
            with self.subTest(text=text, source=source):
                result = await router.route(RoutingInput(text=text))
                self.assertEqual((result.lane, result.reason), ("silent", reason))
                self.assertIsNone(result.candidate)

    async def test_a_repeated_word_is_answered_instead_of_dropped(self):
        router = stub_router()
        first = await router.route(RoutingInput(text="flibbertigibbet"))
        again = await router.route(RoutingInput(text="Flibbertigibbet", previous_text="flibbertigibbet",
                                               previous_text_age_seconds=30))
        self.assertEqual((first.lane, first.reason), ("silent", "isolated_word"))
        self.assertNotEqual(again.lane, "silent")
        self.assertNotEqual((await router.route(RoutingInput(text="Anybody there?"))).lane, "silent")

    async def test_a_catch_phrase_goes_silent_but_a_question_about_one_does_not(self):
        router = stub_router()
        self.assertEqual((await router.route(RoutingInput(text="Previously on The Crown"))).lane, "silent")
        answered = await router.route(RoutingInput(text="Mycroft, what's coming up next?"))
        self.assertNotEqual(answered.lane, "silent")

    async def test_the_router_reads_the_same_signals(self):
        requests = []

        async def classify(text, hints, previous_expert):
            requests.append(text)
            return STUB_CLASSIFIER

        router = Router(Catalog(), classifier=classify)
        await router.route(RoutingInput(text="Under or they're gonna get healed?"))
        await router.route(RoutingInput(text="Set the kitchen to maximum brightness."))
        self.assertEqual(requests, ["under or they're gonna get healed?"])
