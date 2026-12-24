"""DB-21: the notes window (05 §5.4) — every action the plan lists, on a seeded store.

The store is a real `NotesStore` in the test's own temporary directory (`tests/conftest.py`
relocates `BIFLOK_DESKTOP_DATA`), seeded with two sessions: an ended one with three notes and a
summary, and the open one. Everything the plan names is exercised the way the button calls it,
and the two dialogs the plan requires — "this cannot be undone", and the typed word `delete` —
go through the injectable hooks instead of racing a modal loop; the typed dialog itself is also
driven directly, because its guard is the point.

Headless: `QT_QPA_PLATFORM=offscreen` (see desktop-bee-plan/PROGRESS.md).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog
except Exception as error:  # pragma: no cover - depends on the shell, see PROGRESS.md
    pytest.skip(
        f"PySide6 cannot load in this process ({error}); "
        "run the suite with `env -u LD_LIBRARY_PATH QT_QPA_PLATFORM=offscreen`",
        allow_module_level=True,
    )

from biflok_desktop_bee.notes import NotesStore, utc_now
from biflok_desktop_bee.ui.notes_window import (
    ANY_APP_LABEL,
    DELETE_EVERYTHING_WORD,
    NOTES_TITLE,
    NoteRow,
    NotesWindow,
    TypedConfirmDialog,
    format_session_date,
    session_line,
)


@pytest.fixture(scope="module")
def application():
    """The one `QApplication` the widgets need."""
    from biflok_desktop_bee import app as bee_app

    return bee_app.create_application(["biflok-desktop-bee-tests"])


@pytest.fixture
def store(tmp_path):
    """A real note store in the test's own directory, not purged on open."""
    note_store = NotesStore(tmp_path / "notes.db", purge_on_open=False)
    try:
        yield note_store
    finally:
        note_store.close()


@pytest.fixture
def seeded(store):
    """Two sessions: an ended one with three notes and a summary, and the open one."""
    now = utc_now()
    morning = store.start_session(now=now - timedelta(hours=3), title="Morning planning")
    store.add_note(
        "Wrote the ticket list in Kate",
        session_id=morning.id,
        app="org.kde.kate",
        activity="writing",
        at=now - timedelta(hours=2, minutes=55),
    )
    store.add_note(
        "Read the plan in Firefox",
        session_id=morning.id,
        app="firefox",
        activity="reading",
        at=now - timedelta(hours=2, minutes=30),
    )
    store.add_note(
        "Answered mail in KMail",
        session_id=morning.id,
        app="org.kde.kmail2",
        activity="mail",
        at=now - timedelta(hours=2),
    )
    store.set_summary(morning.id, "Planned the desktop ticket.")
    store.end_session(morning.id, now=now - timedelta(hours=1, minutes=50))
    open_session = store.start_session(now=now - timedelta(minutes=40), title="Now")
    store.add_note(
        "Watching the build in Konsole",
        session_id=open_session.id,
        app="org.kde.konsole",
        activity="building",
        at=now - timedelta(minutes=25),
    )
    store.add_note(
        "Skimmed the changelog in Firefox",
        session_id=open_session.id,
        app="firefox",
        activity="reading",
        at=now - timedelta(minutes=5),
    )
    return {
        "store": store,
        "morning": store.get_session(morning.id),
        "open": store.get_session(open_session.id),
    }


class Doubles:
    """The dialogs and hooks the window would otherwise open, recorded instead."""

    def __init__(self) -> None:
        self.questions: list[tuple[str, str]] = []
        self.typed_words: list[str] = []
        self.pauses: list[float | None] = []
        self.resumes = 0
        self.confirm_answer = True
        self.typed_answer = True
        self.save_path: str | None = None
        self.suggested_name: str | None = None

    def confirm(self, title: str, text: str) -> bool:
        self.questions.append((title, text))
        return self.confirm_answer

    def typed_confirm(self, word: str) -> bool:
        self.typed_words.append(word)
        return self.typed_answer

    def ask_save_path(self, suggested: str) -> str | None:
        self.suggested_name = suggested
        return self.save_path

    def on_pause(self, minutes: float | None) -> None:
        self.pauses.append(minutes)

    def on_resume(self) -> None:
        self.resumes += 1


@pytest.fixture
def doubles():
    return Doubles()


