"""Play music in the house through Music Assistant.

Three tools: put something on in the speaker's own room, another room or everywhere, control what is playing, and say
what is playing. The model names a room and a thing; the console's Music Assistant settings
decide which player a room is and which uri a household name means. A request reaches a room
the household configured, the house group, or, with no saved name for a room, the Music
Assistant player whose Home Assistant area is that room (the speaker's own area when no room is
named). A player on the saved Home Assistant blocklist is never picked, controlled or listed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
import logging
import re
from typing import Annotated, Any, Literal

import httpx
from pydantic import Field, StringConstraints

from .. import lists, music
from .. import now_playing as house
from ..settings_store import HomeAssistantSettings, public_home_assistant_sections
from .registry import Tool, ToolArguments, ToolOutput

logger = logging.getLogger(__name__)

Want = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Room = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
KEYWORDS = ("music", "song", "songs", "play", "playing", "playlist", "album", "artist", "track",
            "radio", "jazz", "spotify", "volume", "speaker", "speakers", "pause", "resume", "skip",
            "shuffle", "mute", "unmute", "louder", "quieter", "turn it up", "turn it down",
            "volume up", "volume down", "next song", "previous song", "stop the music", "stop playing",
            "tune", "melody", "sound", "audio", "stereo", "band", "concert", "now playing", "silence",
            "softer", "turn off the music")
LoadSettings = Callable[[], Awaitable[music.MusicSettings]]
OpenConnection = Callable[[], Awaitable[HomeAssistantSettings]]
LoadBlocklist = Callable[[], Awaitable[set[str]]]


class PlayArguments(ToolArguments):
    """What to play and where: a household name, a phrase, or a Music Assistant uri."""

    what: Want = Field(description="The playlist, artist, album, station or phrase to play")
    room: Room | None = Field(default=None, description=(
        "Leave room out to play in the room the person is speaking from; say room='everywhere' only "
        "when they ask for the whole house or every speaker"))
    radio: bool | None = Field(default=None, description="Keep choosing similar music afterwards")
    shuffle: bool | None = None


class ControlArguments(ToolArguments):
    """One playback action, in one room or everywhere."""

    action: Literal["pause", "resume", "next", "previous", "stop", "volume", "volume_up", "volume_down"]
    room: Room | None = None
    level: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False, description=(
        "The volume to end at, for action 'volume' only: \"to 30%\" is 0.3"))
    by: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False, description=(
        "How far to go, for volume_up and volume_down only: \"down by 10%\" is 0.1"))


class NowPlayingArguments(ToolArguments):
    """What is playing, in one room or everywhere."""

    room: Room | None = Field(default=None, description=(
        "Leave room out to hear every speaker that is playing, this room first; name a room only "
        "when the person did"))


# How far "louder" and "quieter" go.
VOLUME_STEPS = {"volume_up": .1, "volume_down": -.1}
# How long a request for music waits before it is answered. Music Assistant takes ten to
# twenty-five seconds to start a player, and a room left in silence that long asks again.
PLAY_REPLY_SECONDS = 2.5
# A search takes about a second; one that hangs must still leave time to say so.
SEARCH_SECONDS = 8.0
# The same for a skip or a stop, which Music Assistant can take ten seconds to confirm.
CONTROL_REPLY_SECONDS = 2.0
UNDER_WAY = {"pause": "Pausing.", "resume": "Starting it again.", "next": "Skipping.", "previous": "Going back a track.",
             "stop": "Stopping the music.", "volume": "Changing the volume."}
# Players still starting after their request was answered, held so none is collected midway.
_starting: set[asyncio.Task] = set()


# The last command sent to each player. The next one waits for it: a stop sent while a song was
# still starting was carried out first, and the song then played on.
_last: dict[str, asyncio.Task] = {}


def in_turn(player: str, work: Awaitable[Any]) -> asyncio.Task:
    """Carry out one command on a player once the command before it is done."""
    before = _last.get(player)

    async def run():
        if before is not None:
            await asyncio.wait({before})
        return await work

    task = asyncio.create_task(run())
    _last[player] = task
    _starting.add(task)
    task.add_done_callback(_started)
    return task


def _started(task: asyncio.Task) -> None:
    _starting.discard(task)
    for player in [player for player, last in _last.items() if last is task]:
        del _last[player]
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.warning("Music did not start: %s", type(error).__name__)


def music_tools(
    state, *, settings: LoadSettings | None = None, connection: OpenConnection | None = None,
    area: str | None = None, blocklist: LoadBlocklist | None = None,
) -> list[Tool]:
    """Bind the house's music to the three tools the model may call.

    The connection and the settings are read on every call, so a console change applies to
    the next request; a test hands the group its own HTTP through ``state.music_transport``,
    the way the lists do, so no Home Assistant anywhere is contacted.
    """

    def transport() -> httpx.AsyncBaseTransport | None:
        return getattr(state, "music_transport", None)

    async def load() -> music.MusicSettings:
        if settings is not None:
            return await settings()
        return await music.read_music(state.db)

    async def open_connection() -> HomeAssistantSettings:
        if connection is not None:
            return await connection()
        return await lists.read_connection(state.db, getattr(state, "secret_box", None))

    async def blocked() -> set[str]:
        """The saved Home Assistant blocklist, read on every call like the settings."""
        if blocklist is not None:
            return {entity.casefold() for entity in await blocklist()}
        if getattr(state, "db", None) is None:
            return set()
        _, policy = await public_home_assistant_sections(state.db)
        return {str(entity).casefold() for entity in policy["blocklist"]}

    def disabled() -> ToolOutput:
        return ToolOutput({"outcome": "disabled", "message":
                           "Music is switched off in the Biflok settings."}, verified=False)

    def in_room(entity: str, area_id: str | None, room: str) -> bool:
        known = getattr(state, "home_areas", None)
        named = known[1].get(entity) if isinstance(known, tuple) and len(known) == 2 else None
        wanted = music.area_key(room)
        return wanted in {music.area_key(area_id), music.area_key(named)} - {""}

    async def area_player(saved: music.MusicSettings, room: str, client: httpx.AsyncClient | None,
                          skip: set[str]) -> str | None:
        """The player standing in one room: the household's saved name for it, else the Music
        Assistant player whose area is that room (a satellite's own speaker, say). A blocked
        player is never the answer."""
        if (player := saved.room_player(room)) and player.casefold() not in skip:
            return player
        found = [(player.player, player.area, len(player.group_members) > 1) for player in house.current(state)]
        if not found and client is not None:
            try:
                found = [(item["entity_id"], item.get("area_id"), len(item.get("group_members") or ()) > 1)
                         for item in await music.players(client)]
            except httpx.HTTPError:
                found = []
        # A group that happens to carry an area is not the room's own speaker.
        matches = sorted((grouped, entity) for entity, area_id, grouped in found
                         if entity != saved.player and entity.casefold() not in skip
                         and in_room(entity, area_id, room))
        return matches[0][1] if matches else None

    async def player_for(room: str | None, client: httpx.AsyncClient | None = None,
                         ) -> tuple[music.MusicSettings, str] | ToolOutput:
        """The player a request means. No room is the room the turn came from; only the words
        for every speaker, or a turn with no room at all (Matrix), reach the house group."""
        saved = await load()
        if not saved.enabled:
            return disabled()
        wanted = room if room is not None else area
        skip = await blocked()
        if wanted is None or saved.everywhere(wanted):
            player = saved.player if saved.player and saved.player.casefold() not in skip else None
        else:
            player = await area_player(saved, wanted, client, skip)
        if player is None:
            where = "the whole house" if wanted is None or saved.everywhere(wanted) else f"the {music.area_name(wanted)}"
            rooms = sorted(saved.rooms) or []
            output = {"outcome": "unknown_room", "room": room,
                      "message": f"I don't know which player is {where}.", "rooms": rooms}
            if room is None:
                output["hint"] = "Name a room, or say room='everywhere' for the whole house."
            return ToolOutput(output, verified=False)
        return saved, player

    @asynccontextmanager
    async def opened():
        async with lists.client_for(await open_connection(), transport=transport()) as client:
            yield client

    def unplayable(error: LookupError) -> ToolOutput:
        return ToolOutput({"outcome": "unavailable", "message": str(error)}, verified=False)

    async def resolve(client: httpx.AsyncClient, saved: music.MusicSettings, what: str) -> tuple[str, str] | None:
        """One uri and the name to say back, from a favourite, a phrase or a uri itself."""
        if "://" in what:
            return what, what.rsplit("/", 1)[-1]
        if favorite := saved.favorite(what):
            return favorite.uri, favorite.name
        try:
            async with asyncio.timeout(SEARCH_SECONDS):
                results = await music.search(client, saved.player or "", what)
        except (TimeoutError, httpx.TimeoutException):
            # A provider that hangs left the room with nothing at all (turn 2559).
            raise LookupError("The music search is not answering right now, so nothing was started.") from None
        found = music.choose(results, what)
        if found is None:
            return None
        return str(found["media_content_id"]), str(found.get("title") or what)

    async def start(player: str, uri: str, *, radio: bool, shuffle: bool) -> dict:
        async with opened() as client:
            await music.play(client, player, uri, radio=radio, shuffle=shuffle)
            return await music.playing(client, player)

    def said(name: str) -> str:
        """A playlist's name as a person would say it: "Top 100 Jazz | Best Music of All Time" is its first part."""
        return re.split(r"\s*[|\[(\u2013\u2014]|\s+-\s+", name)[0].strip() or name

    async def play(arguments: PlayArguments) -> ToolOutput:
        saved = await load()
        if not saved.enabled:
            return disabled()
        try:
            async with opened() as client:
                resolved = await player_for(arguments.room, client)
                if isinstance(resolved, ToolOutput):
                    return resolved
                saved, player = resolved
                if saved.volume is not None and player == saved.player:
                    await music.control(client, player, "volume", level=saved.volume)
                # The search runs against the player we are about to use, so a request only
                # ever resolves from the library that player can actually reach.
                search_player = saved.player or player
                chosen = await resolve(client, saved.model_copy(update={"player": search_player}), arguments.what)
                if chosen is None:
                    return ToolOutput({
                        "outcome": "not_found", "query": arguments.what,
                        "message": f"I couldn't find {arguments.what} in Music Assistant.",
                        "favorites": [favorite.name for favorite in saved.favorites][:20],
                    }, verified=False)
                uri, name = chosen
                radio = saved.radio if arguments.radio is None else arguments.radio
            starting = in_turn(player, start(player, uri, radio=radio, shuffle=bool(arguments.shuffle)))
            done, _ = await asyncio.wait({starting}, timeout=PLAY_REPLY_SECONDS)
            if not done:
                # The room hears that it is on its way; the player carries on starting.
                place = "through the whole house" if player == saved.player else "here" if arguments.room is None \
                    else f"in the {music.area_name(arguments.room)}"
                return ToolOutput({"outcome": "starting", "player": player, "uri": uri, "name": name,
                                   "radio": radio, "echo": f"Starting {said(name)} {place}. Give it a few seconds."},
                                  verified=True)
            answer = starting.result()
        except LookupError as error:
            return unplayable(error)
        except httpx.TimeoutException:
            return ToolOutput({"outcome": "slow", "message":
                               "Music Assistant took too long to answer, so that may still start."},
                              verified=False)
        except httpx.HTTPError:
            return ToolOutput({"outcome": "unreachable", "message":
                               "Music Assistant did not answer through Home Assistant."}, verified=False)
        speaker = answer.get("name") or player
        place = "through the whole house" if player == saved.player else f"on {speaker}"
        playing = answer.get("state") == "playing"
        title = answer.get("title") or name
        artist = answer.get("artist")
        heard = f"{title} by {artist}" if artist else str(title)
        return ToolOutput({
            "outcome": "playing" if playing else "started_unconfirmed",
            "player": player, "player_name": speaker, "uri": uri, "name": name, "radio": radio,
            "title": answer.get("title"), "artist": artist, "state": answer.get("state"),
            "echo": (f"Playing {heard} {place}." if playing else
                     f"I started {name} {place}, but it hasn't reported that it is playing yet."),
        }, verified=playing)

    async def control(arguments: ControlArguments) -> ToolOutput:
        if arguments.action == "volume" and arguments.level is None:
            return ToolOutput({"outcome": "no_level", "message": "What volume?"}, verified=False)
        if arguments.room is None:
            return await control_playing(arguments)
        resolved = await player_for(arguments.room)
        if isinstance(resolved, ToolOutput):
            return resolved
        _, player = resolved
        return await control_player(arguments, player)

    async def control_playing(arguments: ControlArguments) -> ToolOutput:
        """A command with no room acts on whatever is playing, this room's player first."""
        saved = await load()
        if not saved.enabled:
            return ToolOutput({"outcome": "disabled", "message":
                               "Music is switched off in the Biflok settings."}, verified=False)
        skip = await blocked()
        try:
            async with opened() as client:
                players = [player for player in house.build(await music.players(client), saved,
                                                            house.current(state))
                           if player.player.casefold() not in skip]
        except LookupError as error:
            return unplayable(error)
        except httpx.HTTPError:
            return ToolOutput({"outcome": "unreachable", "message":
                               "Music Assistant did not answer through Home Assistant."}, verified=False)
        chosen = house.pick(players, area, arguments.action, saved.player)
        if chosen is None and area is not None:
            # Nothing playing: a volume is for the room the words came from, never every speaker
            # in the house, and so is a stop while that room's music is still starting.
            local = await player_for(None)
            if not isinstance(local, ToolOutput) and (
                    arguments.action.startswith("volume") or local[1] in _last):
                return await control_player(arguments, local[1])
        if (chosen is None and area is None and arguments.action == "volume" and saved.player
                and saved.player.casefold() not in skip):
            # Nothing playing: the volume is set where "everywhere" plays next.
            return await control_player(arguments, saved.player)
        if chosen is None:
            return ToolOutput({"outcome": "nothing_playing", "message": "Nothing is playing right now.",
                               "echo": "Nothing is playing right now."}, verified=False)
        return await control_player(arguments, chosen.player)

    async def control_player(arguments: ControlArguments, player: str) -> ToolOutput:
        if player.casefold() in await blocked():
            return ToolOutput({"outcome": "blocked", "player": player, "message":
                               "That player is blocked in the Home Assistant settings."}, verified=False)
        if arguments.action in VOLUME_STEPS:
            step = VOLUME_STEPS[arguments.action]
            if arguments.by is not None:
                step = arguments.by if step > 0 else -arguments.by
            try:
                async with opened() as client:
                    now = (await music.snapshot(client, player)).get("volume")
            except LookupError as error:
                return unplayable(error)
            except httpx.HTTPError:
                now = None
            if not isinstance(now, (int, float)):
                return ToolOutput({"outcome": "unreachable", "player": player, "message":
                                   "Could not read the volume before changing it."}, verified=False)
            level = min(1.0, max(0.0, round(now + step, 2)))
            arguments = arguments.model_copy(update={"action": "volume", "level": level, "by": None})
        try:
            async with opened() as client:
                try:
                    before = await music.snapshot(client, player) if arguments.action in {"next", "previous"} else {}
                except httpx.HTTPError:
                    return ToolOutput({"outcome": "unreachable", "message":
                                       "Could not read the music player before sending the command."}, verified=False)
            async def carry_out() -> dict | None:
                async with opened() as client:
                    await music.control(client, player, arguments.action, level=arguments.level)
                    return await music.confirm_control(client, player, arguments.action, arguments.level, before)

            acting = in_turn(player, carry_out())
            done, _ = await asyncio.wait({acting}, timeout=CONTROL_REPLY_SECONDS)
            if not done:
                # Sent, and still being carried out: said as something under way, not as done.
                return ToolOutput({"outcome": "under_way", "player": player, "echo": UNDER_WAY[arguments.action]},
                                  verified=True)
            try:
                answer = acting.result()
            except httpx.HTTPStatusError as error:
                if not error.response.is_client_error:
                    raise
                return ToolOutput({"outcome": "refused", "player": player, "message":
                                   "Home Assistant refused the playback command."}, verified=False)
        except LookupError as error:
            return unplayable(error)
        if answer is None:
            return ToolOutput({"outcome": "state_unconfirmed", "player": player, "message":
                               "The music player did not confirm the requested change."}, verified=False)
        if arguments.action == "volume":
            echo = f"Volume is now {round(float(answer.get('volume') or 0) * 100)}%."
        else:
            echo = {"pause": "Paused.", "resume": "Playing again.", "next": "Next track.",
                    "previous": "Back a track.", "stop": "Stopped."}[arguments.action]
            if arguments.action in {"next", "previous"} and answer.get("title"):
                heard = f"{answer['title']} by {answer['artist']}" if answer.get("artist") else answer["title"]
                echo = ("Skipped" if arguments.action == "next" else "Back a track") + f" \u2014 now playing {heard}."
        return ToolOutput({
            "outcome": arguments.action, "player": player, "player_name": answer.get("name") or player,
            "state": answer.get("state"),
            "volume": answer.get("volume"), "title": answer.get("title"), "echo": echo,
        }, verified=True)

    async def now_playing(arguments: NowPlayingArguments) -> ToolOutput:
        if arguments.room is None:
            return await everything_playing()
        resolved = await player_for(arguments.room)
        if isinstance(resolved, ToolOutput):
            return resolved
        saved, player = resolved
        try:
            async with opened() as client:
                answer = await music.snapshot(client, player)
        except LookupError as error:
            return unplayable(error)
        except httpx.HTTPError:
            return ToolOutput({"outcome": "unreachable", "message":
                               "Music Assistant did not answer through Home Assistant."}, verified=False)
        speaker = answer.get("name") or player
        place = "through the whole house" if player == saved.player else f"on {speaker}"
        title, artist = answer.get("title"), answer.get("artist")
        if answer.get("state") != "playing" or not title:
            echo = f"Nothing is playing {place}."
        else:
            echo = f"{title} by {artist} is playing {place}." if artist else f"{title} is playing {place}."
        return ToolOutput({**answer, "echo": echo})

    async def everything_playing() -> ToolOutput:
        """Every speaker and screen that is playing or paused, the turn's own room first.

        One fresh read of Home Assistant: Music Assistant's players with their groups folded
        in, then every other media player that says what it plays — a television, a Cast
        speaker, Jellyfin — and never a satellite reading out an answer.
        """
        saved = await load()
        if not saved.enabled:
            return disabled()
        try:
            async with opened() as client:
                rows = await music.states(client)
        except LookupError as error:
            return unplayable(error)
        except httpx.HTTPError:
            return ToolOutput({"outcome": "unreachable", "message":
                               "Home Assistant did not answer."}, verified=False)
        skip = await blocked()
        listed = [item for item in music.players_from(rows) if str(item["entity_id"]).casefold() not in skip]
        built = [player for player in house.build(listed, saved, house.current(state))
                 if player.player.casefold() not in skip]
        covered = {item["entity_id"].casefold() for item in listed}
        for item in listed:
            covered.update(str(member).casefold() for member in item.get("group_members") or ())
        found: list[dict] = []
        heard: set[tuple] = set()
        for player in built:
            if player.state not in music.SHOWN_MEDIA:
                continue
            heard.add((str(player.title or "").casefold(), str(player.artist or "").casefold()))
            found.append({"player": player.player, "name": player.name, "area": player.area,
                          "state": player.state, "title": player.title, "artist": player.artist,
                          "here": house.in_area(player, area), "source": "Music Assistant"})
        for entry in music.other_media(rows, covered | skip, heard):
            found.append({"player": entry["entity_id"], "name": entry["name"], "area": None,
                          "state": entry["state"], "title": entry["title"] or entry["app"],
                          "artist": entry["artist"], "here": bool(area) and in_room(entry["entity_id"], None, area),
                          "source": entry["app"] or ("Music Assistant" if entry["music_assistant"] else None)})
        found.sort(key=lambda item: (not item["here"], music.SHOWN_MEDIA.index(item["state"])))
        if not found:
            return ToolOutput({"outcome": "nothing_playing", "players": [],
                               "echo": "Nothing is playing on any speaker."})
        said = []
        for item in found[:4]:
            what = f"{item['title']} by {item['artist']}" if item["artist"] else str(item["title"])
            verb = "is playing" if item["state"] == "playing" else "is paused"
            said.append(f"{what} {verb} on {item['name']}")
        echo = "; ".join(said) + "."
        return ToolOutput({"outcome": "playing", "players": found, "echo": echo[:1].upper() + echo[1:]})

    roles = frozenset({"adult", "child", "anonymous"})
    return [
        Tool("music.play",
             "Put music on in one room or through the whole house. Name what to play the way the "
             "household would say it — a playlist, artist, album, radio station or a phrase. Leave "
             "room out to play in the room the person is speaking from; say room='everywhere' only "
             "when they ask for the whole house or every speaker. Endless mix keeps playing "
             "similar music after the first item. The result names the player it reached: say that "
             "player, not a speaker the household only mentioned.",
             PlayArguments, play, "write", roles, target_source="context", keywords=KEYWORDS, house_control=True, timeout=35),
        Tool("music.control",
             "Pause, resume, skip, stop or set the volume of music that is already playing. Leave "
             "room out to act on whatever is playing (this room's speaker first); name a room only "
             "when the person did. \"By 10%\" is volume_up or volume_down with by, never a level. "
             "The result names the player it reached.",
             ControlArguments, control, "write", roles, target_source="context", keywords=KEYWORDS, house_control=True,
             timeout=20),
        Tool("music.now_playing",
             "Say what is playing now and on which players: music, TVs, Cast speakers and Jellyfin. "
             "Leave room out to hear every player that is playing, this room first. Call it before "
             "saying nothing is on.",
             NowPlayingArguments, now_playing, "read", roles, target_source="context", keywords=KEYWORDS, house_control=True),
    ]
