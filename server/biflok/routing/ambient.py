"""What the room around a satellite is playing, read out of memory.

A turn has to know whether the television or the music is on where the person stood, and
a turn must never wait for Home Assistant to say so. The answer is built from the two
caches the API already keeps: the state snapshot each integration bridge pushes
(``app.state.bridge``) and the Music Assistant snapshot rebuilt every few seconds
(:mod:`biflok.now_playing`). Nothing here asks Home Assistant anything. The one request
this module makes is to the media server's own API, for the captions of what it plays
(:func:`subtitle_match`), and only for a room whose television is already playing.

A playing player the music snapshot does not know is read as the television. Music in
this house is Music Assistant's, so whatever else a room is playing is a video: a TV, a
media server, a console. A player Home Assistant puts in no room is left out, because
nothing can be said about which room hears it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
import re
from typing import Literal

import httpx

from .. import now_playing
from ..tools.providers import subtitles

# A paused player makes no noise: nobody talks over it and the room is quiet again.
PLAYING = frozenset({"playing", "buffering"})
MEDIA_PLAYER = "media_player."
KINDS = ("tv", "music", "none")
# The routing reason a transcript taken from the room's own captions goes silent with.
SUBTITLE_REASON = "subtitle_match"
# A word sung again this often, and the endings of two lines that chime, are what a song
# sounds like to a microphone. Both only weigh in while music plays, and neither silences a
# turn: they ask the classifier to decide.
SUNG_AGAIN = 3
RHYMING = 0.6
CHIME = re.compile(r"[.!?;]+")
WORD = re.compile(r"[a-z0-9']+")
VOWELS = frozenset("aeiouy")
# Words a chorus and a request both repeat.
IGNORED = frozenset({"the", "and", "you", "that", "this", "for", "with", "are", "was", "not",
                     "but", "all", "can", "get", "got", "out", "she", "her", "his", "him", "they"})


@dataclass(frozen=True)
class MediaContext:
    """What one room is playing, as a turn in it needs to know."""

    active: bool = False
    kind: Literal["tv", "music", "none"] = "none"
    title: str | None = None
    artist: str | None = None
    entity_id: str | None = None
    # When what is playing started: the snapshot's own stamp for music, the first read
    # that saw the player playing for the rest.
    since: datetime | None = None


IDLE = MediaContext()


def place(value: str | None) -> str:
    """One room name as the house compares it: case, spaces and underscores do not count."""
    return " ".join(str(value or "").replace("_", " ").casefold().split())


def places(area_id: str | Sequence[str] | None) -> frozenset[str]:
    """The rooms an area argument stands for: one name, or every room the mic hears."""
    if area_id is None:
        return frozenset()
    names = [area_id] if isinstance(area_id, str) else list(area_id)
    return frozenset(name for name in (place(value) for value in names) if name)


def hearing(settings) -> Mapping[str, Sequence[str]]:
    """The saved satellite-to-rooms map, whichever way the caller passed the settings."""
    saved = getattr(settings, "ambient_areas", settings)
    return saved if isinstance(saved, Mapping) else {}


def areas_for(satellite_id: str | None, area_id: str | None = None,
              settings=None) -> tuple[str, ...]:
    """The rooms one satellite hears: its own, then the ones the household mapped to it.

    ``settings`` is the loaded :class:`ConversationSettings`, or the ``ambient_areas``
    map itself. A satellite always hears the room it stands in, so that room comes first
    whether or not the household listed it; a satellite nobody mapped hears only its own.
    """
    rooms: list[str] = [area_id] if area_id else []
    named = hearing(settings).get(satellite_id) if satellite_id else None
    rooms.extend(named or ())
    kept: dict[str, str] = {}
    for room in rooms:
        if isinstance(room, str) and room.strip() and place(room) not in kept:
            kept[place(room)] = room.strip()
    return tuple(kept.values())


def reported(state) -> dict[str, object]:
    """The media players the bridges last reported, without asking Home Assistant."""
    bridge = getattr(state, "bridge", None)
    if bridge is None:
        return {}
    try:
        known = bridge.states()
    except Exception:  # noqa: BLE001 - an unreadable snapshot only means no media
        return {}
    return {entity_id: entity for entity_id, entity in known.items()
            if entity_id.startswith(MEDIA_PLAYER)}


def remembered(state, playing: Iterable[str]) -> dict[str, datetime]:
    """When each of these players was first seen playing; a player gone quiet is forgotten."""
    seen = getattr(state, "ambient_since", None)
    if not isinstance(seen, dict):
        seen = state.ambient_since = {}
    listening = set(playing)
    for entity_id in [entity_id for entity_id in seen if entity_id not in listening]:
        del seen[entity_id]
    return seen


def _order(item: MediaContext) -> tuple:
    """The television before the music, and the most recently started first within each."""
    return (KINDS.index(item.kind), -(item.since.timestamp() if item.since else 0.0))


async def media_state(state, area_id: str | Sequence[str] | None, *,
                      now: datetime | None = None) -> MediaContext:
    """What is playing in this room, or in any of these rooms, from the caches alone."""
    rooms = places(area_id)
    if not rooms:
        return IDLE
    music = {player.player: player for player in now_playing.current(state)}
    playing = {entity_id: entity for entity_id, entity in reported(state).items()
               if str(getattr(entity, "state", "")).casefold() in PLAYING}
    seen = remembered(state, playing)
    stamp = now or datetime.now(timezone.utc)
    found: list[MediaContext] = []
    for entity_id, entity in playing.items():
        player = music.get(entity_id)
        room = place(player.area if player is not None else getattr(entity, "area_id", None))
        if room not in rooms:
            continue
        if player is not None:
            found.append(MediaContext(active=True, kind="music", title=player.title,
                                      artist=player.artist, entity_id=entity_id,
                                      since=player.changed_at))
        else:
            found.append(MediaContext(active=True, kind="tv", entity_id=entity_id,
                                      since=seen.setdefault(entity_id, stamp)))
    return min(found, key=_order) if found else IDLE


def media_server(state) -> subtitles.Server | None:
    """The media server whose captions can be read, when the household has connected one."""
    server = getattr(state, "media_server", None)
    return server if isinstance(server, subtitles.Server) else None


def reading(state) -> subtitles.Reading:
    """What the media server said last, kept across the turns of one room."""
    kept = getattr(state, "subtitle_reading", None)
    if not isinstance(kept, subtitles.Reading):
        kept = state.subtitle_reading = subtitles.Reading()
    return kept


async def subtitle_match(state, text: str, media: MediaContext) -> bool:
    """Whether these words are the caption of the television that is playing in the room."""
    server = media_server(state)
    if not media.active or media.kind != "tv" or server is None:
        return False
    transport = getattr(state, "subtitles_transport", None)
    try:
        async with httpx.AsyncClient(base_url=server.url, transport=transport,
                                     timeout=subtitles.TIMEOUT) as client:
            return await subtitles.overheard(client, server, text, reading=reading(state))
    except httpx.HTTPError:
        return False


@dataclass(frozen=True)
class Overheard:
    """What the room's own noise says about one transcript."""

    media: MediaContext = IDLE
    subtitles: bool = False
    lyrics: bool = False

    @property
    def reason(self) -> str | None:
        """The reason this turn is the room talking rather than the person, if it is."""
        return SUBTITLE_REASON if self.subtitles else None

    @property
    def background(self) -> bool:
        """Whether the words are probably the room's own, so the classifier has to decide."""
        return self.subtitles or self.lyrics

    def result(self):
        """The silent route for a transcript the room spoke first, or nothing at all."""
        reason = self.reason
        if reason is None:
            return None
        from .engine import RouteResult  # imported here so reading a room needs no router

        return RouteResult(lane="silent", reason=reason)


