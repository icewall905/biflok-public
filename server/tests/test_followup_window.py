"""A satellite that listens on after an answer: when it opens, and what is heard in it."""

import json
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from biflok import followup_window as fw
from biflok.config import Backend
from biflok.conversation import Turn, may_follow_up
from biflok.conversation_settings import ConversationSettings
from biflok.fast_path import closing_reply
from biflok.routing.catalog import Catalog
from biflok.routing.classifier import build_classifier
from biflok.routing.engine import ClassifierContext, ModelRoute, Router, RoutingInput
from tests.test_continue_conversation import ContinueConversationTests as Base

OFFICE = "assist_satellite.office_office_assistant_assist_satellite"


class WindowTests(unittest.TestCase):
    def take(self, reply, age, text="And tomorrow?"):
        windows = fw.Windows()
        with patch("biflok.followup_window.monotonic", return_value=100 + age):
            windows.open("office", reply, 100)
            return windows.take("office", text), windows.take("office", text)

    def test_words_right_after_the_answer_came_through_the_window_once(self):
        first, again = self.take("It is five degrees." * 3, 9)
        self.assertIsNotNone(first)
        self.assertIsNone(again)

    def test_a_wake_word_during_or_long_after_the_answer_did_not(self):
        self.assertIsNone(self.take("x" * 280, 5)[0])
        self.assertIsNone(self.take("Done.", 60)[0])

    def test_a_question_listens_longer(self):
        self.assertIsNone(self.take("Done.", 12.5)[0])
        self.assertTrue(self.take("Which?", 12.5)[0].question)

    def test_closing_words(self):
        for text in ("That's all.", "No, that's all, thanks", "No thanks.", "Nothing else", "I'm good, thank you.",
                     "Good night", "Bye!", "Okay, that's it.", "Thanks, that's all.",
                     "Thank you. Good night!", "Okay, thanks, bye."):
            self.assertTrue(fw.CLOSING.fullmatch(text), text)
        for text in ("That's all wrong", "Nothing works", "Good night lights", "No, the kitchen", "I'm good at maths",
                     "Thanks, and tomorrow?", "Thank you, now turn it off"):
            self.assertIsNone(fw.CLOSING.fullmatch(text), text)


class ClosingReplyTests(unittest.TestCase):
    def reply(self, text, previous=None, window=None, cut=None):
        return closing_reply(SimpleNamespace(text=text, satellite_id=OFFICE, previous_assistant_reply=previous,
                                             _window=window, _cut=cut))

    def test_a_goodbye_that_talks_over_the_answer_never_brings_the_answer_back(self):
        self.assertEqual(self.reply("Thanks, that's all.", cut=object()), "Any time.")
        self.assertEqual(self.reply("That's all.", window=object()), "Okay.")
        self.assertEqual(self.reply("Good night.", previous="It is five degrees."), "Good night.")

    def test_words_that_may_answer_a_question_go_to_the_model(self):
        self.assertIsNone(self.reply("Nothing else.", previous="Shall I add anything else?"))
        self.assertIsNone(self.reply("Good night"))
        self.assertIsNone(self.reply("And tomorrow?", cut=object()))


class ReopenTests(unittest.IsolatedAsyncioTestCase):
    async def done(self, reply, body, **kwargs):
        return await Base().done(reply, {"satellite_id": OFFICE, **body}, **kwargs)

    async def reopens(self, reply="Owls can't move their eyes.", **body):
        return (await self.done(reply, body))[0]["continue_conversation"]

    async def test_every_answer_reopens_only_where_it_is_switched_on(self):
        self.assertTrue(await self.reopens())
        self.assertTrue(await self.reopens(satellite_id="assist_satellite.kitchen_speaker_assist_satellite"))
        self.assertTrue(await self.reopens(satellite_id="assist_satellite.bathroom_bathroom_assistant_assist_satellite"))
        self.assertFalse(await self.reopens(satellite_id="assist_satellite.kids_room"))
        off, _ = await self.done("Owls.", {}, preferences=ConversationSettings(followup_satellites=[]))
        self.assertFalse(off["continue_conversation"])

    async def test_the_end_of_a_conversation_and_music_do_not(self):
        for text in ("Good night", "Play some jazz", "Resume the music"):
            self.assertFalse(await self.reopens("Okay.", text=text), text)

    async def test_a_classifier_that_never_answered_does_not_end_it_after_a_wake_word(self):
        trace = SimpleNamespace(device_command=False, signals=None, route=SimpleNamespace(
            reason="fallback", classifier="unavailable", capabilities=["general"]))
        state = SimpleNamespace(bridge=None)
        turn = Turn(text="Is it cold outside?", satellite_id=OFFICE)
        with patch("biflok.conversation.playback_states", return_value={}):
            self.assertTrue(may_follow_up(state, turn, trace, "Five degrees."))
            turn._window = fw.Window(0, 1, False)
            self.assertFalse(may_follow_up(state, turn, trace, "Five degrees."))

    async def test_a_failed_turn_and_a_room_playing_something_do_not(self):
        self.assertFalse((await self.done("Owls", {}, fail=True))[0]["continue_conversation"])
        playing, _ = await self.done("Owls.", {"bridge_id": "fixture"}, playing=True)
        self.assertFalse(playing["continue_conversation"])


