"""In-memory providers for route and policy replay."""

from collections.abc import Callable
from functools import partial
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ..routing.catalog import Catalog
from .builtin import BrightnessArguments, EntityArguments, LightArguments, read_tools
from .registry import Registry, Role, Tool, ToolArguments, ToolOutput

LIGHT = "light.biflok_fixture"
# A lamp of the same room that only moves its white point, and the room that groups them.
LAMP = "light.biflok_fixture_lamp"
ROOM = "light.biflok_fixture_room"
MEMBERS = (LIGHT, LAMP)
LOCK = "lock.biflok_fixture"
FAN = "fan.biflok_fixture"
VACUUM = "vacuum.biflok_fixture"
PLAYER = "media_player.biflok_fixture"
SHOPPING = "list.biflok_fixture"
BROADCAST = "group.biflok_fixture"
# What each of the room's lights can do, as Home Assistant reports it in a state row.
WHITE = {"brightness": 128, "color_temp_kelvin": 2700, "color_mode": "color_temp",
         "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2202,
         "max_color_temp_kelvin": 6535}
COLOURFUL = {**WHITE, "supported_color_modes": ["color_temp", "xy"]}
LIGHT_ROWS = {LIGHT: COLOURFUL, LAMP: WHITE, ROOM: {**WHITE, "entity_id": list(MEMBERS)}}
PRINCIPAL = "fixture-resident"
RESIDENTS: frozenset[Role] = frozenset({"child", "adult"})
ADULTS: frozenset[Role] = frozenset({"adult"})


class LockArguments(EntityArguments):
    entity_id: Annotated[str, StringConstraints(pattern=r"^lock\.[a-z0-9_]+$", max_length=255)]
    action: Literal["lock", "unlock"]


class VolumeArguments(EntityArguments):
    level: float = Field(ge=0, le=1, allow_inf_nan=False)


class MuteArguments(EntityArguments):
    muted: bool


class TextArguments(EntityArguments):
    text: str = Field(min_length=2, max_length=8192)


class AnnouncementArguments(ToolArguments):
    """A house announcement names nobody: every speaker hears the same sentence."""

    text: str = Field(min_length=2, max_length=500)


class LightStateArguments(EntityArguments):
    """A level, a step or a colour, as the router names them."""

    level: str | None = Field(default=None, max_length=32)
    percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    relative: str | None = Field(default=None, max_length=32)
    warmth: str | None = Field(default=None, max_length=32)
    warmth_step: str | None = Field(default=None, max_length=32)
    color: str | None = Field(default=None, max_length=32)


class ShoppingArguments(EntityArguments):
    items: list[Annotated[str, StringConstraints(min_length=1, max_length=60)]] = Field(min_length=1, max_length=25)


ROUTE_TO_TOOL = {
    "light.turn_on": "ha.light_on", "light.turn_off": "ha.light_off",
    "light.brightness": "ha.light_brightness", "light.set": "ha.light_state", "light.read": "ha.state",
    "door.request": "ha.lock_change", "door.read": "ha.state",
    "fan.turn_on": "ha.fan_on", "fan.turn_off": "ha.fan_off",
    "vacuum.start": "ha.vacuum_start", "vacuum.stop": "ha.vacuum_stop",
    "vacuum.return_to_base": "ha.vacuum_dock",
    "media.pause": "ha.media_pause", "media.resume": "ha.media_resume", "media.stop": "ha.media_stop",
    "media.next": "ha.media_next", "media.previous": "ha.media_previous",
    "media.volume_up": "ha.media_volume_up", "media.volume_down": "ha.media_volume_down",
    "media.volume_set": "ha.media_volume", "media.mute": "ha.media_mute",
    "note.append": "notes.append", "idea.append": "notes.append", "list.append": "lists.append",
    "message.request": "messaging.send", "broadcast.request": "messaging.broadcast",
}
FIXTURE_TARGETS = {"door.read": LOCK, "list.append": SHOPPING, "broadcast.request": BROADCAST}


