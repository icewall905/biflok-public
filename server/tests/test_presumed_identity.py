"""Somebody saying who they are to a room that does not recognise their voice."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.conversation import Turn, TurnTrace, identity_gap_line, said_name
from biflok.identity import Principal


class SaidNameTests(unittest.TestCase):
    def test_a_name_given_about_themselves(self):
        self.assertEqual(said_name("It's Hugo, turn the kitchen lights on"), "Hugo")
        self.assertEqual(said_name("This is Mila."), "Mila")
        self.assertEqual(said_name("I'm Lena"), "Lena")

    def test_words_that_are_not_a_name(self):
        self.assertIsNone(said_name("It's the kitchen"))
        self.assertIsNone(said_name("Turn the light off"))
        self.assertIsNone(said_name("It's 8 o'clock"))

    def test_turn_1742_a_guest_is_not_a_name(self):
        for text in ("I'm a guest. Please set a timer for 10 minutes.", "I'm guest", "I am a visitor",
                     "I'm just a guest"):
            with self.subTest(text=text):
                self.assertIsNone(said_name(text))


class IdentityGapTests(unittest.TestCase):
    def test_the_line_says_how_to_be_recognised(self):
        line = identity_gap_line(Principal(None, "household", "satellite", shared=True), False)
        self.assertIn("I didn't catch who's speaking", line)
        self.assertIn('say \'it\'s Hugo\'', line)
        self.assertNotIn("say you need to know who is asking", line)

    def test_turns_1741_1742_room_timers_are_not_scripted_as_a_refusal(self):
        for principal in (Principal(None, "household", "satellite", ("no mapped identity",), shared=True),
                          Principal("lily", "probable", "speaker_id", kind="child", shared=True)):
            line = identity_gap_line(principal, False, house=True, room_timers=True)
            self.assertIn("calendar, mail, reminders, lists and packages", line)
            self.assertNotIn("reminders, timers", line)
            self.assertIn("Timers at this speaker belong to the room: use timers.* for anyone, "
                          "guests included, and never ask who is speaking.", line)

    def test_a_recognised_person_is_told_nothing(self):
        gap = Principal("hugo", "recognized", "speaker_id")
        self.assertEqual(identity_gap_line(gap, True), "")


class PresumedIdentityTests(unittest.IsolatedAsyncioTestCase):
    def app(self):
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        return app

    async def prepare(self, app, turn, person=None):
        with (
            patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
            patch("biflok.conversation.named_person", return_value=person),
        ):
            await TurnTrace().prepare(turn, SimpleNamespace(app=app), authenticated_ha=True)
        return turn._principal

    async def test_a_name_said_in_the_room_makes_a_probable_speaker(self):
        turn = Turn(text="It's Hugo", satellite_id="assist_satellite.kitchen")
        principal = await self.prepare(self.app(), turn, {"key": "hugo", "kind": "adult", "rules": None})
        self.assertEqual((principal.person_key, principal.trust), ("hugo", "probable"))

    async def test_a_name_nobody_knows_changes_nothing(self):
        turn = Turn(text="It's Zebedee", satellite_id="assist_satellite.kitchen")
        self.assertEqual((await self.prepare(self.app(), turn)).trust, "household")

    async def test_the_room_keeps_the_guess_for_its_lights(self):
        app = self.app()
        await self.prepare(app, Turn(text="It's Hugo", satellite_id="assist_satellite.kitchen"),
                           {"key": "hugo", "kind": "adult", "rules": None})
        lights = await self.prepare(app, Turn(text="Kitchen lights off", satellite_id="assist_satellite.kitchen"))
        self.assertEqual((lights.person_key, lights.trust), ("hugo", "probable"))

    async def test_the_guess_does_not_reach_the_calendar(self):
        app = self.app()
        await self.prepare(app, Turn(text="It's Hugo", satellite_id="assist_satellite.kitchen"),
                           {"key": "hugo", "kind": "adult", "rules": None})
        calendar = await self.prepare(app, Turn(text="What is on my calendar today?",
                                                satellite_id="assist_satellite.kitchen"))
        self.assertEqual(calendar.trust, "household")

    async def test_the_guess_does_not_outlive_its_seconds(self):
        app = self.app()
        await self.prepare(app, Turn(text="It's Hugo", satellite_id="assist_satellite.kitchen"),
                           {"key": "hugo", "kind": "adult", "rules": None})
        with patch("biflok.conversation.monotonic", return_value=10**9):
            lights = await self.prepare(app, Turn(text="Kitchen lights off",
                                                 satellite_id="assist_satellite.kitchen"))
        self.assertEqual(lights.trust, "household")

    async def test_turn_1742_a_guest_does_not_inherit_the_last_name_said_in_the_room(self):
        app = self.app()
        await self.prepare(app, Turn(text="It's Hugo", satellite_id="assist_satellite.kitchen"),
                           {"key": "hugo", "kind": "adult", "rules": None})
        guest = await self.prepare(app, Turn(text="I'm a guest. Please set a timer for 10 minutes.",
                                             satellite_id="assist_satellite.kitchen"))
        self.assertEqual((guest.person_key, guest.trust), (None, "household"))