@pytest.fixture
def build(application):
    """A factory for shown windows, closed again when the test ends."""
    made: list[NotesWindow] = []

    def factory(note_store, **kwargs) -> NotesWindow:
        window = NotesWindow(note_store, **kwargs)
        window.show_window()
        application.processEvents()
        made.append(window)
        return window

    try:
        yield factory
    finally:
        for window in made:
            window.close()
            window.deleteLater()
        application.processEvents()


@pytest.fixture
def window(build, seeded, doubles):
    """The window over the seeded store, with every dialog recorded."""
    return build(
        seeded["store"],
        on_pause=doubles.on_pause,
        on_resume=doubles.on_resume,
        confirm=doubles.confirm,
        typed_confirm=doubles.typed_confirm,
        ask_save_path=doubles.ask_save_path,
    )


# -- The window itself --------------------------------------------------------------------


def test_the_window_is_titled_and_ready(window):
    assert window.windowTitle() == NOTES_TITLE
    assert window.search.placeholderText().startswith("Search every session")
    assert window.search.text() == ""
    assert window.delete_all_button.text().startswith("Delete everything")


def test_only_note_rows_are_note_rows(window):
    assert window.notes_list.count() == 2
    for index in range(window.notes_list.count()):
        assert isinstance(window.notes_list.itemWidget(window.notes_list.item(index)), NoteRow)


def test_closing_the_notes_window_does_not_quit_the_app(application, store):
    """04 §4.5: the windows live beside the overlay, so closing one ends nothing."""
    fired: list[int] = []

    def record() -> None:
        fired.append(1)

    was_quit_on_close = application.quitOnLastWindowClosed()
    application.setQuitOnLastWindowClosed(False)
    application.lastWindowClosed.connect(record)
    window = NotesWindow(store)
    try:
        assert window.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose) is False
        window.show()
        application.processEvents()
        window.close()
        application.processEvents()
        assert fired == []
    finally:
        application.lastWindowClosed.disconnect(record)
        application.setQuitOnLastWindowClosed(was_quit_on_close)
        window.deleteLater()
        application.processEvents()


# -- The left pane: sessions ---------------------------------------------------------------


def test_the_session_list_shows_title_date_and_note_count(window, seeded):
    sessions = window.sessions_on_screen()
    assert [session.id for session in sessions] == [seeded["open"].id, seeded["morning"].id]
    open_text = window.session_list.item(0).text()
    morning_text = window.session_list.item(1).text()
    assert "Now" in open_text and "2 notes" in open_text
    assert "Morning planning" in morning_text and "3 notes" in morning_text
    assert format_session_date(seeded["morning"]) in morning_text
    assert morning_text == session_line(seeded["morning"])


def test_rename_a_session(window, store, seeded):
    window.select_session(seeded["morning"].id)
    window.begin_rename()
    assert window.rename_edit.isVisible()
    assert window.rename_edit.text() == "Morning planning"
    window.rename_edit.setText("Morning, renamed")
    assert window.apply_rename() is True
    assert store.get_session(seeded["morning"].id).title == "Morning, renamed"
    assert "Morning, renamed" in window.session_list.item(1).text()
    assert window.rename_edit.isVisible() is False
    assert "Renamed to “Morning, renamed”" in window.last_message


def test_a_blank_session_title_is_refused(window, store, seeded):
    window.select_session(seeded["morning"].id)
    window.begin_rename()
    window.rename_edit.setText("   ")
    assert window.apply_rename() is False
    assert store.get_session(seeded["morning"].id).title == "Morning planning"
    assert "could not be renamed" in window.last_message


def test_deleting_a_session_asks_first_saying_it_cannot_be_undone(window, store, seeded, doubles):
    window.select_session(seeded["morning"].id)
    doubles.confirm_answer = False
    assert window.delete_session() is False
    title, question = doubles.questions[-1]
    assert title == "Delete session"
    assert "cannot be undone" in question
    assert "Morning planning" in question
    assert len(store.sessions()) == 2

    doubles.confirm_answer = True
    assert window.delete_session() is True
    assert [session.id for session in store.sessions()] == [seeded["open"].id]
    assert store.notes(seeded["morning"].id) == []
    assert window.session_list.count() == 1
    assert window.last_message == "Deleted a session with 3 notes."


def test_start_new_session_opens_one_and_ends_the_previous(window, store, seeded):
    session = window.start_new_session()
    assert session is not None and session.is_open
    assert session.id != seeded["open"].id
    assert store.current_session().id == session.id
    assert store.get_session(seeded["open"].id).is_open is False
    assert window.session_list.count() == 3
    assert window.selected_session().id == session.id
    assert window.notes_list.count() == 0


