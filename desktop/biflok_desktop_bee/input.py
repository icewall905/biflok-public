"""Text and pointer input: keysyms, combos, the allow/refuse lists and the timing (04 §4.2.2).

The portal injects input with `NotifyKeyboardKeysym` / `NotifyPointerMotionAbsolute`, so the
client never depends on the keyboard layout: a character is sent as its X11 keysym (ASCII and
Latin-1 are the code point itself, anything else is `0x01000000 + codepoint`) and the compositor
turns that into a key press. `Platform` (`platform/base.py`) is the seam underneath; the fake
platform records the identical event stream without a portal, which is what the tests assert.

What lives here, and why:

* **Keysym mapping** — `keysym_for_char()` for typed text, `key_keysym()` for named keys.
  Control characters are refused rather than injected: their meaning on the receiving side is
  unpredictable, and a text that cannot be typed in full must not be typed in part, so
  `keysyms_for_text()` maps the whole string *before* the first event is sent.
* **Timing** — `EVENT_DELAY_SECONDS` (8 ms) between two events and `CHARACTER_DELAY_SECONDS`
  (25 ms) between characters (04 §4.2.2). A sleep function is injected, so tests assert the
  delays without waiting.
* **Combos** — `parse_combo("ctrl+shift+t")` gives the modifiers in the order written and the
  key; `KeyCombo.keysyms` is the press order and `KeyCombo.release_keysyms` the reverse.
* **Allow-list and refuse-list** — `NAMED_KEYS` + `MODIFIERS` are everything `desktop.key` may
  press; `REFUSED_COMBOS` are the session-level shortcuts (VT switch, lock, kill X) an
  automated bee must never press. A combo that holds *every* modifier of a refused combo is
  refused too: `ctrl+alt+shift+Delete` must not slip through.
* **Pressed state** — `InputController` remembers every key and button it pressed, in order, so
  `release_all()` can let go of everything after the kill switch (06 §6.1).
* **Frame → stream mapping** — `StreamMapping` wraps `map_frame_to_stream()` from
  `platform/kde_wayland.py` instead of re-deriving the letterbox and scale maths, so there is
  exactly one implementation of 04 §4.2.3 in the tree.

Data handling (06 §6.5): typed text is never logged. Log lines here carry counts and key
*names* the server already knows; the only thing logged about typing is how many characters
went out, and a failed release is logged without the keysym.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from .platform.base import (
    BUTTONS,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Platform,
    Rect,
    StartInfo,
)
from .platform.kde_wayland import map_frame_to_stream

log = logging.getLogger(__name__)

# -- Timing (04 §4.2.2) -------------------------------------------------------------------

#: Between two consecutive input events (press and release, two keys, ...): 8 ms.
EVENT_DELAY_SECONDS = 0.008
#: A drag's steps, the pause after each, and how long the pointer rests before and after them.
DRAG_STEPS = 12
DRAG_STEP_SECONDS = 0.025
DRAG_HOLD_SECONDS = 0.15

#: Between two characters of a typed text: 25 ms.
CHARACTER_DELAY_SECONDS = 0.025

# -- X11 keysyms (keysymdef.h) -----------------------------------------------------------

KEYSYM_BACKSPACE = 0xFF08
KEYSYM_TAB = 0xFF09
KEYSYM_RETURN = 0xFF0D
KEYSYM_ESCAPE = 0xFF1B
KEYSYM_HOME = 0xFF50
KEYSYM_LEFT = 0xFF51
KEYSYM_UP = 0xFF52
KEYSYM_RIGHT = 0xFF53
KEYSYM_DOWN = 0xFF54
KEYSYM_PAGE_UP = 0xFF55
KEYSYM_PAGE_DOWN = 0xFF56
KEYSYM_END = 0xFF57
KEYSYM_F1 = 0xFFBE
KEYSYM_F12 = 0xFFC9
KEYSYM_SHIFT_L = 0xFFE1
KEYSYM_CONTROL_L = 0xFFE3
KEYSYM_ALT_L = 0xFFE9
KEYSYM_SUPER_L = 0xFFEB
KEYSYM_DELETE = 0xFFFF
KEYSYM_SPACE = 0x0020

#: Keysym base for a code point outside Latin-1: `0x01000000 + codepoint` (04 §4.2.2).
UNICODE_KEYSYM_BASE = 0x01000000

#: The four modifiers a combo may use, in the names `desktop.key` uses.
#:
#: `meta` is `XK_Super_L`, not `XK_Meta_L`: on a PC keyboard KDE's Meta *is* the Super key, and
#: `XK_Meta_L` is a modifier-only keysym that most keymaps do not bind to a physical key.
MODIFIERS: dict[str, int] = {
    "ctrl": KEYSYM_CONTROL_L,
    "shift": KEYSYM_SHIFT_L,
    "alt": KEYSYM_ALT_L,
    "meta": KEYSYM_SUPER_L,
}

#: Every named key `desktop.key` may press, keyed by its lower-case spelling.
#:
#: Letters and digits are accepted by `key_keysym()` itself (a–z, A–Z, 0–9 keep their own
#: keysym, so an upper-case letter is a different keysym from the lower-case one).
NAMED_KEYS: dict[str, int] = {
    "return": KEYSYM_RETURN,
    "enter": KEYSYM_RETURN,
    "escape": KEYSYM_ESCAPE,
    "esc": KEYSYM_ESCAPE,
    "tab": KEYSYM_TAB,
    "backspace": KEYSYM_BACKSPACE,
    "delete": KEYSYM_DELETE,
    "space": KEYSYM_SPACE,
    "home": KEYSYM_HOME,
    "end": KEYSYM_END,
    "pageup": KEYSYM_PAGE_UP,
    "pgup": KEYSYM_PAGE_UP,
    "pagedown": KEYSYM_PAGE_DOWN,
    "pgdown": KEYSYM_PAGE_DOWN,
    "left": KEYSYM_LEFT,
    "arrowleft": KEYSYM_LEFT,
    "up": KEYSYM_UP,
    "arrowup": KEYSYM_UP,
    "right": KEYSYM_RIGHT,
    "arrowright": KEYSYM_RIGHT,
    "down": KEYSYM_DOWN,
    "arrowdown": KEYSYM_DOWN,
    **{f"f{number}": KEYSYM_F1 + number - 1 for number in range(1, 13)},
}

#: Combos the client never presses: they switch VT (and kill the session), lock the screen or
#: end the display server. Each entry is `(modifiers that must all be held, key, canonical
#: name)`, compared case-insensitively and by superset of modifiers (04 §4.2.2).
REFUSED_COMBOS: tuple[tuple[frozenset[str], str, str], ...] = (
    (frozenset({"ctrl", "alt"}), "delete", "ctrl+alt+Delete"),
    (frozenset({"meta"}), "l", "meta+l"),
    (frozenset({"ctrl", "alt"}), "backspace", "ctrl+alt+Backspace"),
) + tuple(
    (frozenset({"ctrl", "alt"}), f"f{number}", f"ctrl+alt+F{number}")
    for number in range(1, 13)
)

#: `desktop.scroll` steps are bounded by 02's tool table.
MAX_SCROLL_STEPS = 10

Sleep = Callable[[float], Awaitable[None]]


class InputError(Exception):
    """The input module cannot send what it was asked to send."""


class UnknownKeyError(InputError):
    """A key name is not on the allow-list, or the combo is not a combo."""


class RefusedComboError(InputError):
    """The combo is parsed and allowed by name, but it is on the refuse-list."""


class UnsupportedTextError(InputError):
    """The text holds something that cannot be typed (a control character)."""


# -- Keysyms ------------------------------------------------------------------------------


def key_keysym(name: str) -> int:
    """The keysym for one allow-listed key name, case-insensitively.

    Letters and digits keep their own keysym (`"t"` is 0x74, `"T"` is 0x54, `"1"` is 0x31);
    everything else is a name from `NAMED_KEYS`. Raises `UnknownKeyError` off the list.
    """
    if not isinstance(name, str):
        raise UnknownKeyError(f"a key name must be a string, not {type(name).__name__}")
    key = name.strip()
    if len(key) == 1 and key.isascii() and key.isalnum():
        return ord(key)
    named = NAMED_KEYS.get(key.lower())
    if named is None:
        raise UnknownKeyError(f"{key!r} is not on the key allow-list")
    return named


def keysym_for_char(character: str) -> int:
    """The keysym for one character of typed text (04 §4.2.2).

    ASCII and Latin-1 are the code point itself (so `æ`, `ø`, `å`, `é`, `ß` need no Unicode
    keysym), a newline or carriage return is `Return`, a tab is `Tab`, and any other code point
    is `0x01000000 + codepoint`. Control characters are refused: they have no printable
    meaning, and injecting one is a guess about what the focused app will do with it.
    """
    if not isinstance(character, str) or len(character) != 1:
        raise UnsupportedTextError("input works one character at a time")
    code = ord(character)
    if character in ("\n", "\r"):
        return KEYSYM_RETURN
    if character == "\t":
        return KEYSYM_TAB
    if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF:
        return code
    if _is_control(code):
        raise UnsupportedTextError("a control character cannot be typed")
    return UNICODE_KEYSYM_BASE + code


def keysyms_for_text(text: str) -> tuple[int, ...]:
    """Every keysym of `text`, in order, or an error before anything is typed.

    The whole string is mapped first: a text that cannot be typed in full is never half-typed.
    """
    if not isinstance(text, str):
        raise UnsupportedTextError(f"text must be a string, not {type(text).__name__}")
    return tuple(keysym_for_char(character) for character in text)


def _is_control(code: int) -> bool:
    """C0, DEL and C1: the code points that are keysyms for control functions, not glyphs."""
    return code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F


# -- Combos -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyCombo:
    """A parsed combo: the modifiers in the order written, then the key."""

    modifiers: tuple[str, ...] = ()
    key: str = ""

    def __str__(self) -> str:
        return "+".join((*self.modifiers, self.key))

    @property
    def keysyms(self) -> tuple[int, ...]:
        """The keysyms to press, in order: modifiers first, then the key.

        An upper-case letter under an explicit `shift` is normalised to its lower-case keysym,
        because the shift is already held: sending `T` *and* Shift would ask for a double shift
        on a keymap where the compositor derives the level from the modifiers it was given.
        """
        pressed = [MODIFIERS[modifier] for modifier in self.modifiers]
        keysym = key_keysym(self.key)
        if "shift" in self.modifiers and len(self.key) == 1 and self.key.isupper():
            keysym = key_keysym(self.key.lower())
        pressed.append(keysym)
        return tuple(pressed)

    @property
    def release_keysyms(self) -> tuple[int, ...]:
        """The keysyms to release, in reverse press order."""
        return tuple(reversed(self.keysyms))

    @property
    def refused(self) -> bool:
        """True when this combo is on the refuse-list (or holds all of a refused combo's mods)."""
        return is_refused_combo(self.modifiers, self.key) is not None


def is_refused_combo(modifiers: tuple[str, ...] | frozenset[str], key: str) -> str | None:
    """The canonical name of the refused combo this one matches, or None.

    Matching is case-insensitive and by superset: a combo that holds *all* the modifiers of a
    refused combo is refused too, so `shift+ctrl+alt+Delete` cannot get past the list.
    """
    held = frozenset(modifier.lower() for modifier in modifiers)
    lowered = key.strip().lower()
    for required, refused_key, name in REFUSED_COMBOS:
        if required <= held and lowered == refused_key:
            return name
    return None


def parse_combo(text: str) -> KeyCombo:
    """Parse `"ctrl+shift+t"` into `KeyCombo(("ctrl", "shift"), "t")` (04 §4.2.2).

    Modifiers come first, the key last, and each name is checked against the allow-list. A
    refused combo raises `RefusedComboError`; anything unparseable or off the allow-list raises
    `UnknownKeyError`.
    """
    if not isinstance(text, str) or not text.strip():
        raise UnknownKeyError("a key combo is required")
    parts = [part.strip() for part in text.split("+")]
    if any(not part for part in parts):
        raise UnknownKeyError(f"{text.strip()!r} is not a key combo")
    modifiers: list[str] = []
    key: str | None = None
    for part in parts:
        name = part.lower()
        if name in MODIFIERS and key is None:
            if name in modifiers:
                raise UnknownKeyError(f"{text.strip()!r} names {name} twice")
            modifiers.append(name)
        elif key is not None:
            raise UnknownKeyError(f"{text.strip()!r} names more than one key")
        else:
            key = part
    if key is None:
        raise UnknownKeyError(f"{text.strip()!r} is only modifiers; a key is required")
    key_keysym(key)  # validates the name before the refusal check looks at it
    combo = KeyCombo(modifiers=tuple(modifiers), key=key)
    refusal = is_refused_combo(combo.modifiers, combo.key)
    if refusal is not None:
        raise RefusedComboError(f"{refusal} is refused")
    return combo


# -- Frame → stream mapping (04 §4.2.3) ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class StreamMapping:
    """Where the visible screen sits in the 1280×720 frame, and how it scales into the stream.

    Built once per portal session from the `StartInfo` the platform reports (its `screen_width`
    and `screen_height` *are* the stream geometry) plus the pointer scale `--calibrate`
    measured (DB-05). `to_stream()` delegates to `platform.kde_wayland.map_frame_to_stream`, so
    this type only carries the numbers and never re-derives the mapping.

    The KDE platform applies the same function inside `pointer_move()`, so a click that goes
    through `InputController` is mapped exactly once; `to_stream()` is for the callers that need
    the stream pixel itself (calibration, and any platform that wants stream coordinates).
    """

    letterbox: Rect
    stream_width: int
    stream_height: int
    scale: float = 1.0

    @classmethod
    def from_start_info(cls, info: StartInfo, *, scale: float = 1.0) -> StreamMapping:
        """The mapping of a session, from what `Platform.start()` reported."""
        return cls(
            letterbox=info.letterbox,
            stream_width=info.screen_width,
            stream_height=info.screen_height,
            scale=scale,
        )

    @classmethod
    def whole_frame(cls, width: int = FRAME_WIDTH, height: int = FRAME_HEIGHT) -> StreamMapping:
        """The identity mapping: the visible area is the whole frame (the fake platform)."""
        return cls(
            letterbox=Rect(0.0, 0.0, float(width), float(height)),
            stream_width=width,
            stream_height=height,
        )

    def to_stream(self, x: float, y: float) -> tuple[float, float]:
        """One frame pixel → the coordinate the portal wants (delegates, never duplicates)."""
        return map_frame_to_stream(
            x,
            y,
            letterbox=self.letterbox,
            stream_width=self.stream_width,
            stream_height=self.stream_height,
            scale=self.scale,
        )


# -- The controller -----------------------------------------------------------------------


class InputController:
    """Sends input events through a `Platform` and remembers what is still pressed.

    Every method is async and waits `EVENT_DELAY_SECONDS` after each event and
    `CHARACTER_DELAY_SECONDS` between characters; pass `sleep=` to record the delays in a test
    instead of waiting. Nothing here decides whether an action is allowed — that is
    `safety.SafetyGate`; this module only enforces the allow-list and the refuse-list, so a
    caller that forgot the gate still cannot press a session-level shortcut.
    """

    def __init__(
        self, platform: Platform, *, sleep: Sleep | None = None,
        dead_keys: Callable[[], Mapping[str, int]] | None = None,
    ) -> None:
        self._platform = platform
        #: Characters the keyboard layout only has as a dead key (`layout.py`); None is none.
        self._dead_keys = dead_keys
        self._sleep: Sleep = asyncio.sleep if sleep is None else sleep
        self._pressed_keys: list[int] = []
        self._pressed_buttons: list[str] = []
        self._mapping: StreamMapping | None = None

    # -- State -------------------------------------------------------------------------

    @property
    def platform(self) -> Platform:
        """The platform this controller injects into."""
        return self._platform

    @property
    def pressed_keys(self) -> tuple[int, ...]:
        """The keysyms currently held down, in press order (06 §6.1)."""
        return tuple(self._pressed_keys)

    @property
    def pressed_buttons(self) -> tuple[str, ...]:
        """The mouse buttons currently held down, in press order (06 §6.1)."""
        return tuple(self._pressed_buttons)

    @property
    def holding(self) -> bool:
        """True while anything at all is held down."""
        return bool(self._pressed_keys or self._pressed_buttons)

    @property
    def mapping(self) -> StreamMapping | None:
        """The frame → stream mapping of the current session, or None while unknown."""
        return self._mapping

    @mapping.setter
    def mapping(self, mapping: StreamMapping | None) -> None:
        self._mapping = mapping

    def stream_point(self, x: float, y: float) -> tuple[float, float]:
        """A frame point in stream pixels, through the session's mapping (04 §4.2.3)."""
        if self._mapping is None:
            raise InputError("no stream mapping is set for this session")
        return self._mapping.to_stream(x, y)

    # -- Pointer -----------------------------------------------------------------------

    async def move(self, x: float, y: float) -> None:
        """Move the pointer to frame coordinates."""
        _check_point(x, y)
        await self._platform.pointer_move(float(x), float(y))
        await self._pause()

    async def click(
        self, x: float, y: float, *, button: str = "left", count: int = 1, ctrl: bool = False
    ) -> None:
        """Click `count` (1–3) times with `button` at frame coordinates, holding Ctrl or not."""
        _check_button(button)
        _check_count(count)
        await self.move(x, y)
        if ctrl:
            await self._press(MODIFIERS["ctrl"])
        for index in range(count):
            if index:
                await self._pause()
            await self.pointer_down(button)
            await self.pointer_up(button)
        if ctrl:
            await self._release(MODIFIERS["ctrl"])

    async def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        button: str = "left",
    ) -> None:
        """Press `button` at the first point, move to the second in small steps, release.

        A program starts a drag on the first movement and learns the drop place from the ones
        after it. One jump followed by the release moved nothing on Wayland.
        """
        _check_button(button)
        _check_point(x1, y1)
        _check_point(x2, y2)
        await self.move(x1, y1)
        await self.pointer_down(button)
        await self._sleep(DRAG_HOLD_SECONDS)
        for step in range(1, DRAG_STEPS + 1):
            part = step / DRAG_STEPS
            await self.move(x1 + (x2 - x1) * part, y1 + (y2 - y1) * part)
            await self._sleep(DRAG_STEP_SECONDS)
        await self._sleep(DRAG_HOLD_SECONDS)
        await self.pointer_up(button)

    async def scroll(self, x: float, y: float, dx: int = 0, dy: int = 0) -> None:
        """Hover frame coordinates then turn the wheel `dx`/`dy` steps (positive right/down)."""
        _check_point(x, y)
        _check_scroll(dx, dy)
        await self.move(x, y)
        await self._platform.scroll(int(dx), int(dy))
        await self._pause()

    async def pointer_down(self, button: str = "left") -> None:
        """Press a mouse button and keep it pressed until `pointer_up()` or `release_all()`."""
        _check_button(button)
        await self._platform.pointer_button(button, True)
        if button not in self._pressed_buttons:
            self._pressed_buttons.append(button)
        await self._pause()

    async def pointer_up(self, button: str = "left") -> None:
        """Release a mouse button."""
        _check_button(button)
        await self._platform.pointer_button(button, False)
        if button in self._pressed_buttons:
            self._pressed_buttons.remove(button)
        await self._pause()

    # -- Keyboard ----------------------------------------------------------------------

    async def type_text(self, text: str) -> None:
        """Type `text`, one keysym press/release pair per character (04 §4.2.2).

        A character the layout only has as a dead key is that key and then space.
        """
        dead = dict(self._dead_keys()) if self._dead_keys is not None else {}
        keysyms: list[int] = []
        for character, keysym in zip(text, keysyms_for_text(text), strict=True):
            keysyms += [dead[character], 0x20] if character in dead else [keysym]
        log.debug("typing %s characters", len(text))
        for index, keysym in enumerate(keysyms):
            if index:
                await self._sleep(CHARACTER_DELAY_SECONDS)
            await self._press(keysym)
            await self._release(keysym)

    async def press_combo(self, combo: str | KeyCombo) -> None:
        """Press a combo and release it again, in reverse order."""
        parsed = _as_combo(combo)
        await self.key_down(parsed)
        await self.key_up(parsed)

    async def key_down(self, combo: str | KeyCombo) -> None:
        """Hold a combo's keys down (modifiers first) until `key_up()` or `release_all()`."""
        parsed = _as_combo(combo)
        for keysym in parsed.keysyms:
            await self._press(keysym)

    async def key_up(self, combo: str | KeyCombo) -> None:
        """Release a combo's keys in reverse press order."""
        parsed = _as_combo(combo)
        for keysym in parsed.release_keysyms:
            await self._release(keysym)

    # -- The kill switch (06 §6.1) -----------------------------------------------------

    async def release_all(self) -> None:
        """Let go of every key and button this controller pressed, newest first.

        The kill switch calls this: it must not raise, must not stop at the first failure (a
        dead portal must not leave a key stuck down) and must leave the pressed state empty so a
        second STOP is harmless. Nothing about the keys is logged: a keysym can be one character
        of typed text (06 §6.5).
        """
        keys = tuple(reversed(self._pressed_keys))
        buttons = tuple(reversed(self._pressed_buttons))
        self._pressed_keys.clear()
        self._pressed_buttons.clear()
        for keysym in keys:
            try:
                await self._platform.key(keysym, False)
            except Exception:  # noqa: BLE001 - releasing the rest matters more
                log.warning("releasing a pressed key failed; releasing the rest")
            await self._pause()
        for button in buttons:
            try:
                await self._platform.pointer_button(button, False)
            except Exception:  # noqa: BLE001 - releasing the rest matters more
                log.warning("releasing the %s button failed; releasing the rest", button)
            await self._pause()

    # -- Internals ---------------------------------------------------------------------

    async def _press(self, keysym: int) -> None:
        await self._platform.key(keysym, True)
        if keysym not in self._pressed_keys:
            self._pressed_keys.append(keysym)
        await self._pause()

    async def _release(self, keysym: int) -> None:
        await self._platform.key(keysym, False)
        if keysym in self._pressed_keys:
            self._pressed_keys.remove(keysym)
        await self._pause()

    async def _pause(self) -> None:
        await self._sleep(EVENT_DELAY_SECONDS)


