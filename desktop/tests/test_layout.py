"""Characters a keyboard layout only has as dead keys (`layout.py`)."""

from __future__ import annotations

import ctypes.util

import pytest

from biflok_desktop_bee import layout
from biflok_desktop_bee.input import InputController


@pytest.mark.skipif(not ctypes.util.find_library("xkbcommon"), reason="needs libxkbcommon")
def test_danish_makes_tilde_with_a_dead_key_and_american_does_not():
    assert layout.dead_keys_for("dk") == layout.DEAD_KEYS
    assert layout.dead_keys_for("us") == {}
    assert layout.dead_keys_for("no-such-layout") == {}


def test_the_layout_is_plasmas_first(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert layout.current_layout() == ("", "")
    (tmp_path / "kxkbrc").write_text(
        "[$Version]\nupdate_info=a,b\n\n[Layout]\nLayoutList=dk,us\nVariantList=nodeadkeys,\nUse=true\n")
    assert layout.current_layout() == ("dk", "nodeadkeys")


async def test_a_dead_key_character_is_the_dead_key_and_space():
    sent: list[int] = []

    class Platform:
        async def key(self, keysym, pressed):
            if pressed:
                sent.append(keysym)

    async def sleep(_):
        return None

    await InputController(Platform(), sleep=sleep, dead_keys=lambda: {"~": 0xFE53}).type_text("~/a")
    assert sent == [0xFE53, 0x20, 0x2F, 0x61]
