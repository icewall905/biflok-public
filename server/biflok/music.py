"""Play the house's music through Home Assistant's Music Assistant integration.

Biflok keeps no second Music Assistant credential: the Home Assistant connection already
reaches Music Assistant through its integration, whose services search the library, play one
uri, and keep going with a radio mode of similar music. What this module adds is the
household's own view of it — which player is which room, which playlists and artists they
actually ask for — and the resolution of one spoken request into one uri and one player.

Everything here is HTTP against the Home Assistant REST API, so a test hands it an
``httpx.MockTransport`` and no music ever starts.
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .settings_store import EntityID, timestamp

KEY = "music_assistant"
SECTION = "music_assistant"
MAX_ROOMS = 32
MAX_FAVORITES = 80
MAX_NAME = 128
# The order a spoken request falls back through when several kinds share a name.
PREFERENCE = ("playlist", "radio", "artist", "album", "track", "audiobook", "podcast")
PLAYABLE = frozenset(PREFERENCE)
Room = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
# A uri names its own kind: library://playlist/2087, opensubsonic://artist/abc, ytmusic_free--x://track/1
URI = re.compile(r"^(?P<scheme>[a-z0-9_.-]+(?::[a-z0-9_.-]+)?)://(?P<kind>[a-z]+)/")
# The words that mean every speaker at once. Nothing else reaches the house group when the
# turn came from a room: "in here" from the bedroom is the bedroom (turn 2082).
EVERYWHERE = frozenset({"all", "everywhere", "every room", "whole house", "the whole house", "the house",
                        "house", "all speakers", "every speaker", "all rooms", "all over the house"})


def area_key(value: str | None) -> str:
    """One spelling for a room: Home Assistant's living_room and the household's "Living Room"."""
    return " ".join(re.sub(r"[_\-]+", " ", value or "").split()).casefold()


def area_name(value: str | None) -> str:
    """A Home Assistant area id said the way the household says it: living_room is living room."""
    return area_key(value)


class Favorite(BaseModel):
    """One thing the household asks for by name, bound to the uri Music Assistant plays."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME)]
    uri: str = Field(min_length=3, max_length=512)
    kind: Literal["playlist", "radio", "artist", "album", "track"] = "playlist"


class MusicSettings(BaseModel):
    """What the console saves about the house's music, read on every turn that plays it."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    # The player that answers "everywhere" or "all speakers": a Music Assistant group.
    player: EntityID | None = None
    # Spoken room name to Music Assistant player, so "the kitchen speaker" is exact.
    rooms: dict[Room, EntityID] = Field(default_factory=dict, max_length=MAX_ROOMS)
    favorites: list[Favorite] = Field(default_factory=list, max_length=MAX_FAVORITES)
    # Endless mix: Music Assistant keeps choosing similar music once the first item runs out.
    radio: bool = True
    # Tell the assistant what the house is playing on every turn, at the end of the prompt.
    now_playing_context: bool = True
    # A quiet start for the whole house; one room keeps its own level when this is unset.
    volume: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)

    @field_validator("rooms")
    @classmethod
    def rooms_are_named_once(cls, value: dict[str, str]) -> dict[str, str]:
        names: dict[str, str] = {}
        for room, player in value.items():
            name = room.strip().casefold()
            if name in names and names[name] != player:
                raise ValueError(f"Two players are both called {room}")
            names[name] = player
        return names

    def player_for(self, room: str | None) -> str | None:
        """The player a spoken room means, or the group that stands for the whole house."""
        if room is None or self.everywhere(room):
            return self.player
        return self.room_player(room)

    @staticmethod
    def everywhere(room: str | None) -> bool:
        """Whether a spoken room asks for every speaker at once."""
        return room is not None and area_key(room) in EVERYWHERE

    def room_player(self, room: str | None) -> str | None:
        """The saved player for one room, matched however the room is spelled."""
        wanted = area_key(room)
        if not wanted:
            return None
        return next((player for name, player in self.rooms.items() if area_key(name) == wanted), None)

    def favorite(self, query: str) -> Favorite | None:
        """The saved item a request names by its whole name.

        A request selects a favourite when it says all of that name — "put the dinner jazz
        playlist on" — never when it says a word from inside it, because "jazz" should search
        the library rather than land on whichever saved playlist happens to contain the word.
        """
        wanted = query.strip().casefold()
        named = [favorite for favorite in self.favorites if favorite.name.casefold() in wanted]
        return max(named, key=lambda favorite: len(favorite.name), default=None)

    def public(self) -> dict:
        return {
            "enabled": self.enabled,
            "player": self.player,
            "rooms": dict(sorted(self.rooms.items())),
            "favorites": [favorite.model_dump() for favorite in self.favorites],
            "radio": self.radio,
            "volume": self.volume,
        }


def public_music_value(
    value: dict | None, updated_at=None, updated_by: str | None = None,
) -> dict:
    """Describe the saved section for the console."""
    settings = MusicSettings.model_validate(value or {})
    return {**settings.public(), "updated_at": timestamp(updated_at), "updated_by": updated_by}


async def public_music(engine) -> dict:
    """The console's view of the saved section, with nothing secret in it."""
    from sqlalchemy import text

    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return public_music_value(row["value"] if row is not None else None,
                              row["updated_at"] if row is not None else None,
                              row["updated_by"] if row is not None else None)


