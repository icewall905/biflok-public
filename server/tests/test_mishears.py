"""What the transcriber wrote, and what the person said. The first group is from real turns."""

import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from biflok import fast_path, home_control, pipeline
from biflok.conversation import Turn
from biflok.mishears import correct
from biflok.routing.catalog import Catalog
from biflok.routing.engine import ModelRoute, Router, RoutingInput

NAMES = ("Fennel", "Lady Agatha", "Tabletop", "Kids night light")


@patch.dict(os.environ, {"BIFLOK_MISHEARD_NAMES": "Fennel=funnel|final; Lady Agatha=lady agaffa"})
class Mishears(unittest.TestCase):
    def test_heard_wrong(self):
        for heard, said in {
            "Duck the vacuum.": "Dock the vacuum.",
            "Sends Juicy home.": "Send Dreamy home.",
            "Trying on the TV?": "Turn on the TV?",
            "Around the TV.": "Turn on the TV.",
            "Said the kids night lights 25%.": "Set the kids night lights 25%.",
            "I said a meatball timer for 10 minutes.": "Set a meatball timer for 10 minutes.",
            "Set the timer for what 12 minutes.": "Set the timer for 12 minutes.",
            "Turn off the ceiling light and Funnel.": "Turn off the ceiling light and Fennel.",
            "Turn off the final lamp.": "Turn off Fennel lamp.",
            "Set kids from light to purple.": "Set the kids room light to purple.",
            "What sounds a goat make?": "What sound does a goat make?",
            "I add coffee to the shopping list.": "Add coffee to the shopping list.",
            "The microphone that the kids' iPads are 25% brightness.":
                "Set the kids' night light to 25% brightness.",
            "Turn of the lights": "Turn off the lights",
            "Turn on Lady Agaffa": "Turn on Lady Agatha",
            "Turn off the fennal": "Turn off the Fennel",
        }.items():
            with self.subTest(heard=heard):
                self.assertEqual(correct(heard, NAMES)[0], said)

    def test_left_alone(self):
        for text in (
            "Remind me to duck the vacuum", "Send a message to Pia that I said a timer", "Turn it half way.",
            "And add milk to the shopping list", "Put cinnamon on the list", "I said the car was red.",
            "Turn on the heater", "Turn on the radio", "What did he say about Warner?", "The end of the day.",
            "Turn off the Fennel lamp", "Set a timer for ten minutes", "Dock the vacuum", "Add me too",
        ):
            with self.subTest(text=text):
                self.assertEqual(correct(text, NAMES), (text, []))


