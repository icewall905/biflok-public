"""The notes window: sessions, the summary, the notes, and the top bar (05 §5.4).

The window is the whole local-note management UI of 05 §5.4, laid out as the plan draws it:

======================  =====================================================================
left                    the sessions list (title, date, note count), **Rename…**, **Delete…**
                        (a confirmation that says it cannot be undone) and **Start new session**
right                   the session summary (an editable text area with **Save**) and the notes
                        list: time, app chip and text, with per-note edit / pin / delete and a
                        multi-select delete
top bar                 full-text search across every session, a filter by app and by activity,
                        **Pause notes** (15 minutes / 1 hour / until resumed), **Forget last
                        15 min**, **Export** (Markdown of the selected session) and **Delete
                        everything**, which needs the word `delete` typed to go through
======================  =====================================================================

Every edit goes straight to the local SQLite store (`notes.py`) and nothing is synced to Biflok
(05 §5.4, 06 §6.5): the window has no network code at all. Retention is not re-implemented here
either — opening the window asks the store for its own `purge_if_due`, so 05 §5.4's "purged at
startup and daily" stays one behaviour in one place.

**Testability, and why nothing is modal by default.** Deleting a session asks a question and
deleting everything asks for a typed word, so the two dialogs are injectable: `confirm` and
`typed_confirm` default to the real `QMessageBox` / `TypedConfirmDialog`, and the tests pass a
recording double instead of racing a modal loop. Everything a button does is also a plain method
(`apply_rename()`, `delete_session()`, `delete_selected()`, `export_markdown()`, …), which is
what the tests drive and what a future keyboard shortcut would call.

**Focus and quitting.** Both windows set `Qt.WA_QuitOnClose` off: closing the notes window while
the overlay is hidden must leave Desktop Bee running in the tray (04 §4.5), and Qt only counts
widgets with that attribute when it decides that the last window has closed.

Nothing here logs note text, a search query or an exported path's contents (06 §6.5): the log
lines carry counts and exception types only.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..config import RETENTION_DAYS_DEFAULT
from ..notes import (
    DEFAULT_SEARCH_LIMIT,
    FORGET_MINUTES,
    Note,
    NotesError,
    NotesStore,
    Session,
)
from .tray import format_note_time

log = logging.getLogger(__name__)

#: The window title. 05 §5.4 names the window, not its title; this matches the overlay's style.
NOTES_TITLE = "Desktop Bee — notes"

WINDOW_WIDTH = 940
WINDOW_HEIGHT = 640
SPLIT_AT = 320

#: The word 05 §5.4 requires before "Delete everything" may run.
DELETE_EVERYTHING_WORD = "delete"

#: 05 §5.4's three pause lengths. `None` means "until the user resumes".
PAUSE_CHOICES: tuple[tuple[str, float | None], ...] = (
    ("Pause for 15 minutes", 15.0),
    ("Pause for 1 hour", 60.0),
    ("Pause until resumed", None),
)

#: What the two filter combo boxes say when they filter nothing.
ANY_APP_LABEL = "Any app"
ANY_ACTIVITY_LABEL = "Any activity"

#: How many of the newest notes the app/activity filters are built from. A filter list is a hint,
#: not an inventory: reading the whole database to fill two combo boxes would stall the window on
#: a long-lived store.
FILTER_SAMPLE_NOTES = 500

#: What the Export dialog suggests, and the mode the file is written with: an export is note text.
EXPORT_SUFFIX = ".md"
EXPORT_MODE = 0o600

_STYLE = """
#searchEdit, #renameEdit { padding: 4px 6px; }
#appChip, #sessionChip {
    background-color: #2c3340; color: #dfe5ef; border-radius: 6px;
    padding: 1px 6px; font-size: 10px;
}
#pinnedChip {
    background-color: #f0c46a; color: #2b2313; border-radius: 6px;
    padding: 1px 6px; font-size: 10px;
}
#noteText { font-size: 12px; }
#noteError, #errorLabel { color: #b3261e; font-size: 11px; }
#statusLabel, #summaryStatus { color: #4a5160; font-size: 11px; }
#notesHeader, #sessionsHeader, #summaryHeader { font-weight: 600; }
#deleteAllButton { color: #a02c22; }
#pauseLabel { color: #7a5a12; font-size: 11px; }
#noteRow { border-bottom: 1px solid #e3e6ec; }
"""


# -- Small helpers ---------------------------------------------------------------------------


def format_session_date(session: Session) -> str:
    """A session's start in the user's own clock: `16 Dec 2026 10:02` (05 §5.4 left list)."""
    return session.started.astimezone().strftime("%d %b %Y %H:%M")


def session_line(session: Session) -> str:
    """The two lines of one session list entry: its title, then its date and note count."""
    title = session.title or format_session_date(session)
    notes = "1 note" if session.note_count == 1 else f"{session.note_count} notes"
    return f"{title}\n{format_session_date(session)} · {notes}"


def note_line(note: Note) -> str:
    """A note's label text, one line per stored line, as the user wrote or read it."""
    return note.text


