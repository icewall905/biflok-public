"""DB-20: the overlay and the confirm card (04 §4.5, 06 §6.2).

The overlay is checked part by part against 04 §4.5 — the exact title, the 380×520 window, the
header, the transcript, the action line, the STOP button, the input box — and
for the one behaviour that is easy to get wrong: **while driving it must not take focus**
(`Qt.WindowDoesNotAcceptFocus`), and it gets the keyboard back the moment the user clicks into it.

The confirm card is checked for what 06 §6.2 asks of it: the action, its `why`, a zoomed crop of
the target, Allow and Deny, Enter and Escape, and a 60 s auto-deny. The timeout test uses a short
timeout and spins the real Qt event loop, so it is the same `QTimer` path the app uses.
"""

from __future__ import annotations

import asyncio
import io

import pytest

try:
    from PySide6.QtCore import QEvent, QEventLoop, Qt, QTimer
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton
except Exception as error:  # pragma: no cover - depends on the shell, see PROGRESS.md
    pytest.skip(
        f"PySide6 cannot load in this process ({error}); "
        "run the suite with `env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen`",
        allow_module_level=True,
    )

from PIL import Image
from PySide6.QtCore import Qt

from biflok_desktop_bee.controller import ActionPrompt, AskAnswer, ControllerState, Mode
from biflok_desktop_bee.ui.confirm import (
    CROP_BOX,
    CROP_ZOOM,
    TIMEOUT_TEXT,
    ConfirmCard,
    crop_pixmap,
)
from biflok_desktop_bee.ui.overlay import (
    ASK_TIMEOUT_SECONDS,
    ASK_TIMEOUT_TEXT,
    EMPTY_HINT,
    OVERLAY_HEIGHT,
    OVERLAY_TITLE,
    OVERLAY_WIDTH,
    AskCard,
    Overlay,
    render_markdown_lite,
)

NO_FOCUS = Qt.WindowType.WindowDoesNotAcceptFocus


@pytest.fixture(scope="module")
def application():
    """The one `QApplication` the widgets need."""
    from biflok_desktop_bee import app as bee_app

    return bee_app.create_application(["biflok-desktop-bee-tests"])


@pytest.fixture
def overlay(application):
    """A shown overlay, closed afterwards."""
    window = Overlay()
    window.show()
    application.processEvents()
    yield window
    window.close()
    window.deleteLater()
    application.processEvents()


def spin(milliseconds: int) -> None:
    """Run the Qt event loop for a while, so timers really fire."""
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def jpeg(size: tuple[int, int] = (1280, 720)) -> bytes:
    """A real JPEG at the frame size, so the crop has something to cut from."""
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 40, 50)).save(buffer, format="JPEG", quality=70)
    return buffer.getvalue()


def state(
    mode: Mode = Mode.IDLE,
    *,
    watching: bool = False,
    paused: bool = False,
    allow_actions: bool = False,
    busy: bool = False,
    error: str | None = None,
) -> ControllerState:
    """A controller state to draw."""
    return ControllerState(
        mode=mode,
        watching=watching,
        paused=paused,
        allow_actions=allow_actions,
        busy=busy,
        error=error,
    )


def prompt(**overrides) -> ActionPrompt:
    """The confirmation 04 §4.5 draws a card for."""
    fields = {
        "tool": "desktop.click",
        "detail": "→ click (640,360): Open Downloads",
        "why": "Biflok asked you to confirm this action",
        "x": 640.0,
        "y": 360.0,
        "frame_jpeg": jpeg(),
        "timeout_seconds": 60.0,
    }
    fields.update(overrides)
    return ActionPrompt(**fields)


