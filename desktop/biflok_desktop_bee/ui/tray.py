"""The system tray icon, its five states and its menu (04 §4.5).

The tray is the app's always-visible face: it shows whether Desktop Bee is idle, watching,
driving, paused or in error (04 §4.5), its tooltip adds the mode and the time of the last note,
a left click toggles the overlay, and the menu carries the actions of 04 §4.5 — Open, Ask…,
Start/Stop watching, Pause 15 min, Notes…, Settings…, Reconnect, Quit — plus **Stop** (06 §6.1
names the tray's Stop item as one of the three kill switches, so it belongs here even though
04 §4.5's list is shorter).

The widget decides nothing. Every menu item only emits a signal; `controller.SessionController`
connects them (`SessionController.bind_tray`) and `SessionController.state` is what `set_state`
draws. That keeps the tray usable from a test with no controller, and keeps the controller free
of Qt.

The icons are drawn here with `QPainter` rather than loaded from files: the package ships no
binary resources, and a drawn bee at 22 px is a few lines of code that scale to the tray's size.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

#: The size the tray icons are drawn at; KDE scales it to the panel (04 §4.5).
ICON_SIZE = 22

#: What the tooltip calls each state (04 §4.5's five states).
STATE_LABELS: dict[str, str] = {
    "idle": "idle",
    "watching": "watching",
    "driving": "driving",
    "paused": "paused",
    "error": "error",
}

#: The bee's colours per state: a muted gold at rest, bright while watching or driving, grey
#: while paused and red in error.
STATE_COLOURS: dict[str, str] = {
    "idle": "#c8b26a",
    "watching": "#f0c46a",
    "driving": "#f2a33c",
    "paused": "#8d949e",
    "error": "#e05a4f",
}

#: The menu items of 04 §4.5 (and Stop, from 06 §6.1), with the object name each one gets.
MENU_ITEMS: tuple[tuple[str, str], ...] = (
    ("open", "Open"),
    ("ask", "Ask…"),
    ("watch", "Start watching"),
    ("pause", "Pause 15 min"),
    ("stop", "Stop"),
    ("notes", "Notes…"),
    ("settings", "Settings…"),
    ("reconnect", "Reconnect"),
    ("quit", "Quit"),
)

#: The separator lines inside the menu, by the item they come before.
SEPARATORS_BEFORE = ("notes", "quit")


class TrayState(StrEnum):
    """The five icon states of 04 §4.5."""

    IDLE = "idle"
    WATCHING = "watching"
    DRIVING = "driving"
    PAUSED = "paused"
    ERROR = "error"


def tray_state(
    mode: str,
    *,
    watching: bool = False,
    paused: bool = False,
    error: str | None = None,
) -> TrayState:
    """Which of the five icons fits the app right now (04 §4.5).

    Error wins over everything (a broken connection is what the user has to see), then paused,
    then a driving turn; a watching session, whether or not it is in a turn, shows the eye, and
    anything else is idle.
    """
    if error:
        return TrayState.ERROR
    if paused:
        return TrayState.PAUSED
    name = getattr(mode, "value", mode)
    if str(name) == "driving":
        return TrayState.DRIVING
    if watching or str(name) in ("watching", "asking"):
        return TrayState.WATCHING
    return TrayState.IDLE


def format_note_time(value: str | None) -> str:
    """The local time of a stored note timestamp (`2026-12-16T14:32:05Z` → `14:32`).

    `notes.py` stores ISO-8601 UTC with a `Z`; the tooltip shows the user's own clock. Anything
    unreadable returns "" so a stray value cannot break the tray's tooltip.
    """
    if not value:
        return ""
    text = str(value).strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%H:%M")


def tooltip_text(state: TrayState, last_note_at: str | None = None) -> str:
    """The one-line tooltip: the mode, then the last note's local time (04 §4.5)."""
    label = STATE_LABELS.get(str(state), str(state))
    stamp = format_note_time(last_note_at)
    return f"Desktop Bee — {label} · last note {stamp}" if stamp else (
        f"Desktop Bee — {label} · no notes yet"
    )


# -- Icons ---------------------------------------------------------------------------------


def bee_pixmap(size: int = ICON_SIZE, state: TrayState | str = TrayState.IDLE) -> QPixmap:
    """Draw the bee for `state` at `size`×`size`, transparent around it.

    The same helper paints the tray icons and the overlay's avatar, so the
    app has one bee rather than two drawings (04 §4.5).
    """
    wanted = TrayState(str(state)) if not isinstance(state, TrayState) else state
    extent = max(8, int(size))
    pixmap = QPixmap(extent, extent)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        _paint_bee(painter, float(extent), wanted)
    finally:
        painter.end()
    return pixmap