def confirm_with_message_box(title: str, text: str, parent: QWidget | None = None) -> bool:
    """The default confirmation: a warning `QMessageBox` with Yes/No, No preselected."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


class TypedConfirmDialog(QDialog):
    """"Delete everything" asks for a word to be typed (05 §5.4).

    The OK button stays disabled until the field holds the word exactly, so a stray Return or a
    double click cannot destroy anything: the guard is the button's own state, not a check the
    caller could forget.
    """

    def __init__(
        self,
        word: str,
        *,
        title: str = "Delete everything",
        message: str = "",
        detail: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("typedConfirmDialog")
        self.setWindowTitle(title)
        self.setModal(True)
        self.word = word
        self.message_label = QLabel(message, self)
        self.message_label.setWordWrap(True)
        self.detail_label = QLabel(detail, self)
        self.detail_label.setWordWrap(True)
        self.detail_label.setObjectName("noteError")
        self.prompt = QLabel(f"Type {word!r} to confirm:", self)
        self.field = QLineEdit(self)
        self.field.setObjectName("typedConfirmEdit")
        self.field.setPlaceholderText(word)
        self.ok_button = QPushButton(title, self)
        self.ok_button.setObjectName("typedConfirmOk")
        self.ok_button.setEnabled(False)
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.setObjectName("typedConfirmCancel")

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.ok_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.message_label)
        layout.addWidget(self.detail_label)
        layout.addWidget(self.prompt)
        layout.addWidget(self.field)
        layout.addLayout(buttons)

        self.field.textChanged.connect(self._update_ok)
        self.field.returnPressed.connect(self._submit)
        self.ok_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)

    def matches(self) -> bool:
        """Whether the field holds the word, ignoring surrounding whitespace."""
        return self.field.text().strip() == self.word

    def _update_ok(self) -> None:
        self.ok_button.setEnabled(self.matches())

    def _submit(self) -> None:
        """Return in the field is only a confirmation when the word is right."""
        if self.matches():
            self.accept()

    def accept(self) -> None:
        """Accept, but never without the word (a programmatic click is checked too)."""
        if not self.matches():
            return
        super().accept()

    @classmethod
    def ask(
        cls,
        word: str,
        *,
        title: str = "Delete everything",
        message: str = "",
        detail: str = "",
        parent: QWidget | None = None,
    ) -> bool:
        """Show the dialog and report whether the user typed the word."""
        dialog = cls(word, title=title, message=message, detail=detail, parent=parent)
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()


# -- One note ---------------------------------------------------------------------------------


class NoteRow(QFrame):
    """One note in the list: time, app chip, text, and edit / pin / delete (05 §5.4).

    The row owns the three per-note actions so the window does not have to find a button by
    position, and it emits `changed` after a successful store write: the window then reloads,
    which keeps every count, chip and the session list consistent with the database.
    """

    changed = Signal()

    def __init__(
        self,
        note: Note,
        store: NotesStore,
        *,
        session_label: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("noteRow")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.note = note
        self._store = store

        self.select_box = QCheckBox(self)
        self.select_box.setObjectName("noteSelect")
        self.select_box.setToolTip("Select this note for a multi-select delete")
        self.time = QLabel(format_note_time(note.at), self)
        self.time.setObjectName("noteTime")
        self.time.setToolTip(note.at)
        self.app_chip = QLabel(note.app or "", self)
        self.app_chip.setObjectName("appChip")
        self.app_chip.setVisible(bool(note.app))
        self.session_chip = QLabel(session_label or "", self)
        self.session_chip.setObjectName("sessionChip")
        self.session_chip.setVisible(bool(session_label))
        self.pinned_chip = QLabel("pinned", self)
        self.pinned_chip.setObjectName("pinnedChip")
        self.pinned_chip.setVisible(bool(note.pinned))

        self.text = QLabel(note_line(note), self)
        self.text.setObjectName("noteText")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.error = QLabel("", self)
        self.error.setObjectName("noteError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)

        self.activity_chip = QLabel(note.activity or "", self)
        self.activity_chip.setObjectName("appChip")
        self.activity_chip.setVisible(bool(note.activity))

        self.edit_button = QPushButton("Edit", self)
        self.edit_button.setObjectName("editNoteButton")
        self.pin_button = QPushButton("Unpin" if note.pinned else "Pin", self)
        self.pin_button.setObjectName("pinNoteButton")
        self.delete_button = QPushButton("Delete", self)
        self.delete_button.setObjectName("deleteNoteButton")

        self.editor = QPlainTextEdit(self)
        self.editor.setObjectName("noteEditor")
        self.editor.setFixedHeight(64)
        self.editor.setPlainText(note.text)
        self.editor.setVisible(False)
        self.save_edit_button = QPushButton("Save", self)
        self.save_edit_button.setObjectName("saveNoteEditButton")
        self.save_edit_button.setVisible(False)
        self.cancel_edit_button = QPushButton("Cancel", self)
        self.cancel_edit_button.setObjectName("cancelNoteEditButton")
        self.cancel_edit_button.setVisible(False)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        header.addWidget(self.select_box)
        header.addWidget(self.time)
        header.addWidget(self.app_chip)
        header.addWidget(self.activity_chip)
        header.addWidget(self.session_chip)
        header.addWidget(self.pinned_chip)
        header.addStretch(1)
        header.addWidget(self.edit_button)
        header.addWidget(self.pin_button)
        header.addWidget(self.delete_button)

        editing = QHBoxLayout()
        editing.setContentsMargins(0, 0, 0, 0)
        editing.setSpacing(6)
        editing.addWidget(self.save_edit_button)
        editing.addWidget(self.cancel_edit_button)
        editing.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(3)
        layout.addLayout(header)
        layout.addWidget(self.text)
        layout.addWidget(self.editor)
        layout.addLayout(editing)
        layout.addWidget(self.error)

        self.edit_button.clicked.connect(self.begin_edit)
        self.save_edit_button.clicked.connect(self.commit_edit)
        self.cancel_edit_button.clicked.connect(self.cancel_edit)
        self.pin_button.clicked.connect(self.toggle_pin)
        self.delete_button.clicked.connect(self.delete)

    # -- State -------------------------------------------------------------------------

    @property
    def note_id(self) -> int:
        """The database id of the note this row shows."""
        return self.note.id

    @property
    def checked(self) -> bool:
        """Whether this row is ticked for a multi-select delete."""
        return self.select_box.isChecked()

    @property
    def editing(self) -> bool:
        """Whether the inline editor is open."""
        return self.editor.isVisible()

    def set_checked(self, checked: bool) -> None:
        """Tick (or untick) this row's selection box."""
        self.select_box.setChecked(bool(checked))

    def _fail(self, what: str, error: BaseException) -> None:
        """Show a failure inline, and log its type only: note text never reaches the log."""
        log.warning("%s failed (%s)", what, type(error).__name__)
        self.error.setText(f"{what} failed ({type(error).__name__}): {error}")
        self.error.setVisible(True)

    # -- Inline editing ----------------------------------------------------------------

    def begin_edit(self) -> None:
        """Swap the note's text for an editor holding it (05 §5.4 "edit inline")."""
        self.error.setVisible(False)
        self.editor.setPlainText(self.note.text)
        self.editor.setVisible(True)
        self.text.setVisible(False)
        self.save_edit_button.setVisible(True)
        self.cancel_edit_button.setVisible(True)
        self.edit_button.setEnabled(False)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_edit_text(self, text: str) -> None:
        """Put `text` into the inline editor (what typing does, for a script or a test)."""
        self.editor.setPlainText(text)

    def commit_edit(self) -> bool:
        """Store the edited text; an empty note is refused rather than saved."""
        text = self.editor.toPlainText()
        if not text.strip():
            self.error.setText("A note needs text.")
            self.error.setVisible(True)
            return False
        try:
            self.note = self._store.edit_note(self.note.id, text)
        except NotesError as error:
            self._fail("saving the note", error)
            return False
        self.error.setVisible(False)
        self.cancel_edit()
        self.text.setText(note_line(self.note))
        self.changed.emit()
        return True

    def cancel_edit(self) -> None:
        """Close the inline editor and show the stored text again."""
        self.editor.setVisible(False)
        self.text.setVisible(True)
        self.save_edit_button.setVisible(False)
        self.cancel_edit_button.setVisible(False)
        self.edit_button.setEnabled(True)

    # -- Pin and delete ----------------------------------------------------------------

    def toggle_pin(self) -> bool:
        """Pin or unpin the note (05 §5.3 sends pinned notes with every request)."""
        try:
            self.note = self._store.set_pinned(self.note.id, not self.note.pinned)
        except NotesError as error:
            self._fail("pinning the note", error)
            return False
        self.pinned_chip.setVisible(bool(self.note.pinned))
        self.pin_button.setText("Unpin" if self.note.pinned else "Pin")
        self.changed.emit()
        return True

    def delete(self) -> bool:
        """Delete this one note."""
        try:
            removed = self._store.delete_note(self.note.id)
        except NotesError as error:
            self._fail("deleting the note", error)
            return False
        self.changed.emit()
        return removed


