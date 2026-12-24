"""DB-20: the tray icon's five states, its menu and its tooltip (04 §4.5).

The tray decides nothing: every menu item only emits a signal, and `set_state` draws what the
controller says. These tests therefore check three things — the state mapping, the icons, and
that each item of 04 §4.5's menu (plus 06 §6.1's **Stop**) emits its own signal.

Headless: `QT_QPA_PLATFORM=offscreen` (see PROGRESS.md); a desktop with no StatusNotifier host
never sees the icon, so `show_in_tray()` is checked for "says No, does not raise".
"""

from __future__ import annotations

from datetime import datetime

import pytest

try:
    from PySide6.QtWidgets import QSystemTrayIcon
except Exception as error:  # pragma: no cover - depends on the shell, see PROGRESS.md
    pytest.skip(
        f"PySide6 cannot load in this process ({error}); "
        "run the suite with `env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen`",
        allow_module_level=True,
    )

from biflok_desktop_bee.ui.tray import (
    ICON_SIZE,
    MENU_ITEMS,
    STATE_LABELS,
    Tray,
    TrayState,
    bee_pixmap,
    format_note_time,
    icon_for,
    tooltip_text,
    tray_state,
)

#: 04 §4.5's menu, in its order, plus Stop from 06 §6.1.
EXPECTED_ITEMS = [
    "open",
    "ask",
    "watch",
    "pause",
    "stop",
    "notes",
    "settings",
    "reconnect",
    "quit",
]

#: Each item and the tray signal it is supposed to emit.
ITEM_SIGNALS = {
    "open": "open_requested",
    "ask": "ask_requested",
    "watch": "watch_requested",
    "pause": "pause_requested",
    "stop": "stop_requested",
    "notes": "notes_requested",
    "settings": "settings_requested",
    "reconnect": "reconnect_requested",
    "quit": "quit_requested",
}


class FakeState:
    """What `set_state` gets: the controller's state object, without importing it."""

    def __init__(
        self,
        mode: str = "idle",
        *,
        watching: bool = False,
        paused: bool = False,
        error: str | None = None,
        busy: bool = False,
        last_note_at: str | None = None,
    ) -> None:
        self.mode = mode
        self.watching = watching
        self.paused = paused
        self.error = error
        self.busy = busy
        self.last_note_at = last_note_at


@pytest.fixture(scope="module")
def application():
    """The one `QApplication` a widget needs (created by the app's own bootstrap)."""
    from biflok_desktop_bee import app as bee_app

    return bee_app.create_application(["biflok-desktop-bee-tests"])


@pytest.fixture
def tray(application):
    """A tray with no controller behind it, torn down afterwards."""
    widget = Tray()
    yield widget
    widget.hide()
    widget.deleteLater()
    application.processEvents()


def watch_signal(signal) -> list[object]:
    """Record every emission of a signal."""
    seen: list[object] = []
    signal.connect(lambda *args: seen.append(args[0] if len(args) == 1 else args))
    return seen


# -- The five states -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "watching", "paused", "error", "expected"),
    [
        ("idle", False, False, None, TrayState.IDLE),
        ("watching", True, False, None, TrayState.WATCHING),
        # 01: watching overlaps a turn, and the eye keeps showing while it does.
        ("asking", True, False, None, TrayState.WATCHING),
        ("driving", True, False, None, TrayState.DRIVING),
        ("driving", True, True, None, TrayState.PAUSED),
        ("watching", True, False, "cannot reach Biflok", TrayState.ERROR),
        ("idle", False, False, "cannot reach Biflok", TrayState.ERROR),
    ],
)
def test_the_state_mapping_follows_04_4_5(mode, watching, paused, error, expected):
    assert tray_state(mode, watching=watching, paused=paused, error=error) is expected


def test_a_fresh_tray_is_idle(tray):
    assert tray.state is TrayState.IDLE
    assert tray.action("stop").isEnabled() is False


@pytest.mark.parametrize("state", list(TrayState))
def test_every_state_has_its_own_icon(application, state):
    icon = icon_for(state)
    assert not icon.isNull()
    pixmap = bee_pixmap(ICON_SIZE, state)
    assert pixmap.width() == ICON_SIZE
    assert pixmap.height() == ICON_SIZE
    assert not pixmap.isNull()


def test_the_five_icons_are_all_different(application):
    images = {
        state: bee_pixmap(ICON_SIZE, state).toImage().bits().tobytes()
        for state in TrayState
    }
    assert len(set(images.values())) == len(TrayState)


def test_every_state_has_a_label():
    assert set(STATE_LABELS) == {state.value for state in TrayState}


