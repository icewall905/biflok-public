"""Turn a request about a light into the brightness and colour it should have.

A spoken request names an intent, not a number: "cosy", "min", "too bright",
"warmer". This module keeps the house's answer to each of those and turns it into the
brightness and colour temperature Home Assistant is asked for, so the model chooses
*what* was asked and this chooses *how much*.

The house has one floor, and it is one percent. Its own night settings all sit there:
"Bathroom Nightlight" and "Food zone Nightlight" set brightness 3 of 255, and the
bathroom remote steps down to 3 before it wraps around. So "minimum" means the dimmest
the house accepts, never nothing and never off.

Brightness and colour are separate axes. A request that asks only how bright changes
only brightness, so "turn it down" leaves the colour alone. Only a named mood carries
both, because "cosy" is as much a colour as it is a level.
"""

from dataclasses import dataclass
import re

FLOOR = 1.0
CEILING = 100.0
# Smoothing on every write, so a voice command fades rather than snaps. The house's own
# remote automations use 0.4 to 0.5.
TRANSITION = .4
# What a lamp is taken to be at when asked to go up or down while it is off and its
# brightness is unknown.
UNKNOWN = CEILING
# The smallest change a relative step makes, in percentage points. A lamp at one percent
# scaled by 1.3 rounds to the same 3/255 in Home Assistant, so "brighter" would do nothing.
MIN_STEP = 5.0


@dataclass(frozen=True)
class Level:
    percent: float
    kelvin: int | None = None


# Named levels sit on the house's own scale rather than an invented one: its scenes use
# 100 (Bright), 30 (Dimmed) and 1 (Nightlight). A mood adds colour because that is what
# makes it a mood; a plain level leaves colour where the room had it.
LEVELS: dict[str, Level] = {
    "max": Level(100),
    "bright": Level(80),
    "normal": Level(60),
    "dim": Level(30),
    "cosy": Level(20, 2202),
    "relax": Level(25, 2400),
    "read": Level(100, 3600),
    "focus": Level(100, 4200),
    "energise": Level(100, 5500),
    "night": Level(1, 2000),
    "min": Level(1),
}

# Relative requests scale what is there. Twenty points off a lamp at twenty-five would put
# it out, while twenty off a ceiling at a hundred is barely visible, so a fraction travels
# better than an amount.
RELATIVE = {
    "down": .75,
    "up": 1.3,
    "a_little_down": .85,
    "a_little_up": 1.15,
    "much_down": .4,
    "much_up": 1.8,
    "too_bright": .6,
}

WARMTH: dict[str, int | None] = {"warmest": None, "warm": 2400, "neutral": 3500, "cool": 5000,
                                 "coolest": None}
WARMTH_STEP = {"warmer": -500, "cooler": 500}
COLOURS = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink", "white")
# The hue Home Assistant reports for each colour name it was sent (its CSS colour table),
# so a write can be checked rather than assumed. White has no hue, only low saturation.
HUES = {"red": 0, "orange": 39, "yellow": 60, "green": 120, "cyan": 180, "blue": 240,
        "purple": 300, "pink": 350}
HUE_TOLERANCE = 30

# The words people say for a level or a warmth, mapped onto the house's own names. The
# router and the write check both read these, so a word one accepts the other cannot refuse.
LEVEL_WORDS = {
    "max": "max", "maximum": "max", "full": "max", "brightest": "max", "bright": "bright",
    "normal": "normal", "dim": "dim", "dimmed": "dim",
    "cosy": "cosy", "cozy": "cosy", "cosier": "cosy", "cozier": "cosy", "cosiest": "cosy", "coziest": "cosy",
    "hygge": "cosy", "relax": "relax", "relaxed": "relax", "relaxing": "relax",
    "read": "read", "reading": "read", "focus": "focus", "focused": "focus",
    "concentrate": "focus", "concentration": "focus",
    "energise": "energise", "energize": "energise", "energised": "energise", "energized": "energise",
    "night": "night", "nightlight": "night", "night light": "night",
    "min": "min", "minimum": "min", "lowest": "min", "dimmest": "min",
}
WARMTH_NAMES = {"warmest": "warmest", "warm": "warm", "neutral": "neutral", "cool": "cool",
                "coolest": "coolest", "daylight": "coolest", "candle": "warmest", "candlelight": "warmest"}

