"""The inline confirmation card: Allow / Deny for one action (04 §4.5, 06 §6.2).

06 §6.2 makes the client ask before some actions: whatever Biflok marked `needs_confirmation`,
every `desktop.type_submit`, a `Return` after a `type` in a browser/mail/chat window, and once
after fifteen steps. This module is the card that asks. It is a `QFrame` that lives inside the
overlay, above the input box, and shows

* what the action is (`→ click (640,360): Open Downloads`),
* *why* it is being asked (the gate's own sentence, e.g. "this types the text and then presses
  Return"),
* a zoomed crop of the target area, so the user sees what is about to be clicked, and
* **Allow** and **Deny**, with Enter and Escape when the card has focus.

`ConfirmCard.confirm()` is the awaitable form: it shows the card, waits for an answer, and hides
it again. The card auto-denies after 60 s (04 §4.5) — a confirmation that nobody answered is a
no, and the stop must not depend on the user coming back to the desk.

The card is not a modal dialog on purpose: while driving, the overlay must not take focus from
the app being driven (04 §4.5), so the card never calls `activateWindow()`. Enter and Escape work
once the card has focus, which the user gives it by clicking the card (the overlay then drops its
`WindowDoesNotAcceptFocus` flag).
"""

from __future__ import annotations

import asyncio
import io
from typing import TYPE_CHECKING

from PIL import Image
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:  # pragma: no cover - type only, no Qt import cycle at run time
    from ..controller import ActionPrompt

#: 04 §4.5: the card decides by itself after this long.
CONFIRM_TIMEOUT_SECONDS = 60.0

#: How much of the frame around the target the crop shows, and how far it is zoomed up.
CROP_BOX = (240, 150)
CROP_ZOOM = 2

#: What the card says when the timer runs out.
TIMEOUT_TEXT = "No answer in time — denied"

#: The card's own stylesheet: a lighter card on the overlay's dark one, red for Deny.
_STYLE = """
#confirmCard {
    background-color: rgba(245, 158, 61, 20);
    border: 1px solid rgba(245, 158, 61, 140);
    border-radius: 12px;
}
#confirmTitle { color: #f8d6a8; font-size: 13px; font-weight: 600; }
#confirmDetail { color: #f0f2f5; font-size: 12px; }
#confirmWhy { color: #b8c0cd; font-size: 12px; }
#confirmTimeout { color: #8d949e; font-size: 11px; }
#confirmCrop { background-color: #0d0f13; border-radius: 8px; }
#allowButton {
    background-color: #f5b83d; color: #17130a; border: none; border-radius: 8px;
    padding: 6px 16px; font-weight: 600;
}
#allowButton:hover { background-color: #f8c660; }
#denyButton {
    background-color: rgba(255, 255, 255, 14); color: #dfe4ec; border: none; border-radius: 8px;
    padding: 6px 16px; font-weight: 600;
}
#denyButton:hover { background-color: rgba(239, 106, 95, 70); }
"""


def crop_pixmap(
    frame_jpeg: bytes | None,
    x: float | None,
    y: float | None,
    *,
    box: tuple[int, int] = CROP_BOX,
    zoom: int = CROP_ZOOM,
) -> QPixmap | None:
    """A zoomed crop of the frame around `(x, y)`, or None when there is nothing to show.

    The frame is a JPEG in 1280×720 frame coordinates (01 "Coordinate model"); the box is
    clamped to the image so a click near an edge still produces a picture. A frame that Pillow
    cannot read is a missing picture, never an exception: the card must still show the action.
    """
    if not frame_jpeg or x is None or y is None:
        return None
    try:
        image = Image.open(io.BytesIO(frame_jpeg))
        image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    if image.mode != "RGB":
        image = image.convert("RGB")
    width = min(int(box[0]), image.width)
    height = min(int(box[1]), image.height)
    if width <= 0 or height <= 0:
        return None
    left = int(max(0, min(float(x) - width / 2, image.width - width)))
    top = int(max(0, min(float(y) - height / 2, image.height - height)))
    crop = image.crop((left, top, left + width, top + height))
    factor = max(1, int(zoom))
    if factor > 1:
        crop = crop.resize(
            (crop.width * factor, crop.height * factor), Image.Resampling.NEAREST
        )
    data = crop.tobytes("raw", "RGB")
    qimage = QImage(
        data, crop.width, crop.height, crop.width * 3, QImage.Format.Format_RGB888
    ).copy()
    return QPixmap.fromImage(qimage)