def test_set_state_swaps_the_icon_and_the_menu_wording(tray, application):
    tray.set_state(FakeState("driving", watching=True, busy=True))
    driving = tray.icon().cacheKey()
    assert tray.state is TrayState.DRIVING
    assert tray.action("watch").text() == "Stop watching"
    assert tray.action("stop").isEnabled() is True  # 06 §6.1: there is something to stop

    tray.set_state(FakeState("watching", watching=True, paused=True))
    assert tray.state is TrayState.PAUSED
    assert tray.action("pause").text() == "Resume"
    assert tray.action("stop").isEnabled() is False
    assert tray.icon().cacheKey() != driving

    tray.set_state(FakeState("idle", error="cannot reach Biflok"))
    assert tray.state is TrayState.ERROR
    assert "cannot reach Biflok" not in tray.toolTip()  # the message is not in the tooltip


# -- The tooltip -----------------------------------------------------------------------------


def test_the_tooltip_shows_the_mode_and_the_last_note_time():
    stamp = "2026-12-16T14:32:05Z"
    local = (
        datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    )

    text = tooltip_text(TrayState.WATCHING, stamp)

    assert text.startswith("Desktop Bee — watching")
    assert local in text


def test_the_tooltip_says_so_when_there_is_no_note_yet():
    assert tooltip_text(TrayState.IDLE) == "Desktop Bee — idle · no notes yet"


def test_a_note_time_is_shown_on_the_users_clock():
    local = datetime.now().astimezone().replace(
        hour=14, minute=32, second=5, microsecond=0
    )

    assert format_note_time(local.isoformat()) == "14:32"
    assert format_note_time("not a timestamp") == ""
    assert format_note_time(None) == ""


def test_the_tray_tooltip_follows_the_state(tray):
    tray.set_state(FakeState("watching", watching=True, last_note_at="2026-12-16T14:32:05Z"))
    assert "watching" in tray.toolTip()
    assert "last note" in tray.toolTip()


# -- The menu -------------------------------------------------------------------------------


def test_the_menu_is_the_one_in_04_4_5(tray):
    assert [action.objectName() for action in tray.menu.actions() if not action.isSeparator()] == (
        EXPECTED_ITEMS
    )
    assert len(MENU_ITEMS) == len(EXPECTED_ITEMS)
    labels = {name: label for name, label in MENU_ITEMS}
    assert labels["ask"] == "Ask…"
    assert labels["notes"] == "Notes…"
    assert labels["settings"] == "Settings…"


def test_the_menu_group_separators_are_where_they_belong(tray):
    kinds = ["separator" if action.isSeparator() else action.objectName()
             for action in tray.menu.actions()]
    assert kinds.count("separator") == 2
    assert kinds[kinds.index("notes") - 1] == "separator"
    assert kinds[kinds.index("quit") - 1] == "separator"


@pytest.mark.parametrize("name", EXPECTED_ITEMS)
def test_each_menu_item_emits_its_own_signal(tray, name):
    watched = watch_signal(getattr(tray, ITEM_SIGNALS[name]))
    # Stop is disabled at rest (there is nothing to stop); a disabled QAction never triggers.
    tray.action(name).setEnabled(True)

    tray.action(name).trigger()

    assert len(watched) == 1, f"{name} did not emit {ITEM_SIGNALS[name]}"
    for other in EXPECTED_ITEMS:
        if other == name:
            continue
        assert watch_signal(getattr(tray, ITEM_SIGNALS[other])) == []


def test_a_left_click_toggles_the_overlay_and_a_right_click_does_not(tray):
    toggles = watch_signal(tray.toggle_requested)

    tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    assert len(toggles) == 1

    tray.activated.emit(QSystemTrayIcon.ActivationReason.Context)
    assert len(toggles) == 1

    tray.activated.emit(QSystemTrayIcon.ActivationReason.DoubleClick)
    assert len(toggles) == 2


def test_the_watch_item_starts_watching_when_nothing_watches(tray):
    assert tray.action("watch").text() == "Start watching"

    tray.set_state(FakeState("watching", watching=True))

    assert tray.action("watch").text() == "Stop watching"


def test_an_unknown_menu_item_is_a_plain_key_error(tray):
    with pytest.raises(KeyError):
        tray.action("self-destruct")


def test_no_tray_host_means_no_icon_and_no_crash(application):
    widget = Tray()
    try:
        # Headless Qt has no StatusNotifier host, so this is False; the point is that it answers.
        assert widget.show_in_tray() is False
    finally:
        widget.deleteLater()


def test_the_tooltip_says_phone_connected(tray):
    tray.set_phone_connected(True)
    assert tray.toolTip().endswith("Phone connected")
    tray.set_phone_connected(False)
    assert "Phone connected" not in tray.toolTip()
