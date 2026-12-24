"""The local note store: sessions and notes in SQLite, on this machine only (05 §5.1).

Path: `<data dir>/notes.db` — `config.data_dir()`, relocatable with `BIFLOK_DESKTOP_DATA`, so
tests never touch the real user directory. The file is created mode 600 inside the 0700 data
directory, runs in WAL mode, and has `secure_delete` on, so a deleted note is overwritten in the
file instead of lingering in free pages (06 §6.5). Nothing here talks to Biflok: notes are never
synced, and note text is never logged.

Schema and migrations
---------------------
`schema_version` lives in the `meta` table; `MIGRATIONS` is the ordered list of steps and
`migrate()` is the only thing that writes the version. Step 1 is the relational core from 05 §5.1
(`sessions`, `notes` with the `source` CHECK, `meta`); step 2 adds the `notes_fts` external-content
index with its three sync triggers and rebuilds it, so notes written before the index existed stay
searchable. A database written by a newer build is refused rather than silently downgraded.

What the plan's UI needs (05 §5.4)
----------------------------------
Sessions (start, end, list, rename, delete with cascade), notes (insert, edit, pin, delete,
multi-delete), family search across sessions (FTS) with app/activity filters, forget the last 15
minutes, compaction bookkeeping (`folded`), Markdown export, retention purge (default 30 days,
0 = keep) and "delete everything".

Timestamps
----------
Every timestamp is ISO-8601 UTC to the second with a `Z` suffix (`2026-12-16T10:02:00Z`). Stored
as text, that form sorts chronologically, so SQL comparisons and `ORDER BY` are correct.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from .config import RETENTION_DAYS_DEFAULT, data_path, ensure_data_dir

log = logging.getLogger(__name__)

#: The database file inside the data directory.
NOTES_DB_FILE_NAME = "notes.db"

#: Only the user may read the notes: mode 600 for the database and its WAL sidecars.
NOTES_DB_MODE = 0o600

#: The schema version this module writes; `MIGRATIONS` must end here.
SCHEMA_VERSION = 2

#: 05 §5.2: compact once a session holds this many unfolded notes.
UNFOLDED_COMPACTION_THRESHOLD = 20

#: 05 §5.4: "Forget last 15 min" and the daily retention check.
FORGET_MINUTES = 15
PURGE_INTERVAL_HOURS = 24

#: Where a note came from; the `notes.source` CHECK holds the same three values.
SOURCE_OBSERVER = "observer"
SOURCE_TASK = "task"
SOURCE_USER = "user"
SOURCES = (SOURCE_OBSERVER, SOURCE_TASK, SOURCE_USER)

#: Default cap for a search box query; the window passes its own.
DEFAULT_SEARCH_LIMIT = 100

#: How many whitespace-separated words one search query may carry.
_SEARCH_MAX_TERMS = 32

#: The imported `importance` bounds (02: `ObservationNote.importance` is 1..3).
_IMPORTANCE_MIN = 1
_IMPORTANCE_MAX = 3


class NotesError(Exception):
    """The note store cannot do what was asked."""


class SessionNotFound(NotesError, LookupError):
    """No session has that id (or none is open)."""


class NoteNotFound(NotesError, LookupError):
    """No note has that id."""


class SchemaVersionError(NotesError):
    """The database was written by a newer build than this one."""


# -- Timestamps ------------------------------------------------------------------------------


def text_for_model(note: Note) -> str:
    """A note as Biflok's model gets it: a task note without the reply that task ended with.

    The reply said what the screen showed then. Given it back, the model repeats it word for
    word for the next request like it, whatever the screen shows now. The stored note keeps it.
    """
    if note.source != SOURCE_TASK or not note.text.startswith("Did: "):
        return note.text
    return re.split(" (?:->|→) ", note.text, maxsplit=1)[0]


def utc_now() -> datetime:
    """Now, as an aware UTC datetime."""
    return datetime.now(timezone.utc)


def to_timestamp(moment: datetime) -> str:
    """The one stored form: ISO-8601 UTC, whole seconds, `Z` suffix."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def parse_timestamp(value: str) -> datetime:
    """Read a stored timestamp back. A naive value is taken as UTC."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise NotesError(f"not an ISO-8601 timestamp: {value!r}") from error
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _timestamp(value: datetime | str | None) -> str:
    """Normalise a caller's `at`/`now` (datetime, string or None = now) to the stored form."""
    if value is None:
        return to_timestamp(utc_now())
    if isinstance(value, datetime):
        return to_timestamp(value)
    return to_timestamp(parse_timestamp(str(value)))


