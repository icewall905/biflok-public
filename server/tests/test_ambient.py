"""What the room around a satellite is playing, read from the caches alone.

Every case builds a bridge snapshot and a now-playing snapshot by hand: no Home
Assistant is contacted, and any attempt would fail the test.
"""

from datetime import datetime, timedelta, timezone
import unittest
from types import SimpleNamespace

import json

import httpx

from biflok import bridge, now_playing
from biflok.conversation_settings import ConversationSettings
from biflok.routing import ambient
from biflok.tools.providers import subtitles

LIVING = "living_room"
KITCHEN = "kitchen"
TV = "media_player.living_room_tv"
SPEAKER = "media_player.kitchen_speaker_3"
STARTED = datetime(2026, 12, 10, 20, 15, tzinfo=timezone.utc)
JELLYFIN = subtitles.Server(kind="jellyfin", url="http://media.invalid", token="token-a")
SUBTITLES = """1
00:01:15,000 --> 00:01:18,000
There's a guy on the stairs.

2
00:01:35,000 --> 00:01:38,000
Nobody move.
"""
JELLYFIN_ANSWERS = {
    "/Sessions": (200, json.dumps([{
        "NowPlayingItem": {"Id": "abc", "Name": "The Bear", "Type": "Episode"},
        "PlayState": {"PositionTicks": 800_000_000, "IsPaused": False},
    }])),
    "/Items/abc/PlaybackInfo": (200, json.dumps({"MediaSources": [{"MediaStreams": [
        {"Type": "Video"},
        {"Type": "Subtitle", "DeliveryUrl": "/Videos/abc/source/Subtitles/2/Stream.srt"},
    ]}]})),
    "/Videos/abc/source/Subtitles/2/Stream.srt": (200, SUBTITLES),
}


def player(entity_id: str, area: str, *, title: str = "Nightswimming", artist: str = "R.E.M.",
           state: str = "playing", changed_at: datetime = STARTED) -> now_playing.PlayerNow:
    """One player as the music snapshot keeps it."""
    return now_playing.PlayerNow(
        player=entity_id, name=entity_id.split(".", 1)[1], area=area, state=state, title=title,
        artist=artist, album=None, volume=0.3, group_members=(), changed_at=changed_at,
    )


class MediaStateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = SimpleNamespace(bridge=bridge.BridgeCache())

    def snapshot(self, entities: dict[str, tuple[str, str | None]]) -> None:
        self.state.bridge.snapshots["home-1"] = (object(), {
            entity_id: bridge.EntityState(state=state, area_id=area)
            for entity_id, (state, area) in entities.items()
        })

    def music(self, *players: now_playing.PlayerNow, age: float = 0.0) -> None:
        now_playing.publish(self.state, list(players), context=True)
        self.state.now_playing.read_at -= age

    async def test_a_quiet_room_has_nothing_playing(self):
        self.snapshot({TV: ("off", LIVING)})
        self.assertEqual(await ambient.media_state(self.state, LIVING), ambient.IDLE)
        self.assertFalse((await ambient.media_state(self.state, LIVING)).active)

    async def test_the_television_in_the_room_is_the_media(self):
        self.snapshot({TV: ("playing", LIVING), "light.hall": ("on", LIVING)})
        media = await ambient.media_state(self.state, LIVING)
        self.assertTrue(media.active)
        self.assertEqual((media.kind, media.entity_id), ("tv", TV))
        self.assertIsNone(media.title)

    async def test_the_room_around_the_name_is_the_one_that_counts(self):
        self.snapshot({TV: ("playing", LIVING)})
        self.assertTrue((await ambient.media_state(self.state, "living room")).active)
        self.assertTrue((await ambient.media_state(self.state, ["kitchen", LIVING])).active)

    async def test_another_rooms_television_does_not_count(self):
        self.snapshot({TV: ("playing", LIVING)})
        self.assertEqual(await ambient.media_state(self.state, KITCHEN), ambient.IDLE)

    async def test_a_paused_television_makes_no_noise(self):
        self.snapshot({TV: ("paused", LIVING)})
        self.assertEqual(await ambient.media_state(self.state, LIVING), ambient.IDLE)

    async def test_music_carries_what_is_playing(self):
        self.snapshot({SPEAKER: ("playing", None)})
        self.music(player(SPEAKER, "Kitchen"))
        media = await ambient.media_state(self.state, KITCHEN)
        self.assertEqual((media.active, media.kind), (True, "music"))
        self.assertEqual((media.title, media.artist), ("Nightswimming", "R.E.M."))
        self.assertEqual((media.entity_id, media.since), (SPEAKER, STARTED))

    async def test_the_television_wins_over_the_music_it_is_heard_with(self):
        self.snapshot({TV: ("playing", LIVING), SPEAKER: ("playing", None)})
        self.music(player(SPEAKER, "Kitchen"))
        media = await ambient.media_state(self.state, [LIVING, KITCHEN])
        self.assertEqual(media.kind, "tv")

    async def test_since_is_the_first_read_that_saw_it_playing(self):
        self.snapshot({TV: ("playing", LIVING)})
        first = await ambient.media_state(self.state, LIVING, now=STARTED)
        later = await ambient.media_state(self.state, LIVING, now=STARTED + timedelta(minutes=5))
        self.assertEqual(first.since, STARTED)
        self.assertEqual(later.since, STARTED)

    async def test_a_player_gone_quiet_is_forgotten(self):
        self.snapshot({TV: ("playing", LIVING)})
        await ambient.media_state(self.state, LIVING, now=STARTED)
        self.snapshot({TV: ("off", LIVING)})
        await ambient.media_state(self.state, LIVING, now=STARTED + timedelta(minutes=5))
        self.assertEqual(self.state.ambient_since, {})
        self.snapshot({TV: ("playing", LIVING)})
        again = await ambient.media_state(self.state, LIVING, now=STARTED + timedelta(minutes=9))
        self.assertEqual(again.since, STARTED + timedelta(minutes=9))

    async def test_a_stale_music_snapshot_names_no_music(self):
        self.snapshot({SPEAKER: ("playing", KITCHEN)})
        self.music(player(SPEAKER, "Kitchen"), age=now_playing.STALE_SECONDS + 1)
        media = await ambient.media_state(self.state, KITCHEN)
        self.assertEqual((media.kind, media.title), ("tv", None))

    async def test_a_player_home_assistant_puts_in_no_room_is_left_out(self):
        self.snapshot({TV: ("playing", None)})
        self.assertEqual(await ambient.media_state(self.state, LIVING), ambient.IDLE)

    async def test_no_room_asked_about_answers_nothing(self):
        self.snapshot({TV: ("playing", LIVING)})
        self.assertEqual(await ambient.media_state(self.state, None), ambient.IDLE)
        self.assertEqual(await ambient.media_state(self.state, []), ambient.IDLE)

    async def test_the_answer_costs_no_home_assistant_call(self):
        self.snapshot({TV: ("playing", LIVING)})
        self.music(player(SPEAKER, KITCHEN))
        opened = []

        def refuse(*args, **kwargs):
            opened.append(args)
            raise AssertionError("the hot path must not call Home Assistant")

        original = httpx.AsyncClient
        httpx.AsyncClient = refuse
        try:
            media = await ambient.media_state(self.state, [LIVING, KITCHEN])
        finally:
            httpx.AsyncClient = original
        self.assertEqual(media.kind, "tv")
        self.assertEqual(opened, [])