def key(widget, code: Qt.Key) -> None:
    """Send one key press to `widget`."""
    event = QKeyEvent(QEvent.Type.KeyPress, code, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


# -- The window of 04 §4.5 -------------------------------------------------------------------


def test_the_overlay_is_the_planned_window(overlay):
    assert overlay.windowTitle() == "Desktop Bee — overlay"
    assert overlay.windowTitle() == OVERLAY_TITLE
    assert (overlay.width(), overlay.height()) == (OVERLAY_WIDTH, OVERLAY_HEIGHT)
    assert (OVERLAY_WIDTH, OVERLAY_HEIGHT) == (380, 520)
    assert overlay.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert overlay.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    # Resizable: a minimum, but no fixed size.
    assert overlay.minimumWidth() < overlay.width()
    assert overlay.maximumWidth() > overlay.width()


def test_the_overlay_has_every_part_04_4_5_lists(overlay):
    assert overlay.avatar.pixmap().width() == 24
    assert overlay.mode_chip.text() == "Idle"
    assert overlay.drive_toggle.text() == "Let it drive"
    assert overlay.drive_toggle.isChecked() is False  # 06 §6.1: off by default
    assert overlay.watch_toggle.isCheckable()
    assert overlay.minimize_button.isEnabled()
    assert overlay.clear_button.isEnabled()
    assert overlay.transcript_view.isReadOnly()
    assert overlay.action_line.isHidden()
    assert overlay.stop_button.text() == "STOP"
    assert overlay.stop_button.isHidden()
    assert isinstance(overlay.input, QLineEdit)
    assert overlay.input.isEnabled()
    assert overlay.mic_button.accessibleName() == "Mic"
    assert overlay.send_button.accessibleName() == "Send"


def test_the_mode_chip_follows_the_state(overlay):
    overlay.set_state(state(Mode.WATCHING, watching=True))
    assert overlay.mode_chip.text() == "Watching"
    assert overlay.watch_toggle.isChecked()
    assert overlay.watch_toggle.text() == "Watching"

    overlay.set_state(state(Mode.DRIVING, watching=True, allow_actions=True, busy=True))
    assert overlay.mode_chip.text() == "Driving"
    assert overlay.drive_toggle.isChecked()

    overlay.set_state(state(Mode.ASKING, paused=True))
    assert overlay.mode_chip.text() == "Asking · paused"

    overlay.set_state(state(error="cannot reach Biflok"))
    assert overlay.mode_chip.text() == "Error"
    assert overlay.mode_chip.toolTip() == "cannot reach Biflok"


def test_drawing_the_state_does_not_emit_the_toggles(overlay):
    seen: list[bool] = []
    overlay.drive_toggled.connect(seen.append)
    overlay.watch_toggled.connect(seen.append)

    overlay.set_state(state(Mode.DRIVING, watching=True, allow_actions=True))

    assert seen == []


def test_the_toggles_emit_when_the_user_flips_them(overlay):
    drives: list[bool] = []
    watches: list[bool] = []
    overlay.drive_toggled.connect(drives.append)
    overlay.watch_toggled.connect(watches.append)

    overlay.drive_toggle.setChecked(True)
    overlay.watch_toggle.setChecked(True)

    assert drives == [True]
    assert watches == [True]


# -- The transcript, the action line and the STOP button -------------------------------------


def test_the_transcript_streams_a_reply(overlay):
    overlay.add_entry("user", "What is on my screen?")
    overlay.begin_reply()
    overlay.append_reply("You have a ")
    overlay.append_reply("**Dolphin** window open.")
    overlay.end_reply("You have a **Dolphin** window open.")

    text = overlay.transcript_view.toPlainText()
    assert "What is on my screen?" in text
    assert "You have a Dolphin window open." in text
    assert "You" in text and "Desktop Bee" in text


def test_markdown_lite_renders_bold_code_headings_and_bullets(application):
    rendered = render_markdown_lite("**hi** and `ls -l`\n# Title\n- one\n* two")

    assert "<b>hi</b>" in rendered
    assert "<code>ls -l</code>" in rendered
    assert "<b>Title</b>" in rendered
    assert "• one" in rendered
    assert "• two" in rendered


def test_markdown_lite_never_becomes_markup(application):
    rendered = render_markdown_lite("<script>alert('x')</script> & <b>no</b>")

    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "&amp;" in rendered


def test_each_transcript_entry_survives_markup_in_the_text(overlay):
    overlay.add_entry("bee", "<i>not italic</i>")

    text = overlay.transcript_view.toPlainText()
    assert "<i>not italic</i>" in text


def test_the_action_line_is_the_shape_04_4_5_writes(overlay):
    overlay.set_action("→ click (640,360): Open Downloads")

    assert overlay.action_line.isHidden() is False
    assert overlay.action_line.text() == "→ click (640,360): Open Downloads"

    overlay.set_action(None)
    assert overlay.action_line.isHidden() is True
    assert overlay.action_line.text() == ""


def test_stop_is_only_there_while_driving(overlay):
    overlay.set_state(state(Mode.ASKING))
    assert overlay.stop_button.isHidden() is True

    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    assert overlay.stop_button.isHidden() is False

    overlay.set_state(state(Mode.DRIVING, paused=True))
    assert overlay.stop_button.isHidden() is True  # paused beats driving, as in the tray


def test_the_stop_button_emits_stop_clicked(overlay):
    overlay.set_state(state(Mode.DRIVING, allow_actions=True))
    seen: list[None] = []
    overlay.stop_clicked.connect(lambda: seen.append(None))

    overlay.stop_button.click()

    assert len(seen) == 1


# -- Focus, while driving and after a click --------------------------------------------------


def test_driving_sets_window_does_not_accept_focus(overlay):
    assert bool(overlay.windowFlags() & NO_FOCUS) is False

    overlay.set_state(state(Mode.DRIVING, watching=True, allow_actions=True, busy=True))

    assert bool(overlay.windowFlags() & NO_FOCUS) is True
    assert overlay.isVisible() is True  # changing the flag did not leave it hidden


def test_the_overlay_takes_the_keyboard_back_when_the_user_clicks_the_input(overlay):
    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    assert bool(overlay.windowFlags() & NO_FOCUS) is True

    overlay.input.clicked.emit()

    assert bool(overlay.windowFlags() & NO_FOCUS) is False
    assert overlay.isVisible() is True


def test_a_second_state_during_the_same_turn_keeps_the_focus_the_user_took(overlay):
    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    overlay.input.clicked.emit()

    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    overlay.notice("still driving")

    assert bool(overlay.windowFlags() & NO_FOCUS) is False


def test_the_turn_after_a_driving_turn_starts_with_the_flag_again(overlay):
    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    overlay.input.clicked.emit()
    overlay.set_state(state(Mode.WATCHING, watching=True))
    assert bool(overlay.windowFlags() & NO_FOCUS) is False

    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))

    assert bool(overlay.windowFlags() & NO_FOCUS) is True


