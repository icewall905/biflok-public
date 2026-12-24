"""Reading a media server's captions, and matching a transcript against them.

Every request goes through an ``httpx.MockTransport``, so no media server is contacted.
"""

import json
import unittest

import httpx

from biflok.tools.providers import subtitles

JELLYFIN = subtitles.Server(kind="jellyfin", url="http://media.invalid", token="token-a")
PLEX = subtitles.Server(kind="plex", url="http://media.invalid", token="token-b")

SRT = """1
00:01:15,000 --> 00:01:18,000
<i>There's a guy on the stairs.</i>

2
00:01:35,000 --> 00:01:38,000
Nobody move.
"""

VTT = """WEBVTT

00:20.000 --> 00:23.000
{\\an8}Put the kettle on
and wait for me.

cue-2
00:24.000 --> 00:26.000
Right.
"""

JELLYFIN_SESSIONS = [{
    "NowPlayingItem": {"Id": "abc", "Name": "The Bear", "Type": "Episode"},
    "PlayState": {"PositionTicks": 800_000_000, "IsPaused": False},
}]

JELLYFIN_PLAYBACK = {"MediaSources": [{"MediaStreams": [
    {"Type": "Video"},
    {"Type": "Subtitle", "DeliveryUrl": "/Videos/abc/source/Subtitles/2/Stream.srt"},
]}]}

JELLYFIN_SILENT = {"MediaSources": [{"MediaStreams": [{"Type": "Video"}]}]}

PLEX_SESSIONS = """<MediaContainer>
  <Video ratingKey="42" title="The Bear" viewOffset="80000">
    <Media><Part><Stream streamType="3" key="/library/streams/9" format="srt"/></Part></Media>
  </Video>
</MediaContainer>"""

PLEX_METADATA = """<MediaContainer>
  <Video ratingKey="42"><Media><Part>
    <Stream streamType="1" key="/library/streams/1"/>
    <Stream streamType="3" key="/library/streams/9" format="srt"/>
  </Part></Media></Video>
</MediaContainer>"""


def transport(asked: list[str], answers: dict[str, tuple[int, str]]) -> httpx.MockTransport:
    """A media server that answers these paths and records every request."""
    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        status, body = answers.get(request.url.path, (404, ""))
        return httpx.Response(status, text=body)
    return httpx.MockTransport(handle)


class ParsingTests(unittest.TestCase):
    def test_srt_keeps_its_lines_in_order_without_the_markup(self):
        track = subtitles.cues(SRT)
        self.assertEqual([cue.text for cue in track],
                         ["There's a guy on the stairs.", "Nobody move."])
        self.assertEqual((track[0].start, track[0].end), (75.0, 78.0))

    def test_webvtt_is_read_too(self):
        track = subtitles.cues(VTT)
        self.assertEqual([(cue.start, cue.text) for cue in track],
                         [(20.0, "Put the kettle on and wait for me."), (24.0, "Right.")])

    def test_a_timing_may_be_written_with_a_comma_or_a_point(self):
        self.assertEqual(subtitles.seconds("00:01:20,500"), 80.5)
        self.assertEqual(subtitles.seconds("00:01:20.500"), 80.5)
        self.assertEqual(subtitles.seconds("01:00:00.000"), 3600.0)
        with self.assertRaises(ValueError):
            subtitles.seconds("soon")

    def test_the_window_is_twenty_seconds_either_side(self):
        track = subtitles.cues(SRT)
        self.assertEqual(subtitles.window(track, 76.0), ("There's a guy on the stairs.", "Nobody move."))
        self.assertEqual(subtitles.window(track, 200.0), ())