# The order the ladder is walked in when a mood is resolved.
_COLOUR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
# The bands of the white scale, as the house hears them, warmest first: each entry is the
# top of one band and the word for it. A lamp reads as the band its temperature sits in, and
# a step that stays inside a band still says which way it went.
WARMTH_BANDS: tuple[tuple[int, str], ...] = (
    (2300, "candlelight"),
    (2900, "warm white"),
    (3500, "soft white"),
    (4500, "neutral white"),
)
COOL_WHITE = "cool white"


@dataclass(frozen=True)
class Change:
    """One request, as far as a light is concerned: intent, not a service call."""

    on: bool | None = None
    level: str | None = None
    percent: float | None = None
    relative: str | None = None
    # A signed amount in percentage points: "brighter by twenty" is +20.
    step: float | None = None
    warmth: str | None = None
    warmth_step: str | None = None
    color: str | None = None

    @property
    def moves_from_current(self) -> bool:
        """Whether this change only makes sense from where the lamp already is."""
        return bool(self.relative or self.step is not None or self.warmth_step)

    def axes(self) -> set[str]:
        """Which of the four things a light can be told are named here."""
        named = set()
        if self.on is not None:
            named.add("power")
        if self.level or self.percent is not None or self.relative or self.step is not None:
            named.add("brightness")
            if self.level and LEVELS[self.level].kelvin is not None:
                named.add("warmth")
        if self.warmth or self.warmth_step:
            named.add("warmth")
        if self.color:
            named.add("color")
        return named


@dataclass(frozen=True)
class State:
    on: bool
    percent: float | None = None
    kelvin: int | None = None
    color: str | None = None


@dataclass(frozen=True)
class Limits:
    """What the lamp in front of us can actually be asked for.

    A real light advertises its colour modes and its range, and those are read before
    anything is sent. These defaults only stand in for a caller with no state row to read.
    """

    min_kelvin: int = 2000
    max_kelvin: int = 6535
    temperature: bool = True
    color: bool = True


def read(row: dict) -> tuple[State, Limits]:
    """Read one Home Assistant state row as the state and limits of that lamp."""
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    modes = attributes.get("supported_color_modes")
    modes = frozenset(mode for mode in modes if isinstance(mode, str)) if isinstance(modes, list) else frozenset()
    brightness = attributes.get("brightness")
    percent = round(brightness / 255 * 100) if isinstance(brightness, (int, float)) else None
    kelvin = attributes.get("color_temp_kelvin")
    state = State(
        on=row.get("state") == "on",
        percent=float(percent) if percent is not None else None,
        kelvin=kelvin if isinstance(kelvin, int) else None,
        color=colour_of(attributes),
    )
    limits = Limits(
        min_kelvin=attributes.get("min_color_temp_kelvin") or 2000,
        max_kelvin=attributes.get("max_color_temp_kelvin") or 6535,
        # A bulb that advertises only brightness has no white point to move, so a
        # temperature is dropped rather than sent and refused.
        temperature="color_temp" in modes or bool(modes & _COLOUR_MODES),
        color=bool(modes & _COLOUR_MODES),
    )
    return state, limits


def colour_of(attributes: dict) -> str | None:
    """The colour name a lamp's reported hue is closest to, if it reports one."""
    if attributes.get("color_mode") not in _COLOUR_MODES:
        return None
    hs = attributes.get("hs_color")
    if not (isinstance(hs, (list, tuple)) and len(hs) == 2 and all(isinstance(v, (int, float)) for v in hs)):
        return None
    hue, saturation = hs
    if saturation < 15:
        return "white"
    distance = {name: min(abs(hue - value), 360 - abs(hue - value)) for name, value in HUES.items()}
    name = min(distance, key=distance.get)
    return name if distance[name] <= HUE_TOLERANCE else None


def unsupported(change: Change, limits: Limits) -> set[str]:
    """The axes a request named that this lamp cannot show."""
    dropped = set()
    if change.color and not limits.color:
        dropped.add("color")
    # A mood's white point is part of the mood, not something the person asked for by
    # itself, so a white-only bulb at "cosy" is not reported as having refused anything.
    if (change.warmth or change.warmth_step) and not limits.temperature:
        dropped.add("warmth")
    return dropped


def offer(limits: Limits) -> str:
    """The nearest thing a lamp can do when it cannot show what was asked for."""
    return "warm and dim" if limits.temperature else "dim"