async def overheard(state, text: str, area_id: str | Sequence[str] | None = None) -> Overheard:
    """Read the room a transcript came from, and whether the words are the room's own."""
    media = await media_state(state, area_id)
    return Overheard(media=media, subtitles=await subtitle_match(state, text, media),
                     lyrics=lyrics(text, media))


def sang(text: str) -> list[str]:
    """The words of a transcript, in the order they were heard."""
    return WORD.findall(text.casefold())


def named(text: str, media: MediaContext) -> bool:
    """Whether the words name the track that is playing, by its title or its artist."""
    heard = set(sang(text))
    artist = [word for word in sang(media.artist or "") if len(word) > 2]
    if artist and all(word in heard for word in artist):
        return True
    title = [word for word in sang(media.title or "") if len(word) > 3 and word not in IGNORED]
    if not title:
        return False
    found = [word for word in title if word in heard]
    return len(found) >= min(2, len(title))


def repeated(text: str) -> bool:
    """Whether one word is said over and over, as a chorus does."""
    words = [word for word in sang(text) if len(word) > 2 and word not in IGNORED]
    return any(words.count(word) >= SUNG_AGAIN for word in set(words))


def rime(word: str) -> str:
    """The end of a word from its first vowel on: what two lines that rhyme have in common."""
    return next((word[index:] for index, letter in enumerate(word) if letter in VOWELS), word)


def rhyming(text: str) -> bool:
    """Whether the ends of two lines chime, as sung lines do.

    "night" and "light" rhyme outright, and "street" and "beat" nearly do, which is closer
    to what a caption of a song looks like than spelling the endings out in full.
    """
    endings = [(sang(sentence) or [""])[-1] for sentence in CHIME.split(text)]
    endings = [ending for ending in endings if len(ending) >= 3]
    return any(first != second and SequenceMatcher(None, rime(first), rime(second)).ratio() >= RHYMING
               for first, second in zip(endings, endings[1:]))


def lyrics(text: str, media: MediaContext) -> bool:
    """Whether these words are the song that is playing rather than a request to the assistant."""
    if not media.active or media.kind != "music":
        return False
    return named(text, media) or repeated(text) or rhyming(text)