def test_the_input_mouse_press_is_what_asks_for_the_focus(overlay):
    from PySide6.QtGui import QMouseEvent

    seen: list[None] = []
    overlay.input.clicked.connect(lambda: seen.append(None))

    position = overlay.input.rect().center()
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        position,
        overlay.input.mapToGlobal(position),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(overlay.input, press)

    assert len(seen) == 1


def test_clicking_the_confirm_card_also_takes_the_focus_back(overlay):
    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    overlay.confirm_card.show_request(prompt())

    overlay.confirm_card.focus_requested.emit()

    assert bool(overlay.windowFlags() & NO_FOCUS) is False


# -- The input box and minimising -----------------------------------------------------------


def test_the_send_button_needs_text_and_no_turn(overlay):
    assert overlay.send_button.isEnabled() is False

    overlay.input.setText("What is on my screen?")
    assert overlay.send_button.isEnabled() is True

    overlay.set_busy(True)
    assert overlay.send_button.isEnabled() is False

    overlay.set_busy(False)
    assert overlay.send_button.isEnabled() is True


def test_sending_comes_out_of_the_input_box_and_clears_it(overlay):
    sent: list[str] = []
    overlay.submitted.connect(sent.append)
    overlay.input.setText("  open my downloads  ")

    overlay.send_button.click()

    assert sent == ["open my downloads"]
    assert overlay.input.text() == ""


def test_return_in_the_input_sends_and_a_busy_turn_does_not(overlay):
    sent: list[str] = []
    overlay.submitted.connect(sent.append)
    overlay.input.setText("hello")
    overlay.set_busy(True)

    overlay.input.returnPressed.emit()
    assert sent == []

    overlay.set_busy(False)
    overlay.input.returnPressed.emit()
    assert sent == ["hello"]


def test_the_mic_button_waits_for_voice(overlay):
    assert overlay.mic_button.isEnabled() is False
    assert overlay.mic_button.toolTip() == "Voice is not available"

    pressed: list[None] = []
    released: list[None] = []
    overlay.mic_pressed.connect(lambda: pressed.append(None))
    overlay.mic_released.connect(lambda: released.append(None))

    overlay.set_mic_available(True)
    assert overlay.mic_button.isEnabled() is True
    overlay.mic_button.pressed.emit()
    overlay.mic_button.released.emit()
    assert (len(pressed), len(released)) == (1, 1)


def test_minimise_hides_everything_and_leaves_nothing_on_screen(overlay, application):
    overlay.set_state(state(Mode.WATCHING, watching=True))
    overlay.minimize_button.click()
    application.processEvents()
    assert overlay.isVisible() is False
    # Nothing else of Desktop Bee floats on the desktop while it is hidden.
    ours = [w for w in application.topLevelWidgets()
            if w.isVisible() and (w is overlay or w.parent() is overlay)]
    assert ours == []

    overlay.show_overlay()
    application.processEvents()
    assert overlay.isVisible() is True