def warmth_start(step: str, kelvin: int | None, limits: Limits) -> int:
    """Where a warmth step begins: the lamp's own temperature, or the end it moves towards.

    Nobody knows a lamp's white point until it reports one, and starting from the middle of
    its range would cool a lamp that was already warm.
    """
    if kelvin is not None:
        return kelvin
    return limits.min_kelvin if step == "warmer" else limits.max_kelvin


def clamp(percent: float) -> float:
    return round(min(CEILING, max(FLOOR, percent)), 1)


def resolve(change: Change, current: State, limits: Limits) -> State:
    """The state the lamp should end up in, with the house floor applied.

    Only the axes the request named come back. A lamp told to dim keeps whatever colour it
    is showing, and sending the old brightness back with a colour change would undo the
    other axis on a bulb that had been left somewhere else.
    """
    if change.on is False or (change.percent is not None and change.percent <= 0
                              and not change.level and not change.relative and change.step is None):
        # Zero percent is a request for dark, and dark is off.
        return State(False)
    percent = None
    if change.level or change.percent is not None or change.relative or change.step is not None:
        # An axis nobody asked about keeps what the room already had. Only a relative
        # request on a lamp with no known brightness has to pick a starting point.
        percent = current.percent if current.percent is not None else UNKNOWN
        if change.level:
            percent = LEVELS[change.level].percent
        if change.percent is not None:
            percent = change.percent
        if change.relative:
            start = percent
            percent *= RELATIVE[change.relative]
            # Every step is at least visible, whichever way it goes.
            if percent > start:
                percent = max(percent, start + MIN_STEP)
            elif percent < start:
                percent = min(percent, start - MIN_STEP)
        if change.step is not None:
            percent += change.step
        percent = clamp(percent)

    kelvin = None
    mood = LEVELS[change.level].kelvin if change.level else None
    if mood is not None or change.warmth or change.warmth_step:
        kelvin = mood if mood is not None else current.kelvin
        if change.warmth:
            # "Warmest" and "coolest" mean the ends of this lamp's own range, not a number
            # of ours: two bulbs in one room rarely stop at the same place.
            named = WARMTH[change.warmth]
            kelvin = named if named is not None else (
                limits.min_kelvin if change.warmth == "warmest" else limits.max_kelvin)
        if change.warmth_step:
            kelvin = warmth_start(change.warmth_step, kelvin, limits) + WARMTH_STEP[change.warmth_step]
        kelvin = min(limits.max_kelvin, max(limits.min_kelvin, kelvin)) if limits.temperature else None

    color = change.color if change.color and limits.color else None
    if color is not None:
        # A colour and a white point are not the same request, so a colour replaces it.
        kelvin = None
    return State(True, percent, kelvin, color)


def service_data(state: State) -> dict:
    """The attributes of one light.turn_on call, without the entity it names."""
    data: dict = {"transition": TRANSITION}
    if state.percent is not None:
        data["brightness_pct"] = state.percent
    if state.kelvin is not None:
        data["color_temp_kelvin"] = state.kelvin
    if state.color is not None:
        data["color_name"] = state.color
    return data


def matches(wanted: State, observed: State) -> bool:
    """Whether the lamp ended up where it was sent, within what it can report."""
    if observed.on != wanted.on:
        return False
    if wanted.on is False:
        return True
    if wanted.percent is not None and (observed.percent is None or abs(observed.percent - wanted.percent) > 2):
        return False
    if wanted.kelvin is not None and observed.kelvin is not None and abs(observed.kelvin - wanted.kelvin) > 60:
        return False
    # A lamp that reports a hue must show the one asked for; one that reports none cannot be
    # checked, and the reply then does not claim the colour (see :func:`confirmed_colour`).
    if wanted.color is not None and observed.color is not None and observed.color != wanted.color:
        return False
    return True


def confirmed_colour(wanted: State, observed: State) -> str | None:
    """The colour a reply may name: only one the lamp itself reported back."""
    return wanted.color if wanted.color is not None and observed.color == wanted.color else None


def warmth_band(kelvin: int) -> int:
    """Which band of the white scale a temperature sits on, warmest being zero."""
    return next((index for index, (limit, _) in enumerate(WARMTH_BANDS) if kelvin < limit),
                len(WARMTH_BANDS))


def warmth_word(kelvin: int) -> str:
    band = warmth_band(kelvin)
    return WARMTH_BANDS[band][1] if band < len(WARMTH_BANDS) else COOL_WHITE


