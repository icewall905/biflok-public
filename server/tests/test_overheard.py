""""What did you hear?": the room can check what the gate let go by, and why (U06)."""

import unittest
from unittest.mock import patch

import httpx

from biflok import conversation
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation import NOTHING_OVERHEARD, Overheard, overheard_line
from biflok.conversation_settings import ConversationSettings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.routing.live import StaticRouting

SATELLITE = "assist_satellite.living_room"


class OverheardStoreTests(unittest.TestCase):
    def test_the_last_line_per_satellite_for_a_quarter_of_an_hour(self):
        lines = Overheard()
        lines.remember(SATELLITE, "Oh, there's a guy on the stairs.", None, True, now=100)
        lines.remember(SATELLITE, "What? What the fuck?", "reaction", False, now=110)
        lines.remember("assist_satellite.kitchen", "Right.", "isolated_word", False, now=110)
        self.assertEqual(lines.last(SATELLITE, now=120), ("What? What the fuck?", "reaction", False))
        self.assertIsNone(lines.last(SATELLITE, now=110 + conversation.OVERHEARD_SECONDS + 1))
        self.assertIsNone(lines.last(None))

    def test_the_answer_names_the_line_and_the_reason(self):
        self.assertEqual(overheard_line(("Oh, there's a guy on the stairs.", "classifier_ignore", True)),
                         'I heard "Oh, there\'s a guy on the stairs", and it sounded like the TV.')
        self.assertEqual(overheard_line(("Right.", "isolated_word", False)),
                         'I heard "Right", and it was a single word on its own.')
        self.assertEqual(overheard_line(None), NOTHING_OVERHEARD)

    def test_a_long_line_is_cut_short(self):
        line = overheard_line((" ".join(["word"] * 30), "dialogue", False))
        self.assertIn("…", line)
        self.assertLess(len(line.split()), 30)

    def test_the_question_is_recognised(self):
        for said in ("What did you hear?", "Mycroft, what did you just hear", "Why didn't you answer?"):
            with self.subTest(said=said):
                self.assertTrue(conversation.OVERHEARD_ASK.search(said))
        self.assertIsNone(conversation.OVERHEARD_ASK.search("Did you hear the news today?"))


class OverheardTurnTests(unittest.IsolatedAsyncioTestCase):
    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "Model answer."}}]})
        ))
        self.addAsyncCleanup(client.aclose)
        app.state.client = client
        return app

    async def say(self, app, text: str) -> dict:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(ConversationSettings(), None)),
            ):
                response = await api.post("/v1/converse", json={"text": text, "satellite_id": SATELLITE},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_the_room_hears_what_was_let_go_by(self):
        app = self.app()
        ignored = await self.say(app, "What? What the fuck?")
        self.assertTrue(ignored["silent"])
        asked = await self.say(app, "What did you hear?")
        self.assertFalse(asked["silent"])
        self.assertEqual(asked["text"], 'I heard "What? What the fuck", and it sounded like a reaction, not a question.')

    async def test_nothing_let_go_by_yet(self):
        asked = await self.say(self.app(), "Mycroft, what did you hear?")
        self.assertEqual(asked["text"], NOTHING_OVERHEARD)

    async def test_it_is_answered_in_a_room_that_asked_to_be_left_alone(self):
        app = self.app()
        await self.say(app, "Mycroft, movie time")
        await self.say(app, "Under or they're gonna get healed")
        asked = await self.say(app, "what did you hear")
        self.assertFalse(asked["silent"])
        self.assertIn("stay quiet during the film", asked["text"])