class AreasTests(unittest.TestCase):
    """Which rooms one satellite's microphone is taken to hear."""

    def test_a_satellite_nobody_mapped_hears_its_own_room(self):
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", KITCHEN), (KITCHEN,))
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", KITCHEN,
                                           ConversationSettings()), (KITCHEN,))

    def test_the_household_map_adds_the_rooms_it_names(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": ["dining", "lounge"]})
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", KITCHEN, settings),
                         (KITCHEN, "dining", "lounge"))

    def test_the_rooms_of_another_satellite_are_not_heard(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.office": ["office"]})
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", KITCHEN, settings), (KITCHEN,))

    def test_the_mic_never_hears_its_own_room_twice(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": [KITCHEN, "Living Room"]})
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", KITCHEN, settings),
                         (KITCHEN, "Living Room"))

    def test_a_room_is_named_once_however_it_is_spelled(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": ["living room", "dining"]})
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", LIVING, settings),
                         (LIVING, "dining"))

    def test_the_map_itself_may_be_passed_instead_of_the_settings(self):
        hearing = {"assist_satellite.kitchen": ["dining"]}
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", KITCHEN, hearing),
                         ambient.areas_for("assist_satellite.kitchen", KITCHEN,
                                           ConversationSettings(ambient_areas=hearing)))

    def test_a_satellite_with_no_room_hears_only_what_was_mapped(self):
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", None), ())
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": ["dining"]})
        self.assertEqual(ambient.areas_for("assist_satellite.kitchen", None, settings), ("dining",))
        self.assertEqual(ambient.areas_for(None, KITCHEN, settings), (KITCHEN,))

    def test_the_rooms_feed_the_media_state(self):
        settings = ConversationSettings(ambient_areas={"assist_satellite.kitchen": ["living room"]})
        rooms = ambient.areas_for("assist_satellite.kitchen", KITCHEN, settings)
        self.assertEqual(ambient.places(rooms), {"kitchen", "living room"})