# -- The right pane: summary and notes ----------------------------------------------------


def test_the_summary_is_editable_and_saved(window, store, seeded):
    window.select_session(seeded["morning"].id)
    assert window.summary_edit.toPlainText() == "Planned the desktop ticket."
    window.summary_edit.setPlainText("Renamed the sessions and exported one.")
    assert window.save_summary() is True
    stored = store.get_session(seeded["morning"].id)
    assert stored.summary == "Renamed the sessions and exported one."
    assert stored.summary_at is not None
    assert window.summary_status.text() != ""
    assert "Summary saved" in window.last_message


def test_a_note_is_edited_inline(window, store, seeded):
    window.select_session(seeded["open"].id)
    row = window.note_rows()[0]
    row.begin_edit()
    assert row.editing is True
    assert row.editor.toPlainText() == "Watching the build in Konsole"
    row.set_edit_text("Watched the build finish in Konsole")
    assert row.commit_edit() is True
    stored = store.get_note(row.note_id)
    assert stored.text == "Watched the build finish in Konsole"
    assert stored.edited is True
    assert window.displayed_notes()[0].text == "Watched the build finish in Konsole"
    assert row.editing is False


def test_an_empty_note_edit_is_refused(window, store, seeded):
    window.select_session(seeded["open"].id)
    row = window.note_rows()[0]
    note_id = row.note_id
    row.begin_edit()
    row.set_edit_text("   ")
    assert row.commit_edit() is False
    assert store.get_note(note_id).text == "Watching the build in Konsole"
    assert row.error.text() == "A note needs text."


def test_a_note_is_pinned_and_unpinned(window, store, seeded):
    window.select_session(seeded["open"].id)
    row = window.note_rows()[0]
    note_id = row.note_id
    assert row.pin_button.text() == "Pin"
    assert row.pinned_chip.isVisible() is False
    assert row.toggle_pin() is True
    assert store.get_note(note_id).pinned is True
    # The row is rebuilt after a change, so the reloaded one is what the user would see.
    pinned = window.note_rows()[0]
    assert pinned.pin_button.text() == "Unpin"
    assert pinned.pinned_chip.isVisible() is True
    assert pinned.toggle_pin() is True
    assert store.get_note(note_id).pinned is False
    assert window.note_rows()[0].pin_button.text() == "Pin"


def test_a_single_note_is_deleted(window, store, seeded):
    window.select_session(seeded["open"].id)
    row = window.note_rows()[0]
    note_id = row.note_id
    assert row.delete() is True
    assert note_id not in [note.id for note in store.notes(seeded["open"].id)]
    assert len(window.note_rows()) == 1


def test_multiple_notes_are_deleted_in_one_go(window, store, seeded):
    window.select_session(seeded["open"].id)
    rows = window.note_rows()
    assert len(rows) == 2
    for row in rows:
        row.set_checked(True)
    assert window.delete_selected() == 2
    assert store.notes(seeded["open"].id) == []
    assert window.note_rows() == []
    assert window.last_message == "Deleted 2 notes."


def test_the_list_selection_also_counts_for_a_multi_delete(window, store, seeded):
    window.select_session(seeded["open"].id)
    window.notes_list.item(0).setSelected(True)
    assert [row.note.app for row in window.selected_rows()] == ["org.kde.konsole"]
    assert window.delete_selected() == 1
    assert [note.app for note in store.notes(seeded["open"].id)] == ["firefox"]


def test_deleting_with_nothing_selected_deletes_nothing(window, store, seeded):
    window.select_session(seeded["open"].id)
    assert window.delete_selected() == 0
    assert window.last_message == "Nothing is selected."
    assert len(store.notes(seeded["open"].id)) == 2


# -- The top bar: search and filters ------------------------------------------------------


def test_search_finds_notes_in_every_session(window, seeded):
    window.select_session(seeded["open"].id)
    window.search.setText("firefox")
    assert window.searching is True
    hits = window.displayed_notes()
    assert {note.session_id for note in hits} == {seeded["open"].id, seeded["morning"].id}
    assert len(hits) == 2
    assert window.notes_header.text().startswith("2 matches for “firefox”")
    assert "all sessions" in window.notes_header.text()
    assert {row.session_chip.text() for row in window.note_rows()} == {
        "Now",
        "Morning planning",
    }
    window.search.clear()
    assert window.searching is False
    assert len(window.displayed_notes()) == 2
    assert "in this session" in window.notes_header.text()