class FixtureProviders:
    def __init__(self) -> None:
        self.state = {
            LIGHT: {"state": "off"}, LOCK: {"state": "locked"}, FAN: {"state": "off"},
            VACUUM: {"state": "docked"}, PLAYER: {"state": "playing", "level": .5},
            LAMP: {"state": "off"}, ROOM: {"state": "off", "members": list(MEMBERS)},
        }
        self.writes = 0

    @staticmethod
    def catalog() -> Catalog:
        catalog = Catalog()
        catalog.areas["fixture"] = LIGHT
        catalog.speakers["fixture"] = PLAYER
        catalog.entities.update({"fan": FAN, "vacuum": VACUUM, "lamp": LAMP, "room": ROOM})
        catalog.people[PRINCIPAL] = "resident"
        catalog.door_people = frozenset({"resident"})
        catalog.door_targets = {"lock": LOCK, "unlock": LOCK}
        catalog.notebooks = {"resident": "resident"}
        catalog.recipients = {"alex": "alex"}
        return catalog

    async def apply(self, arguments: EntityArguments, *, update: Callable[[EntityArguments], dict]) -> ToolOutput:
        self.writes += 1
        expected = update(arguments)
        target = self.state.setdefault(arguments.entity_id, {})
        target.update(expected)
        return ToolOutput(target.copy(), verified=all(target[key] == value for key, value in expected.items()))

    def registry(self) -> Registry:
        def state_tool(name, arguments, state):
            return self.tool(name, arguments, lambda _: {"state": state})

        def volume_step(arguments, delta):
            previous = self.state[arguments.entity_id].get("level", .5)
            return {"level": round(min(1, max(0, previous + delta)), 2)}

        def append(arguments):
            existing = self.state.get(arguments.entity_id, {}).get("entries", [])
            entries = arguments.items if isinstance(arguments, ShoppingArguments) else [arguments.text]
            return {"entries": [*existing, *entries]}

        async def announce(arguments):
            """The real tool fans out to every satellite; the fixture records the sentence."""
            self.writes += 1
            entries = [*self.state.get(BROADCAST, {}).get("entries", []), arguments.text]
            self.state[BROADCAST] = {"entries": entries}
            return ToolOutput({"entries": entries, "speakers_reached": 3}, verified=True)

        def light_state(arguments):
            """Only what was asked for, so a replayed level and a replayed step stay distinct."""
            named = {"level": arguments.level, "percent": arguments.percent,
                     "relative": arguments.relative, "warmth": arguments.warmth,
                     "warmth_step": arguments.warmth_step, "color": arguments.color}
            return {"state": "on", **{key: value for key, value in named.items() if value is not None}}

        return Registry([
            *read_tools(self.state.get),
            state_tool("ha.light_on", LightArguments, "on"),
            state_tool("ha.light_off", LightArguments, "off"),
            self.tool("ha.light_brightness", BrightnessArguments, lambda args: {"state": "on", "percent": args.percent}),
            self.tool("ha.light_state", LightStateArguments, light_state),
            self.tool("ha.lock_change", LockArguments, lambda args: {
                "state": "unlocked" if args.action == "unlock" else "locked",
            }, roles=ADULTS, confirmation=True),
            state_tool("ha.fan_on", EntityArguments, "on"),
            state_tool("ha.fan_off", EntityArguments, "off"),
            state_tool("ha.vacuum_start", EntityArguments, "cleaning"),
            state_tool("ha.vacuum_stop", EntityArguments, "idle"),
            state_tool("ha.vacuum_dock", EntityArguments, "docked"),
            state_tool("ha.media_pause", EntityArguments, "paused"),
            state_tool("ha.media_resume", EntityArguments, "playing"),
            state_tool("ha.media_stop", EntityArguments, "idle"),
            self.tool("ha.media_next", EntityArguments, lambda _: {"track_change": "next"}),
            self.tool("ha.media_previous", EntityArguments, lambda _: {"track_change": "previous"}),
            self.tool("ha.media_volume_up", EntityArguments, partial(volume_step, delta=.05)),
            self.tool("ha.media_volume_down", EntityArguments, partial(volume_step, delta=-.05)),
            self.tool("ha.media_volume", VolumeArguments, lambda args: {"level": args.level}),
            self.tool("ha.media_mute", MuteArguments, lambda args: {"muted": args.muted}),
            self.tool("notes.append", TextArguments, append),
            self.tool("lists.append", ShoppingArguments, append),
            self.tool("messaging.send", TextArguments, append, confirmation=True),
            # Mycroft broadcast with no confirmation, to anyone the household had identified,
            # so the person asking is the policy target rather than a chosen entity.
            Tool("messaging.broadcast", "Apply messaging.broadcast to the in-memory fixture",
                 AnnouncementArguments, announce, "write", RESIDENTS, target_source="context"),
        ])

    def tool(self, name, arguments, update, *, roles=RESIDENTS, confirmation=False) -> Tool:
        return Tool(name, f"Apply {name} to the in-memory fixture", arguments, partial(self.apply, update=update),
                    "write", roles, "entity_id", confirmation=confirmation)
