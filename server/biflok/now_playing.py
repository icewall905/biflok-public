"""What the house is playing, read on a timer and answered without waiting.

Music Assistant knows the state of every player, but a conversation turn must never wait for
it. The API process keeps one snapshot on ``app.state`` and rebuilds it every few seconds, so
the prompt and the music tools read what is on out of memory. Each entry says which player it
is, which room the household gave it, what it plays, how loud it is and when it last changed;
a group that is playing is listed once, without the members it plays through.

A snapshot older than half a minute is not answered with at all. When music is switched off or
the Home Assistant connection is missing, the task reads nothing and the house reports nothing
playing, rather than a room that went quiet an hour ago.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import time

import httpx

from . import background, lists, music
from .settings_store import HomeAssistantSettings

LOGGER = logging.getLogger("uvicorn.error")
# How often the snapshot is rebuilt while Music Assistant answers.
REFRESH_SECONDS = 5.0
# A snapshot older than this is not answered with at all.
STALE_SECONDS = 30.0
# While Music Assistant is failing, read again this often instead of every few seconds.
RETRY_SECONDS = 30.0
LoadSettings = Callable[[], Awaitable[music.MusicSettings]]
OpenConnection = Callable[[], Awaitable[HomeAssistantSettings]]


@dataclass(frozen=True)
class PlayerNow:
    """One Music Assistant player as the house is using it now."""

    player: str
    name: str
    area: str | None
    state: str | None
    title: str | None
    artist: str | None
    album: str | None
    volume: float | None
    group_members: tuple[str, ...]
    changed_at: datetime


@dataclass
class NowPlaying:
    """The last snapshot, and the moment of the read that produced it."""

    players: list[PlayerNow] = field(default_factory=list)
    # time.monotonic(), so a changed wall clock cannot make a fresh read look stale.
    read_at: float = 0.0
    # Whether the prompt carries the snapshot: music on, a connection, and the switch on.
    context: bool = False


def current(state) -> list[PlayerNow]:
    """The house as last read, or nothing once that read is more than half a minute old."""
    cache = getattr(state, "now_playing", None)
    if not isinstance(cache, NowPlaying) or not cache.players:
        return []
    if time.monotonic() - cache.read_at > STALE_SECONDS:
        return []
    return list(cache.players)


def publish(state, players: list[PlayerNow], *, context: bool = False) -> None:
    """Keep a snapshot for the turns that follow."""
    state.now_playing = NowPlaying(players=players, read_at=time.monotonic(), context=context)


def in_area(player: PlayerNow, area: str | None) -> bool:
    """Whether a player stands in a room, however either side spells it (living_room, Living Room)."""
    return bool(area and player.area and music.area_key(player.area) == music.area_key(area))


CONTEXT_LINES = 4
SHOWN_STATES = ("playing", "paused")


def _line(player: PlayerNow, area: str | None) -> str:
    here = in_area(player, area)
    place = player.area or player.name
    named = player.name and player.name != player.player and player.name.casefold() != (player.area or "").casefold()
    detail = [player.name] if player.area and named else []
    if here:
        detail.append("this room")
    label = f"{place} ({', '.join(detail)})" if detail else place
    what = f'"{player.title}"' if player.title else "something"
    if player.artist:
        what += f" by {player.artist}"
    line = f"{label}: {player.state} {what}"
    if player.state == "playing" and isinstance(player.volume, (int, float)):
        line += f" \u00b7 vol {round(float(player.volume) * 100)}%"
    return line


def block(state, area: str | None) -> str:
    """The <now_playing> block for the end of the prompt, or nothing when it is off or stale.

    Playing players come first, then paused ones, the turn's own room first within each.
    """
    cache = getattr(state, "now_playing", None)
    if not isinstance(cache, NowPlaying) or not cache.context:
        return ""
    if time.monotonic() - cache.read_at > STALE_SECONDS:
        return ""
    shown = [player for player in cache.players if player.state in SHOWN_STATES]
    if not shown:
        return "<now_playing>nothing is playing</now_playing>"

    def order(player: PlayerNow):
        here = in_area(player, area)
        return (SHOWN_STATES.index(player.state), not here, -player.changed_at.timestamp())

    lines = [_line(player, area) for player in sorted(shown, key=order)[:CONTEXT_LINES]]
    return "<now_playing>\n" + "\n".join(lines) + "\n</now_playing>"


def build(
    listed: list[dict], saved: music.MusicSettings, previous: Sequence[PlayerNow] = (),
    *, now: datetime | None = None,
) -> list[PlayerNow]:
    """The players to keep, with the household's room names on them and groups listed once.

    A group that is playing carries the members it plays through, so those members are left
    out: one speaker in the kitchen and one in the office reach the house as one group rather
    than three lines. ``changed_at`` moves only when what a player does changes, so the most
    recently started player can be picked out later.
    """
    stamp = now or datetime.now(timezone.utc)
    rooms = {player.casefold(): room for room, player in saved.rooms.items()}
    grouped: set[str] = set()
    for item in listed:
        members = [str(member).casefold() for member in item.get("group_members") or ()]
        if item.get("state") != "playing" or not members:
            continue
        # A group entity does not list itself and stands for all of its members. Speakers
        # synced without one each list the whole set, the leader first: the leader speaks
        # for the rest.
        own = str(item["entity_id"]).casefold()
        grouped.update(members if own not in members else members[1:])
    before = {item.player: item for item in previous}
    kept: list[PlayerNow] = []
    for item in listed:
        player = str(item["entity_id"])
        if player.casefold() in grouped:
            continue
        state = item.get("state")
        title, artist, album = item.get("title"), item.get("artist"), item.get("album")
        volume = item["volume_level"] if "volume_level" in item else item.get("volume")
        earlier = before.get(player)
        changed_at = stamp
        if earlier is not None and (
            (earlier.state, earlier.title, earlier.artist, earlier.album)
            == (state, title, artist, album)
        ):
            changed_at = earlier.changed_at
        kept.append(PlayerNow(
            player=player,
            name=str(item.get("name") or player),
            area=rooms.get(player.casefold()) or music.area_name(item.get("area_id")) or None,
            state=state,
            title=title,
            artist=artist,
            album=album,
            volume=volume,
            group_members=tuple(item.get("group_members") or ()),
            changed_at=changed_at,
        ))
    return kept


async def collect(
    client: httpx.AsyncClient, saved: music.MusicSettings, previous: Sequence[PlayerNow] = (),
    *, now: datetime | None = None,
) -> list[PlayerNow]:
    """Read every Music Assistant player once and keep what the house needs to know."""
    return build(await music.players(client), saved, previous, now=now)


class NowPlayingLoop:
    """Rebuild the house's snapshot every few seconds for as long as the API runs."""

    def __init__(
        self, state, *, settings: LoadSettings | None = None, connection: OpenConnection | None = None,
        refresh_seconds: float = REFRESH_SECONDS, retry_seconds: float = RETRY_SECONDS,
    ) -> None:
        self.state = state
        self.load_settings = settings
        self.open_connection = connection
        self.refresh_seconds = refresh_seconds
        self.retry_seconds = retry_seconds

    def transport(self) -> httpx.AsyncBaseTransport | None:
        return getattr(self.state, "music_transport", None)

    async def load(self) -> music.MusicSettings:
        if self.load_settings is not None:
            return await self.load_settings()
        return await music.read_music(self.state.db)

    async def connect(self) -> HomeAssistantSettings:
        if self.open_connection is not None:
            return await self.open_connection()
        return await lists.read_connection(self.state.db, getattr(self.state, "secret_box", None))

    async def run_once(self) -> list[PlayerNow]:
        """One read of the house: the players Music Assistant reports, or nothing at all."""
        saved = await self.load()
        if not saved.enabled:
            publish(self.state, [])
            return []
        try:
            connection = await self.connect()
        except LookupError:
            publish(self.state, [])
            return []
        if not connection.url or connection.token is None:
            publish(self.state, [])
            return []
        cache = getattr(self.state, "now_playing", None)
        earlier = cache.players if isinstance(cache, NowPlaying) else []
        async with lists.client_for(connection, transport=self.transport()) as client:
            players = await collect(client, saved, earlier)
        publish(self.state, players, context=saved.now_playing_context)
        return players

    async def run(self) -> None:
        """Refresh until cancelled, waiting longer after a failure and saying so once."""
        failing = False
        while True:
            try:
                await self.run_once()
            except Exception as error:  # noqa: BLE001 - the house keeps running without music
                if not failing:
                    LOGGER.warning("Biflok cannot read what the house is playing: %s", error)
                failing = True
            else:
                failing = False
            await asyncio.sleep(self.retry_seconds if failing else self.refresh_seconds)


