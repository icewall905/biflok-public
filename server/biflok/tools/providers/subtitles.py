"""Read what the media server has captioned, and match a transcript to it.

A television in the room speaks the words that reach the microphone, and the film or
episode playing often carries its own subtitles: the same words, in order, written down.
Matching a transcript against them is the surest sign that a turn is overheard rather than
addressed to the assistant, and it needs no model.

Jellyfin and Plex each answer the two questions this needs: what is playing now and where
it has got to, and the subtitle track of that item. The track is read once per item and
kept, because a track does not change while one thing plays, and a session reading is kept
for a few seconds, so a burst of turns in the same room costs one request. A server that
says nothing is playing, or an item with no subtitle track, is kept as "nothing to read"
for the same few seconds: a household that never turns subtitles on is not asked twice a
turn.

Everything here is HTTP against the media server's own API, so a test hands it an
``httpx.MockTransport`` and no television is contacted.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from time import monotonic
from typing import Literal
import xml.etree.ElementTree as ElementTree

import httpx

# The words said within this many seconds either side of the playing position. Transcription
# lags the room, and a caption can carry a line for a few seconds.
WINDOW_SECONDS = 20.0
# How alike a transcript and a caption line have to be, ignoring word order.
MATCH_RATIO = 0.6
# A session reading is kept this long: the caption window is forty seconds wide.
READ_SECONDS = 5.0
# A subtitle track is kept this long, and only this many of them.
KEEP_SECONDS = 3600.0
MAX_TRACKS = 8
TIMEOUT = httpx.Timeout(5, connect=3)

STAMP = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
TIMING = re.compile(r"^\s*(?P<start>\S+)\s*-->\s*(?P<end>\S+)")
MARKUP = re.compile(r"<[^>]*>|\{\\[^}]*\}")
WORDS = re.compile(r"[a-z0-9']+")
# The kinds of thing whose captions matter: an episode or a film, never an album.
VIDEO = frozenset({"episode", "movie", "video", "musicvideo", "clip"})


@dataclass(frozen=True)
class Server:
    """One media server the house can read subtitles from."""

    kind: Literal["jellyfin", "plex"]
    url: str
    token: str


@dataclass(frozen=True)
class Playing:
    """What the media server is playing, and how far into it the room is."""

    item: str
    title: str | None
    position: float


@dataclass(frozen=True)
class Cue:
    """One subtitle line, from when it appears to when it is replaced."""

    start: float
    end: float
    text: str


def seconds(stamp: str) -> float:
    """A subtitle timing as seconds: ``00:01:20,500`` and ``00:01:20.500`` both say 80.5."""
    match = STAMP.fullmatch(stamp.strip())
    if match is None:
        raise ValueError(f"Not a subtitle timing: {stamp}")
    hours, minutes, whole, fraction = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(whole) + int(fraction.ljust(3, "0")) / 1000


def cues(document: str) -> tuple[Cue, ...]:
    """The cues of one SRT or WebVTT track, in the order they are said."""
    found: list[Cue] = []
    for block in re.split(r"\n\s*\n", document.replace("\r\n", "\n").replace("\r", "\n")):
        rows = block.strip().split("\n")
        index = next((number for number, row in enumerate(rows) if TIMING.match(row)), None)
        if index is None:
            continue
        timing = TIMING.match(rows[index])
        try:
            start, end = seconds(timing["start"]), seconds(timing["end"])
        except ValueError:
            continue
        text = " ".join(MARKUP.sub("", " ".join(rows[index + 1:])).split())
        if text:
            found.append(Cue(start=start, end=end, text=text))
    return tuple(sorted(found, key=lambda cue: cue.start))


def window(track: Sequence[Cue], position: float, *, seconds: float = WINDOW_SECONDS) -> tuple[str, ...]:
    """The caption lines carrying on within this many seconds of the playing position."""
    return tuple(cue.text for cue in track
                 if cue.end >= position - seconds and cue.start <= position + seconds)


def tokens(text: str) -> set[str]:
    return set(WORDS.findall(text.casefold()))


def ratio(first: str, second: str) -> float:
    """How alike two lines are from nothing to everything, with word order made to count for none.

    The words both lines share are compared with each line in turn, so a transcription that
    dropped a word or added one still scores high: "Oh, there's a guy on the stairs" against
    its own caption is one word apart.
    """
    left, right = tokens(first), tokens(second)
    if not left or not right:
        return 0.0
    common = left & right
    if not common:
        return 0.0
    shared = " ".join(sorted(common))
    return max(_alike(shared, " ".join(sorted(left))), _alike(shared, " ".join(sorted(right))))


def _alike(first: str, second: str) -> float:
    return SequenceMatcher(None, first, second).ratio()


def match(utterance: str, lines: Sequence[str], *, threshold: float = MATCH_RATIO) -> bool:
    """Whether one transcript is one of these caption lines, loosely enough for speech.

    A caption breaks a sentence over two cues, so each line is tried alone and together
    with the line after it.
    """
    spoken_words = utterance.strip()
    if not spoken_words or not lines:
        return False
    together = [*lines, *(" ".join(pair) for pair in zip(lines, lines[1:]))]
    return max(ratio(spoken_words, line) for line in together) >= threshold


def headers(server: Server) -> dict[str, str]:
    """The token a media server expects, in the header it expects it in."""
    if server.kind == "plex":
        return {"X-Plex-Token": server.token, "Accept": "application/xml"}
    return {"X-Emby-Token": server.token, "Accept": "application/json"}


def jellyfin_stream(document: dict) -> str | None:
    """Where Jellyfin serves the first subtitle stream of an item, when it has one."""
    for source in document.get("MediaSources") or ():
        for stream in source.get("MediaStreams") or ():
            if str(stream.get("Type") or "").casefold() == "subtitle" and stream.get("DeliveryUrl"):
                return str(stream["DeliveryUrl"])
    return None


def jellyfin_playing(document) -> Playing | None:
    """The video session Jellyfin is playing, when it is playing one."""
    for session in document if isinstance(document, list) else ():
        item = session.get("NowPlayingItem") or {}
        play_state = session.get("PlayState") or {}
        if not item.get("Id") or str(item.get("Type") or "").casefold() not in VIDEO:
            continue
        if play_state.get("IsPaused"):
            continue
        ticks = play_state.get("PositionTicks") or 0
        return Playing(item=str(item["Id"]), title=item.get("Name"), position=float(ticks) / 10_000_000)
    return None


def plex_stream(document: str) -> str | None:
    """Where Plex serves the first subtitle stream of an item, when it has one."""
    for stream in ElementTree.fromstring(document).iter("Stream"):
        if str(stream.get("streamType")) == "3" and stream.get("key"):
            return str(stream.get("key"))
    return None


def plex_playing(document: str) -> Playing | None:
    """The video session Plex is playing, when it is playing one."""
    for video in ElementTree.fromstring(document).iter("Video"):
        if not video.get("ratingKey"):
            continue
        return Playing(item=str(video.get("ratingKey")), title=video.get("title"),
                       position=float(video.get("viewOffset") or 0) / 1000)
    return None


async def now_playing(client: httpx.AsyncClient, server: Server) -> Playing | None:
    """What the media server is playing now, or nothing when the house is not watching."""
    if server.kind == "plex":
        answer = await client.get("/status/sessions", headers=headers(server))
        answer.raise_for_status()
        return plex_playing(answer.text)
    answer = await client.get("/Sessions", headers=headers(server))
    answer.raise_for_status()
    return jellyfin_playing(answer.json())


async def read_track(client: httpx.AsyncClient, server: Server, item: str) -> tuple[Cue, ...]:
    """One item's subtitle track, read from the media server; nothing when it has none."""
    if server.kind == "plex":
        listed = await client.get(f"/library/metadata/{item}", headers=headers(server))
        listed.raise_for_status()
        where = plex_stream(listed.text)
        if where is None:
            return ()
        answer = await client.get(where, headers=headers(server), params={"encoding": "utf-8"})
    else:
        listed = await client.get(f"/Items/{item}/PlaybackInfo", headers=headers(server))
        listed.raise_for_status()
        where = jellyfin_stream(listed.json())
        if where is None:
            return ()
        answer = await client.get(where, headers=headers(server))
    answer.raise_for_status()
    return cues(answer.text)