def test_a_search_that_matches_nothing_says_so(window):
    window.search.setText("zzzznotpresent")
    assert window.displayed_notes() == []
    assert window.notes_header.text().startswith("0 matches")
    assert window.delete_selected_button.isEnabled() is False


def test_clicking_a_session_leaves_the_search_results(window, seeded):
    window.search.setText("firefox")
    assert window.searching is True
    # A click selects the row (currentRowChanged) and then reports it (itemClicked).
    window.session_list.setCurrentRow(1)
    window.session_list.itemClicked.emit(window.session_list.item(1))
    assert window.search.text() == ""
    assert window.selected_session().id == seeded["morning"].id
    assert len(window.displayed_notes()) == 3


def test_the_app_filter_narrows_the_notes(window, seeded):
    window.select_session(seeded["open"].id)
    assert window.app_filter.itemText(0) == ANY_APP_LABEL
    assert window.app_filter.findText("firefox") > 0
    window.app_filter.setCurrentIndex(window.app_filter.findText("firefox"))
    assert [note.app for note in window.displayed_notes()] == ["firefox"]
    assert "app firefox" in window.notes_header.text()
    window.app_filter.setCurrentIndex(0)
    assert len(window.displayed_notes()) == 2


def test_the_activity_filter_narrows_the_notes(window, seeded):
    window.select_session(seeded["morning"].id)
    assert window.activity_filter.findText("mail") > 0
    window.activity_filter.setCurrentIndex(window.activity_filter.findText("mail"))
    assert [note.activity for note in window.displayed_notes()] == ["mail"]
    window.activity_filter.setCurrentIndex(window.activity_filter.findText("reading"))
    assert [note.activity for note in window.displayed_notes()] == ["reading"]


def test_the_filters_apply_to_search_results_too(window):
    window.search.setText("firefox")
    window.app_filter.setCurrentIndex(window.app_filter.findText("firefox"))
    assert len(window.displayed_notes()) == 2
    window.activity_filter.setCurrentIndex(window.activity_filter.findText("reading"))
    assert len(window.displayed_notes()) == 2
    window.activity_filter.setCurrentIndex(window.activity_filter.findText("building"))
    assert window.displayed_notes() == []


# -- The top bar: pause ---------------------------------------------------------------


def test_the_pause_menu_offers_fifteen_minutes_an_hour_and_until_resumed(window, doubles):
    actions = {action.objectName(): action for action in window.pause_menu.actions()}
    assert set(actions) == {"pause_15min", "pause_60min", "pause_resumed", "resumeNotes"}
    actions["pause_15min"].trigger()
    actions["pause_60min"].trigger()
    actions["pause_resumed"].trigger()
    assert doubles.pauses == [15.0, 60.0, None]
    assert window.paused is True
    assert window.pause_label.text() == "Notes paused until you resume them"
    actions["resumeNotes"].trigger()
    assert doubles.resumes == 1
    assert window.paused is False
    assert window.pause_label.text() == ""


def test_the_pause_state_can_be_pushed_in(window):
    window.set_paused(True)
    assert window.paused is True
    assert window.pause_label.text() != ""
    window.set_paused(False)
    assert window.paused is False
    assert window.pause_label.text() == ""


# -- Forget, export and delete everything ---------------------------------------------


def test_forget_last_15_min_drops_only_those_notes(build, store):
    now = utc_now()
    session = store.start_session(now=now - timedelta(hours=1), title="Open")
    recent = store.add_note("Just now", session_id=session.id, at=now - timedelta(minutes=3))
    older = store.add_note("A while ago", session_id=session.id, at=now - timedelta(minutes=50))
    window = build(store)
    assert window.forget_recent() == 1
    assert [note.id for note in store.notes(session.id)] == [older.id]
    assert recent.id not in [note.id for note in store.notes(session.id)]
    assert window.last_message == "Forgot 1 notes from the last 15 minutes."


def test_forget_last_15_min_clears_a_summary_that_covered_them(build, store):
    now = utc_now()
    session = store.start_session(now=now - timedelta(hours=1), title="Open")
    store.add_note("Just now", session_id=session.id, at=now - timedelta(minutes=3))
    store.record_compaction(session.id, "A summary of the recent notes.")
    window = build(store)
    assert store.get_session(session.id).summary != ""
    assert window.forget_recent() == 1
    assert store.get_session(session.id).summary == ""
    assert "summary was cleared" in window.last_message