def test_an_empty_transcript_shows_a_hint(overlay):
    assert EMPTY_HINT.split(",")[0] in overlay.transcript_view.toPlainText()
    overlay.add_entry("user", "hello")
    assert EMPTY_HINT.split(",")[0] not in overlay.transcript_view.toPlainText()


def test_toggling_hides_and_shows_the_overlay(overlay, application):
    assert overlay.isVisible() is True

    overlay.toggle()
    application.processEvents()
    assert overlay.isVisible() is False

    overlay.toggle()
    application.processEvents()
    assert overlay.isVisible() is True


# -- The confirm card (04 §4.5, 06 §6.2) ----------------------------------------------------


def test_the_card_shows_the_action_the_why_and_a_zoomed_crop(application):
    card = ConfirmCard()
    card.show_request(prompt())
    try:
        assert card.detail.text() == "→ click (640,360): Open Downloads"
        assert card.why.text() == "Biflok asked you to confirm this action"
        assert card.crop.isHidden() is False
        pixmap = card.crop.pixmap()
        assert (pixmap.width(), pixmap.height()) == (
            CROP_BOX[0] * CROP_ZOOM,
            CROP_BOX[1] * CROP_ZOOM,
        )
        assert "60 s" in card.timeout.text()
        assert card.allow_button.isEnabled() and card.deny_button.isEnabled()
    finally:
        card.close()


def test_without_a_target_point_the_card_shows_no_crop(application):
    card = ConfirmCard()
    card.show_request(prompt(x=None, y=None, frame_jpeg=None))
    try:
        assert card.crop.isHidden() is True
        assert card.detail.text().startswith("→ click")
    finally:
        card.close()


def test_the_crop_is_clamped_at_the_edge_of_the_frame(application):
    pixmap = crop_pixmap(jpeg(), 1279.0, 719.0)

    assert pixmap is not None
    assert pixmap.width() == CROP_BOX[0] * CROP_ZOOM


def test_a_frame_that_is_not_an_image_is_no_crop(application):
    assert crop_pixmap(b"not a jpeg", 10.0, 10.0) is None
    assert crop_pixmap(None, 10.0, 10.0) is None


def test_allow_answers_once_and_locks_the_buttons(application):
    card = ConfirmCard()
    answers: list[bool] = []
    card.answered.connect(answers.append)
    card.show_request(prompt())
    try:
        card.allow_button.click()
        card.deny_button.click()

        assert answers == [True]
        assert card.is_answered is True
        assert card.allow_button.isEnabled() is False
    finally:
        card.close()


def test_deny_answers_no(application):
    card = ConfirmCard()
    answers: list[bool] = []
    card.answered.connect(answers.append)
    card.show_request(prompt())
    try:
        card.deny_button.click()

        assert answers == [False]
    finally:
        card.close()


def test_enter_allows_and_escape_denies_when_the_card_has_focus(application):
    card = ConfirmCard()
    card.show()
    answers: list[bool] = []
    card.answered.connect(answers.append)

    try:
        card.show_request(prompt())
        card.setFocus()
        key(card, Qt.Key.Key_Return)
        assert answers == [True]

        card.show_request(prompt())
        card.setFocus()
        key(card, Qt.Key.Key_Escape)
        assert answers == [True, False]
    finally:
        card.close()


def test_the_card_denies_itself_when_nobody_answers(application):
    card = ConfirmCard()
    card.show()
    answers: list[bool] = []
    card.answered.connect(answers.append)
    try:
        card.show_request(prompt(timeout_seconds=0.05))

        deadline = 200
        while not answers and deadline > 0:
            spin(10)
            deadline -= 10

        assert answers == [False]
        assert card.timeout.text() == TIMEOUT_TEXT
    finally:
        card.close()


def test_hiding_the_card_stops_its_timer(application):
    card = ConfirmCard()
    card.show()
    answers: list[bool] = []
    card.answered.connect(answers.append)
    try:
        card.show_request(prompt(timeout_seconds=0.05))
        card.hide_request()

        spin(120)

        assert answers == []
        assert card.isVisible() is False
    finally:
        card.close()