class UnpromptedRouteTests(unittest.IsolatedAsyncioTestCase):
    async def route(self, text, verdict, unprompted=True):
        seen = []

        async def classifier(text, hints, context):
            seen.append(context)
            return verdict

        result = await Router(Catalog(), None, classifier).route(RoutingInput(
            text=text, satellite_id=OFFICE, area="office", unprompted=unprompted, previous_expert="generalist",
            previous_reply="It is five degrees and cloudy.", previous_turn_age_seconds=6))
        return result, seen

    def verdict(self, sure, ignore=False, reason="request"):
        return ModelRoute(expert="home", capabilities=["weather"], confidence=.9, ignore=ignore,
                          addressed_to_assistant=sure, reason=reason)

    async def test_the_classifier_reads_every_topic_and_has_to_be_surer(self):
        text = "The weather was terrible when we drove home"
        result, seen = await self.route(text, self.verdict(.55))
        self.assertEqual(result.lane, "silent")
        self.assertTrue(seen[0].unprompted)
        result, _ = await self.route(text, self.verdict(.9, True, "overheard_people"))
        self.assertEqual(result.lane, "silent")

    async def test_a_follow_up_is_answered(self):
        result, _ = await self.route("And what about tomorrow", self.verdict(.95, reason="followup"))
        self.assertNotEqual(result.lane, "silent")

    async def test_without_a_verdict_chatter_stays_unanswered(self):
        result, _ = await self.route("Yeah he said the weather was awful", None)
        self.assertEqual((result.lane, result.reason), ("silent", "classifier_unavailable"))

    async def test_who_was_spoken_to_is_asked_on_its_own(self):
        def respond(request):
            body = json.loads(request.content)
            if not body.get("logprobs") and "Saturday" in body["messages"][1]["content"]:
                return httpx.Response(500)
            if body.get("logprobs"):
                ours = any(day in body["messages"][1]["content"] for day in ("tomorrow", "Saturday"))
                return httpx.Response(200, json={"choices": [{"logprobs": {"content": [{"top_logprobs": [
                    {"token": "A", "logprob": math.log(.95 if ours else .02)}]}]}}]})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "expert": "home", "capabilities": ["weather"], "confidence": .4, "ignore": True,
                "addressed_to_assistant": .1, "reason": "overheard_people", "room": None})}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            classify = build_classifier(client, Backend(url="http://open-mic.test/v1", model="fixture"))
            context = ClassifierContext(previous_reply="Five degrees.", unprompted=True)
            kept = await classify("And tomorrow?", set(), context)
            left = await classify("Did you lock the car?", set(), context)
            asked = await classify("And tomorrow?", set(), ClassifierContext())
            carried = await classify("And Saturday?", set(), ClassifierContext(
                previous_reply="Five degrees.", previous_expert="home", unprompted=True))
        self.assertEqual((kept.ignore, round(kept.addressed_to_assistant, 2), kept.capabilities), (False, .95, ["weather"]))
        self.assertTrue(left.ignore)
        self.assertTrue(asked.ignore)
        self.assertEqual((carried.expert, carried.ignore), ("home", False))


if __name__ == "__main__":
    unittest.main()