# -- Validation ---------------------------------------------------------------------------


def _as_combo(combo: str | KeyCombo) -> KeyCombo:
    return parse_combo(combo) if isinstance(combo, str) else combo


def _check_point(x: Any, y: Any) -> None:
    for value in (x, y):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InputError(f"coordinates must be numbers, not {type(value).__name__}")
        if not math.isfinite(float(value)):
            raise InputError("coordinates must be finite")


def _check_button(button: Any) -> None:
    if button not in BUTTONS:
        raise InputError(f"button must be one of {BUTTONS}, not {button!r}")


def _check_count(count: Any) -> None:
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 3:
        raise InputError(f"count must be 1, 2 or 3, not {count!r}")


def _check_scroll(dx: Any, dy: Any) -> None:
    for value in (dx, dy):
        if isinstance(value, bool) or not isinstance(value, int):
            raise InputError(f"scroll steps must be whole numbers, not {type(value).__name__}")
        if not -MAX_SCROLL_STEPS <= value <= MAX_SCROLL_STEPS:
            raise InputError(f"scroll steps must be within ±{MAX_SCROLL_STEPS}, not {value}")


__all__ = [
    "CHARACTER_DELAY_SECONDS",
    "EVENT_DELAY_SECONDS",
    "InputController",
    "InputError",
    "KEYSYM_BACKSPACE",
    "KEYSYM_DELETE",
    "KEYSYM_DOWN",
    "KEYSYM_END",
    "KEYSYM_ESCAPE",
    "KEYSYM_F1",
    "KEYSYM_F12",
    "KEYSYM_HOME",
    "KEYSYM_LEFT",
    "KEYSYM_PAGE_DOWN",
    "KEYSYM_PAGE_UP",
    "KEYSYM_RETURN",
    "KEYSYM_RIGHT",
    "KEYSYM_SPACE",
    "KEYSYM_TAB",
    "KEYSYM_UP",
    "KeyCombo",
    "MAX_SCROLL_STEPS",
    "MODIFIERS",
    "NAMED_KEYS",
    "REFUSED_COMBOS",
    "RefusedComboError",
    "StreamMapping",
    "UNICODE_KEYSYM_BASE",
    "UnknownKeyError",
    "UnsupportedTextError",
    "is_refused_combo",
    "key_keysym",
    "keysym_for_char",
    "keysyms_for_text",
    "map_frame_to_stream",
    "parse_combo",
]
