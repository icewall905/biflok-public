"""Strict mode: a room watching a film asks to be left alone for a while."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from biflok import conversation
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation import Muted
from biflok.conversation_settings import ConversationSettings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router
from biflok.routing.live import StaticRouting

FILM_LINE = "Under or they're gonna get healed"


class MuteModeTests(unittest.IsolatedAsyncioTestCase):
    """One app, several turns: what the room hears while it is in strict mode."""

    def app(self) -> object:
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.state.live_routing = StaticRouting(Router(Catalog()))
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "Sure."}}]})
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
                response = await api.post("/v1/converse",
                                          json={"text": text, "satellite_id": "assist_satellite.living_room"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_a_film_line_is_silenced_once_the_room_asked(self):
        app = self.app()
        armed = await self.say(app, "Mycroft, movie time")
        self.assertEqual(armed["text"], conversation.MUTED_LINE)
        self.assertIn("assist_satellite.living_room", app.state.mute.rooms)
        heard = await self.say(app, FILM_LINE)
        self.assertTrue(heard["silent"])
        self.assertEqual(heard["text"], "")

    async def test_the_wake_word_and_a_request_still_get_through(self):
        app = self.app()
        await self.say(app, "Mycroft, movie time")
        answered = await self.say(app, "Mycroft, turn off the kitchen lights")
        self.assertFalse(answered["silent"])
        self.assertTrue(answered["text"])

    async def test_im_back_ends_it(self):
        app = self.app()
        await self.say(app, "Mycroft, movie time")
        back = await self.say(app, "Mycroft, I'm back")
        self.assertEqual(back["text"], conversation.UNMUTED_LINE)
        self.assertEqual(app.state.mute.rooms, {})
        heard = await self.say(app, FILM_LINE)
        self.assertFalse(heard["silent"])

    async def test_movie_time_with_the_television_playing_remembers_the_film(self):
        app = self.app()
        playing = {"media_player.living_room_tv": "playing"}
        with patch("biflok.conversation.playback_states", return_value=playing):
            armed = await self.say(app, "Mycroft, movie time")
        self.assertEqual(armed["text"], conversation.MUTED_LINE)
        self.assertTrue(app.state.mute.playing["assist_satellite.living_room"])

    async def test_an_armed_room_is_answered_at_all_only_by_name(self):
        app = self.app()
        await self.say(app, "Mycroft, movie time")
        self.assertTrue((await self.say(app, "turn the lights off"))["silent"])


class MutedTests(unittest.IsolatedAsyncioTestCase):
    """Strict mode's own clock and its two ways out."""

    def read(self, *, addressed: bool = False, decisive: bool = False, media_active: bool = True):
        return SimpleNamespace(addressed=addressed, decisive=decisive, media_active=media_active)

    def test_it_ends_after_three_hours(self):
        rooms = Muted()
        rooms.on("kitchen", playing=True, now=100)
        self.assertTrue(rooms.strict("kitchen", self.read(), now=100 + 60))
        self.assertFalse(rooms.strict("kitchen", self.read(), now=100 + conversation.MUTE_SECONDS + 1))

    def test_a_film_that_stops_lets_the_room_listen_again(self):
        rooms = Muted()
        rooms.on("kitchen", playing=True, now=100)
        self.assertFalse(rooms.strict("kitchen", self.read(media_active=False), now=110))
        self.assertEqual(rooms.rooms, {})

    def test_a_room_that_was_quiet_when_it_asked_is_not_unmuted_by_itself(self):
        rooms = Muted()
        rooms.on("kitchen", playing=False, now=100)
        self.assertTrue(rooms.strict("kitchen", self.read(media_active=False), now=110))

    def test_the_commands(self):
        rooms = Muted()
        self.assertEqual(rooms.command("Mycroft, movie time"), "on")
        self.assertEqual(rooms.command("movie mode, please"), "on")
        self.assertEqual(rooms.command("Mycroft, I'm back"), "off")
        self.assertEqual(rooms.command("stop movie mode"), "off")
        self.assertIsNone(rooms.command("turn off the kitchen lights"))