def test_forget_with_no_open_session_says_so(build, store):
    window = build(store)
    assert window.forget_recent() == 0
    assert "no open session" in window.last_message.lower()


def test_export_writes_the_selected_session_as_markdown(window, seeded, doubles, tmp_path):
    window.select_session(seeded["morning"].id)
    markdown = window.export_markdown()
    assert markdown.startswith("# Morning planning")
    assert "## Summary" in markdown and "Planned the desktop ticket." in markdown
    for text in (
        "Wrote the ticket list in Kate",
        "Read the plan in Firefox",
        "Answered mail in KMail",
    ):
        assert text in markdown
    assert "Skimmed the changelog" not in markdown

    target = tmp_path / "export" / "session.md"
    doubles.save_path = str(target)
    assert window.export_to_file() == str(target)
    assert doubles.suggested_name.startswith("biflok-notes-")
    assert target.read_text(encoding="utf-8") == markdown
    assert target.stat().st_mode & 0o777 == 0o600


def test_a_cancelled_export_writes_nothing(window, seeded, doubles, tmp_path):
    window.select_session(seeded["morning"].id)
    doubles.save_path = None
    assert window.export_to_file() is None
    assert "cancelled" in window.last_message
    assert list(tmp_path.glob("*.md")) == []


def test_export_without_a_session_says_so(build, store):
    window = build(store)
    assert window.export_to_file() is None
    assert "Select a session to export" in window.last_message


def test_delete_everything_needs_the_typed_word(window, store, doubles):
    doubles.typed_answer = False
    assert window.delete_everything() is False
    assert doubles.typed_words == [DELETE_EVERYTHING_WORD]
    assert len(store.sessions()) == 2
    assert len(store.notes()) == 5
    assert window.last_message == "Nothing was deleted."

    doubles.typed_answer = True
    assert window.delete_everything() is True
    assert store.sessions() == []
    assert store.notes() == []
    assert window.session_list.count() == 0
    assert window.note_rows() == []
    assert "Deleted every note" in window.last_message


def test_the_typed_dialog_only_accepts_the_word():
    dialog = TypedConfirmDialog(DELETE_EVERYTHING_WORD)
    try:
        assert dialog.ok_button.isEnabled() is False
        dialog.field.setText("Delete")
        assert dialog.ok_button.isEnabled() is False
        dialog.field.setText("delete now")
        assert dialog.ok_button.isEnabled() is False
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        dialog.field.setText(f"  {DELETE_EVERYTHING_WORD}  ")
        assert dialog.ok_button.isEnabled() is True
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def test_an_accept_without_the_word_is_refused_by_the_dialog_itself():
    dialog = TypedConfirmDialog(DELETE_EVERYTHING_WORD)
    try:
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        dialog.ok_button.click()
        assert dialog.result() != QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


# -- Retention ---------------------------------------------------------------------------


def test_opening_the_window_applies_retention_through_the_stores_purge(application, tmp_path):
    note_store = NotesStore(tmp_path / "retention.db", purge_on_open=False)
    try:
        now = utc_now()
        old = note_store.start_session(now=now - timedelta(days=90), title="Long ago")
        note_store.add_note("An ancient note", session_id=old.id, at=now - timedelta(days=90))
        note_store.end_session(old.id, now=now - timedelta(days=90) + timedelta(minutes=5))
        fresh = note_store.start_session(now=now - timedelta(hours=1), title="Today")
        note_store.add_note("A recent note", session_id=fresh.id, app="firefox")

        window = NotesWindow(note_store, retention_days=30)
        try:
            window.show_window()
            application.processEvents()
            assert [session.id for session in note_store.sessions()] == [fresh.id]
            assert [note.text for note in note_store.notes()] == ["A recent note"]
            assert [session.title for session in window.sessions_on_screen()] == ["Today"]
        finally:
            window.close()
            window.deleteLater()
            application.processEvents()
    finally:
        note_store.close()


def test_retention_zero_keeps_everything(application, tmp_path):
    note_store = NotesStore(tmp_path / "keep.db", purge_on_open=False)
    try:
        now = utc_now()
        old = note_store.start_session(now=now - timedelta(days=400), title="Long ago")
        note_store.add_note("An ancient note", session_id=old.id, at=now - timedelta(days=400))
        note_store.end_session(old.id, now=now - timedelta(days=399))
        window = NotesWindow(note_store)
        try:
            window.retention_days = 0
            window.purge()
            assert len(note_store.sessions()) == 1
        finally:
            window.close()
            window.deleteLater()
            application.processEvents()
    finally:
        note_store.close()