class MatchTests(unittest.TestCase):
    def test_a_transcript_matches_its_own_caption(self):
        self.assertGreaterEqual(subtitles.ratio("Oh, there's a guy on the stairs.", "There's a guy on the stairs."), .6)
        self.assertTrue(subtitles.match("Oh, there's a guy on the stairs.", ["There's a guy on the stairs."]))

    def test_a_caption_split_over_two_lines_still_matches(self):
        captions = ["Put the kettle on", "and wait for me."]
        self.assertTrue(subtitles.match("put the kettle on and wait for me", captions))

    def test_unrelated_words_do_not_match(self):
        self.assertLess(subtitles.ratio("set a timer for ten minutes", "There's a guy on the stairs."), .6)
        self.assertFalse(subtitles.match("set a timer for ten minutes", subtitles.window(subtitles.cues(SRT), 76.0)))

    def test_everything_but_the_caption_scores_nothing(self):
        self.assertEqual(subtitles.ratio("", "There's a guy on the stairs."), 0.0)
        self.assertEqual(subtitles.ratio("There's a guy", ""), 0.0)
        self.assertEqual(subtitles.ratio("hello there", "run away"), 0.0)
        self.assertFalse(subtitles.match("", []))
        self.assertFalse(subtitles.match("anything at all", []))


class ReadingTests(unittest.TestCase):
    def test_a_track_is_read_once_per_item(self):
        kept = subtitles.Reading()
        track = subtitles.cues(SRT)
        self.assertIsNone(kept.track("abc"))
        self.assertEqual(kept.keep("abc", track), track)
        self.assertEqual(kept.track("abc"), track)

    def test_a_track_is_forgotten_when_it_is_too_old(self):
        kept = subtitles.Reading(keep_seconds=0)
        kept.keep("abc", subtitles.cues(SRT))
        self.assertIsNone(kept.track("abc"))

    def test_the_lines_are_kept_for_a_moment_only(self):
        kept = subtitles.Reading(read_seconds=0)
        self.assertIsNone(kept.recent())
        kept.remember(("Nobody move.",))
        self.assertIsNone(kept.recent())
        kept.read_seconds = 60
        kept.remember(("Nobody move.",))
        self.assertEqual(kept.recent(), ("Nobody move.",))

    def test_only_the_items_asked_about_most_recently_are_kept(self):
        kept = subtitles.Reading(limit=2)
        for item in ("a", "b", "c"):
            kept.keep(item, subtitles.cues(SRT))
        self.assertEqual(list(kept.tracks), ["b", "c"])