# -- The window -------------------------------------------------------------------------------


class NotesWindow(QWidget):
    """05 §5.4's notes window over one `NotesStore`.

    The store is the only collaborator. Pausing is not the window's state to keep, so the two
    pause hooks are callables the app supplies (`on_pause(minutes_or_None)`, `on_resume()`), and
    the same is true of the three dialogs (`confirm`, `typed_confirm`, `ask_save_path`) — see the
    module docstring for why they are injectable.
    """

    def __init__(
        self,
        store: NotesStore,
        *,
        retention_days: int = RETENTION_DAYS_DEFAULT,
        on_pause: Callable[[float | None], None] | None = None,
        on_resume: Callable[[], None] | None = None,
        confirm: Callable[[str, str], bool] | None = None,
        typed_confirm: Callable[[str], bool] | None = None,
        ask_save_path: Callable[[str], str | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("notesWindow")
        self.setWindowTitle(NOTES_TITLE)
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setStyleSheet(_STYLE)
        # Closing the notes window must not count as closing the app's last window (04 §4.5).
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)

        self.store = store
        self.retention_days = int(retention_days)
        self._on_pause = on_pause
        self._on_resume = on_resume
        self._confirm = confirm or (
            lambda title, text: confirm_with_message_box(title, text, self)
        )
        self._typed_confirm = typed_confirm or (
            lambda word: TypedConfirmDialog.ask(
                word,
                message="This deletes every session and every note on this machine.",
                detail="Nothing is kept on Biflok, so nothing can be recovered from there. "
                "This cannot be undone.",
                parent=self,
            )
        )
        self._ask_save_path = ask_save_path or self._ask_save_path_with_dialog
        self._session_id: str | None = None
        self._session_cache: list[Session] = []
        self._loading = False
        self._paused = False
        self._pause_text = ""
        self.last_message = ""
        self._build()
        self.refresh()

    # -- Layout -------------------------------------------------------------------------

    def _build(self) -> None:
        """Build the top bar, the two panes and the status line (05 §5.4)."""
        self.search = QLineEdit(self)
        self.search.setObjectName("searchEdit")
        self.search.setPlaceholderText("Search every session…")
        self.search.setClearButtonEnabled(True)
        self.app_filter = QComboBox(self)
        self.app_filter.setObjectName("appFilter")
        self.activity_filter = QComboBox(self)
        self.activity_filter.setObjectName("activityFilter")

        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(6)
        search_row.addWidget(QLabel("Search", self))
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.app_filter)
        search_row.addWidget(self.activity_filter)

        self.pause_button = QToolButton(self)
        self.pause_button.setObjectName("pauseButton")
        self.pause_button.setText("Pause notes")
        self.pause_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.pause_menu = QMenu(self.pause_button)
        self.pause_button.setMenu(self.pause_menu)
        for label, minutes in PAUSE_CHOICES:
            action = self.pause_menu.addAction(label)
            name = "resumed" if minutes is None else f"{int(minutes)}min"
            action.setObjectName(f"pause_{name}")
            action.setData(minutes)
            action.triggered.connect(lambda *_, value=minutes: self.pause_for(value))
        self.resume_action = self.pause_menu.addAction("Resume notes")
        self.resume_action.setObjectName("resumeNotes")
        self.resume_action.triggered.connect(lambda *_: self.resume_notes())
        self.pause_label = QLabel("", self)
        self.pause_label.setObjectName("pauseLabel")

        self.forget_button = QPushButton("Forget last 15 min", self)
        self.forget_button.setObjectName("forgetButton")
        self.export_button = QPushButton("Export…", self)
        self.export_button.setObjectName("exportButton")
        self.delete_all_button = QPushButton("Delete everything…", self)
        self.delete_all_button.setObjectName("deleteAllButton")

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(6)
        action_row.addWidget(self.pause_button)
        action_row.addWidget(self.pause_label)
        action_row.addWidget(self.forget_button)
        action_row.addWidget(self.export_button)
        action_row.addWidget(self.delete_all_button)
        action_row.addStretch(1)

        top = QVBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addLayout(search_row)
        top.addLayout(action_row)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.addWidget(self._build_sessions())
        splitter.addWidget(self._build_notes())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([SPLIT_AT, WINDOW_WIDTH - SPLIT_AT])
        self.splitter = splitter

        self.status = QLabel("", self)
        self.status.setObjectName("statusLabel")
        self.status.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        layout.addLayout(top)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.status)

        self.search.textChanged.connect(lambda *_: self.refresh_notes())
        self.search.returnPressed.connect(lambda *_: self.refresh_notes())
        self.app_filter.currentIndexChanged.connect(lambda *_: self.refresh_notes())
        self.activity_filter.currentIndexChanged.connect(lambda *_: self.refresh_notes())
        self.forget_button.clicked.connect(lambda *_: self.forget_recent())
        self.export_button.clicked.connect(lambda *_: self.export_to_file())
        self.delete_all_button.clicked.connect(lambda *_: self.delete_everything())

    def _build_sessions(self) -> QWidget:
        """The left pane: the sessions list and the three session actions (05 §5.4)."""
        pane = QWidget(self)
        pane.setObjectName("sessionsPane")
        header = QLabel("Sessions", pane)
        header.setObjectName("sessionsHeader")
        self.session_list = QListWidget(pane)
        self.session_list.setObjectName("sessionList")
        self.session_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.session_list.setAlternatingRowColors(True)

        self.rename_edit = QLineEdit(pane)
        self.rename_edit.setObjectName("renameEdit")
        self.rename_edit.setPlaceholderText("New title")
        self.rename_edit.setVisible(False)
        self.rename_save_button = QPushButton("OK", pane)
        self.rename_save_button.setObjectName("renameSaveButton")
        self.rename_save_button.setVisible(False)
        self.rename_cancel_button = QPushButton("Cancel", pane)
        self.rename_cancel_button.setObjectName("renameCancelButton")
        self.rename_cancel_button.setVisible(False)
        rename_row = QHBoxLayout()
        rename_row.setContentsMargins(0, 0, 0, 0)
        rename_row.setSpacing(4)
        rename_row.addWidget(self.rename_edit, 1)
        rename_row.addWidget(self.rename_save_button)
        rename_row.addWidget(self.rename_cancel_button)

        self.new_session_button = QPushButton("Start new session", pane)
        self.new_session_button.setObjectName("newSessionButton")
        self.rename_button = QPushButton("Rename…", pane)
        self.rename_button.setObjectName("renameButton")
        self.delete_session_button = QPushButton("Delete…", pane)
        self.delete_session_button.setObjectName("deleteSessionButton")
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        buttons.addWidget(self.new_session_button)
        buttons.addWidget(self.rename_button)
        buttons.addWidget(self.delete_session_button)

        layout = QVBoxLayout(pane)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(6)
        layout.addWidget(header)
        layout.addWidget(self.session_list, 1)
        layout.addLayout(rename_row)
        layout.addLayout(buttons)

        self.session_list.currentRowChanged.connect(self._on_session_changed)
        self.session_list.itemClicked.connect(self._on_session_clicked)
        self.new_session_button.clicked.connect(lambda *_: self.start_new_session())
        self.rename_button.clicked.connect(lambda *_: self.begin_rename())
        self.delete_session_button.clicked.connect(lambda *_: self.delete_session())
        self.rename_save_button.clicked.connect(lambda *_: self.apply_rename())
        self.rename_cancel_button.clicked.connect(lambda *_: self.cancel_rename())
        self.rename_edit.returnPressed.connect(lambda *_: self.apply_rename())
        return pane

    def _build_notes(self) -> QWidget:
        """The right pane: summary, then the notes list (05 §5.4)."""
        pane = QWidget(self)
        pane.setObjectName("notesPane")
        summary_header = QLabel("Session summary", pane)
        summary_header.setObjectName("summaryHeader")
        self.summary_edit = QPlainTextEdit(pane)
        self.summary_edit.setObjectName("summaryEdit")
        self.summary_edit.setFixedHeight(88)
        self.summary_edit.setPlaceholderText("What this session was about — Edit and Save.")
        self.save_summary_button = QPushButton("Save summary", pane)
        self.save_summary_button.setObjectName("saveSummaryButton")
        self.summary_status = QLabel("", pane)
        self.summary_status.setObjectName("summaryStatus")
        summary_row = QHBoxLayout()
        summary_row.setContentsMargins(0, 0, 0, 0)
        summary_row.setSpacing(6)
        summary_row.addWidget(self.save_summary_button)
        summary_row.addWidget(self.summary_status, 1)

        self.notes_header = QLabel("Notes", pane)
        self.notes_header.setObjectName("notesHeader")
        self.delete_selected_button = QPushButton("Delete selected", pane)
        self.delete_selected_button.setObjectName("deleteSelectedButton")
        notes_row = QHBoxLayout()
        notes_row.setContentsMargins(0, 0, 0, 0)
        notes_row.setSpacing(6)
        notes_row.addWidget(self.notes_header)
        notes_row.addStretch(1)
        notes_row.addWidget(self.delete_selected_button)

        self.notes_list = QListWidget(pane)
        self.notes_list.setObjectName("notesList")
        self.notes_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.notes_list.setUniformItemSizes(False)

        layout = QVBoxLayout(pane)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(summary_header)
        layout.addWidget(self.summary_edit)
        layout.addLayout(summary_row)
        layout.addLayout(notes_row)
        layout.addWidget(self.notes_list, 1)

        self.save_summary_button.clicked.connect(lambda *_: self.save_summary())
        self.delete_selected_button.clicked.connect(lambda *_: self.delete_selected())
        return pane

    # -- Showing ------------------------------------------------------------------------

    def show_window(self) -> None:
        """Apply retention, reload from the store and show the window (05 §5.4)."""
        self.purge()
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def purge(self) -> None:
        """Run the store's retention check: 05 §5.4's purge, not a second implementation."""
        try:
            self.store.purge_if_due(self.retention_days)
        except NotesError as error:
            log.warning("the retention purge failed (%s)", type(error).__name__)

    # -- Reading the store --------------------------------------------------------------

    def all_sessions(self) -> list[Session]:
        """Every session, newest first, as the store lists them."""
        try:
            return self.store.sessions()
        except NotesError as error:
            log.warning("the sessions could not be listed (%s)", type(error).__name__)
            return []

    def sessions_on_screen(self) -> list[Session]:
        """The sessions in the left list, in the order they are shown."""
        result: list[Session] = []
        for row in range(self.session_list.count()):
            session_id = self.session_list.item(row).data(Qt.ItemDataRole.UserRole)
            for session in self._session_cache:
                if session.id == session_id:
                    result.append(session)
                    break
        return result

    def selected_session(self) -> Session | None:
        """The session the right pane shows, read fresh from the store, or None."""
        if self._session_id is None:
            return None
        try:
            return self.store.get_session(self._session_id)
        except NotesError:
            return None

    def note_rows(self) -> list[NoteRow]:
        """The note rows on screen, top to bottom (what the tests and a shortcut drive)."""
        rows = []
        for index in range(self.notes_list.count()):
            widget = self.notes_list.itemWidget(self.notes_list.item(index))
            if isinstance(widget, NoteRow):
                rows.append(widget)
        return rows

    def displayed_notes(self) -> list[Note]:
        """The notes on screen, in order."""
        return [row.note for row in self.note_rows()]

    def current_app(self) -> str | None:
        """The app filter's value, or None for "any app"."""
        return None if self.app_filter.currentIndex() <= 0 else self.app_filter.currentText()

    def current_activity(self) -> str | None:
        """The activity filter's value, or None for "any activity"."""
        return (
            None
            if self.activity_filter.currentIndex() <= 0
            else self.activity_filter.currentText()
        )

    def search_query(self) -> str:
        """The text in the search box, stripped."""
        return self.search.text().strip()

    @property
    def searching(self) -> bool:
        """Whether the notes list is showing full-text matches instead of one session."""
        return bool(self.search_query())

    # -- Reloading ----------------------------------------------------------------------

    def refresh(self) -> None:
        """Reload the filters, the session list, the summary and the notes."""
        self._reload_filter_options()
        self._reload_sessions()
        self._reload_summary()
        self.refresh_notes()

    def _reload_filter_options(self) -> None:
        """Fill the two filter boxes with the apps and activities the newest notes carry."""
        try:
            sample = self.store.notes(limit=FILTER_SAMPLE_NOTES, newest_first=True)
        except NotesError:
            sample = []
        apps = sorted({note.app for note in sample if note.app})
        activities = sorted({note.activity for note in sample if note.activity})
        self._fill_combo(self.app_filter, ANY_APP_LABEL, apps)
        self._fill_combo(self.activity_filter, ANY_ACTIVITY_LABEL, activities)

    def _fill_combo(self, combo: QComboBox, any_label: str, values: list[str]) -> None:
        """Replace a combo box's entries, keeping the user's choice when it still exists."""
        chosen = combo.currentText() if combo.count() else any_label
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem(any_label)
            combo.addItems(values)
            index = combo.findText(chosen)
            combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            combo.blockSignals(False)

    def _reload_sessions(self) -> None:
        """Rebuild the sessions list, keeping (or falling back from) the selection."""
        previous = self._session_id
        self._session_cache = self.all_sessions()
        self._loading = True
        try:
            self.session_list.clear()
            for session in self._session_cache:
                item = QListWidgetItem(session_line(session))
                item.setData(Qt.ItemDataRole.UserRole, session.id)
                item.setSizeHint(QSize(0, 40))
                item.setToolTip(f"{session.title}\nstarted {format_session_date(session)}")
                self.session_list.addItem(item)
            self._select_session_id(previous)
        finally:
            self._loading = False

    def _select_session_id(self, session_id: str | None) -> None:
        """Select one session by id, or the first one when the wanted id is gone."""
        index = -1
        for row in range(self.session_list.count()):
            if self.session_list.item(row).data(Qt.ItemDataRole.UserRole) == session_id:
                index = row
                break
        if index < 0 and self.session_list.count():
            index = 0
        self.session_list.setCurrentRow(index)
        item = self.session_list.item(index) if index >= 0 else None
        self._session_id = None if item is None else item.data(Qt.ItemDataRole.UserRole)

    def select_session(self, session_id: str | None) -> None:
        """Show `session_id` in the right pane."""
        self._select_session_id(session_id)
        self._reload_summary()
        self.refresh_notes()

    def _reload_summary(self) -> None:
        """Put the selected session's summary in the editor."""
        session = self.selected_session()
        has_session = session is not None
        self.summary_edit.setEnabled(has_session)
        self.save_summary_button.setEnabled(has_session)
        self.summary_edit.setPlainText("" if session is None else session.summary)
        self.summary_status.setText(
            "" if session is None or not session.summary_at
            else f"saved {format_note_time(session.summary_at)}"
        )

    def refresh_notes(self) -> None:
        """Reload the notes list: search matches, or the selected session with its filters."""
        app = self.current_app()
        activity = self.current_activity()
        query = self.search_query()
        session = self.selected_session()
        titles = {candidate.id: candidate.title for candidate in self._session_cache}
        notes: list[Note] = []
        try:
            if query:
                notes = self.store.search(
                    query,
                    app=app,
                    activity=activity,
                    limit=DEFAULT_SEARCH_LIMIT,
                )
            elif session is not None:
                notes = self.store.notes(session.id, app=app, activity=activity)
        except NotesError as error:
            log.warning("the notes could not be listed (%s)", type(error).__name__)
            self._say(f"The notes could not be read ({type(error).__name__}): {error}")
        self._fill_notes(notes, show_session=bool(query), titles=titles)
        self.notes_header.setText(self._notes_header_text(len(notes), session, query))
        self.delete_selected_button.setEnabled(bool(notes))

    def _fill_notes(
        self, notes: list[Note], *, show_session: bool, titles: dict[str, str]
    ) -> None:
        """Replace the notes list with one `NoteRow` per note."""
        self._clear_notes()
        for note in notes:
            label = titles.get(note.session_id, "") if show_session else None
            row = NoteRow(note, self.store, session_label=label or None)
            row.changed.connect(self.refresh)
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            self.notes_list.addItem(item)
            self.notes_list.setItemWidget(item, row)
            row.adjustSize()
            item.setSizeHint(row.sizeHint())

    def _clear_notes(self) -> None:
        """Drop the rows, destroying their widgets after the current signal has unwound.

        A row emits `changed` from inside one of its own methods (pin, delete, save), and that
        signal reloads this list; `deleteLater` (instead of `clear()`, which deletes the widgets
        at once) keeps the emitting widget alive until the event loop comes back.
        """
        while self.notes_list.count():
            item = self.notes_list.item(0)
            widget = self.notes_list.itemWidget(item)
            self.notes_list.takeItem(0)
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _notes_header_text(self, count: int, session: Session | None, query: str) -> str:
        """The label above the notes: how many, and of what."""
        filters = [
            label
            for label in (
                None if self.current_app() is None else f"app {self.current_app()}",
                None
                if self.current_activity() is None
                else f"activity {self.current_activity()}",
            )
            if label
        ]
        suffix = f" ({', '.join(filters)})" if filters else ""
        if query:
            return f"{count} match{'es' if count != 1 else ''} for “{query}” in all sessions{suffix}"
        if session is None:
            return f"No session selected{suffix}"
        return f"{count} note{'s' if count != 1 else ''} in this session{suffix}"

    # -- Session actions ----------------------------------------------------------------

    def _on_session_changed(self, row: int) -> None:
        """The selected session changed: reload the summary and the notes."""
        if self._loading or row < 0:
            return
        item = self.session_list.item(row)
        self._session_id = None if item is None else item.data(Qt.ItemDataRole.UserRole)
        self._reload_summary()
        self.refresh_notes()

    def _on_session_clicked(self, item: QListWidgetItem) -> None:
        """A click on a session leaves the search results behind, as the user expects."""
        if item is not None and self.searching:
            self.search.clear()

    def start_new_session(self) -> Session | None:
        """"Start new session": open one now, ending whichever session was open (05 §5.1)."""
        try:
            session = self.store.start_session()
        except NotesError as error:
            log.warning("a new session could not be started (%s)", type(error).__name__)
            self._say(f"A new session could not be started ({type(error).__name__}): {error}")
            return None
        self.search.clear()
        self.refresh()
        self.select_session(session.id)
        self._say(f"Started “{session.title}”.")
        return session

    def begin_rename(self) -> None:
        """Show the title editor for the selected session."""
        session = self.selected_session()
        if session is None:
            self._say("Select a session to rename.")
            return
        self.rename_edit.setText(session.title)
        for widget in (
            self.rename_edit,
            self.rename_save_button,
            self.rename_cancel_button,
        ):
            widget.setVisible(True)
        self.rename_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.rename_edit.selectAll()

    def apply_rename(self) -> bool:
        """Store the title in the editor; an empty title is refused by the store."""
        session = self.selected_session()
        if session is None:
            self._say("Select a session to rename.")
            return False
        title = self.rename_edit.text()
        try:
            renamed = self.store.rename_session(session.id, title)
        except (ValueError, NotesError) as error:
            self._say(f"The session could not be renamed: {error}")
            return False
        self.cancel_rename()
        self._session_id = renamed.id
        self.refresh()
        self._say(f"Renamed to “{renamed.title}”.")
        return True

    def cancel_rename(self) -> None:
        """Close the title editor without saving."""
        for widget in (
            self.rename_edit,
            self.rename_save_button,
            self.rename_cancel_button,
        ):
            widget.setVisible(False)

    def delete_session(self) -> bool:
        """Delete the selected session and its notes, after a confirmation (05 §5.4)."""
        session = self.selected_session()
        if session is None:
            self._say("Select a session to delete.")
            return False
        notes = "1 note" if session.note_count == 1 else f"{session.note_count} notes"
        question = (
            f"Delete the session “{session.title}” and its {notes}?\n\n"
            "This cannot be undone."
        )
        if not self._confirm("Delete session", question):
            self._say("The session was not deleted.")
            return False
        try:
            removed = self.store.delete_session(session.id)
        except NotesError as error:
            log.warning("the session could not be deleted (%s)", type(error).__name__)
            self._say(f"The session could not be deleted ({type(error).__name__}).")
            return False
        self._session_id = None
        self.refresh()
        self._say(f"Deleted a session with {removed.notes} notes.")
        return True

    # -- Summary ------------------------------------------------------------------------

    def save_summary(self) -> bool:
        """Store the summary the user edited (05 §5.4 "summary (editable text area, Save)")."""
        session = self.selected_session()
        if session is None:
            self._say("Select a session to summarise.")
            return False
        try:
            updated = self.store.set_summary(session.id, self.summary_edit.toPlainText())
        except NotesError as error:
            log.warning("the summary could not be saved (%s)", type(error).__name__)
            self._say(f"The summary could not be saved ({type(error).__name__}): {error}")
            return False
        self.summary_status.setText("saved just now")
        self._say(f"Summary saved for “{updated.title}”.")
        return True

    # -- Note actions -------------------------------------------------------------------

    def selected_rows(self) -> list[NoteRow]:
        """The rows ticked or selected in the list — the multi-select of 05 §5.4."""
        chosen: list[NoteRow] = []
        selected = list(self.notes_list.selectedItems())
        for index in range(self.notes_list.count()):
            item = self.notes_list.item(index)
            widget = self.notes_list.itemWidget(item)
            if not isinstance(widget, NoteRow):
                continue
            if widget.checked or any(item is other for other in selected):
                chosen.append(widget)
        return chosen

    def delete_selected(self) -> int:
        """Delete every ticked or selected note in one transaction."""
        rows = self.selected_rows()
        if not rows:
            self._say("Nothing is selected.")
            return 0
        try:
            removed = self.store.delete_notes([row.note_id for row in rows])
        except NotesError as error:
            log.warning("the notes could not be deleted (%s)", type(error).__name__)
            self._say(f"The notes could not be deleted ({type(error).__name__}): {error}")
            return 0
        self.refresh()
        self._say(f"Deleted {'1 note' if removed == 1 else f'{removed} notes'}.")
        return removed

    # -- Pause --------------------------------------------------------------------------

    def pause_for(self, minutes: float | None) -> None:
        """"Pause notes" for `minutes`, or until resumed when it is None (05 §5.4)."""
        if self._on_pause is not None:
            self._on_pause(minutes)
        self._paused = True
        self._pause_text = (
            "Notes paused until you resume them"
            if minutes is None
            else f"Notes paused for {_duration(minutes)}"
        )
        self.pause_label.setText(self._pause_text)
        self._say(self._pause_text + ".")
        log.info("notes paused (%s)", "until resumed" if minutes is None else "timed")

    def resume_notes(self) -> None:
        """Undo a pause."""
        if self._on_resume is not None:
            self._on_resume()
        self._paused = False
        self._pause_text = ""
        self.pause_label.setText("")
        self._say("Notes are running again.")

    def set_paused(self, paused: bool, text: str | None = None) -> None:
        """Reflect the observer's pause state without changing it (what the app calls)."""
        self._paused = bool(paused)
        self._pause_text = (text or "Notes are paused") if paused else ""
        self.pause_label.setText(self._pause_text)

    @property
    def paused(self) -> bool:
        """Whether this window is showing a paused state."""
        return self._paused

    # -- Forget, export and delete everything -------------------------------------------

    def forget_recent(self) -> int:
        """"Forget last 15 min": drop those notes and, if needed, the summary (05 §5.4).

        `NotesStore.forget_recent` owns the rule: when a forgotten note had already been folded
        into the summary it clears the summary and unfolds the rest, so the next compaction
        rebuilds it from what is left.
        """
        session = self.store.current_session()
        if session is None:
            self._say("There is no open session to forget notes from.")
            return 0
        had_summary = bool(session.summary.strip())
        try:
            removed = self.store.forget_recent(minutes=FORGET_MINUTES)
        except NotesError as error:
            log.warning("the recent notes could not be forgotten (%s)", type(error).__name__)
            self._say(f"The recent notes could not be forgotten ({type(error).__name__}).")
            return 0
        self.refresh()
        summary_left = self.selected_session()
        cleared = removed and had_summary and (
            summary_left is None or not summary_left.summary.strip()
        )
        if cleared:
            self._say(
                f"Forgot {removed} notes from the last {FORGET_MINUTES} minutes; the summary was "
                "cleared and will be rebuilt from what is left."
            )
        elif removed:
            self._say(f"Forgot {removed} notes from the last {FORGET_MINUTES} minutes.")
        else:
            self._say(f"There were no notes in the last {FORGET_MINUTES} minutes.")
        log.info("forgot %s recent notes", removed)
        return removed

    def export_markdown(self) -> str:
        """The selected session as Markdown (05 §5.4 "Export"), raising `NotesError`."""
        session = self.selected_session()
        if session is None:
            raise NotesError("select a session to export")
        return self.store.export_session_markdown(session.id)

    def export_to_file(self) -> str | None:
        """Ask where to save, then write the selected session's Markdown there."""
        session = self.selected_session()
        if session is None:
            self._say("Select a session to export.")
            return None
        try:
            markdown = self.export_markdown()
        except NotesError as error:
            self._say(f"The session could not be exported ({type(error).__name__}): {error}")
            return None
        suggested = f"biflok-notes-{session.started_at[:10]}{EXPORT_SUFFIX}"
        path = self._ask_save_path(suggested)
        if not path:
            self._say("The export was cancelled.")
            return None
        target = Path(path).expanduser()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(markdown, encoding="utf-8")
            os.chmod(target, EXPORT_MODE)
        except OSError as error:
            log.warning("the export could not be written (%s)", type(error).__name__)
            self._say(f"The export could not be written ({type(error).__name__}).")
            return None
        self._say(f"Exported {len(markdown.splitlines())} lines to {str(target)}.")
        log.info("exported one session to Markdown")
        return str(target)

    def _ask_save_path_with_dialog(self, suggested: str) -> str | None:
        """The default save dialog, offering the Markdown file name."""
        path, _ = QFileDialog.getSaveFileName(
            self, "Export session", str(Path.home() / suggested), "Markdown (*.md);;All files (*)"
        )
        return path or None

    def delete_everything(self) -> bool:
        """"Delete everything", only after the word `delete` is typed (05 §5.4)."""
        if not self._typed_confirm(DELETE_EVERYTHING_WORD):
            self._say("Nothing was deleted.")
            return False
        try:
            removed = self.store.delete_everything()
        except NotesError as error:
            log.warning("nothing could be deleted (%s)", type(error).__name__)
            self._say(f"Nothing could be deleted ({type(error).__name__}): {error}")
            return False
        self._session_id = None
        self.search.clear()
        self.refresh()
        self._say(
            f"Deleted every note ({removed.notes} notes in {removed.sessions} sessions)."
        )
        return True

    # -- Odds and ends ------------------------------------------------------------------

    def _say(self, message: str) -> None:
        """Put a sentence in the status line, and keep it for a caller that asks."""
        self.last_message = message
        self.status.setText(message)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        """Closing the window only hides it: it is the app's, and it reopens (04 §4.5)."""
        event.accept()


def _duration(minutes: float) -> str:
    """A pause length in words: `15 minutes`, `1 hour`, `90 minutes`."""
    if minutes == 60:
        return "1 hour"
    if minutes == 1:
        return "1 minute"
    return f"{minutes:g} minutes"


__all__ = [
    "ANY_ACTIVITY_LABEL",
    "ANY_APP_LABEL",
    "DELETE_EVERYTHING_WORD",
    "EXPORT_MODE",
    "EXPORT_SUFFIX",
    "FILTER_SAMPLE_NOTES",
    "NOTES_TITLE",
    "PAUSE_CHOICES",
    "NoteRow",
    "NotesWindow",
    "TypedConfirmDialog",
    "confirm_with_message_box",
    "format_session_date",
    "note_line",
    "session_line",
]
