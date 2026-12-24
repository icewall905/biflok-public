"""What the house looks like right now, in a few plain lines every turn can carry.

A small model answers "is anyone home?", "which lights are on?" or "is a window open?" best
when the answer is already in front of it, in short sentences, not behind a tool it has to
think of calling. The API keeps one snapshot of Home Assistant on ``app.state`` and rebuilds
it every twenty seconds, so a turn reads it out of memory and never waits.

The block is a reading, not a promise: a change is still made with a tool, and a snapshot
older than ninety seconds is left out rather than shown as if it were now.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import re
import time

import httpx

from . import background, lists, music, now_playing
from .climate import OUTSIDE, readings, said, value_of
from .home_control import NOT_A_LAMP
from .tools.ha_inspect import UNSEEN, entity_areas

LOGGER = logging.getLogger("uvicorn.error")
REFRESH_SECONDS = 20.0
RETRY_SECONDS = 60.0
STALE_SECONDS = 90.0
OPENINGS = {"door", "window", "opening", "garage_door"}
# The household's own forecast first; any weather entity will do after that.
WEATHER_ORDER = ("weather.forecast_home", "weather.openweathermap", "weather.open_meteo")
CONDITIONS = {"partlycloudy": "partly cloudy", "clear-night": "clear", "lightning-rainy": "thunder and rain",
              "snowy-rainy": "sleet", "windy-variant": "windy and cloudy", "exceptional": "unusual weather"}
SHOWN_MEDIA = music.SHOWN_MEDIA


@dataclass
class Snapshot:
    text: str
    read_at: float
    # The raw states the text was made from, so the media line can be said again at turn time
    # from the fresher Music Assistant snapshot instead of a reading up to ninety seconds old.
    rows: dict[str, dict] | None = None


def title(text: str) -> str:
    return text[:1].upper() + text[1:]


def short_name(name: str, area: str | None) -> str:
    """ "Living room ceiling" in the living room is just "ceiling"."""
    cleaned = name.strip()
    if area and cleaned.casefold().startswith(area.casefold() + " "):
        cleaned = cleaned[len(area) + 1:]
    cleaned = re.sub(r"\s+(?:light|lamp)$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.casefold() or name.casefold()


def weather_line(rows: dict[str, dict]) -> str | None:
    chosen = next((rows[e] for e in WEATHER_ORDER if e in rows), None) or next(
        (row for entity, row in rows.items() if entity.startswith("weather.")), None)
    if chosen is None or chosen.get("state") in UNSEEN:
        return None
    attributes = chosen.get("attributes") or {}
    condition = CONDITIONS.get(chosen["state"], str(chosen["state"]).replace("-", " "))
    line = f"Weather outside: {condition}"
    if isinstance(attributes.get("temperature"), (int, float)):
        unit = attributes.get("temperature_unit") or "°C"
        line += f", {said(float(attributes['temperature']))} {unit}"
    return line + "."


def people_line(rows: dict[str, dict]) -> str | None:
    home, away = [], []
    for entity, row in sorted(rows.items()):
        if not entity.startswith("person.") or row.get("state") in UNSEEN:
            continue
        name = (row.get("attributes") or {}).get("friendly_name") or entity.removeprefix("person.").title()
        state = str(row.get("state"))
        if state == "home":
            home.append(name)
        elif state == "not_home":
            away.append(name)
        else:
            away.append(f"{name} (at {state})")
    if not home and not away:
        return None
    parts = [f"At home: {', '.join(home)}." if home else "Nobody is home."]
    if away:
        parts.append(f"Away: {', '.join(away)}.")
    return " ".join(parts)


def lights_line(rows: dict[str, dict], areas: dict[str, str]) -> str:
    rooms: dict[str, list[str]] = {}
    for entity, row in rows.items():
        if not entity.startswith("light.") or row.get("state") != "on":
            continue
        attributes = row.get("attributes") or {}
        name = attributes.get("friendly_name") or entity.removeprefix("light.").replace("_", " ")
        # A group repeats the lamps it holds, and a status LED is not a lamp anyone means.
        if isinstance(attributes.get("entity_id"), list) or NOT_A_LAMP.search(entity) or NOT_A_LAMP.search(name):
            continue
        area = areas.get(entity)
        label = short_name(name, area)
        if isinstance(attributes.get("brightness"), (int, float)):
            label += f" {round(attributes['brightness'] / 255 * 100)}%"
        rooms.setdefault(area or "no room", []).append(label)
    if not rooms:
        return "Lights on: none. All lights are off."
    listed = "; ".join(f"{room.casefold()} ({', '.join(sorted(lamps))})"
                       for room, lamps in sorted(rooms.items(), key=lambda item: (item[0] == "no room", item[0])))
    return f"Lights on: {listed}. All other lights are off."


def climate_lines(rows: list[dict], areas: dict[str, str]) -> list[str]:
    lines = []
    for kind, noun, unit in (("temperature", "Indoor temperature", " °C"), ("humidity", "Humidity", "%")):
        found = readings(rows, areas, kind)
        spoken = [f"{area.casefold()} {said(value)}{unit}" for area, slot in sorted(found.items())
                  if not OUTSIDE.search(area) and (value := value_of(slot)) is not None]
        if spoken:
            lines.append(f"{noun}: {', '.join(spoken)}.")
    return lines


def openings_line(rows: dict[str, dict]) -> str | None:
    opened, unknown, seen = [], [], 0
    for entity, row in sorted(rows.items()):
        attributes = row.get("attributes") or {}
        if not entity.startswith("binary_sensor.") or attributes.get("device_class") not in OPENINGS:
            continue
        name = attributes.get("friendly_name") or entity
        # "Open Doors" is a summary of the sensors below it, not a door.
        if name.casefold().startswith("open "):
            continue
        seen += 1
        name = re.sub(r"\s+sensor$", "", name, flags=re.IGNORECASE).casefold()
        if row.get("state") == "on":
            opened.append(name)
        elif row.get("state") in UNSEEN:
            unknown.append(name)
    if not seen:
        return None
    line = f"Open now: {', '.join(opened)}." if opened else "Open now: nothing. All doors and windows are closed."
    if unknown:
        line += f" No reading from: {', '.join(unknown)}."
    return line


def locks_line(rows: dict[str, dict]) -> str | None:
    """The door locks. A lock is often named after its make ("Lock Pro E477"), so a search for the
    "front door lock" finds nothing: a house with one lock is told that it is the one."""
    found = [((row.get("attributes") or {}).get("friendly_name") or entity, str(row.get("state") or "unknown"))
             for entity, row in sorted(rows.items()) if entity.startswith("lock.")]
    if not found:
        return None
    said_state = [(name, "no reading" if state in UNSEEN else state) for name, state in found]
    if len(said_state) == 1:
        return f"Door lock: {said_state[0][1]} ({said_state[0][0]}, the only lock in the house)."
    return f"Door locks: {', '.join(f'{name} {state}' for name, state in said_state)}."


def _said(title: str | None, artist: str | None, series: str | None = None) -> str:
    what = f'"{series}: {title}"' if series and title else f'"{title}"' if title else "something"
    return what + (f" by {artist}" if artist else "")


def media_line(rows: dict[str, dict], players: list) -> str:
    """Every player that is playing or paused something: Music Assistant, TVs, Cast, Jellyfin.

    ``players`` is Music Assistant's own snapshot, members of a playing group folded into the
    group. Every other media player that says what it plays is listed too, unless Music
    Assistant already answered for it or it is a satellite reading out an answer (turn 613
    said nothing was playing while something was).
    """
    playing = []
    covered: set[str] = set()
    heard: set[tuple] = set()
    for player in players:
        covered.add(player.player.casefold())
        covered.update(str(member).casefold() for member in player.group_members)
        if player.state in SHOWN_MEDIA:
            place = (player.area or player.name or player.player).casefold()
            playing.append(f"{place}: {player.state} {_said(player.title, player.artist)} (Music Assistant)")
            heard.add((str(player.title or "").casefold(), str(player.artist or "").casefold()))
    if players:
        # A fresh Music Assistant read answers for every queue, idle ones and folded members included.
        covered.update(entity.casefold() for entity, row in rows.items()
                       if (row.get("attributes") or {}).get("active_queue"))
    for entry in music.other_media(list(rows.values()), covered, heard):
        what = _said(entry["title"], entry["artist"], entry["series"]) if entry["title"] else entry["app"]
        if "jellyfin" in entry["entity_id"]:
            who = entry["entity_id"].removeprefix("media_player.home_jellyfin_").removeprefix("user_").replace("_", " ")
            playing.append(f"Jellyfin ({who}): {entry['state']} {what}")
            continue
        source = "Music Assistant" if entry["music_assistant"] else entry["app"]
        if source and entry["title"]:
            what += f" ({source})"
        playing.append(f"{str(entry['name']).casefold()}: {entry['state']} {what}")
    return f"Playing: {'; '.join(playing)}." if playing else "Playing: nothing."


HEADER = "<house>\nThe house right now (a reading; use a tool to change anything):\n"


def by_entity_id(rows: list[dict]) -> dict[str, dict]:
    return {row["entity_id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("entity_id"), str)}


def render(rows: list[dict], areas: dict[str, str], players: list) -> str:
    """The <house> block: one short sentence per subject, nothing a small model must decode."""
    by_entity = by_entity_id(rows)
    lines = [weather_line(by_entity), people_line(by_entity), lights_line(by_entity, areas),
             *climate_lines(list(by_entity.values()), areas), openings_line(by_entity), locks_line(by_entity),
             media_line(by_entity, players)]
    body = "\n".join(line for line in lines if line)
    return f"{HEADER}{body}\n</house>"


def block(state) -> str:
    """The last snapshot, or nothing when there is none or it is too old to be true.

    The media line is said again from the now-playing snapshot, read every few seconds, so
    "what's playing?" is answered from the freshest reading the API holds.
    """
    snapshot = getattr(state, "house_snapshot", None)
    if not isinstance(snapshot, Snapshot) or time.monotonic() - snapshot.read_at > STALE_SECONDS:
        return ""
    if snapshot.rows is None:
        return snapshot.text
    lines = snapshot.text.split("\n")
    fresh = media_line(snapshot.rows, now_playing.current(state))
    return "\n".join(fresh if line.startswith("Playing: ") else line for line in lines)


class HouseSnapshotLoop:
    """Read Home Assistant every twenty seconds for as long as the API runs."""

    def __init__(self, state, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.state = state
        self.transport = transport

    async def run_once(self) -> str:
        connection = await lists.read_connection(self.state.db, getattr(self.state, "secret_box", None))
        async with lists.client_for(connection, transport=self.transport) as client:
            response = await client.get("/api/states")
            response.raise_for_status()
            rows = response.json()
            areas = await entity_areas(self.state, client)
        if not isinstance(rows, list):
            raise ValueError("Home Assistant did not return a list of states")
        text = render(rows, areas or {}, now_playing.current(self.state))
        self.state.house_snapshot = Snapshot(text, time.monotonic(), by_entity_id(rows))
        return text

    async def run(self) -> None:
        failing = False
        while True:
            try:
                await self.run_once()
            except LookupError:
                failing = True  # no Home Assistant connection saved: nothing to read
            except Exception as error:  # noqa: BLE001 - the house keeps running without a snapshot
                if not failing:
                    LOGGER.warning("Biflok cannot read the house snapshot: %s", error)
                failing = True
            else:
                failing = False
            await asyncio.sleep(RETRY_SECONDS if failing else REFRESH_SECONDS)


def start(state) -> asyncio.Task:
    return background.start(state, HouseSnapshotLoop(state).run())