def start(state) -> asyncio.Task:
    """Keep the house's snapshot fresh, as one of the app's own tasks, cancelled at shutdown."""
    return background.start(state, NowPlayingLoop(state).run())


def pick(players: Sequence[PlayerNow], area: str | None, action: str,
         house: str | None = None) -> PlayerNow | None:
    """The player a command with no room means: whatever is playing, this room first.

    One player playing is the answer. Several: the one in the turn's room, else the house
    group when it is one of them, else the one that started last. Nothing playing: a pause,
    skip or step back means the paused player in this room, else the one paused last.
    """
    def here(player: PlayerNow) -> bool:
        return in_area(player, area)

    def latest(group: Sequence[PlayerNow]) -> PlayerNow:
        return max(group, key=lambda player: player.changed_at)

    playing = [player for player in players if player.state == "playing"]
    if len(playing) == 1:
        return playing[0]
    if playing:
        if local := [player for player in playing if here(player)]:
            return latest(local)
        if house and (group := [player for player in playing if player.player == house]):
            return group[0]
        return latest(playing)
    if action in {"pause", "next", "previous", "resume"}:
        paused = [player for player in players if player.state == "paused"]
        if local := [player for player in paused if here(player)]:
            return latest(local)
        if paused:
            return latest(paused)
    return None