class JellyfinTests(unittest.IsolatedAsyncioTestCase):
    """A Jellyfin server answering for what it plays and what it has captioned."""

    async def test_the_caption_of_what_is_playing_is_recognised(self):
        asked: list[str] = []
        answers = {"/Sessions": (200, json.dumps(JELLYFIN_SESSIONS)),
                   "/Items/abc/PlaybackInfo": (200, json.dumps(JELLYFIN_PLAYBACK)),
                   "/Videos/abc/source/Subtitles/2/Stream.srt": (200, SRT)}
        async with httpx.AsyncClient(base_url=JELLYFIN.url,
                                     transport=transport(asked, answers)) as client:
            kept = subtitles.Reading(read_seconds=0)
            self.assertTrue(await subtitles.overheard(client, JELLYFIN, "Oh, there's a guy on the stairs.",
                                                      reading=kept))
            self.assertTrue(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs",
                                                      reading=kept))
        self.assertEqual(asked.count("/Videos/abc/source/Subtitles/2/Stream.srt"), 1)
        self.assertEqual(asked.count("/Items/abc/PlaybackInfo"), 1)

    async def test_a_reading_is_kept_for_a_burst_of_turns(self):
        asked: list[str] = []
        answers = {"/Sessions": (200, json.dumps(JELLYFIN_SESSIONS)),
                   "/Items/abc/PlaybackInfo": (200, json.dumps(JELLYFIN_PLAYBACK)),
                   "/Videos/abc/source/Subtitles/2/Stream.srt": (200, SRT)}
        async with httpx.AsyncClient(base_url=JELLYFIN.url,
                                     transport=transport(asked, answers)) as client:
            kept = subtitles.Reading()
            self.assertTrue(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs",
                                                      reading=kept))
            self.assertTrue(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs",
                                                      reading=kept))
        self.assertEqual(asked, ["/Sessions", "/Items/abc/PlaybackInfo",
                                 "/Videos/abc/source/Subtitles/2/Stream.srt"])

    async def test_an_item_with_no_subtitles_is_not_asked_about_twice(self):
        asked: list[str] = []
        answers = {"/Sessions": (200, json.dumps(JELLYFIN_SESSIONS)),
                   "/Items/abc/PlaybackInfo": (200, json.dumps(JELLYFIN_SILENT))}
        async with httpx.AsyncClient(base_url=JELLYFIN.url,
                                     transport=transport(asked, answers)) as client:
            kept = subtitles.Reading(read_seconds=0)
            self.assertFalse(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs",
                                                       reading=kept))
            self.assertFalse(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs",
                                                       reading=kept))
        self.assertEqual(asked.count("/Items/abc/PlaybackInfo"), 1)

    async def test_nothing_playing_is_read_as_nothing_to_say(self):
        asked: list[str] = []
        async with httpx.AsyncClient(base_url=JELLYFIN.url,
                                     transport=transport(asked, {"/Sessions": (200, "[]")})) as client:
            kept = subtitles.Reading()
            self.assertEqual(await subtitles.lines(client, JELLYFIN, reading=kept), ())
            self.assertFalse(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs",
                                                       reading=kept))
        self.assertEqual(asked, ["/Sessions"])

    async def test_a_paused_session_is_not_the_rooms_noise(self):
        paused = [{**JELLYFIN_SESSIONS[0], "PlayState": {"PositionTicks": 800_000_000, "IsPaused": True}}]
        asked: list[str] = []
        async with httpx.AsyncClient(base_url=JELLYFIN.url, transport=transport(
                asked, {"/Sessions": (200, json.dumps(paused))})) as client:
            self.assertEqual(await subtitles.lines(client, JELLYFIN), ())

    async def test_a_broken_server_says_nothing_rather_than_failing_a_turn(self):
        asked: list[str] = []
        async with httpx.AsyncClient(base_url=JELLYFIN.url,
                                     transport=transport(asked, {"/Sessions": (500, "boom")})) as client:
            self.assertFalse(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs"))
            self.assertEqual(await subtitles.lines(client, JELLYFIN), ())

    async def test_a_media_server_that_is_not_there_says_nothing(self):
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no server", request=request)

        async with httpx.AsyncClient(base_url=JELLYFIN.url, transport=httpx.MockTransport(refuse)) as client:
            self.assertFalse(await subtitles.overheard(client, JELLYFIN, "There's a guy on the stairs"))


class PlexTests(unittest.IsolatedAsyncioTestCase):
    """A Plex server answering in its own XML for what it plays and has captioned."""

    async def test_the_caption_of_what_is_playing_is_recognised(self):
        asked: list[str] = []
        answers = {"/status/sessions": (200, PLEX_SESSIONS),
                   "/library/metadata/42": (200, PLEX_METADATA),
                   "/library/streams/9": (200, SRT)}
        async with httpx.AsyncClient(base_url=PLEX.url,
                                     transport=transport(asked, answers)) as client:
            self.assertTrue(await subtitles.overheard(client, PLEX, "Oh there's a guy on the stairs"))
        self.assertEqual(asked, ["/status/sessions", "/library/metadata/42", "/library/streams/9"])

    async def test_an_item_with_no_subtitle_stream_is_read_as_nothing(self):
        asked: list[str] = []
        answers = {"/status/sessions": (200, PLEX_SESSIONS),
                   "/library/metadata/42": (200, '<MediaContainer><Video ratingKey="42"/></MediaContainer>')}
        async with httpx.AsyncClient(base_url=PLEX.url,
                                     transport=transport(asked, answers)) as client:
            self.assertEqual(await subtitles.lines(client, PLEX), ())
        self.assertEqual(asked, ["/status/sessions", "/library/metadata/42"])

    async def test_unreadable_xml_says_nothing(self):
        asked: list[str] = []
        async with httpx.AsyncClient(base_url=PLEX.url,
                                     transport=transport(asked, {"/status/sessions": (200, "not xml")})) as client:
            self.assertEqual(await subtitles.lines(client, PLEX), ())