async def test_the_awaitable_form_answers_allow_and_deny(application):
    card = ConfirmCard()
    card.show()
    try:
        allowing = asyncio.ensure_future(card.confirm(prompt()))
        await asyncio.sleep(0)
        card.allow_button.click()
        assert await asyncio.wait_for(allowing, 1.0) is True
        assert card.isVisible() is False  # `confirm()` puts the card away again

        denying = asyncio.ensure_future(card.confirm(prompt()))
        await asyncio.sleep(0)
        card.deny_button.click()
        assert await asyncio.wait_for(denying, 1.0) is False
    finally:
        card.close()


def test_the_card_is_not_a_dialog(application):
    # 04 §4.5: an inline card, never a modal window that would take the keyboard.
    card = ConfirmCard()
    try:
        assert card.windowModality() == Qt.WindowModality.NonModal
        assert isinstance(card.allow_button, QPushButton)
        assert card.focusPolicy() == Qt.FocusPolicy.StrongFocus
    finally:
        card.deleteLater()


# -- The question card (02's `desktop.ask_user`, defect 5) -----------------------------------


def test_the_overlay_carries_a_question_card_that_is_hidden_until_asked(overlay):
    assert isinstance(overlay.ask_card, AskCard)
    assert overlay.ask_card.isHidden() is True
    assert overlay.ask_card.pending is False


def test_the_question_card_shows_the_question_and_send_answers_with_the_text(application):
    card = AskCard()
    answers: list[str] = []
    card.answered.connect(answers.append)
    try:
        card.show_request("Which folder should I use?")

        assert card.isHidden() is False
        assert card.question == "Which folder should I use?"
        assert card.question_label.text() == "Which folder should I use?"
        assert card.send_button.isEnabled() is False  # nothing to send yet
        assert card.cancel_button.isEnabled() is True

        card.answer_input.setText("  Downloads  ")
        assert card.send_button.isEnabled() is True
        card.send_button.click()

        assert answers == ["Downloads"]  # the text, trimmed
        assert card.pending is False
        assert card.answer == "Downloads"
        assert card.send_button.isEnabled() is False  # one answer per question
    finally:
        card.close()


def test_the_question_card_cancel_answers_nothing(application):
    card = AskCard()
    seen: list[bool] = []
    card.cancelled.connect(seen.append)
    try:
        card.show_request("Which folder?")

        card.cancel_button.click()

        assert seen == [False]  # cancelled, not timed out
        assert card.pending is False
        assert card.answer == ""
    finally:
        card.close()


def test_escape_in_the_question_card_cancels(application):
    card = AskCard()
    card.show()
    seen: list[bool] = []
    card.cancelled.connect(seen.append)
    try:
        card.show_request("Which folder?")
        card.setFocus()
        key(card, Qt.Key.Key_Escape)

        assert seen == [False]
    finally:
        card.close()


def test_an_empty_question_card_answer_is_not_sent(application):
    card = AskCard()
    answers: list[str] = []
    card.answered.connect(answers.append)
    try:
        card.show_request("Which folder?")
        card.answer_input.setText("   ")

        card.send()

        assert answers == []
        assert card.pending is True
    finally:
        card.close()


def test_the_question_card_gives_up_when_nobody_answers(application):
    card = AskCard()
    card.show()
    seen: list[bool] = []
    card.cancelled.connect(seen.append)
    try:
        card.show_request("Which folder?", timeout=0.05)

        deadline = 200
        while not seen and deadline > 0:
            spin(10)
            deadline -= 10

        assert seen == [True]  # timed out, not cancelled by hand
        assert card.timeout_label.text() == ASK_TIMEOUT_TEXT
        assert card.pending is False
    finally:
        card.close()


def test_hiding_the_question_card_stops_its_timer(application):
    card = AskCard()
    card.show()
    seen: list[bool] = []
    card.cancelled.connect(seen.append)
    try:
        card.show_request("Which folder?", timeout=0.05)
        card.hide_request()

        spin(120)

        assert seen == []
        assert card.isHidden() is True
    finally:
        card.close()


def test_the_question_card_asks_for_the_keyboard_when_it_is_clicked(overlay):
    overlay.set_state(state(Mode.DRIVING, allow_actions=True, busy=True))
    overlay.ask_card.show_request("Which folder?")

    overlay.ask_card.focus_requested.emit()

    assert bool(overlay.windowFlags() & NO_FOCUS) is False
    overlay.ask_card.hide_request()


