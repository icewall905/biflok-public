"""Which characters the current keyboard layout can only make with a dead key.

The portal takes keysyms, but KWin turns each one back into a key of the user's layout and drops
one that has none. A Danish keyboard has no `~`, `^` or backtick of its own, only the dead keys, so
"~/Downloads" arrived as "/Downloads". Pressing the dead key and then space types the character.

libxkbcommon answers what the layout holds. Without it, or with a layout it does not know, the
answer is "nothing special" and typing works as before.
"""

from __future__ import annotations

import configparser
import ctypes
import ctypes.util
import logging
import os
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

#: Character → the dead key that makes it, followed by space (keysymdef.h).
DEAD_KEYS = {"~": 0xFE53, "^": 0xFE52, "`": 0xFE50}


class _RuleNames(ctypes.Structure):
    _fields_ = [(name, ctypes.c_char_p) for name in
                ("rules", "model", "layout", "variant", "options")]


def current_layout() -> tuple[str, str]:
    """Plasma's first configured layout and its variant; empty strings mean the default."""
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string((home / "kxkbrc").read_text("utf-8"))
        section = parser["Layout"]
    except (OSError, KeyError, ValueError, configparser.Error):
        return "", ""
    if section.get("Use", "false").strip().lower() != "true":
        return "", ""
    return (section.get("LayoutList", "").split(",")[0].strip(),
            section.get("VariantList", "").split(",")[0].strip())


def layout_keysyms(layout: str, variant: str = "") -> frozenset[int]:
    """Every keysym the layout has on a key, or nothing when that cannot be read."""
    name = ctypes.util.find_library("xkbcommon")
    if not name or not layout:
        return frozenset()
    xkb = ctypes.CDLL(name)
    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    symbols = ctypes.POINTER(number)
    for function, result, arguments in (
        ("xkb_context_new", pointer, [ctypes.c_int]),
        ("xkb_context_unref", None, [pointer]),
        ("xkb_keymap_new_from_names", pointer,
         [pointer, ctypes.POINTER(_RuleNames), ctypes.c_int]),
        ("xkb_keymap_unref", None, [pointer]),
        ("xkb_keymap_min_keycode", number, [pointer]),
        ("xkb_keymap_max_keycode", number, [pointer]),
        ("xkb_keymap_num_levels_for_key", number, [pointer, number, number]),
        ("xkb_keymap_key_get_syms_by_level", ctypes.c_int,
         [pointer, number, number, number, ctypes.POINTER(symbols)]),
    ):
        entry = getattr(xkb, function)
        entry.restype, entry.argtypes = result, arguments
    context = xkb.xkb_context_new(0)
    if not context:
        return frozenset()
    keymap = None
    try:
        names = _RuleNames(None, None, layout.encode(), variant.encode() or None, None)
        keymap = xkb.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
        if not keymap:
            return frozenset()
        found: set[int] = set()
        held = symbols()
        for key in range(xkb.xkb_keymap_min_keycode(keymap), xkb.xkb_keymap_max_keycode(keymap) + 1):
            for level in range(xkb.xkb_keymap_num_levels_for_key(keymap, key, 0)):
                count = xkb.xkb_keymap_key_get_syms_by_level(
                    keymap, key, 0, level, ctypes.byref(held))
                found.update(held[index] for index in range(count))
        return frozenset(found)
    finally:
        if keymap:
            xkb.xkb_keymap_unref(keymap)
        xkb.xkb_context_unref(context)


@lru_cache(maxsize=8)
def dead_keys_for(layout: str, variant: str = "") -> dict[str, int]:
    """The characters this layout only makes with a dead key, and that key."""
    try:
        keys = layout_keysyms(layout, variant)
    except (OSError, AttributeError, ValueError) as error:
        log.info("the keyboard layout could not be read (%s)", type(error).__name__)
        return {}
    return {character: dead for character, dead in DEAD_KEYS.items()
            if ord(character) not in keys and dead in keys}


def dead_keys() -> dict[str, int]:
    """`dead_keys_for()` the layout Plasma uses now."""
    return dead_keys_for(*current_layout())
