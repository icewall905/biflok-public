"""Input: the keysym table, combos, the allow/refuse lists, the timing and `release_all()`.

04 §4.2.2 fixes the mapping (ASCII/Latin-1 → same value, anything else → `0x01000000 +
codepoint`, newline → `Return`, tab → `Tab`), the 8 ms / 25 ms delays, the combo order and the
two lists; 04 §4.2.3 fixes the frame → stream mapping. Everything below runs on the fake
platform (`platform/fake.py`), which records the identical event stream a portal session would
be given, so the event order, the keysyms and the delays are asserted rather than described.

The live half of DB-13 — typing "Hej æøå 123" into a real Kate window — needs a consent dialog
and a human; `test_typing_hej_aeoeaa_123_is_the_unicode_event_stream` is the fake-platform
proof of the same input.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from biflok_desktop_bee import input as input_module
from biflok_desktop_bee.input import (
    CHARACTER_DELAY_SECONDS,
    EVENT_DELAY_SECONDS,
    KEYSYM_BACKSPACE,
    KEYSYM_CONTROL_L,
    KEYSYM_DELETE,
    KEYSYM_DOWN,
    KEYSYM_END,
    KEYSYM_ESCAPE,
    KEYSYM_F1,
    KEYSYM_F12,
    KEYSYM_HOME,
    KEYSYM_LEFT,
    KEYSYM_PAGE_DOWN,
    KEYSYM_PAGE_UP,
    KEYSYM_RETURN,
    KEYSYM_RIGHT,
    KEYSYM_SHIFT_L,
    KEYSYM_SPACE,
    KEYSYM_SUPER_L,
    KEYSYM_TAB,
    KEYSYM_UP,
    MODIFIERS,
    NAMED_KEYS,
    REFUSED_COMBOS,
    UNICODE_KEYSYM_BASE,
    InputController,
    InputError,
    KeyCombo,
    RefusedComboError,
    StreamMapping,
    UnknownKeyError,
    UnsupportedTextError,
    is_refused_combo,
    key_keysym,
    keysym_for_char,
    keysyms_for_text,
    parse_combo,
)
from biflok_desktop_bee.platform import kde_wayland
from biflok_desktop_bee.platform.base import FRAME_HEIGHT, FRAME_WIDTH, Rect, StartInfo
from biflok_desktop_bee.platform.fake import FakePlatform

# -- Harness ------------------------------------------------------------------------------


class SleepRecorder:
    """Records the delay the controller asked for, instead of waiting."""

    def __init__(self) -> None:
        self.durations: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.durations.append(seconds)


def make_controller(**kwargs) -> tuple[FakePlatform, InputController, SleepRecorder]:
    platform = FakePlatform(**kwargs)
    recorder = SleepRecorder()
    return platform, InputController(platform, sleep=recorder), recorder


def key_events(platform: FakePlatform) -> list[tuple[int, bool]]:
    """The recorded key events as `(keysym, pressed)`, in order."""
    return [(event.keysym, event.pressed) for event in platform.events_of("key")]


def all_events(platform: FakePlatform) -> list[tuple[object, ...]]:
    """Every recorded event as a comparable tuple, in order."""
    return [
        (event.kind, event.keysym, event.pressed, event.button, event.x, event.y, event.dx, event.dy)
        for event in platform.events
    ]


# -- Keysyms (04 §4.2.2) ------------------------------------------------------------------

KEYSYM_TABLE = [
    ("a", 0x61),
    ("z", 0x7A),
    ("A", 0x41),
    ("Z", 0x5A),
    ("0", 0x30),
    ("9", 0x39),
    (" ", KEYSYM_SPACE),
    ("!", 0x21),
    ("~", 0x7E),
    ("æ", 0xE6),
    ("ø", 0xF8),
    ("å", 0xE5),
    ("Æ", 0xC6),
    ("Ø", 0xD8),
    ("Å", 0xC5),
    ("é", 0xE9),
    ("ß", 0xDF),
    ("±", 0xB1),
    ("\u00a0", 0xA0),
    ("\n", KEYSYM_RETURN),
    ("\r", KEYSYM_RETURN),
    ("\t", KEYSYM_TAB),
    ("€", UNICODE_KEYSYM_BASE + 0x20AC),
    ("你", UNICODE_KEYSYM_BASE + 0x4F60),
    ("🐝", UNICODE_KEYSYM_BASE + 0x1F41D),
    ("\u0301", UNICODE_KEYSYM_BASE + 0x0301),  # a combining accent is its own code point
]


@pytest.mark.parametrize(("character", "keysym"), KEYSYM_TABLE)
def test_the_keysym_table(character, keysym):
    assert keysym_for_char(character) == keysym


def test_latin_1_needs_no_unicode_keysym_and_the_nordic_letters_are_latin_1():
    # æ ø å are U+00E6/U+00F8/U+00E5, not Unicode keysyms: the mapping must not add 0x01000000.
    for character in "æøåÆØÅ":
        assert keysym_for_char(character) < UNICODE_KEYSYM_BASE


def test_a_newline_is_return_and_a_tab_is_tab_not_the_latin_1_control_code():
    assert keysym_for_char("\n") == 0xFF0D
    assert keysym_for_char("\n") != 0x0D
    assert keysym_for_char("\t") == 0xFF09
    assert keysym_for_char("\t") != 0x09


@pytest.mark.parametrize("character", ["\x00", "\x07", "\x08", "\x1b", "\x7f", "\x85", "\x9f"])
def test_a_control_character_is_refused_rather_than_injected(character):
    with pytest.raises(UnsupportedTextError):
        keysym_for_char(character)


@pytest.mark.parametrize("text", ["", "ab", None, 7])
def test_a_character_of_text_is_one_character(text):
    with pytest.raises(UnsupportedTextError):
        keysym_for_char(text)


def test_the_keysym_mapping_matches_the_system_keysymdef_header():
    # The named keysyms are checked against X11's own table when this machine has one.
    header = Path("/usr/include/X11/keysymdef.h")
    if not header.exists():
        pytest.skip("no keysymdef.h on this machine")
    text = header.read_text(encoding="utf-8", errors="replace")
    header_values = {
        name: int(value, 16)
        for name, value in re.findall(r"^#define XK_(\w+)\s+0x([0-9a-fA-F]+)", text, re.MULTILINE)
    }
    for name, keysym in {
        "BackSpace": KEYSYM_BACKSPACE,
        "Tab": KEYSYM_TAB,
        "Return": KEYSYM_RETURN,
        "Escape": KEYSYM_ESCAPE,
        "Home": KEYSYM_HOME,
        "Left": KEYSYM_LEFT,
        "Up": KEYSYM_UP,
        "Right": KEYSYM_RIGHT,
        "Down": KEYSYM_DOWN,
        "Prior": KEYSYM_PAGE_UP,
        "Next": KEYSYM_PAGE_DOWN,
        "End": KEYSYM_END,
        "F1": KEYSYM_F1,
        "F12": KEYSYM_F12,
        "Shift_L": KEYSYM_SHIFT_L,
        "Control_L": KEYSYM_CONTROL_L,
        "Delete": KEYSYM_DELETE,
        "space": KEYSYM_SPACE,
        "Super_L": KEYSYM_SUPER_L,
    }.items():
        assert header_values[name] == keysym, name


# -- The allow-list -----------------------------------------------------------------------

ALLOWED_KEY_NAMES = [
    # letters, upper and lower case
    *[chr(code) for code in range(ord("a"), ord("z") + 1)],
    *[chr(code) for code in range(ord("A"), ord("Z") + 1)],
    # digits
    *[str(digit) for digit in range(10)],
    # function keys
    *[f"F{number}" for number in range(1, 13)],
    # arrows and the page keys
    "Left",
    "Up",
    "Right",
    "Down",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    # editing keys
    "Return",
    "Escape",
    "Tab",
    "BackSpace",
    "Delete",
    "space",
]


@pytest.mark.parametrize("name", ALLOWED_KEY_NAMES)
def test_every_name_04_allows_resolves_to_a_keysym(name):
    keysym = key_keysym(name)
    assert isinstance(keysym, int)
    assert keysym > 0


def test_the_four_modifiers_are_exactly_ctrl_shift_alt_meta():
    assert set(MODIFIERS) == {"ctrl", "shift", "alt", "meta"}


def test_the_named_key_table_is_the_plan_list_plus_the_documented_aliases():
    spelled_out = {
        "return",
        "escape",
        "tab",
        "backspace",
        "delete",
        "space",
        "home",
        "end",
        "pageup",
        "pagedown",
        "left",
        "up",
        "right",
        "down",
        *{f"f{number}" for number in range(1, 13)},
    }
    aliases = {
        "enter",
        "esc",
        "pgup",
        "pgdown",
        "arrowleft",
        "arrowup",
        "arrowright",
        "arrowdown",
    }

    assert set(NAMED_KEYS) == spelled_out | aliases
    for name, keysym in NAMED_KEYS.items():
        assert key_keysym(name) == keysym


def test_the_function_keys_are_consecutive_from_f1():
    assert [key_keysym(f"F{number}") for number in range(1, 13)] == [
        KEYSYM_F1 + number for number in range(12)
    ]
    assert key_keysym("F12") == KEYSYM_F12


def test_names_are_case_insensitive_and_letters_keep_their_case():
    assert key_keysym("return") == key_keysym("Return") == key_keysym("RETURN")
    assert key_keysym("pageup") == key_keysym("PageUp")
    assert key_keysym("t") == 0x74
    assert key_keysym("T") == 0x54
    assert key_keysym(" t ") == 0x74


@pytest.mark.parametrize(
    "name",
    ["", "Hyper_L", "ctrl", "shift", "Insert", "Print", "KP_Enter", "F13", "del", "escape_"],
)
def test_a_name_outside_the_allow_list_is_refused(name):
    with pytest.raises(UnknownKeyError):
        key_keysym(name)


def test_a_key_name_that_is_not_a_string_is_refused():
    with pytest.raises(UnknownKeyError):
        key_keysym(7)


# -- Text ---------------------------------------------------------------------------------


def test_hej_aeoeaa_123_maps_to_the_ascii_and_latin_1_keysyms():
    assert keysyms_for_text("Hej æøå 123") == (
        0x48,  # H
        0x65,  # e
        0x6A,  # j
        0x20,  # space
        0xE6,  # æ
        0xF8,  # ø
        0xE5,  # å
        0x20,  # space
        0x31,  # 1
        0x32,  # 2
        0x33,  # 3
    )


def test_an_emoji_is_one_unicode_keysym():
    assert keysyms_for_text("🐝") == (UNICODE_KEYSYM_BASE + 0x1F41D,)


def test_empty_text_has_no_keysyms():
    assert keysyms_for_text("") == ()


def test_text_is_mapped_before_anything_is_typed():
    with pytest.raises(UnsupportedTextError):
        keysyms_for_text("fine\x1bbut not really")


# -- Combos -------------------------------------------------------------------------------

COMBO_TABLE = [
    ("t", (), "t"),
    ("T", (), "T"),
    ("Return", (), "Return"),
    ("return", (), "return"),
    ("ctrl+t", ("ctrl",), "t"),
    ("ctrl+shift+t", ("ctrl", "shift"), "t"),
    ("shift+ctrl+t", ("shift", "ctrl"), "t"),
    ("alt+tab", ("alt",), "tab"),
    ("ctrl+l", ("ctrl",), "l"),
    ("meta+Left", ("meta",), "Left"),
    ("ctrl+shift+alt+meta+t", ("ctrl", "shift", "alt", "meta"), "t"),
]


@pytest.mark.parametrize(("text", "modifiers", "key"), COMBO_TABLE)
def test_the_combo_parser_table(text, modifiers, key):
    combo = parse_combo(text)

    assert combo.modifiers == modifiers
    assert combo.key == key


def test_a_combo_keeps_the_modifier_order_it_was_written_in():
    assert parse_combo("shift+ctrl+t").modifiers == ("shift", "ctrl")
    assert parse_combo("ctrl+shift+t").keysyms == (KEYSYM_CONTROL_L, KEYSYM_SHIFT_L, 0x74)


def test_a_combo_presses_modifiers_then_key_and_releases_in_reverse():
    combo = parse_combo("ctrl+shift+t")

    assert combo.keysyms == (KEYSYM_CONTROL_L, KEYSYM_SHIFT_L, 0x74)
    assert combo.release_keysyms == (0x74, KEYSYM_SHIFT_L, KEYSYM_CONTROL_L)
    assert str(combo) == "ctrl+shift+t"


def test_an_upper_case_letter_under_shift_is_sent_as_the_lower_case_keysym():
    # Shift is already held, so pressing `T` as well would be a double shift.
    assert parse_combo("shift+T").keysyms == (KEYSYM_SHIFT_L, 0x74)
    assert parse_combo("T").keysyms == (0x54,)


@pytest.mark.parametrize(
    "text",
    ["", " ", "ctrl+", "+t", "ctrl++t", "ctrl", "ctrl+shift", "ctrl+ctrl+t", "a+b", "ctrl+alt"],
)
def test_a_malformed_combo_is_refused(text):
    with pytest.raises(UnknownKeyError):
        parse_combo(text)


@pytest.mark.parametrize("text", ["Hyper+t", "ctrl+Insert", "ctrl+alt+del", "ctrl+meta+Print"])
def test_a_combo_with_a_key_off_the_allow_list_is_refused(text):
    with pytest.raises(UnknownKeyError):
        parse_combo(text)


# -- The refuse-list ----------------------------------------------------------------------


@pytest.mark.parametrize(("modifiers", "key", "name"), REFUSED_COMBOS)
def test_every_refused_combo_is_refused(modifiers, key, name):
    with pytest.raises(RefusedComboError):
        parse_combo("+".join((*sorted(modifiers), key)))
    assert is_refused_combo(modifiers, key) == name


@pytest.mark.parametrize(
    "text",
    [
        "ctrl+alt+Delete",
        "alt+ctrl+delete",
        "Ctrl+Alt+DELETE",
        "shift+ctrl+alt+Delete",  # a superset of a refused combo's modifiers is refused too
        "meta+l",
        "Meta+L",
        "ctrl+meta+l",
        "ctrl+alt+Backspace",
        "ctrl+alt+F1",
        "ctrl+alt+F12",
        "alt+ctrl+f7",
    ],
)
def test_the_refuse_list_by_spelling(text):
    with pytest.raises(RefusedComboError):
        parse_combo(text)


@pytest.mark.parametrize(
    "text",
    ["ctrl+t", "ctrl+alt+t", "alt+tab", "ctrl+shift+t", "meta+t", "ctrl+shift+Delete", "F5"],
)
def test_combos_next_to_the_refuse_list_are_allowed(text):
    assert parse_combo(text).refused is False


def test_the_refuse_list_covers_every_function_key_and_the_three_named_combos():
    names = {name for _, _, name in REFUSED_COMBOS}

    assert {f"ctrl+alt+F{number}" for number in range(1, 13)} <= names
    assert {"ctrl+alt+Delete", "meta+l", "ctrl+alt+Backspace"} <= names


# -- Typing on the fake platform (04 §4.2.2) ----------------------------------------------


async def test_the_timing_constants_are_what_04_fixes():
    assert EVENT_DELAY_SECONDS == 0.008
    assert CHARACTER_DELAY_SECONDS == 0.025


async def test_typing_hej_aeoeaa_123_is_the_unicode_event_stream():
    platform, controller, _ = make_controller()

    await controller.type_text("Hej æøå 123")

    assert key_events(platform) == [
        (0x48, True),
        (0x48, False),
        (0x65, True),
        (0x65, False),
        (0x6A, True),
        (0x6A, False),
        (0x20, True),
        (0x20, False),
        (0xE6, True),
        (0xE6, False),
        (0xF8, True),
        (0xF8, False),
        (0xE5, True),
        (0xE5, False),
        (0x20, True),
        (0x20, False),
        (0x31, True),
        (0x31, False),
        (0x32, True),
        (0x32, False),
        (0x33, True),
        (0x33, False),
    ]
    assert controller.pressed_keys == ()


async def test_an_emoji_is_typed_as_its_unicode_keysym():
    platform, controller, _ = make_controller()

    await controller.type_text("🐝")

    assert key_events(platform) == [
        (UNICODE_KEYSYM_BASE + 0x1F41D, True),
        (UNICODE_KEYSYM_BASE + 0x1F41D, False),
    ]


async def test_a_newline_in_typed_text_becomes_return_and_a_tab_becomes_tab():
    platform, controller, _ = make_controller()

    await controller.type_text("a\n\tb")

    assert key_events(platform) == [
        (0x61, True),
        (0x61, False),
        (KEYSYM_RETURN, True),
        (KEYSYM_RETURN, False),
        (KEYSYM_TAB, True),
        (KEYSYM_TAB, False),
        (0x62, True),
        (0x62, False),
    ]


async def test_every_event_is_followed_by_8ms_and_characters_by_25ms():
    _, controller, recorder = make_controller()

    await controller.type_text("Hej")

    assert recorder.durations == [
        EVENT_DELAY_SECONDS,
        EVENT_DELAY_SECONDS,
        CHARACTER_DELAY_SECONDS,
        EVENT_DELAY_SECONDS,
        EVENT_DELAY_SECONDS,
        CHARACTER_DELAY_SECONDS,
        EVENT_DELAY_SECONDS,
        EVENT_DELAY_SECONDS,
    ]
    assert all(
        duration in (EVENT_DELAY_SECONDS, CHARACTER_DELAY_SECONDS)
        for duration in recorder.durations
    )


async def test_untypable_text_sends_nothing_at_all():
    platform, controller, recorder = make_controller()

    with pytest.raises(UnsupportedTextError):
        await controller.type_text("Hej\x1b")

    assert platform.events == []
    assert recorder.durations == []


async def test_typed_text_is_not_logged(caplog):
    _, controller, _ = make_controller()

    with caplog.at_level(logging.DEBUG, logger="biflok_desktop_bee.input"):
        await controller.type_text("Hej æøå 123")

    assert "Hej" not in caplog.text
    assert "æøå" not in caplog.text
    assert "typing 11 characters" in caplog.text


# -- Combos on the fake platform ----------------------------------------------------------


async def test_a_combo_presses_in_order_and_releases_in_reverse_order():
    platform, controller, _ = make_controller()

    await controller.press_combo("ctrl+shift+t")

    assert key_events(platform) == [
        (KEYSYM_CONTROL_L, True),
        (KEYSYM_SHIFT_L, True),
        (0x74, True),
        (0x74, False),
        (KEYSYM_SHIFT_L, False),
        (KEYSYM_CONTROL_L, False),
    ]
    assert controller.pressed_keys == ()


async def test_a_combo_object_can_be_pressed_directly():
    platform, controller, _ = make_controller()

    await controller.press_combo(KeyCombo(modifiers=("alt",), key="tab"))

    assert [keysym for keysym, _ in key_events(platform)][:2] == [0xFFE9, KEYSYM_TAB]


async def test_a_refused_combo_is_never_pressed():
    platform, controller, _ = make_controller()

    with pytest.raises(RefusedComboError):
        await controller.press_combo("ctrl+alt+Delete")

    assert platform.events == []


async def test_an_unknown_key_is_never_pressed():
    platform, controller, _ = make_controller()

    with pytest.raises(UnknownKeyError):
        await controller.press_combo("ctrl+Insert")

    assert platform.events == []


# -- Pointer ------------------------------------------------------------------------------


async def test_a_click_moves_then_presses_and_releases():
    platform, controller, recorder = make_controller()

    await controller.click(640, 360)

    assert all_events(platform) == [
        ("move", None, None, None, 640.0, 360.0, 0, 0),
        ("button", None, True, "left", 640.0, 360.0, 0, 0),
        ("button", None, False, "left", 640.0, 360.0, 0, 0),
    ]
    assert recorder.durations == [EVENT_DELAY_SECONDS] * 3


async def test_a_double_click_presses_twice_with_8ms_between_the_pairs():
    platform, controller, _ = make_controller()

    await controller.click(10, 20, button="right", count=2)

    assert [(event.kind, event.pressed, event.button) for event in platform.events] == [
        ("move", None, None),
        ("button", True, "right"),
        ("button", False, "right"),
        ("button", True, "right"),
        ("button", False, "right"),
    ]


async def test_a_click_can_hold_ctrl():
    platform, controller, _ = make_controller()

    await controller.click(10, 20, ctrl=True)

    assert [(event.kind, event.pressed) for event in platform.events] == [
        ("move", None), ("key", True), ("button", True), ("button", False), ("key", False)]


async def test_a_drag_presses_moves_and_releases():
    platform, controller, _ = make_controller()

    await controller.drag(100, 200, 340, 440)

    # In steps: a program learns the drop place from the movements after the first one.
    steps = [("move", None, None, None, 100.0 + 20 * n, 200.0 + 20 * n, 0, 0) for n in range(1, 13)]
    assert all_events(platform) == [
        ("move", None, None, None, 100.0, 200.0, 0, 0),
        ("button", None, True, "left", 100.0, 200.0, 0, 0),
        *steps,
        ("button", None, False, "left", 340.0, 440.0, 0, 0),
    ]
    assert controller.pressed_buttons == ()


async def test_scroll_hovers_then_turns_the_wheel():
    platform, controller, _ = make_controller()

    await controller.scroll(500, 400, dx=1, dy=-3)

    assert all_events(platform) == [
        ("move", None, None, None, 500.0, 400.0, 0, 0),
        ("scroll", None, None, None, 500.0, 400.0, 1, -3),
    ]


@pytest.mark.parametrize(
    "call",
    [
        lambda controller: controller.move(float("nan"), 1),
        lambda controller: controller.move(float("inf"), 1),
        lambda controller: controller.move("640", 360),
        lambda controller: controller.move(True, 360),
        lambda controller: controller.click(1, 1, button="side"),
        lambda controller: controller.click(1, 1, count=0),
        lambda controller: controller.click(1, 1, count=4),
        lambda controller: controller.scroll(1, 1, dx=11),
        lambda controller: controller.scroll(1, 1, dy=1.5),
    ],
)
async def test_bad_pointer_arguments_send_nothing(call):
    platform, controller, _ = make_controller()

    with pytest.raises(InputError):
        await call(controller)

    assert platform.events == []


# -- Pressed state and release_all() (06 §6.1) --------------------------------------------


async def test_release_all_lets_go_of_everything_in_reverse_order():
    platform, controller, _ = make_controller()
    await controller.key_down(parse_combo("ctrl+shift+t"))
    await controller.pointer_down("left")

    assert controller.pressed_keys == (KEYSYM_CONTROL_L, KEYSYM_SHIFT_L, 0x74)
    assert controller.pressed_buttons == ("left",)
    assert controller.holding is True
    platform.clear_events()

    await controller.release_all()

    assert key_events(platform) == [
        (0x74, False),
        (KEYSYM_SHIFT_L, False),
        (KEYSYM_CONTROL_L, False),
    ]
    assert [(event.button, event.pressed) for event in platform.events_of("button")] == [
        ("left", False)
    ]
    assert controller.pressed_keys == ()
    assert controller.pressed_buttons == ()
    assert controller.holding is False


async def test_release_all_with_nothing_pressed_sends_nothing():
    platform, controller, recorder = make_controller()

    await controller.release_all()
    await controller.release_all()

    assert platform.events == []
    assert recorder.durations == []


async def test_release_all_keeps_going_when_the_platform_fails():
    class HalfDeadPlatform(FakePlatform):
        async def key(self, keysym, pressed):
            if not pressed and keysym == 0x74:
                raise RuntimeError("the portal session is gone")
            await super().key(keysym, pressed)

    platform = HalfDeadPlatform()
    controller = InputController(platform, sleep=SleepRecorder())
    await controller.key_down(parse_combo("ctrl+shift+t"))

    await controller.release_all()

    assert key_events(platform)[-2:] == [(KEYSYM_SHIFT_L, False), (KEYSYM_CONTROL_L, False)]
    assert controller.pressed_keys == ()
    assert controller.holding is False


async def test_a_key_down_is_released_by_key_up():
    platform, controller, _ = make_controller()

    await controller.key_down(parse_combo("alt+F4"))
    assert controller.pressed_keys == (0xFFE9, KEYSYM_F1 + 3)

    await controller.key_up(parse_combo("alt+F4"))

    assert controller.pressed_keys == ()
    assert key_events(platform)[-1] == (0xFFE9, False)


async def test_pressing_one_key_twice_keeps_one_entry_in_the_pressed_state():
    _, controller, _ = make_controller()

    await controller.key_down(parse_combo("ctrl+t"))
    await controller.key_down(parse_combo("ctrl+t"))

    assert controller.pressed_keys == (KEYSYM_CONTROL_L, 0x74)


# -- Frame → stream mapping (04 §4.2.3) ---------------------------------------------------

MAPPING_TABLE = [
    # 16:9 at 100 %: the frame is the screen.
    (Rect(0.0, 0.0, 1280.0, 720.0), 1920, 1080, 1.0, (640.0, 360.0), (960.0, 540.0)),
    (Rect(0.0, 0.0, 1280.0, 720.0), 1920, 1080, 1.0, (0.0, 0.0), (0.0, 0.0)),
    (Rect(0.0, 0.0, 1280.0, 720.0), 1920, 1080, 1.0, (1280.0, 720.0), (1920.0, 1080.0)),
    # the same screen at 150 %: the portal wants physical pixels.
    (Rect(0.0, 0.0, 1280.0, 720.0), 1920, 1080, 1.5, (640.0, 360.0), (1440.0, 810.0)),
    # 21:9 letterboxed to y=90…630.
    (Rect(0.0, 90.0, 1280.0, 540.0), 2560, 1080, 1.0, (640.0, 360.0), (1280.0, 540.0)),
    (Rect(0.0, 90.0, 1280.0, 540.0), 2560, 1080, 1.0, (640.0, 10.0), (1280.0, 0.0)),
    # 16:10 letterboxed to x=64…1216.
    (Rect(64.0, 0.0, 1152.0, 720.0), 1920, 1200, 1.0, (64.0, 0.0), (0.0, 0.0)),
    (Rect(64.0, 0.0, 1152.0, 720.0), 1920, 1200, 1.5, (640.0, 360.0), (1440.0, 900.0)),
]


@pytest.mark.parametrize(
    ("letterbox", "stream_width", "stream_height", "scale", "frame", "expected"),
    MAPPING_TABLE,
)
def test_the_frame_to_stream_mapping_table(
    letterbox, stream_width, stream_height, scale, frame, expected
):
    mapping = StreamMapping(
        letterbox=letterbox,
        stream_width=stream_width,
        stream_height=stream_height,
        scale=scale,
    )

    assert mapping.to_stream(*frame) == pytest.approx(expected)


def test_the_mapping_is_the_platform_layers_function_not_a_copy():
    # One implementation of 04 §4.2.3 in the tree: the input module reuses it by identity, so a
    # click is never mapped by two different formulas.
    assert input_module.map_frame_to_stream is kde_wayland.map_frame_to_stream


@pytest.mark.parametrize(
    ("letterbox", "stream_width", "stream_height", "scale"),
    [
        (Rect(0.0, 0.0, 1280.0, 720.0), 1920, 1080, 1.0),
        (Rect(0.0, 90.0, 1280.0, 540.0), 2560, 1080, 1.5),
        (Rect(64.0, 0.0, 1152.0, 720.0), 1920, 1200, 1.0),
    ],
)
def test_the_wrapper_agrees_with_the_platform_function(
    letterbox, stream_width, stream_height, scale
):
    mapping = StreamMapping(
        letterbox=letterbox,
        stream_width=stream_width,
        stream_height=stream_height,
        scale=scale,
    )

    for x, y in ((0.0, 0.0), (640.0, 360.0), (1279.0, 719.0), (10.0, 700.0)):
        assert mapping.to_stream(x, y) == pytest.approx(
            kde_wayland.map_frame_to_stream(
                x,
                y,
                letterbox=letterbox,
                stream_width=stream_width,
                stream_height=stream_height,
                scale=scale,
            )
        )


def test_a_mapping_from_a_start_info_uses_the_reported_screen_size():
    info = StartInfo(
        platform="kde-wayland",
        screen_width=1920,
        screen_height=1080,
        letterbox=Rect(0.0, 0.0, 1280.0, 720.0),
    )

    mapping = StreamMapping.from_start_info(info)

    assert (mapping.stream_width, mapping.stream_height) == (1920, 1080)
    assert mapping.to_stream(640.0, 360.0) == (960.0, 540.0)


def test_the_whole_frame_mapping_is_the_identity_on_the_fake_screen():
    mapping = StreamMapping.whole_frame()

    assert mapping.letterbox == Rect(0.0, 0.0, float(FRAME_WIDTH), float(FRAME_HEIGHT))
    assert mapping.to_stream(640.0, 360.0) == (640.0, 360.0)


def test_a_degenerate_mapping_is_refused_by_the_delegated_function():
    mapping = StreamMapping(
        letterbox=Rect(0.0, 0.0, 0.0, 720.0), stream_width=1920, stream_height=1080
    )

    with pytest.raises(ValueError):
        mapping.to_stream(10.0, 10.0)


async def test_the_controller_answers_with_the_stream_point_only_when_it_has_a_mapping():
    _, controller, _ = make_controller()

    with pytest.raises(InputError):
        controller.stream_point(640, 360)

    controller.mapping = StreamMapping(
        letterbox=Rect(0.0, 90.0, 1280.0, 540.0), stream_width=2560, stream_height=1080
    )

    assert controller.mapping is not None
    assert controller.stream_point(640, 360) == (1280.0, 540.0)