class Reading:
    """What the media server said, kept for the turns that follow.

    A track is kept per item for as long as one thing plays. The lines being said are kept
    for a few seconds only, because that is how long a caption window stays right.
    """

    def __init__(self, *, keep_seconds: float = KEEP_SECONDS, read_seconds: float = READ_SECONDS,
                 limit: int = MAX_TRACKS) -> None:
        self.keep_seconds = keep_seconds
        self.read_seconds = read_seconds
        self.limit = limit
        self.tracks: OrderedDict[str, tuple[float, tuple[Cue, ...]]] = OrderedDict()
        self.lines: tuple[str, ...] | None = None
        self.read_at = 0.0

    def track(self, item: str) -> tuple[Cue, ...] | None:
        """The track kept for this item, or nothing when it was never read."""
        kept = self.tracks.get(item)
        if kept is None:
            return None
        stamped, track = kept
        if monotonic() - stamped > self.keep_seconds:
            del self.tracks[item]
            return None
        self.tracks.move_to_end(item)
        return track

    def keep(self, item: str, track: Sequence[Cue]) -> tuple[Cue, ...]:
        """Keep one item's track, and forget the ones least recently asked about."""
        kept = tuple(track)
        self.tracks[item] = (monotonic(), kept)
        self.tracks.move_to_end(item)
        while len(self.tracks) > self.limit:
            self.tracks.popitem(last=False)
        return kept

    def recent(self) -> tuple[str, ...] | None:
        """The lines read a moment ago, or nothing when they are too old to trust."""
        if self.lines is None or monotonic() - self.read_at > self.read_seconds:
            return None
        return self.lines

    def remember(self, lines: Sequence[str]) -> None:
        self.lines = tuple(lines)
        self.read_at = monotonic()


async def track(client: httpx.AsyncClient, server: Server, item: str, *,
                reading: Reading | None = None) -> tuple[Cue, ...]:
    """One item's subtitle track, read once and then kept."""
    if reading is not None and (kept := reading.track(item)) is not None:
        return kept
    found = await read_track(client, server, item)
    return found if reading is None else reading.keep(item, found)


async def lines(client: httpx.AsyncClient, server: Server, *, reading: Reading | None = None) -> tuple[str, ...]:
    """The caption lines being said now, or nothing when there is nothing to read."""
    if reading is not None and (kept := reading.recent()) is not None:
        return kept
    try:
        watching = await now_playing(client, server)
        found: tuple[str, ...] = ()
        if watching is not None:
            found = window(await track(client, server, watching.item, reading=reading), watching.position)
    except (httpx.HTTPError, ElementTree.ParseError, ValueError, KeyError, TypeError, IndexError):
        # Reading subtitles only ever saves a turn; a broken media server says nothing.
        return ()
    if reading is not None:
        reading.remember(found)
    return found


async def overheard(client: httpx.AsyncClient, server: Server, utterance: str, *,
                    reading: Reading | None = None) -> bool:
    """Whether this transcript is the caption of what the media server is playing."""
    return match(utterance, await lines(client, server, reading=reading))