class SubtitleTests(unittest.IsolatedAsyncioTestCase):
    """Whether a transcript is the caption of the television playing in the room."""

    def setUp(self):
        self.state = SimpleNamespace(bridge=bridge.BridgeCache())

    def snapshot(self, entities: dict[str, tuple[str, str | None]]) -> None:
        self.state.bridge.snapshots["home-1"] = (object(), {
            entity_id: bridge.EntityState(state=state, area_id=area)
            for entity_id, (state, area) in entities.items()
        })

    def watching(self, asked: list[str]) -> list[str]:
        """A media server answering for what it plays, and a record of every request."""
        def handle(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            status, body = JELLYFIN_ANSWERS.get(request.url.path, (404, ""))
            return httpx.Response(status, text=body)

        self.state.media_server = JELLYFIN
        self.state.subtitles_transport = httpx.MockTransport(handle)
        return asked

    async def test_the_caption_of_the_playing_television_silences_the_turn(self):
        self.snapshot({TV: ("playing", LIVING)})
        asked = self.watching([])
        heard = await ambient.overheard(self.state, "Oh, there's a guy on the stairs.", LIVING)
        self.assertEqual((heard.media.kind, heard.subtitles), ("tv", True))
        self.assertEqual(heard.result().lane, "silent")
        self.assertEqual(heard.result().reason, "subtitle_match")
        self.assertIn("/Sessions", asked)

    async def test_words_the_room_is_not_saying_are_left_for_the_gate(self):
        self.snapshot({TV: ("playing", LIVING)})
        self.watching([])
        heard = await ambient.overheard(self.state, "Set a timer for ten minutes.", LIVING)
        self.assertFalse(heard.subtitles)
        self.assertIsNone(heard.result())

    async def test_a_room_with_nothing_playing_is_never_asked_about(self):
        self.snapshot({TV: ("off", LIVING)})
        asked = self.watching([])
        media = await ambient.media_state(self.state, LIVING)
        self.assertFalse(await ambient.subtitle_match(self.state, "Oh, there's a guy on the stairs.", media))
        self.assertEqual(asked, [])

    async def test_music_has_no_captions_to_match(self):
        self.snapshot({SPEAKER: ("playing", KITCHEN)})
        now_playing.publish(self.state, [player(SPEAKER, KITCHEN)], context=True)
        asked = self.watching([])
        media = await ambient.media_state(self.state, KITCHEN)
        self.assertFalse(await ambient.subtitle_match(self.state, "Oh, there's a guy on the stairs.", media))
        self.assertEqual(asked, [])

    async def test_a_house_with_no_media_server_is_never_asked_anything(self):
        self.snapshot({TV: ("playing", LIVING)})
        media = await ambient.media_state(self.state, LIVING)
        self.assertFalse(await ambient.subtitle_match(self.state, "Oh, there's a guy on the stairs.", media))

    async def test_a_media_server_that_is_down_says_nothing(self):
        self.snapshot({TV: ("playing", LIVING)})
        self.state.media_server = JELLYFIN

        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        self.state.subtitles_transport = httpx.MockTransport(refuse)
        media = await ambient.media_state(self.state, LIVING)
        self.assertFalse(await ambient.subtitle_match(self.state, "Oh, there's a guy on the stairs.", media))


class LyricsTests(unittest.IsolatedAsyncioTestCase):
    """Whether a transcript is the song playing rather than something asked of the assistant."""

    MUSIC = ambient.MediaContext(active=True, kind="music", title="Nightswimming",
                                 artist="Fleetwood Mac")

    def test_the_words_of_the_track_that_is_playing_are_the_song(self):
        self.assertTrue(ambient.lyrics("nightswimming deserves a quiet night", self.MUSIC))
        self.assertTrue(ambient.lyrics("this is fleetwood mac on the radio", self.MUSIC))
        self.assertFalse(ambient.lyrics("this is on the radio", self.MUSIC))

    def test_a_chorus_is_heard_as_a_song(self):
        self.assertTrue(ambient.lyrics("oh baby baby baby", self.MUSIC))

    def test_lines_that_chime_are_heard_as_a_song(self):
        self.assertTrue(ambient.lyrics("We were dancing in the street. Moving to the beat.", self.MUSIC))
        self.assertTrue(ambient.lyrics("I will see you on the way. It has been a long day.", self.MUSIC))

    def test_a_request_is_not_a_song(self):
        for text in ("Skip this track.", "Set a timer for ten minutes.", "Is it raining outside?",
                     "Turn the lights down. It is too bright in here."):
            self.assertFalse(ambient.lyrics(text, self.MUSIC), text)

    def test_a_room_with_nothing_playing_has_no_lyrics(self):
        self.assertFalse(ambient.lyrics("oh baby baby baby", ambient.IDLE))
        self.assertFalse(ambient.lyrics("oh baby baby baby", ambient.MediaContext(active=True, kind="tv")))

    async def test_music_makes_its_words_background_and_never_silent(self):
        state = SimpleNamespace(bridge=bridge.BridgeCache())
        state.bridge.snapshots["home-1"] = (object(), {
            SPEAKER: bridge.EntityState(state="playing", area_id=KITCHEN)})
        now_playing.publish(state, [player(SPEAKER, KITCHEN)], context=True)
        heard = await ambient.overheard(state, "oh baby baby baby", KITCHEN)
        self.assertEqual((heard.media.kind, heard.lyrics), ("music", True))
        self.assertTrue(heard.background)
        self.assertIsNone(heard.result())

    async def test_a_quiet_room_hears_nothing_of_its_own(self):
        state = SimpleNamespace(bridge=bridge.BridgeCache())
        heard = await ambient.overheard(state, "oh baby baby baby", KITCHEN)
        self.assertFalse(heard.background)