# -- app.py: the tray item, the controller and the two windows ---------------------------


class FakeKeyring:
    """A `keyring` stand-in: a dict, and the three methods `TokenStore` uses."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, value: str) -> None:
        self.data[(service, username)] = value

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


class StubObserver:
    """What `SessionController` calls: DB-19's `Observer`, without a server."""

    def __init__(self) -> None:
        self.pauses = 0
        self.resumes = 0
        self.observe_min_seconds = 20

    def pause(self, minutes=None) -> None:
        self.pauses += 1

    def resume(self) -> None:
        self.resumes += 1

    def observe_now(self) -> None:
        return None

    def note_task_turn(self, request: str, reply: str) -> None:
        return None

    @property
    def paused(self) -> bool:
        return False


def wired(application, store, observer=None):
    """A full wiring over `store` with the two windows connected (what `run()` builds)."""
    from biflok_desktop_bee import app as bee_app
    from biflok_desktop_bee.config import Config
    from biflok_desktop_bee.secrets import TokenStore
    from biflok_desktop_bee.ui.tray import Tray

    wiring = bee_app.build_wiring(
        platform=None,
        config=Config(),
        client=None,
        store=store,
        tray=Tray(),
        observer=observer,
    )
    bee_app.connect_windows(wiring, tokens=TokenStore(FakeKeyring()))
    return wiring


def close_quietly(application, wiring) -> None:
    """Take the windows and the overlay down again after a wiring test."""
    for window in (wiring.notes_window, wiring.settings_window):
        if window is not None:
            window.close()
            window.deleteLater()
    wiring.overlay.close()
    wiring.overlay.deleteLater()
    application.processEvents()


def test_the_tray_notes_item_opens_this_window(application, store):
    """04 §4.5: the tray's Notes… opens the window, not a "coming in DB-21" notice."""
    store.start_session(title="Wired")
    store.add_note("The tray opened me")
    wiring = wired(application, store)
    try:
        assert wiring.notes_window is None
        wiring.tray.notes_requested.emit()
        application.processEvents()
        assert wiring.notes_window is not None
        assert wiring.notes_window.isVisible() is True
        assert [note.text for note in wiring.notes_window.displayed_notes()] == [
            "The tray opened me"
        ]
        assert "DB-21" not in wiring.overlay.transcript_view.toPlainText()
        wiring.notes_window.close()
        application.processEvents()
        wiring.tray.notes_requested.emit()
        application.processEvents()
        assert wiring.notes_window.isVisible() is True
    finally:
        close_quietly(application, wiring)


def test_the_notes_window_pause_reaches_the_controller(application, store):
    store.start_session(title="Paused")
    wiring = wired(application, store)
    try:
        wiring.tray.notes_requested.emit()
        application.processEvents()
        window = wiring.notes_window
        assert window is not None
        window.pause_for(15.0)
        assert wiring.controller.paused is True
        assert window.pause_label.text() == "Notes paused for 15 minutes"
        window.resume_notes()
        assert wiring.controller.paused is False
        window.pause_for(None)
        assert wiring.controller.paused is True
        assert wiring.controller.pause_deadline is None
    finally:
        close_quietly(application, wiring)


def test_the_pause_action_reaches_the_observer(application, store):
    """05 §5.4 "Pause notes" is the observer's pause, through the controller (05 §5.2)."""
    observer = StubObserver()
    wiring = wired(application, store, observer=observer)
    try:
        wiring.tray.notes_requested.emit()
        application.processEvents()
        wiring.notes_window.pause_for(15.0)
        assert observer.pauses == 1
        wiring.notes_window.resume_notes()
        assert observer.resumes == 1
    finally:
        close_quietly(application, wiring)


def test_the_trays_pause_updates_an_open_notes_window(application, store):
    wiring = wired(application, store)
    try:
        wiring.tray.notes_requested.emit()
        application.processEvents()
        assert wiring.notes_window.paused is False
        wiring.tray.pause_requested.emit()
        application.processEvents()
        assert wiring.controller.paused is True
        assert wiring.notes_window.paused is True
        assert wiring.notes_window.pause_label.text() != ""
    finally:
        close_quietly(application, wiring)
