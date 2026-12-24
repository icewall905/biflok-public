"""The <now_playing> block at the end of every prompt."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import time
import unittest

from biflok import now_playing
from biflok.now_playing import NowPlaying, PlayerNow

NOW = datetime(2026, 12, 10, 5, 43, tzinfo=UTC)


def player(entity, area, state, title=None, artist=None, volume=None, seconds=0, name=None):
    return PlayerNow(entity, name or entity, area, state, title, artist, None, volume, (),
                     NOW - timedelta(seconds=seconds))


def house(*players, context=True, age=0.0):
    return SimpleNamespace(now_playing=NowPlaying(list(players), time.monotonic() - age, context))


class BlockTests(unittest.TestCase):
    def test_this_room_is_marked_and_comes_first(self):
        state = house(
            player("media_player.living", "living room", "playing", "Other Song", "Band", 0.3, seconds=5),
            player("media_player.kitchen", "kitchen", "playing", "Song", "Artist", 0.4, name="Kitchen Speaker"),
        )
        self.assertEqual(now_playing.block(state, "kitchen"), (
            "<now_playing>\n"
            'kitchen (Kitchen Speaker, this room): playing "Song" by Artist · vol 40%\n'
            'living room: playing "Other Song" by Band · vol 30%\n'
            "</now_playing>"))

    def test_paused_follows_playing_and_idle_is_left_out(self):
        state = house(player("media_player.a", "office", "paused", "Album Track", "Other"),
                      player("media_player.b", "garage", "idle"),
                      player("media_player.c", "kitchen", "playing", "Song"))
        lines = now_playing.block(state, None).splitlines()
        self.assertEqual(lines[1], 'kitchen: playing "Song"')
        self.assertEqual(lines[2], 'office: paused "Album Track" by Other')
        self.assertEqual(len(lines), 4)

    def test_nothing_playing_says_so(self):
        state = house(player("media_player.a", "office", "idle"))
        self.assertEqual(now_playing.block(state, "office"), "<now_playing>nothing is playing</now_playing>")

    def test_switched_off_stale_or_missing_gives_no_block(self):
        self.assertEqual(now_playing.block(house(player("m.a", "x", "playing"), context=False), None), "")
        self.assertEqual(now_playing.block(house(player("m.a", "x", "playing"), age=31), None), "")
        self.assertEqual(now_playing.block(SimpleNamespace(), None), "")

    def test_at_most_four_lines(self):
        state = house(*(player(f"m.{n}", f"room {n}", "playing", "S") for n in range(6)))
        self.assertEqual(len(now_playing.block(state, None).splitlines()), 6)


class AreaSpellingTests(unittest.TestCase):
    def test_area_ids_and_room_names_are_one_room(self):
        state = house(player("media_player.lr", "Living Room", "playing", "Song"))
        self.assertIn("this room", now_playing.block(state, "living_room"))
        self.assertEqual(now_playing.pick(state.now_playing.players, "living_room", "next").player,
                         "media_player.lr")

    def test_a_player_area_id_is_said_as_a_room(self):
        from biflok import music
        built = now_playing.build([{"entity_id": "media_player.x", "name": "X", "state": "playing",
                                    "area_id": "living_room"}], music.MusicSettings())
        self.assertEqual(built[0].area, "living room")


class SpeakerRoomPromptTests(unittest.TestCase):
    """Turn 2082: the prompt never said which room "in here" was."""

    def test_the_turn_names_the_speakers_room(self):
        from biflok.conversation import speaker_area_line
        self.assertEqual(speaker_area_line("living_room"),
                         "This request came from the living room speaker; 'here' / 'in here' means the living room.")
        self.assertEqual(speaker_area_line(None), "")

    def test_the_guidance_asks_for_a_read_before_saying_nothing_is_on(self):
        from biflok.conversation import HOUSE_CONTEXT_GUIDANCE
        self.assertIn("call music.now_playing or jellyfin.playing before saying nothing is on",
                      HOUSE_CONTEXT_GUIDANCE)
