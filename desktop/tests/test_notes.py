"""The local note store (05 §5.1, §5.4): schema, migrations, and every operation the UI needs."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import stat
from datetime import datetime, timedelta, timezone

import pytest

from biflok_desktop_bee import notes
from biflok_desktop_bee.config import data_path
from biflok_desktop_bee.notes import NotesStore

#: A fixed moment, so every timestamp in these tests is predictable.
BASE = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)

ISO_UTC = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"

#: The plan's columns, in order (05 §5.1).
SESSION_COLUMNS = ["id", "started_at", "ended_at", "title", "summary", "summary_at"]
NOTE_COLUMNS = [
    "id",
    "session_id",
    "at",
    "text",
    "app",
    "activity",
    "importance",
    "tags",
    "source",
    "pinned",
    "edited",
    "folded",
]


def minutes(count: int) -> datetime:
    return BASE + timedelta(minutes=count)


@pytest.fixture
def store(tmp_path):
    """An empty store of its own; no startup purge, so the tests decide when retention runs."""
    with NotesStore(tmp_path / "notes.db", purge_on_open=False) as opened:
        yield opened


def raw(path, sql, params=()):
    """Run one statement on a plain connection, outside the store (to read or sabotage it)."""
    connection = sqlite3.connect(str(path))
    try:
        rows = connection.execute(sql, params).fetchall()
        connection.commit()
        return rows
    finally:
        connection.close()


# -- Schema, migrations and the file on disk -------------------------------------------------


def test_the_database_lives_in_the_data_directory_with_the_planned_schema():
    with NotesStore(purge_on_open=False) as store:
        assert store.path == data_path(notes.NOTES_DB_FILE_NAME)
        assert store.schema_version == notes.SCHEMA_VERSION == 2
        assert stat.S_IMODE(os.stat(store.path.parent).st_mode) == 0o700

        tables = {
            row[0]
            for row in raw(
                store.path, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        }
        assert {"sessions", "notes", "notes_fts", "meta"} <= tables
        triggers = {
            row[0]
            for row in raw(store.path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
        assert {"notes_ai", "notes_ad", "notes_au"} <= triggers

        sessions_columns = [
            row[1] for row in raw(store.path, "PRAGMA table_info(sessions)")
        ]
        notes_columns = [row[1] for row in raw(store.path, "PRAGMA table_info(notes)")]
        assert sessions_columns == SESSION_COLUMNS
        assert notes_columns == NOTE_COLUMNS

        # The NOT NULL columns 05 §5.1 spells out.
        not_null = {
            row[1]: row[3] for row in raw(store.path, "PRAGMA table_info(notes)")
        }
        for column in ("session_id", "at", "text", "source", "pinned", "edited", "folded"):
            assert not_null[column] == 1, column

        assert raw(store.path, "SELECT value FROM meta WHERE key = 'schema_version'") == [
            ("2",)
        ]


def test_the_notes_table_carries_the_source_check_and_an_external_content_search_index(store):
    rows = {
        row[0]: " ".join(row[1].split())
        for row in raw(
            store.path, "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        )
    }
    assert "CHECK (source IN ('observer','task','user'))" in rows["notes"]
    assert "content='notes'" in rows["notes_fts"]
    assert "content_rowid='id'" in rows["notes_fts"]

    # And the database itself enforces it, not only this module.
    store.start_session(now=BASE)
    with pytest.raises(sqlite3.IntegrityError):
        raw(
            store.path,
            "INSERT INTO notes (session_id, at, text, source) "
            "SELECT id, '2026-12-16T10:00:00Z', 'x', 'bogus' FROM sessions",
        )


def test_the_database_file_is_mode_600_and_so_are_its_wal_sidecars(tmp_path):
    path = tmp_path / "private" / "notes.db"
    with NotesStore(path, purge_on_open=False) as store:
        session = store.start_session(now=BASE)
        store.add_note("a note", session_id=session.id, at=BASE)

        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        for suffix in ("-wal", "-shm"):
            sidecar = str(path) + suffix
            assert os.path.exists(sidecar), f"{sidecar} should exist while the store is open"
            assert stat.S_IMODE(os.stat(sidecar).st_mode) == 0o600, suffix
        # The directory the store made for itself is private too.
        assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700


def test_the_database_runs_in_wal_mode(store):
    assert raw(store.path, "PRAGMA journal_mode") == [("wal",)]
    with store:
        session = store.start_session(now=BASE)
        store.add_note("a note", session_id=session.id, at=BASE)
        # A second reader sees the WAL journal mode the file itself carries.
        assert raw(store.path, "PRAGMA journal_mode") == [("wal",)]
        assert os.path.exists(str(store.path) + "-wal")


def test_a_database_at_an_older_schema_version_is_upgraded_in_place_and_reindexed(tmp_path):
    path = tmp_path / "old" / "notes.db"
    path.parent.mkdir()
    connection = sqlite3.connect(str(path))
    try:
        assert notes.migrate(connection, target=1) == 1
        assert notes.schema_version(connection) == 1
        # Version 1 has no search index yet: that is what step 2 adds.
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'notes_fts'"
            ).fetchone()
            is None
        )
        connection.execute(
            "INSERT INTO sessions (id, started_at, title) VALUES ('s-old', ?, 'Old')",
            ("2026-12-16T09:00:00Z",),
        )
        connection.execute(
            "INSERT INTO notes (session_id, at, text, app, source) "
            "VALUES ('s-old', '2026-12-16T09:00:01Z', 'paid the hosting invoice', 'firefox', "
            "'observer')"
        )
        connection.commit()
    finally:
        connection.close()

    with NotesStore(path, purge_on_open=False) as store:
        assert store.schema_version == notes.SCHEMA_VERSION
        assert [session.title for session in store.sessions()] == ["Old"]
        # The note survived, and the upgrade rebuilt the index over notes written before it.
        assert [note.text for note in store.search("invoice")] == ["paid the hosting invoice"]
        assert store.notes("s-old")[0].app == "firefox"


def test_a_database_from_a_newer_build_is_refused(tmp_path):
    path = tmp_path / "notes.db"
    NotesStore(path, purge_on_open=False).close()
    raw(path, "UPDATE meta SET value = ? WHERE key = 'schema_version'", ("99",))

    with pytest.raises(notes.SchemaVersionError):
        NotesStore(path, purge_on_open=False)


def test_closing_and_reopening_keeps_everything(tmp_path):
    path = tmp_path / "notes.db"
    with NotesStore(path, purge_on_open=False) as store:
        session = store.start_session(now=BASE, title="Kept")
        store.add_note("first", session_id=session.id, at=BASE, pinned=True)
        store.add_note("second", session_id=session.id, at=minutes(1))
        store.set_summary(session.id, "A summary", now=minutes(1))

    with NotesStore(path, purge_on_open=False) as store:
        assert [session.title for session in store.sessions()] == ["Kept"]
        assert [note.text for note in store.notes(session.id)] == ["first", "second"]
        assert [note.text for note in store.pinned_notes()] == ["first"]
        assert store.get_session(session.id).summary == "A summary"
        assert [note.text for note in store.search("second")] == ["second"]


def test_no_operation_puts_note_text_in_the_log(store, caplog):
    """06 §6.5: note text and titles stay out of the log, at every level."""
    caplog.set_level(logging.DEBUG)
    session = store.start_session(now=BASE, title="SECRET-TITLE")
    note = store.add_note("SECRET-NOTE-TEXT", session_id=session.id, at=BASE)
    store.edit_note(note.id, "SECRET-EDITED-TEXT")
    store.set_pinned(note.id)
    store.record_compaction(session.id, "SECRET-SUMMARY", now=minutes(1))
    store.search("SECRET")
    store.export_session_markdown(session.id)
    store.forget_recent(now=minutes(2))
    store.purge(30, now=minutes(3))
    store.delete_everything()

    logged = [record.getMessage() for record in caplog.records]
    assert logged, "the store logged nothing, so this test would prove nothing"
    assert any("deleted every note" in message for message in logged)
    for secret in ("SECRET-TITLE", "SECRET-NOTE-TEXT", "SECRET-EDITED-TEXT", "SECRET-SUMMARY"):
        assert all(secret not in message for message in logged)


def test_a_closed_store_refuses_further_use(tmp_path):
    store = NotesStore(tmp_path / "notes.db", purge_on_open=False)
    store.close()
    store.close()  # closing twice is fine
    with pytest.raises(notes.NotesError):
        store.current_session()


# -- Sessions --------------------------------------------------------------------------------


def test_a_session_gets_a_title_from_its_start_and_can_be_renamed(store):
    session = store.start_session(now=BASE)
    assert session.title == "Session 2026-12-16 10:00"
    assert session.is_open
    assert session.ended_at is None

    renamed = store.rename_session(session.id, "  Invoice   work ")
    assert renamed.title == "Invoice work"
    assert store.get_session(session.id).title == "Invoice work"

    with pytest.raises(ValueError):
        store.rename_session(session.id, "   ")
    with pytest.raises(notes.SessionNotFound):
        store.rename_session("nope", "Title")


def test_starting_a_session_ends_the_open_one_so_only_one_is_open(store):
    first = store.start_session(now=BASE, title="first")
    second = store.start_session(now=minutes(30), title="second")

    assert store.current_session() == second
    assert store.get_session(first.id).ended_at == "2026-12-16T10:30:00Z"
    assert [session.title for session in store.sessions()] == ["second", "first"]
    assert store.previous_session(second.id) == store.get_session(first.id)


def test_ending_a_session_records_the_time_and_is_idempotent(store):
    session = store.start_session(now=BASE)

    assert store.end_session(now=minutes(20)) is True
    assert store.get_session(session.id).ended_at == "2026-12-16T10:20:00Z"
    assert store.current_session() is None
    assert store.end_session(now=minutes(21)) is False
    assert store.get_session(session.id).ended_at == "2026-12-16T10:20:00Z"

    other = store.start_session(now=minutes(40))
    assert store.end_session(other.id, now=minutes(45)) is True
    with pytest.raises(notes.SessionNotFound):
        store.end_session("nope", now=minutes(45))


def test_the_session_list_carries_note_counts_and_pages(store):
    first = store.start_session(now=BASE, title="first")
    store.add_note("one", session_id=first.id, at=BASE)
    store.add_note("two", session_id=first.id, at=minutes(1))
    second = store.start_session(now=minutes(10), title="second")

    listing = store.sessions()
    assert [(session.title, session.note_count) for session in listing] == [
        ("second", 0),
        ("first", 2),
    ]
    assert [session.title for session in store.sessions(limit=1)] == ["second"]

    # A note without an explicit session lands in the open one.
    assert store.add_note("three", at=minutes(11)).session_id == second.id


def test_deleting_a_session_takes_its_notes_and_search_entries_with_it(store):
    kept = store.start_session(now=BASE, title="kept")
    store.add_note("hosting invoice", session_id=kept.id, at=BASE)
    doomed = store.start_session(now=minutes(10), title="doomed")
    store.add_note("hosting invoice", session_id=doomed.id, at=minutes(11))

    assert store.delete_session(doomed.id) == notes.Removed(sessions=1, notes=1)
    assert [session.title for session in store.sessions()] == ["kept"]
    assert [note.session_id for note in store.notes()] == [kept.id]
    assert [note.session_id for note in store.search("hosting")] == [kept.id]
    with pytest.raises(notes.SessionNotFound):
        store.delete_session(doomed.id)


# -- Notes -----------------------------------------------------------------------------------


def test_a_note_keeps_its_source_app_tags_and_importance(store):
    session = store.start_session(now=BASE)
    note = store.add_note(
        "Wrote the invoice for the hosting",
        session_id=session.id,
        app="kate",
        activity="coding",
        importance=2,
        tags=["work", "billing"],
        source=notes.SOURCE_TASK,
        at=BASE,
    )

    assert note.id > 0
    assert (note.session_id, note.text, note.app, note.activity) == (
        session.id,
        "Wrote the invoice for the hosting",
        "kate",
        "coding",
    )
    assert (note.importance, note.tags, note.source) == (2, ("work", "billing"), "task")
    assert (note.pinned, note.edited, note.folded) == (False, False, False)
    assert store.get_note(note.id) == note


def test_a_note_needs_text_a_known_source_and_an_open_session(store):
    with pytest.raises(notes.SessionNotFound):
        store.add_note("nowhere to go")
    session = store.start_session(now=BASE)
    for bad_source in ("bogus", ""):
        with pytest.raises(ValueError):
            store.add_note("text", session_id=session.id, source=bad_source)
    with pytest.raises(ValueError):
        store.add_note("   ", session_id=session.id)
    with pytest.raises(ValueError):
        store.add_note("text", session_id=session.id, importance=4)
    with pytest.raises(notes.SessionNotFound):
        store.add_note("text", session_id="nope")


def test_editing_a_note_replaces_its_text_and_reindexes_it(store):
    session = store.start_session(now=BASE)
    note = store.add_note("paid the hosting invoice", session_id=session.id, at=BASE)

    edited = store.edit_note(note.id, "paid the rent instead")
    assert edited.text == "paid the rent instead"
    assert edited.edited is True
    assert store.search("invoice") == []
    assert [found.id for found in store.search("rent")] == [note.id]

    with pytest.raises(ValueError):
        store.edit_note(note.id, " ")
    with pytest.raises(notes.NoteNotFound):
        store.edit_note(9999, "text")


def test_pinning_and_unpinning_notes_across_sessions(store):
    first = store.start_session(now=BASE, title="first")
    old = store.add_note("pinned early", session_id=first.id, at=BASE)
    second = store.start_session(now=minutes(10), title="second")
    fresh = store.add_note("pinned later", session_id=second.id, at=minutes(11))

    assert store.set_pinned(old.id).pinned is True
    assert store.set_pinned(fresh.id, True).pinned is True
    assert [note.text for note in store.pinned_notes()] == ["pinned later", "pinned early"]

    assert store.set_pinned(old.id, False).pinned is False
    assert [note.text for note in store.pinned_notes()] == ["pinned later"]
    assert [note.text for note in store.notes(pinned=False)] == ["pinned early"]
    assert [note.text for note in store.pinned_notes(limit=0)] == []
    with pytest.raises(notes.NoteNotFound):
        store.set_pinned(9999)


def test_deleting_one_note_and_deleting_many(store):
    session = store.start_session(now=BASE)
    notes_ = [
        store.add_note(f"note {index}", session_id=session.id, at=minutes(index))
        for index in range(4)
    ]

    assert store.delete_note(notes_[0].id) is True
    assert store.delete_note(notes_[0].id) is False
    assert store.delete_notes([notes_[1].id, notes_[2].id, notes_[2].id]) == 2
    assert store.delete_notes([]) == 0
    assert [note.text for note in store.notes(session.id)] == ["note 3"]
    assert [note.text for note in store.search("note")] == ["note 3"]


def test_forgetting_the_last_fifteen_minutes_spares_the_older_notes(store):
    session = store.start_session(now=BASE)
    old = store.add_note("twenty minutes ago", session_id=session.id, at=minutes(10))
    store.add_note("ten minutes ago", session_id=session.id, at=minutes(20))
    store.add_note("two minutes ago", session_id=session.id, at=minutes(28))
    elsewhere = store.start_session(now=minutes(29), title="elsewhere")
    store.add_note("another session", session_id=elsewhere.id, at=minutes(29))

    assert store.forget_recent(session_id=session.id, now=minutes(30)) == 2

    assert [note.text for note in store.notes(session.id)] == ["twenty minutes ago"]
    # Only that session was touched, and only inside the window.
    assert [note.text for note in store.notes(elsewhere.id)] == ["another session"]
    assert store.get_note(old.id).folded is False

    # Without a session id, "forget" means the open session (05 §5.4).
    assert store.forget_recent(now=minutes(31)) == 1
    assert store.notes(elsewhere.id) == []


def test_forgetting_folded_notes_clears_the_summary_and_unfolds_what_is_left(store):
    session = store.start_session(now=BASE)
    store.add_note("old work", session_id=session.id, at=minutes(1))
    store.add_note("recent work", session_id=session.id, at=minutes(28))
    assert store.record_compaction(session.id, "Summary covering both", now=minutes(29)) == 2

    assert store.forget_recent(now=minutes(30)) == 1

    reopened = store.get_session(session.id)
    assert reopened.summary == ""
    assert reopened.summary_at is None
    # What is left is unfolded again, so the next compaction rebuilds the summary truthfully.
    assert [note.text for note in store.unfolded_notes(session.id)] == ["old work"]


def test_forgetting_with_nothing_recent_or_no_session(store):
    assert store.forget_recent(now=BASE) == 0
    session = store.start_session(now=BASE)
    store.add_note("an hour ago", session_id=session.id, at=BASE)
    assert store.forget_recent(now=minutes(60)) == 0


def test_search_finds_notes_across_sessions_and_ignores_punctuation(store):
    first = store.start_session(now=BASE, title="first")
    second = store.start_session(now=minutes(10), title="second")
    store.add_note("fixed the login page", session_id=first.id, at=BASE, app="firefox")
    store.add_note("reviewed the login copy", session_id=second.id, at=minutes(11), app="kate")

    assert {note.text for note in store.search("login")} == {
        "fixed the login page",
        "reviewed the login copy",
    }
    assert [note.text for note in store.search("login", session_id=second.id)] == [
        "reviewed the login copy"
    ]
    # Quotes and FTS5 operators in a search box are just text.
    assert len(store.search('"login"')) == 2
    assert store.search("login OR page") == []
    assert store.search("   ") == []
    assert store.search("nothing-matches-this") == []


def test_search_never_raises_on_what_a_user_typing_in_the_box_produces(store):
    session = store.start_session(now=BASE)
    store.add_note("fixed the login page", session_id=session.id, at=BASE, app="firefox")

    for query in ("-", "**", "a:b", "NEAR(", '"', "title:firefox", "AND", "()", "'", "\\", "%"):
        assert store.search(query) == [], query


def test_notes_are_ordered_by_their_time_not_by_when_they_were_written(store):
    session = store.start_session(now=BASE)
    store.add_note("later", session_id=session.id, at=minutes(5))
    store.add_note("earlier", session_id=session.id, at=minutes(1))

    assert [note.text for note in store.notes(session.id)] == ["earlier", "later"]
    assert [note.text for note in store.notes(session.id, newest_first=True)] == [
        "later",
        "earlier",
    ]


def test_filtering_notes_by_app_and_activity(store):
    session = store.start_session(now=BASE)
    store.add_note("coding in kate", session_id=session.id, at=BASE, app="kate", activity="coding")
    store.add_note(
        "reading in firefox", session_id=session.id, at=minutes(1), app="firefox", activity="reading"
    )
    store.add_note("more reading", session_id=session.id, at=minutes(2), app="firefox")

    assert [note.text for note in store.notes(session.id, app="firefox")] == [
        "reading in firefox",
        "more reading",
    ]
    assert [note.text for note in store.notes(session.id, activity="coding")] == ["coding in kate"]
    assert [
        note.text
        for note in store.search("reading", app="firefox", activity="reading")
    ] == ["reading in firefox"]


# -- Compaction bookkeeping (05 §5.2) --------------------------------------------------------


def test_compaction_marks_notes_folded_and_keeps_them_visible_and_searchable(store):
    session = store.start_session(now=BASE)
    for index in range(notes.UNFOLDED_COMPACTION_THRESHOLD - 1):
        store.add_note(f"note {index}", session_id=session.id, at=minutes(index))

    assert store.needs_compaction(session.id) is False
    store.add_note("note 19", session_id=session.id, at=minutes(20))
    assert store.unfolded_count(session.id) == notes.UNFOLDED_COMPACTION_THRESHOLD
    assert store.needs_compaction(session.id) is True

    folded = store.record_compaction(session.id, "Twenty notes about one task", now=minutes(21))

    assert folded == notes.UNFOLDED_COMPACTION_THRESHOLD
    assert store.unfolded_count(session.id) == 0
    assert store.needs_compaction(session.id) is False
    assert store.get_session(session.id).summary == "Twenty notes about one task"
    assert store.get_session(session.id).summary_at == "2026-12-16T10:21:00Z"
    # Folded notes stay in the list and stay findable.
    assert len(store.notes(session.id)) == notes.UNFOLDED_COMPACTION_THRESHOLD
    assert [note.folded for note in store.notes(session.id)] == [True] * 20
    assert len(store.search("note")) == 20

    store.add_note("after the summary", session_id=session.id, at=minutes(22))
    assert [note.text for note in store.unfolded_notes(session.id)] == ["after the summary"]
    assert store.fold_notes([store.unfolded_notes(session.id)[0].id]) == 1
    assert store.unfolded_notes(session.id) == []
    assert store.fold_notes([]) == 0


# -- Export, deletion and retention ----------------------------------------------------------


def test_a_session_exports_as_markdown(store):
    session = store.start_session(now=BASE, title="Invoice work")
    pinned = store.add_note(
        "pinned reminder", session_id=session.id, at=BASE, app="kate", pinned=True
    )
    store.add_note("line one\nline two", session_id=session.id, at=minutes(1), activity="coding")
    store.set_summary(session.id, "Wrote the invoice.", now=minutes(2))
    store.fold_notes([pinned.id])
    store.end_session(now=minutes(3))

    markdown = store.export_session_markdown(session.id)

    assert markdown.startswith("# Invoice work\n")
    assert "- started: 2026-12-16T10:00:00Z" in markdown
    assert "- ended: 2026-12-16T10:03:00Z" in markdown
    assert "- notes: 2" in markdown
    assert "## Summary\n\nWrote the invoice." in markdown
    assert "- **2026-12-16T10:00:00Z · observer · kate · pinned · in summary** — pinned reminder" in (
        markdown
    )
    assert "line one line two" in markdown

    empty = store.start_session(now=minutes(30), title="Empty")
    markdown = store.export_session_markdown(empty.id)
    assert "## Summary\n\n_No summary yet._" in markdown
    assert "_No notes yet._" in markdown
    assert "- ended: still open" in markdown
    with pytest.raises(notes.SessionNotFound):
        store.export_session_markdown("nope")


def test_delete_everything_empties_sessions_notes_and_the_search_index(store):
    first = store.start_session(now=BASE, title="first")
    store.add_note("hosting invoice", session_id=first.id, at=BASE, pinned=True)
    second = store.start_session(now=minutes(10), title="second")
    store.add_note("more notes", session_id=second.id, at=minutes(11))

    assert store.delete_everything() == notes.Removed(sessions=2, notes=2)

    assert store.sessions() == []
    assert store.notes() == []
    assert store.current_session() is None
    assert store.search("hosting") == []
    assert store.delete_everything() == notes.Removed()


def test_retention_purges_old_sessions_and_recent_ones_stay(store):
    old = store.start_session(now=BASE - timedelta(days=40), title="old")
    store.add_note("ancient", session_id=old.id, at=BASE - timedelta(days=40))
    store.end_session(now=BASE - timedelta(days=40) + timedelta(hours=1))
    recent = store.start_session(now=BASE - timedelta(days=5), title="recent")
    store.add_note("recent", session_id=recent.id, at=BASE - timedelta(days=5))
    store.end_session(now=BASE - timedelta(days=5) + timedelta(hours=1))
    open_session = store.start_session(now=BASE, title="open")

    assert store.purge(30, now=BASE) == notes.Removed(sessions=1, notes=1)
    assert [session.title for session in store.sessions()] == ["open", "recent"]
    assert [note.text for note in store.notes()] == ["recent"]
    assert store.get_session(open_session.id).is_open


def test_retention_purge_drops_old_notes_from_a_session_that_is_still_open(store):
    session = store.start_session(now=BASE - timedelta(days=60))
    store.add_note("very old", session_id=session.id, at=BASE - timedelta(days=60))
    store.add_note("fresh", session_id=session.id, at=BASE)

    assert store.purge(30, now=BASE) == notes.Removed(sessions=0, notes=1)
    assert [note.text for note in store.notes(session.id)] == ["fresh"]
    assert store.get_session(session.id).is_open


def test_retention_zero_keeps_everything(store):
    old = store.start_session(now=BASE - timedelta(days=900), title="old")
    store.add_note("ancient", session_id=old.id, at=BASE - timedelta(days=900))
    store.end_session(now=BASE - timedelta(days=899))

    assert store.purge(0, now=BASE) == notes.Removed()
    assert [session.title for session in store.sessions()] == ["old"]
    assert [note.text for note in store.notes()] == ["ancient"]


def test_purge_runs_at_startup_and_then_once_a_day(tmp_path):
    # Relative to the real clock, because the startup check uses it.
    today = notes.utc_now().replace(microsecond=0)
    path = tmp_path / "notes.db"
    with NotesStore(path, purge_on_open=False) as store:
        old = store.start_session(now=today - timedelta(days=45), title="old")
        store.add_note("ancient", session_id=old.id, at=today - timedelta(days=45))
        store.end_session(now=today - timedelta(days=44))
        store.start_session(now=today, title="today")

    # Opening the store is the startup check (05 §5.4) and it purges what is over 30 days old.
    with NotesStore(path, retention_days=30) as store:
        assert [session.title for session in store.sessions()] == ["today"]
        assert store.notes() == []
        # The daily timer's call is the same method: not due again within the day.
        assert store.purge_if_due(30, now=today + timedelta(hours=2)) is None
        due = store.purge_if_due(30, now=today + timedelta(hours=25))
        assert due is not None
        assert due == notes.Removed()


def test_purge_if_due_purges_once_a_day(tmp_path):
    with NotesStore(tmp_path / "notes.db", purge_on_open=False) as store:
        old = store.start_session(now=BASE - timedelta(days=10), title="old")
        store.add_note("older than a week", session_id=old.id, at=BASE - timedelta(days=10))
        store.end_session(now=BASE - timedelta(days=9))

        assert store.purge(7, now=BASE) == notes.Removed(sessions=1, notes=1)
        assert store.purge_if_due(7, now=BASE + timedelta(hours=1)) is None
        assert store.purge_if_due(7, now=BASE + timedelta(hours=24)) == notes.Removed()


# -- Timestamps ------------------------------------------------------------------------------


def test_every_timestamp_is_iso_8601_utc_to_the_second(store):
    session = store.start_session(now=datetime(2026, 12, 16, 12, 0, 1, 987654, tzinfo=timezone.utc))
    note = store.add_note("a note", session_id=session.id)
    store.set_summary(session.id, "a summary")

    assert session.started_at == "2026-12-16T12:00:01Z"
    assert re.match(ISO_UTC, session.started_at)
    assert re.match(ISO_UTC, note.at)
    assert re.match(ISO_UTC, store.get_session(session.id).summary_at)


def test_timestamps_round_trip_and_naive_ones_are_utc():
    assert notes.to_timestamp(BASE) == "2026-12-16T10:00:00Z"
    assert notes.parse_timestamp("2026-12-16T10:00:00Z") == BASE
    assert notes.parse_timestamp("2026-12-16T10:00:00") == BASE
    assert notes.to_timestamp(datetime(2026, 12, 16, 11, 0)) == "2026-12-16T11:00:00Z"
    assert notes.utc_now().tzinfo is timezone.utc
    with pytest.raises(notes.NotesError):
        notes.parse_timestamp("yesterday")


def test_an_at_string_with_an_offset_is_stored_as_utc(store):
    session = store.start_session(now=BASE)
    note = store.add_note("a note", session_id=session.id, at="2026-12-16T11:00:00+01:00")
    assert note.at == "2026-12-16T10:00:00Z"