async def read_music(engine) -> MusicSettings:
    from sqlalchemy import text

    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return MusicSettings.model_validate((row["value"] if row is not None else None) or {})


async def save_music(engine, author: str, settings: MusicSettings) -> dict:
    from .settings_store import write_settings_row

    async with engine.begin() as connection:
        saved = await write_settings_row(connection, author, KEY, SECTION, settings.public())
    return public_music_value(saved["value"], saved["updated_at"], saved["updated_by"])


def uri_kind(uri: str) -> str | None:
    """The kind of thing a Music Assistant uri points at, from the uri itself."""
    match = URI.match(uri)
    return match["kind"] if match else None


def media_type(uri: str) -> str | None:
    """The media type to play a uri as, or nothing when the uri does not say."""
    kind = uri_kind(uri)
    return kind if kind in PLAYABLE else None


def choose(items: list[dict], query: str) -> dict | None:
    """The best playable match for a spoken name: an exact title first, then by kind."""
    playable = [item for item in items if isinstance(item, dict) and item.get("media_content_id")
                and item.get("can_play") is not False]
    if not playable:
        return None
    wanted = query.strip().casefold()

    def rank(item: dict) -> tuple:
        title = str(item.get("title") or "").casefold()
        kind = str(item.get("media_class") or "")
        return (
            title != wanted,
            kind not in PREFERENCE,
            PREFERENCE.index(kind) if kind in PREFERENCE else len(PREFERENCE),
        )

    return sorted(playable, key=rank)[0]


async def search(client: httpx.AsyncClient, player: str, query: str, *, limit: int = 25) -> list[dict]:
    """Everything Music Assistant will play for a phrase, across every provider."""
    response = await client.post(
        "/api/services/media_player/search_media?return_response",
        json={"entity_id": player, "search_query": query}, timeout=SLOW,
    )
    response.raise_for_status()
    result = ((response.json().get("service_response") or {}).get(player) or {}).get("result") or []
    return [item for item in result if isinstance(item, dict)][:limit]


async def browse(client: httpx.AsyncClient, player: str, kind: str) -> list[dict]:
    """One shelf of the library: playlists, artists or radio stations."""
    response = await client.post(
        "/api/services/media_player/browse_media?return_response",
        json={"entity_id": player, "media_content_type": "directory", "media_content_id": kind},
        timeout=SLOW,
    )
    response.raise_for_status()
    node = (response.json().get("service_response") or {}).get(player) or {}
    return [item for item in node.get("children") or [] if isinstance(item, dict)]


MA_PLAYERS = "media_player."
SATELLITE = "assist_satellite."
# Music Assistant rebuilds a radio queue before it answers, which is slower than a state read.
SLOW = httpx.Timeout(30, connect=5)


async def states(client: httpx.AsyncClient) -> list[dict]:
    """Every entity Home Assistant reports, in one read."""
    response = await client.get("/api/states", timeout=SLOW)
    response.raise_for_status()
    rows = response.json()
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


async def players(client: httpx.AsyncClient) -> list[dict]:
    """Music Assistant's own players, as Home Assistant lists them."""
    return players_from(await states(client))


def players_from(rows: list[dict]) -> list[dict]:
    """Music Assistant's own players out of a states list.

    A Music Assistant player carries an ``active_queue`` attribute; Home Assistant's voice
    satellites carry one too, because they are Music Assistant players here, so the mark is
    the queue rather than the name. What each player is playing and the area its entity
    reports come along, so one read of the states list answers for the whole house.
    """
    found = []
    for state in rows:
        entity_id = state.get("entity_id") if isinstance(state, dict) else None
        attributes = state.get("attributes") or {}
        if not isinstance(entity_id, str) or not entity_id.startswith(MA_PLAYERS):
            continue
        if not attributes.get("active_queue"):
            continue
        found.append({
            "entity_id": entity_id,
            "name": attributes.get("friendly_name") or entity_id,
            "state": state.get("state"),
            "title": attributes.get("media_title"),
            "artist": attributes.get("media_artist"),
            "album": attributes.get("media_album_name"),
            "area_id": attributes.get("area_id"),
            "group_members": attributes.get("group_members") or [],
            "volume_level": attributes.get("volume_level"),
        })
    return sorted(found, key=lambda item: item["name"].casefold())


SHOWN_MEDIA = ("playing", "paused")
# A voice satellite reading out an answer, a timer or an announcement is not "playing" anything.
ANNOUNCEMENT = re.compile(r"tts_proxy|media-source://tts|/api/tts|announce|/local/sounds?/", re.IGNORECASE)


def announcing(attributes: dict) -> bool:
    """Whether a player is only speaking an announcement or an answer."""
    content = str(attributes.get("media_content_id") or "")
    kind = str(attributes.get("media_content_type") or "")
    return bool(ANNOUNCEMENT.search(content) or kind.casefold() in {"announcement", "tts"}
                or attributes.get("announce") is True)