def warmth_move(before: int | None, after: int | None) -> str | None:
    """How the white point moved, when it stayed on the same band of the scale."""
    if before is None or after is None or before == after or warmth_band(before) != warmth_band(after):
        return None
    return "warmer" if after < before else "cooler"


def describe(state: State, previous_kelvin: int | None = None) -> str:
    """One clause a spoken reply can use, with no entity name in it."""
    if not state.on:
        return "is off"
    if state.color:
        return f"is on at {state.percent:g} percent, {state.color}" if state.percent is not None else f"is on, {state.color}"
    if state.percent is not None and state.kelvin is not None:
        if (move := warmth_move(previous_kelvin, state.kelvin)) is not None:
            return f"is on at {state.percent:g} percent, a bit {move} now"
        return f"is on at {state.percent:g} percent, {warmth_word(state.kelvin)}"
    if state.percent is not None:
        return f"is on at {state.percent:g} percent"
    return "is on"


# Five ways to say the same change. Three commands to one room in a row are answered one
# after another, and five identical sentences sound like a machine; the fact stays in every
# one of them, and only the words around it move.
CONFIRMATIONS = (
    "{name} {clause}.",
    "Done — {name} {clause}.",
    "There you go — {name} {clause}.",
    "All set — {name} {clause}.",
    "{name}'s {rest}.",
)


def confirmation(name: str, clause: str, count: int = 0) -> str:
    """What the lamp now is, said one of five ways, picked by how many came before it."""
    frame = CONFIRMATIONS[count % len(CONFIRMATIONS)]
    rest = clause.removeprefix("is ").strip()
    # A name that already ends in an s keeps the plain sentence, and so does a clause that
    # is not of the form the contraction needs.
    if "{rest}" in frame and (not rest or rest == clause or name.casefold().endswith("s")):
        frame = CONFIRMATIONS[0]
    return frame.format(name=name, clause=clause, rest=rest)


# The words that justify moving each axis. A model may name a light and a level, but only
# the words the person actually said decide which axes it may move, so a stray write cannot
# repaint a room nobody asked about.
POWER_WORDS = ("on", "off", "kill", "tænd", "sluk")
# Every inflection, because the request is read as it was spoken rather than as the parser
# rewrote it: "cosier" is a mood word even though the level it names is "cosy".
MOOD_WORDS = (*LEVEL_WORDS, "dimmer", "brighter", "bright")
# Naming a lamp is not asking about its brightness, so "light" and "lamp" are not here:
# "turn on the reading lamp" must not let a write choose a level of its own.
BRIGHTNESS_WORDS = (
    "brightness", "dark", "darker", "darkest", "lighter", "lit", "level", "percent",
    "percentage", "%", "half", "soft", "softer", "up", "down", "higher", "lower", "raise",
    "lowered", "brighten", "stronger", "weaker", *MOOD_WORDS,
)
WARMTH_WORDS = (
    "warm", "warmer", "warmest", "warmth", "cool", "cooler", "coolest", "kelvin", "white",
    "daylight", "candle", "neutral", "colour temperature", "color temperature", "colour temp",
    "color temp", *WARMTH_NAMES,
    # A mood that carries a white point justifies moving it.
    *(word for word, level in LEVEL_WORDS.items() if LEVELS[level].kelvin is not None),
)
COLOUR_WORDS = (
    "colour", "color", "colourful", "colored", "coloured", "hue", "rgb", "farve", "tint",
    *COLOURS,
)


def words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-zæøå']+|%", text.casefold()) if word}


def mentioned(text: str, named: set[str], vocabulary: tuple[str, ...]) -> bool:
    return bool(named & set(vocabulary)) or any(
        " " in word and word in text.casefold() for word in vocabulary)


COMPARATIVE = frozenset({"warmer", "cooler", "colder", "dimmer", "brighter", "darker", "lighter",
                         "softer", "brighten", "darken", "up", "down"})


def comparative(text: str) -> bool:
    """Whether the request moves a lamp from where it is ("warmer", "turn it down")."""
    return bool(words(text) & COMPARATIVE)


def justified(text: str) -> set[str]:
    """Which axes the words of the request support."""
    named = words(text)
    axes = set()
    if mentioned(text, named, POWER_WORDS):
        axes.add("power")
    if mentioned(text, named, BRIGHTNESS_WORDS):
        axes.add("brightness")
    if mentioned(text, named, WARMTH_WORDS):
        axes.add("warmth")
    if mentioned(text, named, COLOUR_WORDS):
        axes.add("color")
    return axes
