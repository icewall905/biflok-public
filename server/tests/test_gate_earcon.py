"""The soft chirp a satellite plays for a turn the gate heard and kept quiet."""

import json
import unittest
from unittest.mock import patch

import httpx

from biflok import conversation
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation_settings import ConversationSettings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.routing.live import StaticRouting

WOKEN = "Hey, Mycroft!"     # the wake word and nothing else: the gate keeps the room quiet
TELEVISION = "um"


def events(response) -> list[tuple[str, dict]]:
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class GateEarconTests(unittest.IsolatedAsyncioTestCase):
    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        app.state.client = None
        return app

    async def converse(self, text: str, preferences: ConversationSettings, *, headers=None):
        app = self.app()
        read = []

        async def saved(engine):
            read.append(engine)
            return preferences, None

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", saved),
            ):
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.living_room"},
                                          headers={"Authorization": "Bearer fixture", **(headers or {})})
        self.assertEqual(response.status_code, 200, response.text)
        return response, read

    async def test_a_wake_word_the_gate_keeps_quiet_is_answered_with_a_chirp(self):
        response, _ = await self.converse(WOKEN, ConversationSettings(gate_earcon=True))
        reply = response.json()
        self.assertTrue(reply["silent"])
        self.assertEqual(reply["earcon"], conversation.EARCON)

    async def test_the_chirp_is_only_played_when_it_was_asked_for(self):
        response, _ = await self.converse(WOKEN, ConversationSettings())
        self.assertTrue(response.json()["silent"])
        self.assertIsNone(response.json().get("earcon"))

    async def test_a_stream_carries_the_chirp_in_its_done_event(self):
        response, _ = await self.converse(WOKEN, ConversationSettings(gate_earcon=True),
                                          headers={"Accept": "text/event-stream"})
        heard = events(response)
        self.assertEqual([kind for kind, _ in heard], ["done"])
        self.assertTrue(heard[-1][1]["silent"])
        self.assertEqual(heard[-1][1]["earcon"], conversation.EARCON)

    async def test_a_line_of_television_is_not_worth_a_setting_read(self):
        """Nothing addressed the assistant, so the saved settings are never read at all."""
        response, read = await self.converse(TELEVISION, ConversationSettings(gate_earcon=True))
        self.assertTrue(response.json()["silent"])
        self.assertIsNone(response.json().get("earcon"))
        self.assertEqual(read, [])

    def test_the_gate_names_the_sound_and_nothing_more(self):
        self.assertTrue(conversation.EARCON.endswith(".mp3"))
        self.assertIn("sound/", conversation.EARCON)
