"""Verify a satellite listens again when the streamed reply asks a question."""

import json
import unittest
from unittest.mock import patch

import httpx

from biflok.api import create_app
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, Settings
from biflok.conversation import ends_with_question
from biflok.conversation_settings import ConversationSettings
from biflok.identity import Principal
from biflok.llm import ModelError
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.routing.live import StaticRouting


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class QuestionTests(unittest.TestCase):
    def test_question_endings(self):
        self.assertTrue(ends_with_question("Which room? "))
        self.assertTrue(ends_with_question('Did you mean "the lamp?"'))
        self.assertTrue(ends_with_question("Delete it? Say yes within 45 seconds?)"))
        self.assertFalse(ends_with_question("Which room? The office is on."))
        self.assertFalse(ends_with_question(""))


class ContinueConversationTests(unittest.IsolatedAsyncioTestCase):
    async def done(self, reply, body, fail=False, routing=False, preferences=None, playing=False, app=None):
        app = app or create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=routing)
        app.state.bridge = BridgeCache()
        app.state.bridge.snapshots["fixture"] = (
            object(), {"media_player.living_room_tv": EntityState(state="playing" if playing else "idle")},
        )
        if routing:
            app.state.live_routing = StaticRouting(Router(Catalog()))

        async def stream(client, settings, messages, record, *, deadline=None):
            yield reply.pop(0) if isinstance(reply, list) else reply
            if fail:
                raise ModelError("fixture")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation.stream_answer", stream),
                patch("biflok.conversation_settings.get", return_value=(preferences, None)
                      if preferences is not None else (ConversationSettings(), None)),
            ):
                response = await api.post("/v1/converse", json={"text": "Tell me a fun fact about owls.", **body},
                                          headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"})
        received = events(response)
        self.assertEqual(received[-1][0], "done")
        return received[-1][1], app

    async def reopens(self, reply, body, **kwargs) -> bool:
        return (await self.done(reply, body, **kwargs))[0]["continue_conversation"]

    async def test_satellite_question_reopens_listening(self):
        self.assertTrue(await self.reopens("Want another one?", {"satellite_id": "assist_satellite.office"}))

    async def test_statement_does_not(self):
        self.assertFalse(await self.reopens("Owls can't move their eyes.", {"satellite_id": "assist_satellite.office"}))

    async def test_question_without_satellite_does_not(self):
        self.assertFalse(await self.reopens("Want another one?", {}))

    async def test_failed_turn_does_not(self):
        self.assertFalse(await self.reopens("Want another?", {"satellite_id": "assist_satellite.office"}, fail=True))

    async def test_a_question_after_a_fallback_route_does_not_reopen(self):
        self.assertFalse(await self.reopens("Want another one?", {
            "text": "Tell me a fun fact about owls.", "satellite_id": "assist_satellite.office"}, routing=True))

    async def test_a_question_after_a_confident_route_reopens_for_a_recognised_voice(self):
        self.assertTrue(await self.reopens("Which room?", {
            "text": "What is the weather like?", "satellite_id": "assist_satellite.office",
            "speaker": {"status": "recognized", "id": "hugo"},
        }, routing=True))

    async def test_a_question_with_nobody_recognised_stays_shut(self):
        self.assertFalse(await self.reopens("Which room?", {
            "text": "What is the weather like?", "satellite_id": "assist_satellite.office"}, routing=True))

    async def test_a_turn_in_the_window_that_ignores_the_question_goes_silent(self):
        speaking = Principal("hugo", "recognized", "speaker_id", shared=True)
        room = {"text": "What is the weather like?", "satellite_id": "assist_satellite.office"}
        chatter = {"text": "Under or they're gonna get healed", "satellite_id": "assist_satellite.office"}
        with patch("biflok.identity.resolve", return_value=speaking):
            answered, app = await self.done("Which room?", room, routing=True)
            self.assertTrue(answered["continue_conversation"])
            quiet, _ = await self.done("Nothing to say.", chatter, routing=True, app=app)
        self.assertTrue(quiet["silent"])
        self.assertFalse(quiet["continue_conversation"])

    async def test_a_follow_up_that_names_a_topic_stays(self):
        speaking = Principal("hugo", "recognized", "speaker_id", shared=True)
        room = {"text": "What is the weather like?", "satellite_id": "assist_satellite.office"}
        answer = {"text": "the room by the window", "satellite_id": "assist_satellite.office"}
        with patch("biflok.identity.resolve", return_value=speaking):
            answered, app = await self.done("Which room?", room, routing=True)
            self.assertTrue(answered["continue_conversation"])
            kept, _ = await self.done("Which one do you mean?", answer, routing=True, app=app)
        self.assertFalse(kept["silent"])

    async def test_two_silent_turns_end_the_conversation(self):
        room = {"text": "What is the weather like?", "satellite_id": "assist_satellite.office"}
        # Two different lines the room says to itself: the same one twice is a complaint
        # that the assistant heard nothing, and the gate answers that instead of this.
        chatter = [{"text": "Under or they're gonna get healed", "satellite_id": "assist_satellite.office"},
                   {"text": "So there is a guy on the stairs", "satellite_id": "assist_satellite.office"}]
        speaking = Principal("hugo", "recognized", "speaker_id", shared=True)
        with patch("biflok.identity.resolve", return_value=speaking):
            done, app = await self.done("Which room?", room, routing=True)
            self.assertTrue(done["continue_conversation"])
            for line in chatter:
                quiet, app = await self.done("Nothing to say.", line, routing=True, app=app)
                self.assertTrue(quiet["silent"])
            again, _ = await self.done("Which room?", room, routing=True, app=app)
        self.assertTrue(again["silent"] is False)
        self.assertFalse(again["continue_conversation"])

    async def test_a_room_with_the_television_on_gets_a_short_window(self):
        voiced = {"text": "What is the weather like?", "satellite_id": "assist_satellite.office",
                  "bridge_id": "fixture", "speaker": {"status": "recognized", "id": "hugo"}}
        preferences = ConversationSettings(followup_window_media_seconds=4)
        playing, _ = await self.done("Which room?", voiced, routing=True, preferences=preferences, playing=True)
        self.assertTrue(playing["continue_conversation"])
        self.assertEqual(playing["followup_window_s"], 4)
        quiet, _ = await self.done("Which room?", voiced, routing=True, preferences=preferences)
        self.assertTrue(quiet["continue_conversation"])
        self.assertNotIn("followup_window_s", quiet)