# -- Rows ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Session:
    """One session row plus how many notes it holds."""

    id: str
    started_at: str
    ended_at: str | None = None
    title: str = ""
    summary: str = ""
    summary_at: str | None = None
    note_count: int = 0

    @property
    def started(self) -> datetime:
        return parse_timestamp(self.started_at)

    @property
    def ended(self) -> datetime | None:
        return None if self.ended_at is None else parse_timestamp(self.ended_at)

    @property
    def is_open(self) -> bool:
        """True while the session has not been ended."""
        return self.ended_at is None


@dataclass(frozen=True, slots=True)
class Note:
    """One note row, with `tags` already decoded from its JSON array."""

    id: int
    session_id: str
    at: str
    text: str
    app: str | None = None
    activity: str | None = None
    importance: int = 1
    tags: tuple[str, ...] = ()
    source: str = SOURCE_OBSERVER
    pinned: bool = False
    edited: bool = False
    folded: bool = False

    @property
    def at_datetime(self) -> datetime:
        return parse_timestamp(self.at)


@dataclass(frozen=True, slots=True)
class Removed:
    """How many rows an operation removed."""

    sessions: int = 0
    notes: int = 0

    def __bool__(self) -> bool:
        return bool(self.sessions or self.notes)


# -- Schema and migrations -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Migration:
    """One ordered schema step; `version` is the `schema_version` it brings the database to."""

    version: int
    description: str
    apply: Callable[[sqlite3.Connection], None]


_CREATE_CORE_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
  title TEXT,
  summary TEXT NOT NULL DEFAULT '', summary_at TEXT
);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  at TEXT NOT NULL, text TEXT NOT NULL, app TEXT, activity TEXT, importance INTEGER DEFAULT 1,
  tags TEXT DEFAULT '[]',
  source TEXT NOT NULL CHECK (source IN ('observer','task','user')),
  pinned INTEGER NOT NULL DEFAULT 0, edited INTEGER NOT NULL DEFAULT 0,
  folded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS sessions_started ON sessions(started_at);
CREATE INDEX IF NOT EXISTS notes_by_session ON notes(session_id, at);
CREATE INDEX IF NOT EXISTS notes_pinned ON notes(at) WHERE pinned = 1;
CREATE INDEX IF NOT EXISTS notes_unfolded ON notes(session_id, at) WHERE folded = 0;
"""

# The update trigger fires only when text or app change, so pinning, folding or editing a
# timestamp in place does not reindex the row.
_CREATE_SEARCH_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(text, app, content='notes', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
  INSERT INTO notes_fts(rowid, text, app) VALUES (new.id, new.text, new.app);
END;
CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
  INSERT INTO notes_fts(notes_fts, rowid, text, app) VALUES('delete', old.id, old.text, old.app);
END;
CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE OF text, app ON notes BEGIN
  INSERT INTO notes_fts(notes_fts, rowid, text, app) VALUES('delete', old.id, old.text, old.app);
  INSERT INTO notes_fts(rowid, text, app) VALUES (new.id, new.text, new.app);
END;
INSERT INTO notes_fts(notes_fts) VALUES('rebuild');
"""


def _apply_core(connection: sqlite3.Connection) -> None:
    connection.executescript(_CREATE_CORE_SQL)


def _apply_search(connection: sqlite3.Connection) -> None:
    connection.executescript(_CREATE_SEARCH_SQL)


#: Ordered schema steps. A database at version N gets every step with a higher version, in order.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "sessions, notes with the source CHECK, and the meta bookkeeping table",
              _apply_core),
    Migration(2, "the notes_fts search index, its sync triggers, and a rebuild of older notes",
              _apply_search),
)


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1", (name,)
    ).fetchone()
    return row is not None


