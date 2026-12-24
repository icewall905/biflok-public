"""The overlay window (04 §4.5).

The overlay is the app's face while the user works: a frameless, translucent, resizable
**380×520** window titled exactly `Desktop Bee — overlay`, with

* a header: the bee avatar, the title, the mode chip (idle / watching / asking / driving, and
  `· paused` or `Error`), the new-chat and minimize buttons, and below them the **Watch** and
  **Let it drive** toggles;
* the chat transcript, rendered as markdown-lite (bold, italic, `code`, headings, bullets);
* the current action line, as 04 §4.5 writes it: `→ click (640,360): Open Downloads`;
* the inline confirmation card (`ui/confirm.py`), hidden until an action needs an answer;
* the inline question card (`AskCard`), hidden until Biflok's `desktop.ask_user` asks something:
  the question, a text box, **Send** and **Cancel** (02's tool table);
* the red **STOP** button, shown only while driving (06 §6.1);
* the input box with a hold-to-talk mic button and a send button.

Minimising hides the window completely: nothing floats on the desktop while it is hidden. The
tray icon (left click, or **Open**) brings it back, and so does a question from the bee.

**Focus.** While driving, the overlay sets `Qt.WindowDoesNotAcceptFocus`, so the window the bee
is driving keeps the keyboard (04 §4.5). It takes focus back the moment the user asks for it — a
click in the input box or on the confirmation card — and gives the flag up for the rest of that
turn, because a user who reached for the overlay has already decided to use it.

The widget shows what it is told and emits signals; `controller.SessionController` drives it
through the small `View` protocol, and `app.py` connects its signals to the controller's methods.
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .confirm import ConfirmCard
from .tray import bee_pixmap

if TYPE_CHECKING:  # pragma: no cover - type only, no Qt import cycle at run time
    from ..controller import AskAnswer

#: The overlay's window title, exactly as 04 §4.5 specifies it.
OVERLAY_TITLE = "Desktop Bee — overlay"
#: Its caption while a turn drives: the KWin script then moves it off menus that open under it.
DRIVING_TITLE = "Desktop Bee — driving"

#: 04 §4.5: the window is about this big and resizable.
OVERLAY_WIDTH = 380
OVERLAY_HEIGHT = 520
OVERLAY_MIN_WIDTH = 320
OVERLAY_MIN_HEIGHT = 380

#: 02's `desktop.ask_user`: how long the question card waits before it answers "no answer".
ASK_TIMEOUT_SECONDS = 20.0

#: What the question card says when nobody answered it in time.
ASK_TIMEOUT_TEXT = "No answer in time — cancelled"

#: android-app-plan/04 §4.2: what the PC shows while the owner's phone is involved.
PHONE_CONNECTED_TEXT = "Phone connected"
FROM_PHONE_TEXT = "From your phone"

#: How the mode chip names each mode (04 §4.5).
MODE_LABELS: dict[str, str] = {
    "idle": "Idle",
    "watching": "Watching",
    "asking": "Asking",
    "driving": "Driving",
}

#: The chip's colours per mode, so the state is readable at a glance.
MODE_COLOURS: dict[str, str] = {
    "idle": "#9aa3b2",
    "watching": "#f5b83d",
    "asking": "#7aa7f7",
    "driving": "#f59e3d",
    "paused": "#8d949e",
    "error": "#ef6a5f",
}

#: What the transcript calls each role.
ROLE_LABELS: dict[str, str] = {
    "user": "You",
    "bee": "Desktop Bee",
    "system": "Desktop Bee",
    # Read back from the person's own thread with Biflok (`history.py`).
    "heard": "You",
    "home": "Biflok",
}

ROLE_COLOURS: dict[str, str] = {
    "user": "#9fc0ff",
    "bee": "#f5c869",
    "heard": "#9fc0ff",
    "home": "#8fd3b0",
    "system": "#8b93a3",
}

#: The chat bubbles' backgrounds.
BUBBLE_COLOURS: dict[str, str] = {
    "user": "#263450",
    "bee": "#24272f",
    "heard": "#263450",
    "home": "#22302a",
}

#: What an empty transcript says.
#: What a line the person said away from the overlay starts with, by its channel.
CHANNEL_NOTES: dict[str, str] = {
    "voice": "(said aloud) ",
    "console": "(typed in chat) ",
    "matrix": "(on Matrix) ",
}

EMPTY_HINT = "Ask about what's on your screen, or turn on Watch and keep working."

_STYLE = """
#overlayCard {
    background-color: rgba(17, 19, 24, 246);
    border: 1px solid rgba(255, 255, 255, 24);
    border-radius: 16px;
}
#title { color: #f2f4f7; font-size: 14px; font-weight: 600; }
#modeChip { border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600; }
#iconButton { background: transparent; border: none; border-radius: 8px; }
#iconButton:hover { background-color: rgba(255, 255, 255, 18); }
#iconButton:pressed { background-color: rgba(255, 255, 255, 30); }
#watchToggle, #driveToggle {
    background-color: rgba(255, 255, 255, 8);
    color: #b9c0cb;
    border: 1px solid rgba(255, 255, 255, 20);
    border-radius: 12px;
    padding: 3px 11px;
    font-size: 12px;
}
#watchToggle:hover, #driveToggle:hover { background-color: rgba(255, 255, 255, 16); }
#watchToggle:checked {
    background-color: rgba(245, 184, 61, 36);
    border-color: rgba(245, 184, 61, 130);
    color: #f8d58a;
}
#driveToggle:checked {
    background-color: rgba(245, 158, 61, 44);
    border-color: rgba(245, 158, 61, 160);
    color: #fbc58a;
}
#divider { background-color: rgba(255, 255, 255, 14); max-height: 1px; min-height: 1px; border: none; }
#transcript { background: transparent; border: none; color: #e6e9ef; font-size: 13px; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 40); border-radius: 3px; min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
#actionLine {
    background-color: rgba(245, 158, 61, 24);
    border: 1px solid rgba(245, 158, 61, 70);
    color: #f8d6a8;
    border-radius: 10px;
    padding: 7px 10px;
    font-size: 12px;
}
#stopButton {
    background-color: #d6453a;
    color: #ffffff;
    border: none;
    border-radius: 12px;
    font-size: 13px;
    font-weight: 700;
    padding: 8px;
}
#stopButton:hover { background-color: #e5574c; }
#stopButton:pressed { background-color: #b9382f; }
#inputBar {
    background-color: rgba(255, 255, 255, 9);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 14px;
}
#input {
    background: transparent;
    color: #f0f2f5;
    border: none;
    padding: 6px 2px;
    font-size: 13px;
    selection-background-color: #3b5788;
}
#micButton, #sendButton { background: transparent; border: none; border-radius: 11px; }
#micButton:hover { background-color: rgba(255, 255, 255, 18); }
#sendButton:enabled { background-color: #f5b83d; }
#sendButton:enabled:hover { background-color: #f8c660; }
#askCard {
    background-color: rgba(122, 167, 247, 20);
    border: 1px solid rgba(122, 167, 247, 120);
    border-radius: 12px;
}
#askQuestion { color: #f0f2f5; font-size: 13px; font-weight: 600; }
#askAnswer {
    background-color: rgba(0, 0, 0, 60);
    color: #f0f2f5;
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: 8px;
    padding: 6px;
    font-size: 13px;
}
#askSend {
    background-color: #4b7fd6; color: #ffffff; border: none; border-radius: 8px;
    padding: 6px 14px; font-weight: 600;
}
#askSend:hover { background-color: #5b8ee3; }
#askSend:disabled { background-color: rgba(75, 127, 214, 80); color: rgba(255, 255, 255, 120); }
#askCancel {
    background-color: rgba(255, 255, 255, 14); color: #dfe4ec; border: none; border-radius: 8px;
    padding: 6px 14px;
}
#askCancel:hover { background-color: rgba(255, 255, 255, 26); }
#askTimeout { color: #8d949e; font-size: 11px; }
"""


def _glyph(kind: str, colour: str, size: int = 18) -> QIcon:
    """A small line icon drawn in code (the package ships no image files)."""
    pixmap = QPixmap(size * 2, size * 2)  # drawn at 2× so it stays crisp on HiDPI panels
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(colour), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        s = float(size)
        if kind == "minimize":
            painter.drawLine(QPointF(s * 0.28, s * 0.5), QPointF(s * 0.72, s * 0.5))
        elif kind == "new":
            painter.drawRoundedRect(QRectF(s * 0.2, s * 0.2, s * 0.6, s * 0.6), s * 0.14, s * 0.14)
            painter.drawLine(QPointF(s * 0.5, s * 0.36), QPointF(s * 0.5, s * 0.64))
            painter.drawLine(QPointF(s * 0.36, s * 0.5), QPointF(s * 0.64, s * 0.5))
        elif kind == "mic":
            painter.drawRoundedRect(QRectF(s * 0.38, s * 0.16, s * 0.24, s * 0.4), s * 0.12, s * 0.12)
            painter.drawArc(QRectF(s * 0.27, s * 0.3, s * 0.46, s * 0.38), 180 * 16, 180 * 16)
            painter.drawLine(QPointF(s * 0.5, s * 0.68), QPointF(s * 0.5, s * 0.82))
        elif kind == "send":
            painter.drawLine(QPointF(s * 0.5, s * 0.78), QPointF(s * 0.5, s * 0.24))
            painter.drawLine(QPointF(s * 0.3, s * 0.43), QPointF(s * 0.5, s * 0.23))
            painter.drawLine(QPointF(s * 0.7, s * 0.43), QPointF(s * 0.5, s * 0.23))
    finally:
        painter.end()
    return QIcon(pixmap)


# -- Markdown-lite -------------------------------------------------------------------------

_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*([^*\n]+)\*(?!\*)")
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*)$")


def render_markdown_lite(text: str) -> str:
    """The transcript's markdown-lite HTML: `**bold**`, `*italic*`, `` `code` ``, `# heading`,
    `- bullet` and line breaks.

    The text is HTML-escaped first, so whatever Biflok or the screen said is *text* in the
    transcript and can never become markup (06 §6.4's spirit: screen content is evidence, not
    instructions — and not markup either).
    """
    lines: list[str] = []
    for line in (text or "").splitlines() or [""]:
        heading = _HEADING.match(line)
        if heading is not None:
            lines.append(f"<b>{_inline(html.escape(heading.group(1), quote=False))}</b>")
            continue
        bullet = _BULLET.match(line)
        if bullet is not None:
            lines.append(f"• {_inline(html.escape(bullet.group(1), quote=False))}")
            continue
        lines.append(_inline(html.escape(line, quote=False)))
    return "<br/>".join(lines)


def _inline(escaped: str) -> str:
    """Apply code spans, bold and italic, in that order, to already-escaped text."""
    spans: list[str] = []

    def stash(match: re.Match[str]) -> str:
        spans.append(match.group(1))
        return f"\x00{len(spans) - 1}\x00"

    text = _CODE.sub(stash, escaped)
    text = _BOLD.sub(r"<b>\1</b>", text)
    text = _ITALIC.sub(r"<i>\1</i>", text)
    for index, span in enumerate(spans):
        text = text.replace(f"\x00{index}\x00", f"<code>{span}</code>")
    return text


# -- The widgets ---------------------------------------------------------------------------


class _InputLine(QLineEdit):
    """The input box, which tells the overlay when the user clicked into it (04 §4.5)."""

    clicked = Signal()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        super().mousePressEvent(event)
        self.clicked.emit()


class AskCard(QFrame):
    """The inline question card: Biflok asks the person one thing (02's `desktop.ask_user`).

    02's tool table: "Overlay prompt; the answer comes back as the result note." So this card
    shows the question, a text box, **Send** and **Cancel**. Send answers with what was typed,
    Cancel answers "no answer", and so does a card nobody answered within `ASK_TIMEOUT_SECONDS`
    — a question must never hold a turn up for ever.

    `ask()` is the awaitable form `controller.SessionController` uses (its `Asker` protocol): it
    shows the card, waits, and hides it again, returning a `controller.AskAnswer`.
    """

    #: The text the person sent.
    answered = Signal(str)

    #: Cancel, or the timer: True when nobody answered in time.
    cancelled = Signal(bool)

    #: Emitted when the person clicks the card: the overlay drops its no-focus flag for it.
    focus_requested = Signal()

    #: Emitted when a question goes up, so a hidden overlay comes back to ask it.
    shown = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("askCard")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._question = ""
        self._answer: str | None = None

        self.question_label = QLabel("", self)
        self.question_label.setObjectName("askQuestion")
        self.question_label.setWordWrap(True)
        self.answer_input = _InputLine(self)
        self.answer_input.setObjectName("askAnswer")
        self.answer_input.setPlaceholderText("Your answer…")
        self.answer_input.textChanged.connect(self._refresh_send)
        self.answer_input.returnPressed.connect(self.send)
        self.answer_input.clicked.connect(self._on_clicked)
        self.send_button = QPushButton("Send", self)
        self.send_button.setObjectName("askSend")
        self.send_button.setAutoDefault(True)
        self.send_button.setEnabled(False)
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.setObjectName("askCancel")
        self.timeout_label = QLabel("", self)
        self.timeout_label.setObjectName("askTimeout")

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.addWidget(self.answer_input, 1)
        buttons.addWidget(self.send_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        layout.addWidget(self.question_label)
        layout.addLayout(buttons)
        layout.addWidget(self.timeout_label)

        self.send_button.clicked.connect(self.send)
        self.cancel_button.clicked.connect(self.cancel)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.auto_cancel)
        self.hide()

    # -- Showing one question ----------------------------------------------------------

    @property
    def question(self) -> str:
        """The question on screen (empty while the card is hidden)."""
        return self._question

    @property
    def answer(self) -> str | None:
        """The answer this question got, or None while nobody has answered it."""
        return self._answer

    @property
    def pending(self) -> bool:
        """Whether a question is on screen and unanswered."""
        return self._question != "" and self._answer is None

    def show_request(self, question: str, *, timeout: float | None = None) -> None:
        """Show `question` and start the give-up timer."""
        self._question = str(question or "")
        self._answer = None
        self.question_label.setText(self._question)
        self.answer_input.clear()
        self.timeout_label.clear()
        seconds = float(ASK_TIMEOUT_SECONDS if timeout is None else timeout)
        self.timeout_label.setText(f"No answer in {int(round(seconds))} s ends the question")
        self.send_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.show()
        self.raise_()
        self.shown.emit()
        self._timer.start(int(max(0.0, seconds) * 1000))

    def dismiss(self) -> None:
        """Take the card away unanswered, for STOP: the caller gets the cancelled answer."""
        if not self.isVisible():
            return
        self._finish(None, timed_out=False)
        self.hide_request()

    def hide_request(self) -> None:
        """Take the card away and stop its timer."""
        self._timer.stop()
        self._question = ""
        self._answer = None
        self.answer_input.clear()
        self.hide()

    def focus_answer(self) -> None:
        """Put the cursor in the answer box (the overlay grants the focus first)."""
        self.answer_input.setFocus(Qt.FocusReason.MouseFocusReason)

    # -- Answering ---------------------------------------------------------------------

    def send(self) -> None:
        """The person pressed Send: answer with what is in the box, if there is anything."""
        text = self.answer_input.text().strip()
        if not text or self._answer is not None:
            return
        self._finish(text, timed_out=False)

    def cancel(self) -> None:
        """The person pressed Cancel: there is no answer."""
        if self._answer is not None or self._question == "":
            return
        self._finish(None, timed_out=False)

    def auto_cancel(self) -> None:
        """Nobody answered in time: the question ends without an answer."""
        if self._answer is not None or self._question == "":
            return
        self.timeout_label.setText(ASK_TIMEOUT_TEXT)
        self._finish(None, timed_out=True)

    def _finish(self, text: str | None, *, timed_out: bool) -> None:
        """Record the answer once, stop the timer and report it."""
        self._answer = text if text is not None else ""
        self._timer.stop()
        self.send_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        if text is None:
            self.cancelled.emit(bool(timed_out))
            return
        self.answered.emit(text)

    def _refresh_send(self) -> None:
        """Send follows the text in the box."""
        self.send_button.setEnabled(bool(self.answer_input.text().strip()))

    def _on_clicked(self) -> None:
        """A click in the answer box asks the overlay for the keyboard."""
        self.focus_requested.emit()

    # -- Enter, Escape and the mouse ----------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt's name
        """Escape cancels, when the card has the focus."""
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        """A click on the card asks for the keyboard, then takes it."""
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.focus_requested.emit()
        super().mousePressEvent(event)

    # -- The awaitable form -------------------------------------------------------------

    async def ask(self, question: str, timeout: float | None = None) -> AskAnswer:
        """Show `question` and wait for Send, Cancel or the timeout (the controller's `Asker`)."""
        from ..controller import AskAnswer  # late: `ui` never imports the controller at import

        loop = asyncio.get_running_loop()
        future: asyncio.Future[AskAnswer] = loop.create_future()

        def on_answered(text: str) -> None:
            if not future.done():
                future.set_result(AskAnswer(text=str(text)))

        def on_cancelled(timed_out: bool) -> None:
            if not future.done():
                future.set_result(AskAnswer(text=None, timed_out=bool(timed_out)))

        self.answered.connect(on_answered)
        self.cancelled.connect(on_cancelled)
        self.show_request(question, timeout=timeout)
        try:
            return await future
        finally:
            self.answered.disconnect(on_answered)
            self.cancelled.disconnect(on_cancelled)
            self.hide_request()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt's name
        """A card that closes with a question pending answers "no answer", not silence."""
        self.cancel()
        self._timer.stop()
        super().closeEvent(event)


class Overlay(QWidget):
    """The overlay window of 04 §4.5.

    Signals go out (`submitted`, `stop_clicked`, `drive_toggled`, `watch_toggled`, `mic_pressed`,
    `mic_released`); the controller's calls come in through the plain methods below
    (`set_state`, `add_entry`, `begin_reply`, `append_reply`, `end_reply`, `set_action`,
    `notice`, `set_busy`, `focus_input`, `toggle`).
    """

    submitted = Signal(str)
    #: The overlay came on screen; the app reads the person's thread again (`history.py`).
    opened = Signal()
    stop_clicked = Signal()
    clear_clicked = Signal()
    drive_toggled = Signal(bool)
    watch_toggled = Signal(bool)
    mic_pressed = Signal()
    mic_released = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setObjectName("overlay")
        self.setWindowTitle(OVERLAY_TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(OVERLAY_MIN_WIDTH, OVERLAY_MIN_HEIGHT)
        self.resize(OVERLAY_WIDTH, OVERLAY_HEIGHT)
        self.setStyleSheet(_STYLE)

        self.mode = "idle"
        self._entries: list[tuple[str, str]] = []
        #: The newest thread turn `add_history` has shown, so a refresh only adds what is newer.
        self._history_turn = 0
        self._busy = False
        self._driving = False
        self._focus_granted = False
        self._mic_available = False

        self._card = QFrame(self)
        self._card.setObjectName("overlayCard")
        self._build_header()
        self._build_body()
        self.confirm_card = ConfirmCard(self._card)
        self.confirm_card.focus_requested.connect(self._on_card_focus_requested)
        self.ask_card = AskCard(self._card)
        self.ask_card.focus_requested.connect(self._on_ask_focus_requested)
        # A question must be seen: it brings a hidden overlay back (04 §4.5).
        self.ask_card.shown.connect(self.show_overlay)
        self._build_layout()
        self._render_transcript()

        self.hide()

    # -- Moving --------------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        """A left press on the header or the card's edge drags the overlay (frameless window).

        `startSystemMove()` hands the drag to the compositor, the only way a Wayland client can
        move its own window; the KWin helper remembers where it was left.
        """
        handle = self.windowHandle()
        if event.button() == Qt.MouseButton.LeftButton and handle is not None:
            if handle.startSystemMove():
                event.accept()
                return
        super().mousePressEvent(event)

    # -- Construction ------------------------------------------------------------------

    def _build_header(self) -> None:
        self.avatar = QLabel(self._card)
        self.avatar.setObjectName("avatar")
        self.avatar.setToolTip("Drag the header to move Desktop Bee")
        self.avatar.setCursor(Qt.CursorShape.SizeAllCursor)
        self.avatar.setPixmap(bee_pixmap(24))
        self.avatar.setFixedSize(24, 24)
        self.title = QLabel("Desktop Bee", self._card)
        self.title.setObjectName("title")
        self.mode_chip = QLabel(MODE_LABELS["idle"], self._card)
        self.mode_chip.setObjectName("modeChip")
        self.mode_chip.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        # android-app-plan/04 §4.2: while the owner's phone watches this session.
        self.phone_chip = QLabel(PHONE_CONNECTED_TEXT, self._card)
        self.phone_chip.setObjectName("phoneChip")
        self.phone_chip.setToolTip("Your phone is watching this session")
        self.phone_chip.hide()
        self.mode_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mode_chip.setFixedHeight(20)
        self._paint_chip(MODE_COLOURS["idle"])
        self.clear_button = self._icon_button("new", "New chat")
        self.minimize_button = self._icon_button("minimize", "Hide (the tray icon brings it back)")

        self.watch_toggle = QToolButton(self._card)
        self.watch_toggle.setObjectName("watchToggle")
        self.watch_toggle.setText("Watch")
        self.watch_toggle.setCheckable(True)
        self.watch_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.watch_toggle.setToolTip("Watch the screen and keep background notes")
        self.drive_toggle = QToolButton(self._card)
        self.drive_toggle.setObjectName("driveToggle")
        self.drive_toggle.setText("Let it drive")
        self.drive_toggle.setCheckable(True)
        self.drive_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.drive_toggle.setToolTip(
            "Off by default: while it is off the bee may look and ask, but not act (06 §6.1)"
        )

        self._header = QHBoxLayout()
        self._header.setContentsMargins(2, 0, 0, 0)
        self._header.setSpacing(8)
        self._header.addWidget(self.avatar)
        self._header.addWidget(self.title)
        self._header.addWidget(self.mode_chip)
        self._header.addWidget(self.phone_chip)
        self._header.addStretch(1)
        self._header.addWidget(self.clear_button)
        self._header.addWidget(self.minimize_button)

        self._toggles = QHBoxLayout()
        self._toggles.setContentsMargins(0, 0, 0, 0)
        self._toggles.setSpacing(6)
        self._toggles.addWidget(self.watch_toggle)
        self._toggles.addWidget(self.drive_toggle)
        self._toggles.addStretch(1)

        self.drive_toggle.toggled.connect(self.drive_toggled.emit)
        self.watch_toggle.toggled.connect(self.watch_toggled.emit)
        self.minimize_button.clicked.connect(self.minimize)
        self.clear_button.clicked.connect(self.clear_clicked.emit)

    def _icon_button(self, kind: str, tip: str) -> QToolButton:
        """A flat 28×28 header button with a drawn icon."""
        button = QToolButton(self._card)
        button.setObjectName("iconButton")
        button.setIcon(_glyph(kind, "#aab2bf"))
        button.setIconSize(QSize(18, 18))
        button.setFixedSize(28, 28)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _build_body(self) -> None:
        self.transcript_view = QTextBrowser(self._card)
        self.transcript_view.setObjectName("transcript")
        self.transcript_view.setFrameShape(QFrame.Shape.NoFrame)
        self.transcript_view.setOpenExternalLinks(False)
        self.transcript_view.setReadOnly(True)
        self.remote_banner = QLabel(FROM_PHONE_TEXT, self._card)
        self.remote_banner.setObjectName("remoteBanner")
        self.remote_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.remote_banner.hide()
        self.action_line = QLabel("", self._card)
        self.action_line.setObjectName("actionLine")
        self.action_line.setWordWrap(True)
        self.action_line.hide()
        self.stop_button = QPushButton("STOP", self._card)
        self.stop_button.setObjectName("stopButton")
        self.stop_button.setMinimumHeight(40)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setToolTip("Stop: cancel the turn and let go of every key and button")
        self.stop_button.hide()
        self.stop_button.clicked.connect(self.stop_clicked.emit)

        self._input_bar = QFrame(self._card)
        self._input_bar.setObjectName("inputBar")
        self.input = _InputLine(self._input_bar)
        self.input.setObjectName("input")
        self.input.setPlaceholderText("Ask Desktop Bee…")
        self.input.returnPressed.connect(self._submit)
        self.input.clicked.connect(self.accept_focus)
        self.input.textChanged.connect(self._refresh_send)
        self.mic_button = QToolButton(self._input_bar)
        self.mic_button.setObjectName("micButton")
        self.mic_button.setAccessibleName("Mic")
        self.mic_button.setIconSize(QSize(18, 18))
        self.mic_button.setFixedSize(30, 30)
        self.send_button = QToolButton(self._input_bar)
        self.send_button.setObjectName("sendButton")
        self.send_button.setAccessibleName("Send")
        self.send_button.setToolTip("Send (Enter)")
        self.send_button.setIconSize(QSize(18, 18))
        self.send_button.setFixedSize(30, 30)
        self.send_button.setEnabled(False)
        self.set_mic_available(False)
        self.send_button.clicked.connect(self._submit)
        self.mic_button.pressed.connect(self.mic_pressed.emit)
        self.mic_button.released.connect(self.mic_released.emit)

        self._input_row = QHBoxLayout(self._input_bar)
        self._input_row.setContentsMargins(6, 4, 4, 4)
        self._input_row.setSpacing(4)
        self._input_row.addWidget(self.mic_button)
        self._input_row.addWidget(self.input, 1)
        self._input_row.addWidget(self.send_button)

    def _paint_input_icons(self) -> None:
        """Mic and send icons, which follow whether each button can be used."""
        mic = "#aab2bf" if self.mic_button.isEnabled() else "#555c68"
        self.mic_button.setIcon(_glyph("mic", mic))
        send = "#17130a" if self.send_button.isEnabled() else "#555c68"
        self.send_button.setIcon(_glyph("send", send))

    def _paint_chip(self, colour: str) -> None:
        """Tint the mode chip with the mode's colour."""
        tint = QColor(colour)
        rgb = f"{tint.red()}, {tint.green()}, {tint.blue()}"
        self.mode_chip.setStyleSheet(
            f"color: {colour}; background-color: rgba({rgb}, 36);"
            f" border: 1px solid rgba({rgb}, 90);"
        )

    def _build_layout(self) -> None:
        divider = QFrame(self._card)
        divider.setObjectName("divider")
        inner = QVBoxLayout(self._card)
        inner.setContentsMargins(14, 12, 14, 14)
        inner.setSpacing(10)
        inner.addLayout(self._header)
        inner.addLayout(self._toggles)
        inner.addWidget(divider)
        inner.addWidget(self.remote_banner)
        inner.addWidget(self.transcript_view, 1)
        inner.addWidget(self.action_line)
        inner.addWidget(self.confirm_card)
        inner.addWidget(self.ask_card)
        inner.addWidget(self.stop_button)
        inner.addWidget(self._input_bar)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

    # -- What the controller calls -----------------------------------------------------

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt's name
        super().showEvent(event)
        self.opened.emit()

    def set_state(self, state: object) -> None:
        """Show a `controller.ControllerState`: the mode chip, the toggles and the STOP button."""
        mode = str(getattr(getattr(state, "mode", "idle"), "value", getattr(state, "mode", "idle")))
        paused = bool(getattr(state, "paused", False))
        watching = bool(getattr(state, "watching", False))
        error = getattr(state, "error", None)
        self.mode = mode

        chip = MODE_LABELS.get(mode, mode.title())
        colour = MODE_COLOURS.get(mode, MODE_COLOURS["idle"])
        if error:
            chip, colour = "Error", MODE_COLOURS["error"]
        elif paused:
            chip, colour = f"{chip} · paused", MODE_COLOURS["paused"]
        self.mode_chip.setText(chip)
        self._paint_chip(colour)
        self.mode_chip.setToolTip("" if not error else str(error))

        settings = (
            (self.drive_toggle, bool(getattr(state, "allow_actions", False))),
            (self.watch_toggle, watching),
        )
        for toggle, value in settings:
            was_blocked = toggle.blockSignals(True)
            toggle.setChecked(value)
            toggle.blockSignals(was_blocked)
        self.watch_toggle.setText("Watching" if watching else "Watch")

        self._driving = mode == "driving" and not paused
        if not self._driving:
            self._focus_granted = False
        self.stop_button.setVisible(self._driving)
        self.setWindowTitle(DRIVING_TITLE if self._driving else OVERLAY_TITLE)
        self._apply_focus_flag()
        self.set_busy(bool(getattr(state, "busy", False)))

    def add_entry(self, role: str, text: str) -> None:
        """Add one line to the transcript: role is `user`, `bee` or `system`."""
        self._entries.append((str(role), str(text)))
        self._render_transcript()

    def add_history(self, entries: Sequence[object]) -> None:
        """Put turns from the person's thread in the transcript, newer than any already shown.

        Each entry has `turn`, `role` (`heard` / `home`), `text` and `channel`, as
        `history.HistoryEntry` does. A cleared chat stays cleared: only newer turns come back.
        """
        fresh = [entry for entry in entries if int(getattr(entry, "turn", 0)) > self._history_turn]
        if not fresh:
            return
        for entry in fresh:
            role = str(getattr(entry, "role", "home"))
            channel = str(getattr(entry, "channel", ""))
            label = CHANNEL_NOTES.get(channel, "") if role == "heard" else ""
            self._entries.append((role, f"{label}{getattr(entry, 'text', '')}"))
        self._history_turn = max(int(getattr(entry, "turn", 0)) for entry in fresh)
        self._render_transcript()

    def clear_transcript(self) -> None:
        """Empty the transcript for a new chat."""
        self._entries.clear()
        self._render_transcript()

    def begin_reply(self) -> None:
        """Start a bee reply that `append_reply` will grow as deltas arrive."""
        self._entries.append(("bee", ""))
        self._render_transcript()

    def append_reply(self, text: str) -> None:
        """Append one streamed chunk to the reply in progress."""
        if not text:
            return
        if self._entries and self._entries[-1][0] == "bee":
            role, previous = self._entries[-1]
            self._entries[-1] = (role, previous + text)
        else:
            self._entries.append(("bee", text))
        self._render_transcript()

    def end_reply(self, text: str) -> None:
        """Finish the reply in progress, with the final text when there is one."""
        if text:
            if self._entries and self._entries[-1][0] == "bee":
                self._entries[-1] = ("bee", text)
            else:
                self._entries.append(("bee", text))
        self._render_transcript()

    def set_action(self, line: str | None) -> None:
        """Show (or clear) the current action line: `→ click (640,360): Open Downloads`."""
        if not line:
            self.action_line.clear()
            self.action_line.hide()
            return
        self.action_line.setText(str(line))
        self.action_line.show()

    def set_phone_connected(self, connected: bool) -> None:
        """The "Phone connected" chip (android-app-plan/04 §4.2, 06 §6.1 item 7)."""
        self.phone_chip.setVisible(bool(connected))

    def set_remote_turn(self, active: bool) -> None:
        """The "From your phone" banner; a phone turn shows the overlay without taking focus."""
        self.remote_banner.setVisible(bool(active))
        if active and not self.isVisible():
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.show()

    def notice(self, text: str) -> None:
        """A system line in the transcript: "Stopped", a refusal, a connection problem."""
        self.add_entry("system", text)

    def set_busy(self, busy: bool) -> None:
        """Disable sending while a turn is in flight (02 allows one turn at a time)."""
        self._busy = bool(busy)
        self._refresh_send()

    def set_mic_available(self, available: bool) -> None:
        """Enable the hold-to-talk button once voice is wired (DB-22)."""
        self._mic_available = bool(available)
        self.mic_button.setEnabled(self._mic_available)
        self.mic_button.setToolTip(
            "Hold to talk" if self._mic_available else "Voice is not available"
        )
        self._paint_input_icons()

    def focus_input(self) -> None:
        """Show the window and put the cursor in the input box (04 §4.2.5's `ask` hotkey)."""
        self.show_overlay()
        self.accept_focus()

    def accept_focus(self) -> None:
        """Give up `WindowDoesNotAcceptFocus` for this turn and take the keyboard (04 §4.5)."""
        self._focus_granted = True
        self._apply_focus_flag()
        self.raise_()
        self.activateWindow()
        self.input.setFocus(Qt.FocusReason.MouseFocusReason)

    def toggle(self) -> None:
        """Show the overlay, or hide it if it is already up (tray left click)."""
        if self.isVisible():
            self.minimize()
        else:
            self.show_overlay()

    def show_overlay(self) -> None:
        """Bring the overlay back from the tray."""
        self.show()
        self.raise_()

    def minimize(self) -> None:
        """Hide the overlay completely; the tray icon brings it back (nothing stays on screen)."""
        self.hide()

    # -- Internals ---------------------------------------------------------------------

    def _render_transcript(self) -> None:
        """Re-render the transcript as chat bubbles, then scroll to the newest line."""
        if not self._entries:
            self.transcript_view.setHtml(
                '<p align="center" style="color:#6f7785; margin-top:48px">'
                f"{html.escape(EMPTY_HINT)}</p>"
            )
            return
        blocks: list[str] = []
        for role, text in self._entries:
            if role == "system":
                blocks.append(
                    '<p align="center" style="color:#8b93a3; font-size:12px;'
                    f' margin-top:8px; margin-bottom:4px">{html.escape(text)}</p>'
                )
                continue
            body = render_markdown_lite(text) if text else '<span style="color:#8b93a3">…</span>'
            align = "right" if role in {"user", "heard"} else "left"
            colour = ROLE_COLOURS.get(role, ROLE_COLOURS["bee"])
            label = ROLE_LABELS.get(role, ROLE_LABELS["bee"])
            bubble = BUBBLE_COLOURS.get(role, BUBBLE_COLOURS["bee"])
            blocks.append(
                f'<p align="{align}" style="color:{colour}; font-size:11px; font-weight:600;'
                f' margin-top:10px; margin-bottom:3px">{label}</p>'
                f'<table align="{align}" bgcolor="{bubble}" cellpadding="9" cellspacing="0"'
                ' border="0"><tr><td style="color:#e9ecf1">'
                f"{body}</td></tr></table>"
            )
        self.transcript_view.setHtml("".join(blocks))
        bar = self.transcript_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _refresh_send(self) -> None:
        """The send button follows the text and the turn state."""
        enabled = bool(self.input.text().strip()) and not self._busy
        if enabled != self.send_button.isEnabled():
            self.send_button.setEnabled(enabled)
            self._paint_input_icons()

    def _submit(self) -> None:
        """Send what is in the input box, if there is anything and no turn is running."""
        text = self.input.text().strip()
        if not text or self._busy:
            return
        self.input.clear()
        self.submitted.emit(text)

    def _on_card_focus_requested(self) -> None:
        """The user clicked the confirmation card: the overlay may hold the keyboard again."""
        self._focus_granted = True
        self._apply_focus_flag()
        self.confirm_card.setFocus(Qt.FocusReason.MouseFocusReason)

    def _on_ask_focus_requested(self) -> None:
        """The same for the question card, whose answer box is what the person types in."""
        self._focus_granted = True
        self._apply_focus_flag()
        self.ask_card.focus_answer()

    def _apply_focus_flag(self) -> None:
        """Set or clear `WindowDoesNotAcceptFocus` (04 §4.5).

        Qt hides a window to change its flags, so a visible overlay is shown again afterwards.
        """
        wanted = Qt.WindowType.WindowDoesNotAcceptFocus
        refused = self._driving and not self._focus_granted
        if bool(self.windowFlags() & wanted) == refused:
            return
        was_visible = self.isVisible()
        self.setWindowFlag(wanted, refused)
        # Re-mapping a window normally activates it, which would take the keyboard away from
        # the window the bee is about to type into: show it again without activating.
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, refused)
        if was_visible:
            self.show()


__all__ = [
    "ASK_TIMEOUT_SECONDS",
    "ASK_TIMEOUT_TEXT",
    "EMPTY_HINT",
    "MODE_COLOURS",
    "MODE_LABELS",
    "OVERLAY_HEIGHT",
    "OVERLAY_MIN_HEIGHT",
    "OVERLAY_MIN_WIDTH",
    "OVERLAY_TITLE",
    "OVERLAY_WIDTH",
    "AskCard",
    "Overlay",
    "render_markdown_lite",
]