class ConfirmCard(QFrame):
    """The inline Allow/Deny card (04 §4.5).

    `show_request()` displays one `ActionPrompt` and starts the 60 s timer, `allow()` / `deny()` /
    `auto_deny()` answer it, and `answered(bool)` reports the answer. `confirm()` wraps that in an
    awaitable, which is the shape `controller.SessionController` expects of its confirmer.
    """

    answered = Signal(bool)

    #: Emitted when the user clicks the card: the overlay drops its no-focus flag for it.
    focus_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("confirmCard")
        self.setStyleSheet(_STYLE)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._prompt: ActionPrompt | None = None
        self._answered = False

        self.title = QLabel("Confirm this action", self)
        self.title.setObjectName("confirmTitle")
        self.detail = QLabel("", self)
        self.detail.setObjectName("confirmDetail")
        self.detail.setWordWrap(True)
        self.why = QLabel("", self)
        self.why.setObjectName("confirmWhy")
        self.why.setWordWrap(True)
        self.crop = QLabel(self)
        self.crop.setObjectName("confirmCrop")
        self.crop.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.crop.setFixedHeight(CROP_BOX[1] * CROP_ZOOM)
        self.timeout = QLabel("", self)
        self.timeout.setObjectName("confirmTimeout")

        self.allow_button = QPushButton("Allow", self)
        self.allow_button.setObjectName("allowButton")
        self.allow_button.setAutoDefault(True)
        self.deny_button = QPushButton("Deny", self)
        self.deny_button.setObjectName("denyButton")

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.addWidget(self.allow_button)
        buttons.addWidget(self.deny_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        layout.addWidget(self.title)
        layout.addWidget(self.detail)
        layout.addWidget(self.why)
        layout.addWidget(self.crop)
        layout.addWidget(self.timeout)
        layout.addLayout(buttons)

        self.allow_button.clicked.connect(self.allow)
        self.deny_button.clicked.connect(self.deny)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.auto_deny)
        self.hide()

    # -- Showing one request -----------------------------------------------------------

    @property
    def prompt(self) -> ActionPrompt | None:
        """The request on screen, or None while the card is hidden."""
        return self._prompt

    def show_request(self, prompt: ActionPrompt, *, timeout: float | None = None) -> None:
        """Show `prompt` and start the auto-deny timer (04 §4.5)."""
        self._prompt = prompt
        self._answered = False
        self.detail.setText(prompt.detail)
        self.why.setText(prompt.why)
        pixmap = crop_pixmap(prompt.frame_jpeg, prompt.x, prompt.y)
        if pixmap is None:
            self.crop.setPixmap(QPixmap())
            self.crop.setVisible(False)
        else:
            self.crop.setPixmap(pixmap)
            self.crop.setVisible(True)
        seconds = float(prompt.timeout_seconds if timeout is None else timeout)
        self.timeout.setText(f"Denied automatically in {int(round(seconds))} s")
        self.allow_button.setEnabled(True)
        self.deny_button.setEnabled(True)
        self.show()
        self.raise_()
        self._timer.start(int(max(0.0, seconds) * 1000))

    def hide_request(self) -> None:
        """Take the card away and stop its timer."""
        self._timer.stop()
        self._prompt = None
        self.hide()

    # -- Answering ---------------------------------------------------------------------

    @property
    def is_answered(self) -> bool:
        """Whether this request has been answered (or denied on its own)."""
        return self._answered

    def allow(self) -> None:
        """The user said yes."""
        self._finish(True)

    def deny(self) -> None:
        """The user said no."""
        self._finish(False)

    def auto_deny(self) -> None:
        """60 s passed with no answer: deny (04 §4.5)."""
        if not self._answered:
            self.timeout.setText(TIMEOUT_TEXT)
            self._finish(False)

    def _finish(self, allowed: bool) -> None:
        """Lock the buttons, stop the timer and report the answer once."""
        if self._answered:
            return
        self._answered = True
        self._timer.stop()
        self.allow_button.setEnabled(False)
        self.deny_button.setEnabled(False)
        self.answered.emit(bool(allowed))

    # -- Enter and Escape --------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt's name
        """Enter allows, Escape denies, when the card has focus (04 §4.5)."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.allow()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.deny()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name
        """A click on the card asks the overlay for keyboard focus, then takes it."""
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.focus_requested.emit()
        super().mousePressEvent(event)

    # -- The awaitable form -------------------------------------------------------------

    async def confirm(self, prompt: ActionPrompt) -> bool:
        """Show `prompt` and wait for Allow or Deny; a timeout is a Deny.

        This is `controller.Confirmer`: the controller awaits it inside the action it is about to
        run, so the turn waits, and STOP still works because STOP does not go through the card.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()

        def resolve(allowed: bool) -> None:
            if not future.done():
                future.set_result(bool(allowed))

        self.answered.connect(resolve)
        self.show_request(prompt)
        try:
            return await future
        finally:
            self.answered.disconnect(resolve)
            self.hide_request()

__all__ = [
    "CONFIRM_TIMEOUT_SECONDS",
    "CROP_BOX",
    "CROP_ZOOM",
    "TIMEOUT_TEXT",
    "ConfirmCard",
    "crop_pixmap",
]