def listed_media(row: dict) -> dict | None:
    """One media player that is playing or paused something a person would ask about, or nothing.

    Any player counts — a television, a Cast speaker, Jellyfin, a Music Assistant queue —
    as long as it says what it plays (a title or the app), and it is not a satellite
    reading out an answer.
    """
    entity = row.get("entity_id")
    attributes = row.get("attributes") or {}
    if not isinstance(entity, str) or not entity.startswith(MA_PLAYERS) or row.get("state") not in SHOWN_MEDIA:
        return None
    if not (attributes.get("media_title") or attributes.get("app_name")) or announcing(attributes):
        return None
    return {
        "entity_id": entity,
        "name": attributes.get("friendly_name") or entity,
        "state": row.get("state"),
        "title": attributes.get("media_title"),
        "artist": attributes.get("media_artist"),
        "series": attributes.get("media_series_title"),
        "app": attributes.get("app_name"),
        "music_assistant": bool(attributes.get("active_queue"))
                           or attributes.get("source") == "Music Assistant Queue",
    }


def other_media(rows: list[dict], covered: set[str], heard: set[tuple] = frozenset()) -> list[dict]:
    """The playing or paused players a Music Assistant read does not already account for.

    ``covered`` holds the entity ids (casefolded) Music Assistant answered for, its groups'
    members included; ``heard`` the (title, artist) pairs already said, so a speaker Home
    Assistant lists twice — once through Cast, once through Music Assistant — is said once.
    """
    found = []
    for row in sorted(rows, key=lambda item: str(item.get("entity_id"))):
        entry = listed_media(row)
        if entry is None or entry["entity_id"].casefold() in covered:
            continue
        pair = (str(entry["title"] or "").casefold(), str(entry["artist"] or "").casefold())
        if entry["title"] and pair in heard:
            continue
        found.append(entry)
    return found


async def snapshot(client: httpx.AsyncClient, player: str) -> dict:
    """What one player is doing now."""
    response = await client.get(f"/api/states/{player}", timeout=SLOW)
    response.raise_for_status()
    state = response.json()
    attributes = state.get("attributes") or {}
    return {
        "player": player,
        "name": attributes.get("friendly_name") or player,
        "state": state.get("state"),
        "title": attributes.get("media_title"),
        "content_id": attributes.get("media_content_id"),
        "artist": attributes.get("media_artist"),
        "album": attributes.get("media_album_name"),
        "volume": attributes.get("volume_level"),
    }


async def play(
    client: httpx.AsyncClient, player: str, uri: str, *, radio: bool, shuffle: bool = False,
) -> None:
    """Play one uri on one player, replacing what was there."""
    payload: dict[str, Any] = {
        "entity_id": player, "media_id": uri, "enqueue": "replace",
        "radio_mode": radio, "shuffle": shuffle,
    }
    if kind := media_type(uri):
        payload["media_type"] = kind
    response = await client.post("/api/services/music_assistant/play_media", json=payload, timeout=SLOW)
    response.raise_for_status()


async def control(client: httpx.AsyncClient, player: str, action: str, *, level: float | None = None) -> None:
    """Pause, resume, skip, stop or set the volume on one player."""
    if action == "volume":
        payload = {"entity_id": player, "volume_level": level if level is not None else 0.3}
        response = await client.post("/api/services/media_player/volume_set", json=payload, timeout=SLOW)
    else:
        service = {"pause": "media_pause", "resume": "media_play", "next": "media_next_track",
                   "previous": "media_previous_track", "stop": "media_stop"}[action]
        response = await client.post(f"/api/services/media_player/{service}",
                                     json={"entity_id": player}, timeout=SLOW)
    response.raise_for_status()


def control_matches(action: str, level: float | None, before: dict, after: dict) -> bool:
    state = after.get("state")
    if action == "volume":
        volume = after.get("volume")
        return type(volume) in {int, float} and level is not None and abs(volume - level) <= 0.01
    if action == "stop":
        return state in {"idle", "off", "standby"}
    if action in {"pause", "resume"}:
        return state == ("paused" if action == "pause" else "playing")
    # Moving through a queue needs a new title, artist, or track ID as evidence.
    return state == "playing" and any(
        before.get(field) and after.get(field) and before[field] != after[field]
        for field in ("title", "artist", "content_id")
    )


async def confirm_control(client: httpx.AsyncClient, player: str, action: str,
                          level: float | None, before: dict) -> dict | None:
    for attempt in range(7):
        if attempt:
            await asyncio.sleep(.25)
        after = await snapshot(client, player)
        if control_matches(action, level, before, after):
            return after
    return None


async def playing(client: httpx.AsyncClient, player: str, *, seconds: float = 10.0) -> dict:
    """Wait a moment for a player to report that it started, and say what it reports.

    Music Assistant answers before the speaker is playing, so a single read right after the
    call would say idle and turn a working request into a false failure.
    """
    answer = await snapshot(client, player)
    for attempt in range(int(seconds / 0.5)):
        if answer["state"] == "playing":
            return answer
        await asyncio.sleep(0.5)
        answer = await snapshot(client, player)
    return answer