def icon_for(state: TrayState | str) -> QIcon:
    """The tray icon for `state` (04 §4.5)."""
    return QIcon(bee_pixmap(ICON_SIZE, state))


def _paint_bee(painter: QPainter, size: float, state: TrayState) -> None:
    """Paint one icon: a bee, an eye, pause bars or a warning, coloured per state."""
    colour = QColor(STATE_COLOURS[str(state)])
    if state is TrayState.WATCHING:
        _paint_eye(painter, size, colour)
    elif state is TrayState.PAUSED:
        _paint_pause(painter, size, colour)
    elif state is TrayState.ERROR:
        _paint_warning(painter, size, colour)
    else:
        _paint_body(painter, size, colour, moving=state is TrayState.DRIVING)


def _paint_body(painter: QPainter, size: float, colour: QColor, *, moving: bool) -> None:
    """A round bee body with two dark bands and two wings; motion lines while driving."""
    left = size * (0.26 if moving else 0.08)
    width = size - left - size * 0.06
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 70))
    painter.drawEllipse(QRectF(left + width * 0.12, size * 0.05, width * 0.34, size * 0.24))
    painter.drawEllipse(QRectF(left + width * 0.52, size * 0.05, width * 0.34, size * 0.24))
    painter.setBrush(colour)
    painter.drawEllipse(QRectF(left, size * 0.22, width, size * 0.62))
    painter.setBrush(QColor("#2b2b2b"))
    band = size * 0.09
    for fraction in (0.36, 0.58):
        painter.drawRect(
            QRectF(left + width * 0.10, size * fraction, width * 0.80, band)
        )
    if moving:
        painter.setPen(QPen(colour, max(1.0, size * 0.07), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for fraction in (0.34, 0.5, 0.66):
            painter.drawLine(
                QPointF(size * 0.02, size * fraction), QPointF(size * 0.18, size * fraction)
            )


def _paint_eye(painter: QPainter, size: float, colour: QColor) -> None:
    """The watching icon: an open eye (04 §4.5)."""
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(colour, max(1.2, size * 0.09)))
    painter.drawEllipse(QRectF(size * 0.06, size * 0.24, size * 0.88, size * 0.52))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawEllipse(QRectF(size * 0.38, size * 0.36, size * 0.24, size * 0.28))


def _paint_pause(painter: QPainter, size: float, colour: QColor) -> None:
    """The paused icon: two bars."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawRoundedRect(QRectF(size * 0.24, size * 0.20, size * 0.18, size * 0.60), 2.0, 2.0)
    painter.drawRoundedRect(QRectF(size * 0.58, size * 0.20, size * 0.18, size * 0.60), 2.0, 2.0)


def _paint_warning(painter: QPainter, size: float, colour: QColor) -> None:
    """The error icon: a filled circle with a white exclamation mark."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawEllipse(QRectF(size * 0.06, size * 0.06, size * 0.88, size * 0.88))
    painter.setBrush(QColor("#ffffff"))
    painter.drawRoundedRect(
        QRectF(size * 0.44, size * 0.24, size * 0.12, size * 0.34), 1.5, 1.5
    )
    painter.drawEllipse(QRectF(size * 0.42, size * 0.66, size * 0.16, size * 0.16))


# -- The tray ------------------------------------------------------------------------------


#: How long a notification from Biflok stays up (the desktop may keep it in its history).
NOTICE_MILLISECONDS = 15_000


class Tray(QSystemTrayIcon):
    """The `QSystemTrayIcon` of 04 §4.5: five states, one menu, and signals only.

    Every menu item and the icon's left click emit a Qt signal; `controller.SessionController`
    connects them. `set_state` takes the controller's state object (anything with `mode`,
    `watching`, `paused`, `error`, `busy` and `last_note_at`), so the tray never imports the
    controller.
    """

    toggle_requested = Signal()
    open_requested = Signal()
    ask_requested = Signal()
    watch_requested = Signal()
    pause_requested = Signal()
    stop_requested = Signal()
    notes_requested = Signal()
    settings_requested = Signal()
    reconnect_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("tray")
        self.mode = "idle"
        self.watching = False
        self.paused = False
        self.busy = False
        self.error: str | None = None
        self.last_note_at: str | None = None
        self._state = TrayState.IDLE
        self._actions: dict[str, QAction] = {}
        self._menu = QMenu()
        self._build_menu()
        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)
        self.setIcon(icon_for(TrayState.IDLE))
        self.setToolTip(tooltip_text(TrayState.IDLE))

    # -- The menu ----------------------------------------------------------------------

    @property
    def menu(self) -> QMenu:
        """The context menu (04 §4.5's items plus Stop)."""
        return self._menu

    def action(self, name: str) -> QAction:
        """The menu item with this object name (`open`, `ask`, `watch`, `pause`, `stop`,
        `notes`, `settings`, `reconnect`, `quit`)."""
        try:
            return self._actions[name]
        except KeyError:
            raise KeyError(f"no tray menu item named {name!r}") from None

    def _build_menu(self) -> None:
        """Create 04 §4.5's menu in its documented order, each item wired to one signal."""
        signals = {
            "open": self.open_requested,
            "ask": self.ask_requested,
            "watch": self.watch_requested,
            "pause": self.pause_requested,
            "stop": self.stop_requested,
            "notes": self.notes_requested,
            "settings": self.settings_requested,
            "reconnect": self.reconnect_requested,
            "quit": self.quit_requested,
        }
        for name, label in MENU_ITEMS:
            if name in SEPARATORS_BEFORE:
                self._menu.addSeparator()
            action = QAction(label, self._menu)
            action.setObjectName(name)
            signal = signals[name]
            action.triggered.connect(lambda *_, target=signal: target.emit())
            self._menu.addAction(action)
            self._actions[name] = action
        self._actions["stop"].setEnabled(False)

    # -- State -------------------------------------------------------------------------

    def set_phone_connected(self, connected: bool) -> None:
        """The owner's phone is watching (android-app-plan/04 §4.2): say so in the tooltip."""
        self.phone_connected = bool(connected)
        self.refresh()

    def set_state(self, state: object) -> None:
        """Draw a controller state: the icon, the tooltip and the menu's wording."""
        mode = getattr(state, "mode", self.mode)
        self.mode = str(getattr(mode, "value", mode))
        self.watching = bool(getattr(state, "watching", False))
        self.paused = bool(getattr(state, "paused", False))
        self.busy = bool(getattr(state, "busy", False))
        error = getattr(state, "error", None)
        self.error = None if error is None else str(error)
        last_note = getattr(state, "last_note_at", None)
        self.last_note_at = None if last_note is None else str(last_note)
        self.refresh()

    def refresh(self) -> None:
        """Redraw the icon (when it changed), the tooltip and the menu's wording."""
        wanted = tray_state(
            self.mode, watching=self.watching, paused=self.paused, error=self.error
        )
        if wanted is not self._state:
            self._state = wanted
            self.setIcon(icon_for(wanted))
        tooltip = tooltip_text(wanted, self.last_note_at)
        if getattr(self, "phone_connected", False):
            tooltip += " · Phone connected"
        self.setToolTip(tooltip)
        self.action("watch").setText("Stop watching" if self.watching else "Start watching")
        self.action("pause").setText("Resume" if self.paused else "Pause 15 min")
        self.action("stop").setEnabled(self.busy or self.mode == "driving")

    @property
    def state(self) -> TrayState:
        """The icon state currently shown (04 §4.5)."""
        return self._state

    # -- Clicks ------------------------------------------------------------------------

    def show_notice(self, title: str, text: str) -> None:
        """Show a notification Biflok sent to this computer (a reminder, a timer, a message)."""
        self.showMessage(title, text, self.icon(), NOTICE_MILLISECONDS)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """A left click (or a double click) toggles the overlay (04 §4.5)."""
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_requested.emit()

    def show_in_tray(self) -> bool:
        """Put the icon in the tray if the desktop has one; report whether it is showing.

        Headless runs (offscreen Qt, a session without a StatusNotifier host) have no tray, and
        the app keeps working through the overlay and the hotkeys instead (04 §4.2.5's fallback).
        """
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        self.show()
        return self.isVisible()


__all__ = [
    "ICON_SIZE",
    "MENU_ITEMS",
    "SEPARATORS_BEFORE",
    "STATE_COLOURS",
    "STATE_LABELS",
    "Tray",
    "TrayState",
    "bee_pixmap",
    "format_note_time",
    "icon_for",
    "tooltip_text",
    "tray_state",
]