def schema_version(connection: sqlite3.Connection) -> int:
    """The `schema_version` the database holds; 0 when it has no `meta` row yet."""
    if not _table_exists(connection, "meta"):
        return 0
    row = connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if row is None or row[0] in (None, ""):
        return 0
    try:
        return int(row[0])
    except (TypeError, ValueError) as error:
        raise NotesError(f"schema_version is not a number: {row[0]!r}") from error


def migrate(connection: sqlite3.Connection, *, target: int | None = None) -> int:
    """Bring `connection` up to `SCHEMA_VERSION` (or up to `target`) and return its version.

    `target` exists for fixtures and for testing one step: production code never passes it.
    A database newer than this module raises `SchemaVersionError` instead of being touched.
    """
    current = schema_version(connection)
    if target is None and current > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"this database is at schema_version {current}, newer than {SCHEMA_VERSION}: "
            "a newer Desktop Bee wrote it"
        )
    for migration in MIGRATIONS:
        if migration.version <= current:
            continue
        if target is not None and migration.version > target:
            break
        migration.apply(connection)
        connection.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(migration.version),),
        )
        connection.commit()
        log.info("notes schema migrated to version %s (%s)", migration.version,
                 migration.description)
        current = migration.version
    return current


# -- Row helpers -----------------------------------------------------------------------------

_SESSION_SELECT = (
    "SELECT s.id, s.started_at, s.ended_at, s.title, s.summary, s.summary_at, "
    "(SELECT COUNT(*) FROM notes n WHERE n.session_id = s.id) AS note_count FROM sessions s"
)