class NaturalReplies(unittest.TestCase):
    def test_the_lights_are_this_rooms(self):
        here = SimpleNamespace(satellite_id="s", area_id="living_room")
        for text in ("Turn off the lights.", "Switch the lights off please", "turn off the lights in here"):
            self.assertEqual(pipeline.room_lights_request(here, text), "Turn off all the living room lights")
            self.assertEqual(home_control.room_sweep(pipeline.room_lights_request(here, text)).room, "living room")
        self.assertIsNone(pipeline.room_lights_request(here, "Turn off the kitchen lights"))
        self.assertIsNone(pipeline.room_lights_request(SimpleNamespace(satellite_id=None, area_id="office"),
                                                       "Turn off the lights"))

    def test_volume(self):
        for text, wanted in {
            "Set volume to 20%.": {"action": "volume", "level": .2}, "Volume forty": {"action": "volume", "level": .4},
            "Turn the volume down a bit": {"action": "volume_down"}, "Louder!": {"action": "volume_up"},
            "Turn it down": None, "Set the light to 20%": None, "volume 200": None,
            "Decrease the kitchen volume by 10%.": {"action": "volume_down", "by": .1, "room": "kitchen"},
            "Lower the volume in the living room by 15%": {"action": "volume_down", "by": .15, "room": "living room"},
            "Turn the volume up by twenty percent": {"action": "volume_up", "by": .2},
            "Raise the music volume by 5%": {"action": "volume_up", "by": .05},
            "Turn the volume by 10%": None, "Decrease the TV volume by 10%": None, "lower the volume by 0": None,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(fast_path.volume_command(text), wanted)

    def test_it_is_the_room_whose_lights_were_just_switched(self):
        def ask(text, previous, satellite="s"):
            return pipeline.room_lights_again(SimpleNamespace(
                satellite_id=satellite, previous_assistant_reply=previous), text)

        self.assertEqual(ask("Turn it off.", "The office lights are on."), "Turn off all the office lights")
        self.assertEqual(ask("Turn them off again", "The kids room lights are on."), "Turn off all the kids room lights")
        self.assertIsNone(ask("Turn it off.", "The office lights are on, except the ceiling."))
        self.assertIsNone(ask("Turn it off.", "Starting jazz here."))
        self.assertIsNone(ask("What time is it?", "The office lights are on."))
        self.assertIsNone(ask("Turn it off.", "The office lights are on.", satellite=None))

    def test_dreamy_in_a_room(self):
        self.assertEqual(correct("Start dreaming in the kitchen.", NAMES)[0], "Start Dreamy in the kitchen.")
        self.assertEqual(correct("I was dreaming in the kitchen.", NAMES)[1], [])

    def test_it_after_the_light_is_the_room(self):
        turn = Turn(text="Turn it off.", satellite_id="s", area_id="office", history=[
            {"role": "user", "content": "Turn on the light."}, {"role": "assistant", "content": "The office lights are on."}])
        state = SimpleNamespace(settings=SimpleNamespace(tool_selection="decay"))
        for previous in ("The office lights are on.", None):
            turn.previous_assistant_reply = previous
            self.assertEqual(pipeline.decay_light_request(state, turn, turn.text), "Turn off all the office lights")

    def test_already_off_is_a_claim_after_a_refused_change(self):
        said = "The office lights were already off \u2014 nothing to turn off."
        budget = SimpleNamespace(writes=0, refusals={("light_control", "x"): "requested_target_mismatch"})
        self.assertEqual(pipeline.checked(said, budget), pipeline.NO_CHANGE)
        self.assertEqual(pipeline.checked(said, SimpleNamespace(writes=0, refusals={})), said)

    def test_it_is_the_timer_just_named(self):
        rice, pudding, plain = ({"label": label} for label in ("rice", "Rice pudding", "Timer"))
        for reply, expected in {"Rice timer set for 12 minutes.": [rice], "Timer set for 5 minutes.": [plain],
                                "Pasta timer set for 5 minutes.": [], None: [],
                                "Rice pudding timer has 4 minutes left.": [pudding]}.items():
            with self.subTest(reply=reply):
                self.assertEqual(fast_path.timers_spoken_of([rice, pudding, plain], reply), expected)

    def test_music_named_plainly(self):
        for text, what in {"Play some relaxing jazz.": "relaxing jazz", "put on some christmas music": "christmas music",
                           "Play music": None, "Play Frozen": None, "Play the news": None,
                           "Play jazz in the kitchen": None, "Play a video of rock music": None}.items():
            with self.subTest(text=text):
                self.assertEqual(fast_path.play_request(text), what)
        self.assertEqual(fast_path.media_command("Stop the music."), "stop")
        self.assertEqual(fast_path.media_command("Skip this song."), "next")

    def test_timer_change_phrases(self):
        for text in ("actually make it ten minutes.", "change the pasta timer to 12 minutes", "no, make that 5 minutes"):
            self.assertIsNotNone(fast_path.CHANGE_TIMER.fullmatch(text), text)
        for text in ("make it blue", "set a timer for ten minutes", "make it 20 percent"):
            self.assertIsNone(fast_path.CHANGE_TIMER.fullmatch(text), text)

    def test_thanks_needs_a_reply_before_it(self):
        turn = SimpleNamespace(satellite_id="s", text="Thanks!", previous_assistant_reply="Done.")
        self.assertIn(fast_path.thanks_reply(turn), fast_path.WELCOMES)
        turn.previous_assistant_reply = None
        self.assertIsNone(fast_path.thanks_reply(turn))


class SpokenToUs(unittest.IsolatedAsyncioTestCase):
    """Words the classifier says are for us are answered, whatever their topic."""

    async def route(self, text, verdict, *, playing=False, age=None):
        async def classify(*_):
            return ModelRoute(**verdict) if verdict else None

        router = Router(Catalog(), None, classify)
        return await router.route(RoutingInput(
            text=text, area="office", satellite_id="s", previous_reply="The office lamp is on." if age else None,
            previous_turn_age_seconds=age), media_active=playing)

    def verdict(self, addressed, reason="request"):
        return dict(expert="chat", capabilities=["general"], confidence=.9, ignore=False,
                    addressed_to_assistant=addressed, reason=reason)

    async def test_small_talk_to_us_is_answered(self):
        self.assertNotEqual((await self.route("I'm cold.", self.verdict(.9))).lane, "silent")
        self.assertEqual((await self.route("I'm cold.", self.verdict(.9, "overheard_people"))).lane, "silent")
        self.assertEqual((await self.route("I'm cold.", self.verdict(.6), playing=True)).lane, "silent")

    async def test_a_question_judged_a_reaction(self):
        ignored = dict(self.verdict(.85, "reaction"), ignore=True)
        self.assertNotEqual((await self.route("Is there anything you can't do?", ignored)).lane, "silent")
        unflagged = self.verdict(.85, "reaction")
        self.assertNotEqual((await self.route("Is there anything you can't do?", unflagged)).lane, "silent")
        self.assertEqual((await self.route("Oh wow, amazing", unflagged)).lane, "silent")
        self.assertEqual((await self.route("Is there anything you can't do?", ignored, playing=True)).lane, "silent")
        self.assertEqual((await self.route("Oh wow, amazing", ignored)).lane, "silent")

    async def test_no_verdict(self):
        self.assertNotEqual((await self.route("What does subclinical mean?", None)).lane, "silent")
        self.assertEqual((await self.route("What does subclinical mean?", None, playing=True)).lane, "silent")
        self.assertNotEqual((await self.route("Same for the others", None, age=8)).lane, "silent")
        self.assertEqual((await self.route("Same for the others", None)).lane, "silent")
