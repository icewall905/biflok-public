"""Short playback commands skip, pause or resume whatever is playing without a model."""

from datetime import UTC, datetime
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from biflok import fast_path, identity, pipeline
from biflok.config import Backend, Settings
from biflok.conversation import Turn
from biflok.now_playing import NowPlaying, PlayerNow
from biflok.tools.execution import Budget
from biflok.tools.policy import Actor, Context

from test_music import OFFICE, Harness

SATELLITE = "assist_satellite.kitchen_speaker_assist_satellite"


class CommandTests(unittest.TestCase):
    def test_commands_that_match(self):
        cases = {
            "Skip this track.": "next", "skip": "next", "Next song please": "next",
            "hey mycroft skip the song": "next", "Spring over": "next", "næste sang": "next",
            "previous track": "previous", "go back a song": "previous", "forrige nummer": "previous",
            "pause": "pause", "Pause the music!": "pause", "pause musikken": "pause",
            "resume the music": "resume", "play again": "resume", "fortsæt musikken": "resume",
        }
        for said, action in cases.items():
            with self.subTest(said=said):
                self.assertEqual(fast_path.media_command(said), action)

    def test_longer_sentences_do_not_match(self):
        for said in ("skip the meeting tomorrow", "can you skip breakfast for me", "pause for a second and tell me",
                     "what is the next song", "next week remind me", "play jazz in the kitchen"):
            with self.subTest(said=said):
                self.assertIsNone(fast_path.media_command(said))


class ReplayTurn442Tests(unittest.IsolatedAsyncioTestCase):
    """Turn 442: an unrecognised voice in the kitchen says "Skip this track."."""

    def state(self, *, playing=True):
        players = [PlayerNow(OFFICE, "Office speaker", "office", "playing" if playing else "idle",
                             "Jazz for dinner", "Various", None, 0.4, (), datetime.now(UTC))]
        return SimpleNamespace(
            settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                              tools_enabled=True, fast_path_mode="active"),
            now_playing=NowPlaying(players, time.monotonic(), True),
        )

    def turn(self):
        turn = Turn(text="Skip this track.", satellite_id=SATELLITE, area_id="kitchen",
                    device_id="88e7ae74742fca04c761d5748a0da87e")
        turn._principal = identity.Principal(None, "household", "satellite", ("no mapped identity",), None, True)
        return turn

    async def test_the_skip_reaches_the_playing_speaker_without_asking_who_speaks(self):
        harness = Harness()
        harness.fake.players = [{"entity_id": OFFICE, "name": "Office speaker", "state": "playing",
                                 "group_members": [], "volume_level": 0.4}]
        harness.fake.playing.add(OFFICE)
        runtime = SimpleNamespace(registry=harness.registry, executor=harness.executor, budget=Budget())
        turn = self.turn()
        context = Context(uuid4(), Actor(pipeline.actor_id(turn._principal, turn)), allow_writes=True)
        stages = []
        with patch.object(pipeline, "runtime_for", return_value=runtime), \
                patch.object(pipeline, "turn_context", return_value=context):
            reply = await fast_path.respond(self.state(), turn, lambda stage, started, outcome="ok":
                                            stages.append((stage, outcome)))
        self.assertEqual(harness.fake.service("media_next_track"), {"entity_id": OFFICE})
        self.assertTrue(reply.startswith("Skipped"))
        self.assertNotIn("who", reply.casefold())
        self.assertIn(("route.fast.media.next", "applied"), stages)

    async def test_nothing_playing_leaves_it_to_the_model(self):
        # The players are asked, because the snapshot lags a song that just started.
        harness = Harness()
        harness.fake.players = [{"entity_id": OFFICE, "name": "Office speaker", "state": "idle",
                                 "group_members": [], "volume_level": 0.4}]
        runtime = SimpleNamespace(registry=harness.registry, executor=harness.executor, budget=Budget())
        with patch("biflok.fast_path.pipeline.runtime_for", return_value=runtime):
            reply = await fast_path.media_reply(self.state(playing=False), self.turn(), "active",
                                                lambda *args: None, 0.0)
        self.assertIsNone(reply)
        self.assertNotIn("media_next_track", [service for service, _ in harness.fake.bodies])

    async def test_skip_timeout_reports_uncertainty_without_replaying_the_write(self):
        from test_music import Fake

        fake = Fake(control_result="timeout", players=[
            {"entity_id": OFFICE, "name": "Office speaker", "state": "playing",
             "group_members": [], "volume_level": 0.4},
        ])
        fake.playing.add(OFFICE)
        harness = Harness(fake=fake)
        runtime = SimpleNamespace(registry=harness.registry, executor=harness.executor, budget=Budget())
        turn = self.turn()
        context = Context(uuid4(), Actor(pipeline.actor_id(turn._principal, turn)), allow_writes=True)
        with (patch.object(pipeline, "runtime_for", return_value=runtime),
              patch.object(pipeline, "turn_context", return_value=context)):
            reply = await fast_path.respond(self.state(), turn, lambda *_: None)
        self.assertEqual(reply, pipeline.UNCERTAIN)
        self.assertEqual(sum(r.method == "POST" for r in fake.requests), 1)