def _session_from_row(row: sqlite3.Row) -> Session:
    return Session(
        id=row["id"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        title=row["title"] or "",
        summary=row["summary"] or "",
        summary_at=row["summary_at"],
        note_count=int(row["note_count"]) if "note_count" in row.keys() else 0,
    )


def _tags_from_json(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(str(item) for item in parsed)


def _tags_to_json(tags: Iterable[str]) -> str:
    return json.dumps([str(tag) for tag in tags], ensure_ascii=False)


def _note_from_row(row: sqlite3.Row) -> Note:
    return Note(
        id=int(row["id"]),
        session_id=row["session_id"],
        at=row["at"],
        text=row["text"],
        app=row["app"],
        activity=row["activity"],
        importance=int(row["importance"] if row["importance"] is not None else 1),
        tags=_tags_from_json(row["tags"]),
        source=row["source"],
        pinned=bool(row["pinned"]),
        edited=bool(row["edited"]),
        folded=bool(row["folded"]),
    )


def _default_title(started_at: str) -> str:
    """05 §5.1: `"Session <date time>"`, in the same UTC the store keeps."""
    return f"Session {started_at[:16].replace('T', ' ')}"


def _clean_title(title: str) -> str:
    cleaned = " ".join(str(title).split())
    if not cleaned:
        raise ValueError("a session title cannot be empty")
    return cleaned


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _fts_expression(query: str) -> str:
    """Turn a search box query into a safe FTS5 expression, or "" when there is nothing to ask.

    Every whitespace-separated word is quoted, so punctuation and FTS5 operators in the query
    are harmless, and the words are ANDed (FTS5's default between phrases).
    """
    terms = [term for term in str(query).split() if term][:_SEARCH_MAX_TERMS]
    if not terms:
        return ""
    return " ".join('"' + term.replace('"', '""') + '"' for term in terms)


# -- The store -------------------------------------------------------------------------------


class NotesStore:
    """The note database: one SQLite connection, serialised by a lock.

    Use it from the Qt thread like any other local resource; the lock keeps a background call
    (the daily purge, a search from the notes window) from interleaving with a write.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        retention_days: int = RETENTION_DAYS_DEFAULT,
        purge_on_open: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._closed = False
        if path is None:
            ensure_data_dir()
            self.path = data_path(NOTES_DB_FILE_NAME)
        else:
            self.path = Path(path)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        try:
            # Before the first write: SQLite gives a new `-wal`/`-shm` the database file's mode,
            # so the file has to be private before the schema (or anything else) is written.
            self._restrict_permissions()
            self._configure()
            migrate(self._connection)
            self._restrict_permissions()
            if purge_on_open:
                # 05 §5.4: retention runs at startup and daily; `purge_if_due` is both checks.
                self.purge_if_due(retention_days)
        except BaseException:
            self.close()
            raise

    # -- lifecycle ---------------------------------------------------------------------------

    def _configure(self) -> None:
        """WAL for the single-writer pattern, the cascade, a busy timeout, and secure delete."""
        cursor = self._connection.cursor()
        try:
            for pragma in (
                "PRAGMA journal_mode = WAL",
                "PRAGMA synchronous = NORMAL",
                "PRAGMA foreign_keys = ON",
                "PRAGMA busy_timeout = 5000",
                "PRAGMA secure_delete = ON",
            ):
                cursor.execute(pragma)
        finally:
            cursor.close()

    def _restrict_permissions(self) -> None:
        """Mode 600 on the database and on the `-wal`/`-shm` sidecars SQLite may have created."""
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(str(self.path) + suffix, NOTES_DB_MODE)
            except FileNotFoundError:
                continue

    def close(self) -> None:
        """Checkpoint the WAL and close the connection; the store is unusable afterwards."""
        with self._lock:
            if self._closed:
                return
            try:
                self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:  # a read-only or already closed database is still closing
                log.debug("WAL checkpoint failed while closing the note store", exc_info=True)
            self._connection.close()
            self._closed = True

    def __enter__(self) -> NotesStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def _cursor(self) -> Iterator[sqlite3.Cursor]:
        """One serialised unit of work: committed on success, rolled back when the body raises."""
        with self._lock:
            if self._closed:
                raise NotesError("the note store is closed")
            cursor = self._connection.cursor()
            try:
                yield cursor
            except BaseException:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()
            finally:
                cursor.close()

    def _query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    def _query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = self._query(sql, params)
        return rows[0] if rows else None

    @property
    def schema_version(self) -> int:
        """The `schema_version` the open database holds."""
        with self._lock:
            return schema_version(self._connection)

    # -- meta --------------------------------------------------------------------------------

    def _meta_get(self, key: str) -> str | None:
        row = self._query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return None if row is None else row["value"]

    def _meta_set(self, key: str, value: str) -> None:
        with self._cursor() as cursor:
            cursor.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # -- sessions ----------------------------------------------------------------------------

    def start_session(
        self, *, title: str | None = None, now: datetime | str | None = None
    ) -> Session:
        """Open a session, ending the open one first: at most one session is open at a time."""
        started_at = _timestamp(now)
        session_id = uuid.uuid4().hex
        clean_title = _clean_title(title) if title is not None else _default_title(started_at)
        with self._cursor() as cursor:
            cursor.execute("UPDATE sessions SET ended_at = ? WHERE ended_at IS NULL", (started_at,))
            cursor.execute(
                "INSERT INTO sessions (id, started_at, title) VALUES (?, ?, ?)",
                (session_id, started_at, clean_title),
            )
        return self.get_session(session_id)

    def current_session(self) -> Session | None:
        """The open session, or None when nothing is being watched."""
        row = self._query_one(
            _SESSION_SELECT
            + " WHERE s.ended_at IS NULL ORDER BY s.started_at DESC, s.rowid DESC LIMIT 1"
        )
        return None if row is None else _session_from_row(row)

    def get_session(self, session_id: str) -> Session:
        """One session by id; raises `SessionNotFound`."""
        row = self._query_one(_SESSION_SELECT + " WHERE s.id = ?", (session_id,))
        if row is None:
            raise SessionNotFound(f"no session {session_id!r}")
        return _session_from_row(row)

    def sessions(self, *, limit: int | None = None) -> list[Session]:
        """Every session, newest first, each with its note count (05 §5.4, left list)."""
        sql = _SESSION_SELECT + " ORDER BY s.started_at DESC, s.rowid DESC"
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [_session_from_row(row) for row in self._query(sql, params)]

    def previous_session(self, session_id: str) -> Session | None:
        """The session that started right before `session_id`, if there is one."""
        session = self.get_session(session_id)
        row = self._query_one(
            _SESSION_SELECT
            + " WHERE s.started_at < ? ORDER BY s.started_at DESC, s.rowid DESC LIMIT 1",
            (session.started_at,),
        )
        return None if row is None else _session_from_row(row)

    def end_session(
        self, session_id: str | None = None, *, now: datetime | str | None = None
    ) -> bool:
        """End the open session (or `session_id`); True when this call closed it."""
        ended_at = _timestamp(now)
        if session_id is None:
            with self._cursor() as cursor:
                cursor.execute(
                    "UPDATE sessions SET ended_at = ? WHERE ended_at IS NULL", (ended_at,)
                )
                return cursor.rowcount > 0
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE sessions SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
                (ended_at, session_id),
            )
            changed = cursor.rowcount > 0
        if not changed:
            self.get_session(session_id)  # raises when the id does not exist at all
        return changed

    def rename_session(self, session_id: str, title: str) -> Session:
        """Give a session a user-chosen title; raises `SessionNotFound`."""
        clean_title = _clean_title(title)
        with self._cursor() as cursor:
            cursor.execute("UPDATE sessions SET title = ? WHERE id = ?", (clean_title, session_id))
            if cursor.rowcount == 0:
                raise SessionNotFound(f"no session {session_id!r}")
        return self.get_session(session_id)

    def set_summary(
        self, session_id: str, summary: str, *, now: datetime | str | None = None
    ) -> Session:
        """Store a session summary (from compaction, or edited by the user in 05 §5.4)."""
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE sessions SET summary = ?, summary_at = ? WHERE id = ?",
                (summary, _timestamp(now), session_id),
            )
            if cursor.rowcount == 0:
                raise SessionNotFound(f"no session {session_id!r}")
        return self.get_session(session_id)

    def delete_session(self, session_id: str) -> Removed:
        """Delete a session and, by the foreign key cascade, all of its notes."""
        with self._cursor() as cursor:
            notes = cursor.execute(
                "SELECT COUNT(*) FROM notes WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            cursor.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            if cursor.rowcount == 0:
                raise SessionNotFound(f"no session {session_id!r}")
        return Removed(sessions=1, notes=int(notes))

    # -- notes -------------------------------------------------------------------------------

    def add_note(
        self,
        text: str,
        *,
        session_id: str | None = None,
        app: str | None = None,
        activity: str | None = None,
        importance: int = 1,
        tags: Iterable[str] = (),
        source: str = SOURCE_OBSERVER,
        pinned: bool = False,
        at: datetime | str | None = None,
    ) -> Note:
        """Insert one note and return it. `session_id=None` means the open session."""
        if source not in SOURCES:
            raise ValueError(f"source must be one of {', '.join(SOURCES)}, not {source!r}")
        if not text or not text.strip():
            raise ValueError("a note needs text")
        if not _IMPORTANCE_MIN <= importance <= _IMPORTANCE_MAX:
            raise ValueError(f"importance must be {_IMPORTANCE_MIN}..{_IMPORTANCE_MAX}, "
                             f"not {importance!r}")
        session = (
            self.get_session(session_id) if session_id is not None else self.current_session()
        )
        if session is None:
            raise SessionNotFound("no session is open to put the note in")
        note_at = _timestamp(at)
        with self._cursor() as cursor:
            cursor.execute(
                "INSERT INTO notes "
                "(session_id, at, text, app, activity, importance, tags, source, pinned) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session.id,
                    note_at,
                    text,
                    app,
                    activity,
                    int(importance),
                    _tags_to_json(tags),
                    source,
                    int(pinned),
                ),
            )
            note_id = int(cursor.lastrowid or 0)
        return self.get_note(note_id)

    def get_note(self, note_id: int) -> Note:
        """One note by id; raises `NoteNotFound`."""
        row = self._query_one("SELECT * FROM notes WHERE id = ?", (int(note_id),))
        if row is None:
            raise NoteNotFound(f"no note {note_id!r}")
        return _note_from_row(row)

    def edit_note(self, note_id: int, text: str) -> Note:
        """Replace a note's text and mark it edited; the search index follows through the trigger."""
        if not text or not text.strip():
            raise ValueError("a note needs text")
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE notes SET text = ?, edited = 1 WHERE id = ?", (text, int(note_id))
            )
            if cursor.rowcount == 0:
                raise NoteNotFound(f"no note {note_id!r}")
        return self.get_note(note_id)

    def set_pinned(self, note_id: int, pinned: bool = True) -> Note:
        """Pin or unpin a note; pinned notes ride along in every turn (05 §5.3)."""
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE notes SET pinned = ? WHERE id = ?", (int(pinned), int(note_id))
            )
            if cursor.rowcount == 0:
                raise NoteNotFound(f"no note {note_id!r}")
        return self.get_note(note_id)

    def delete_note(self, note_id: int) -> bool:
        """Delete one note; True when it existed."""
        return self.delete_notes([note_id]) == 1

    def delete_notes(self, note_ids: Iterable[int]) -> int:
        """Delete several notes in one transaction and return how many were removed."""
        ids = sorted({int(note_id) for note_id in note_ids})
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        with self._cursor() as cursor:
            cursor.execute(f"DELETE FROM notes WHERE id IN ({placeholders})", ids)
            return int(cursor.rowcount)

    def notes(
        self,
        session_id: str | None = None,
        *,
        app: str | None = None,
        activity: str | None = None,
        pinned: bool | None = None,
        folded: bool | None = None,
        limit: int | None = None,
        newest_first: bool = False,
    ) -> list[Note]:
        """Notes of one session (or all), optionally filtered by app, activity or state.

        Oldest first by default. `newest_first` with `limit` takes the newest N, which is what
        the context assembly and "recent notes" need.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if app is not None:
            clauses.append("app = ?")
            params.append(app)
        if activity is not None:
            clauses.append("activity = ?")
            params.append(activity)
        if pinned is not None:
            clauses.append("pinned = ?")
            params.append(int(pinned))
        if folded is not None:
            clauses.append("folded = ?")
            params.append(int(folded))
        sql = "SELECT * FROM notes"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY at DESC, id DESC" if newest_first else " ORDER BY at, id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [_note_from_row(row) for row in self._query(sql, params)]

    def pinned_notes(self, *, limit: int | None = None) -> list[Note]:
        """Pinned notes across all sessions, newest first (05 §5.3)."""
        sql = "SELECT * FROM notes WHERE pinned = 1 ORDER BY at DESC, id DESC"
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [_note_from_row(row) for row in self._query(sql, params)]

    def search(
        self,
        query: str,
        *,
        session_id: str | None = None,
        app: str | None = None,
        activity: str | None = None,
        limit: int = DEFAULT_SEARCH_LIMIT,
    ) -> list[Note]:
        """Full-text search across sessions, best match first (05 §5.4 top bar)."""
        expression = _fts_expression(query)
        if not expression:
            return []
        clauses = ["notes_fts MATCH ?"]
        params: list[Any] = [expression]
        if session_id is not None:
            clauses.append("n.session_id = ?")
            params.append(session_id)
        if app is not None:
            clauses.append("n.app = ?")
            params.append(app)
        if activity is not None:
            clauses.append("n.activity = ?")
            params.append(activity)
        params.append(int(limit))
        sql = (
            "SELECT n.* FROM notes_fts JOIN notes n ON n.id = notes_fts.rowid "
            "WHERE " + " AND ".join(clauses) + " ORDER BY rank, n.at DESC LIMIT ?"
        )
        return [_note_from_row(row) for row in self._query(sql, params)]

    # -- compaction bookkeeping (05 §5.2) ----------------------------------------------------

    def unfolded_notes(self, session_id: str, *, limit: int | None = None) -> list[Note]:
        """Notes of this session not yet folded into the summary, oldest first."""
        recent = self.notes(session_id, folded=False, newest_first=True, limit=limit)
        recent.reverse()
        return recent

    def unfolded_count(self, session_id: str) -> int:
        """How many notes of this session the summary does not cover yet."""
        row = self._query_one(
            "SELECT COUNT(*) AS n FROM notes WHERE session_id = ? AND folded = 0", (session_id,)
        )
        return 0 if row is None else int(row["n"])

    def needs_compaction(self, session_id: str) -> bool:
        """True once the session has `UNFOLDED_COMPACTION_THRESHOLD` unfolded notes."""
        return self.unfolded_count(session_id) >= UNFOLDED_COMPACTION_THRESHOLD

    def fold_notes(self, note_ids: Iterable[int]) -> int:
        """Mark notes folded: they stay visible and searchable, only the context changes."""
        ids = sorted({int(note_id) for note_id in note_ids})
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        with self._cursor() as cursor:
            cursor.execute(
                f"UPDATE notes SET folded = 1 WHERE id IN ({placeholders})", ids
            )
            return int(cursor.rowcount)

    def record_compaction(
        self, session_id: str, summary: str, *, now: datetime | str | None = None
    ) -> int:
        """Store a new summary and fold every unfolded note it covers; returns the count folded."""
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE sessions SET summary = ?, summary_at = ? WHERE id = ?",
                (summary, _timestamp(now), session_id),
            )
            if cursor.rowcount == 0:
                raise SessionNotFound(f"no session {session_id!r}")
            cursor.execute(
                "UPDATE notes SET folded = 1 WHERE session_id = ? AND folded = 0", (session_id,)
            )
            folded = int(cursor.rowcount)
        return folded

    def forget_recent(
        self,
        *,
        minutes: int = FORGET_MINUTES,
        session_id: str | None = None,
        now: datetime | str | None = None,
    ) -> int:
        """Forget the last `minutes` of the open session and return how many notes went (05 §5.4).

        When any forgotten note had already been folded into the summary, the summary is cleared
        and the remaining notes are unfolded again, so the next compaction rebuilds the summary
        from what is actually left: forgetting must not leave the forgotten content in the
        session summary.
        """
        session = (
            self.get_session(session_id) if session_id is not None else self.current_session()
        )
        if session is None:
            return 0
        cutoff = _timestamp(parse_timestamp(_timestamp(now)) - timedelta(minutes=minutes))
        with self._cursor() as cursor:
            rows = cursor.execute(
                "SELECT id, folded FROM notes WHERE session_id = ? AND at >= ?",
                (session.id, cutoff),
            ).fetchall()
            if not rows:
                return 0
            placeholders = ", ".join("?" for _ in rows)
            cursor.execute(
                f"DELETE FROM notes WHERE id IN ({placeholders})", [row["id"] for row in rows]
            )
            if any(row["folded"] for row in rows):
                cursor.execute(
                    "UPDATE sessions SET summary = '', summary_at = NULL WHERE id = ?",
                    (session.id,),
                )
                cursor.execute(
                    "UPDATE notes SET folded = 0 WHERE session_id = ?", (session.id,)
                )
        return len(rows)

    # -- export ------------------------------------------------------------------------------

    def export_session_markdown(self, session_id: str) -> str:
        """A session as Markdown: title, times, summary and every note (05 §5.4 Export)."""
        session = self.get_session(session_id)
        rows = self.notes(session_id)
        lines = [
            f"# {session.title or _default_title(session.started_at)}",
            "",
            f"- started: {session.started_at}",
            f"- ended: {session.ended_at or 'still open'}",
            f"- notes: {len(rows)}",
            "",
            "## Summary",
            "",
            session.summary.strip() or "_No summary yet._",
            "",
            "## Notes",
            "",
        ]
        if not rows:
            lines.append("_No notes yet._")
        for note in rows:
            labels = [note.at, note.source]
            if note.app:
                labels.append(note.app)
            if note.activity:
                labels.append(note.activity)
            if note.pinned:
                labels.append("pinned")
            if note.folded:
                labels.append("in summary")
            lines.append(f"- **{' · '.join(labels)}** — {_one_line(note.text)}")
        return "\n".join(lines) + "\n"

    # -- deletion and retention --------------------------------------------------------------

    def delete_everything(self) -> Removed:
        """Remove every session and note, then compact the file (05 §5.4 "Delete everything")."""
        with self._cursor() as cursor:
            notes = int(cursor.execute("DELETE FROM notes").rowcount)
            sessions = int(cursor.execute("DELETE FROM sessions").rowcount)
        with self._lock:
            # VACUUM writes a fresh file, so the pages the deleted notes lived on are gone rather
            # than merely marked free (secure_delete has zeroed them already), and it is small.
            self._connection.execute("VACUUM")
        self._restrict_permissions()
        log.info("deleted every note (%s notes, %s sessions)", notes, sessions)
        return Removed(sessions=sessions, notes=notes)

    def purge(
        self,
        retention_days: int | None = RETENTION_DAYS_DEFAULT,
        *,
        now: datetime | str | None = None,
    ) -> Removed:
        """Drop what is older than `retention_days` and record the run (05 §5.4).

        `0` (or any non-positive value) means "keep everything": the run is recorded, nothing is
        deleted. Ended sessions older than the window go with their notes through the cascade;
        notes older than the window in a session that is still open go on their own.
        """
        moment = parse_timestamp(_timestamp(now))
        days = RETENTION_DAYS_DEFAULT if retention_days is None else int(retention_days)
        if days <= 0:
            self._meta_set("last_purge", to_timestamp(moment))
            return Removed()
        cutoff = to_timestamp(moment - timedelta(days=days))
        doomed_sessions = "SELECT id FROM sessions WHERE ended_at IS NOT NULL AND started_at < ?"
        with self._cursor() as cursor:
            # Count what will really go: the notes of the doomed sessions (the cascade deletes
            # those) plus the old notes of the sessions that stay.
            notes = int(
                cursor.execute(
                    f"SELECT COUNT(*) FROM notes WHERE at < ? OR session_id IN ({doomed_sessions})",
                    (cutoff, cutoff),
                ).fetchone()[0]
            )
            sessions = int(
                cursor.execute(
                    "DELETE FROM sessions WHERE ended_at IS NOT NULL AND started_at < ?",
                    (cutoff,),
                ).rowcount
            )
            cursor.execute("DELETE FROM notes WHERE at < ?", (cutoff,))
            cursor.execute(
                "INSERT INTO meta (key, value) VALUES ('last_purge', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (to_timestamp(moment),),
            )
        if sessions or notes:
            log.info("retention purge removed %s notes from %s sessions", notes, sessions)
        return Removed(sessions=sessions, notes=notes)

    def purge_if_due(
        self,
        retention_days: int | None = RETENTION_DAYS_DEFAULT,
        *,
        now: datetime | str | None = None,
        interval_hours: int = PURGE_INTERVAL_HOURS,
    ) -> Removed | None:
        """Run `purge()` when the last run is missing or older than `interval_hours`.

        This is the startup check and the daily timer's call: one method, idempotent, so a
        restart never purges twice in an hour and a long-running app still purges every day.
        """
        last = self._meta_get("last_purge")
        if last:
            try:
                elapsed = parse_timestamp(_timestamp(now)) - parse_timestamp(last)
            except NotesError:
                elapsed = None
            if elapsed is not None and elapsed < timedelta(hours=interval_hours):
                return None
        return self.purge(retention_days, now=now)


__all__ = [
    "DEFAULT_SEARCH_LIMIT",
    "FORGET_MINUTES",
    "MIGRATIONS",
    "NOTES_DB_FILE_NAME",
    "NOTES_DB_MODE",
    "Migration",
    "Note",
    "NoteNotFound",
    "NotesError",
    "NotesStore",
    "PURGE_INTERVAL_HOURS",
    "Removed",
    "SCHEMA_VERSION",
    "SOURCES",
    "SOURCE_OBSERVER",
    "SOURCE_TASK",
    "SOURCE_USER",
    "SchemaVersionError",
    "Session",
    "SessionNotFound",
    "UNFOLDED_COMPACTION_THRESHOLD",
    "migrate",
    "parse_timestamp",
    "schema_version",
    "to_timestamp",
    "text_for_model",
    "utc_now",
]