async def test_the_awaitable_form_answers_the_question(application):
    card = AskCard()
    card.show()
    try:
        asking = asyncio.ensure_future(card.ask("Which folder?"))
        await asyncio.sleep(0)
        card.answer_input.setText("Downloads")
        card.send_button.click()

        answer = await asyncio.wait_for(asking, 1.0)
        assert isinstance(answer, AskAnswer)
        assert (answer.text, answer.timed_out) == ("Downloads", False)
        assert card.isHidden() is True  # `ask()` puts the card away again
    finally:
        card.close()


async def test_the_awaitable_form_answers_cancel_and_timeout(application):
    card = AskCard()
    card.show()
    try:
        cancelling = asyncio.ensure_future(card.ask("Which folder?"))
        await asyncio.sleep(0)
        card.cancel_button.click()
        cancelled = await asyncio.wait_for(cancelling, 1.0)
        assert (cancelled.text, cancelled.timed_out) == (None, False)

        timing_out = asyncio.ensure_future(card.ask("Which folder?"))
        await asyncio.sleep(0)
        card.auto_cancel()  # what the QTimer does; the timer itself is pinned above
        timed_out = await asyncio.wait_for(timing_out, 1.0)
        assert (timed_out.text, timed_out.timed_out) == (None, True)
    finally:
        card.close()


def test_the_question_card_gives_up_inside_the_servers_action_window(application):
    from biflok_desktop_bee import protocol

    card = AskCard()
    try:
        card.show_request("Which folder?")

        # A longer wait than the server's action window would let the turn time out with the
        # card still up, and the answer would be dropped.
        assert ASK_TIMEOUT_SECONDS < protocol.ACTION_RESULT_TIMEOUT_SECONDS
        assert f"{int(ASK_TIMEOUT_SECONDS)} s" in card.timeout_label.text()
    finally:
        card.close()


def test_stop_takes_an_open_question_card_away(application):
    card = AskCard()
    try:
        card.show_request("Which folder?")
        assert card.isVisible()

        card.dismiss()

        assert not card.isVisible()
    finally:
        card.close()


def test_a_question_brings_a_hidden_overlay_back(overlay, application):
    overlay.minimize()
    application.processEvents()
    assert overlay.isVisible() is False

    overlay.ask_card.show_request("Which folder?")

    assert overlay.isVisible() is True  # a question nobody can see is no question
    overlay.ask_card.hide_request()


def test_a_left_press_on_the_overlay_starts_a_compositor_move(overlay, monkeypatch):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QMouseEvent

    calls = []

    class Handle:
        def startSystemMove(self):
            calls.append(True)
            return True

    monkeypatch.setattr(type(overlay), "windowHandle", lambda self: Handle())
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    overlay.mousePressEvent(event)
    assert calls == [True]
    assert event.isAccepted()


# -- The owner's phone (android-app-plan/04 §4.2) ------------------------------------------


def test_the_phone_chip_and_the_from_your_phone_banner(overlay, application):
    assert overlay.phone_chip.isHidden() and overlay.remote_banner.isHidden()
    overlay.set_phone_connected(True)
    overlay.set_remote_turn(True)
    application.processEvents()
    assert overlay.phone_chip.text() == "Phone connected" and not overlay.phone_chip.isHidden()
    assert overlay.remote_banner.text() == "From your phone"
    assert not overlay.remote_banner.isHidden()
    overlay.set_remote_turn(False)
    overlay.set_phone_connected(False)
    assert overlay.phone_chip.isHidden() and overlay.remote_banner.isHidden()


def test_a_phone_turn_shows_a_hidden_overlay_without_taking_focus(overlay, application):
    overlay.hide()
    overlay.set_remote_turn(True)
    application.processEvents()
    assert overlay.isVisible()
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def test_history_adds_voice_turns_once_and_a_cleared_chat_stays_cleared(overlay):
    from biflok_desktop_bee.history import HistoryEntry

    said = [HistoryEntry(6, "heard", "Turn on the office lamp", "voice"),
            HistoryEntry(6, "home", "The office lamp is on.", "voice")]
    overlay.add_history(said)
    assert overlay._entries == [("heard", "(said aloud) Turn on the office lamp"),
                                ("home", "The office lamp is on.")]
    overlay.add_history(said)
    assert len(overlay._entries) == 2
    overlay.clear_transcript()
    overlay.add_history([*said, HistoryEntry(7, "heard", "Music off", "voice")])
    assert overlay._entries == [("heard", "(said aloud) Music off")]
