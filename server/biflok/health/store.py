"""Every database read and write of the Health bee's own tables (HB-03).

``sqlalchemy.text`` over an ``AsyncEngine`` (the ``mailtriage/store.py`` pattern), answering
the shapes in :mod:`biflok.health.models` against migration ``0073_health`` (03 §3.2).
Interpolated table and column names are code constants; every value rides as a bound
parameter. Health data is untrusted (07 §7.3): it never enters a SQL string, a format
string or a log line, and this module logs nothing.

Decisions recorded for the reviewer (also flagged in the HB-03 report):

- **Delivery defaults** are ``models.ROUTINE_DEFAULTS`` unchanged (HB-02): 05 §5.1's Output
  column maps DM → ``notify``, no DM → ``silent``; ``inbox`` stays reserved for alerts.
  Insights reach the person through HealthHub ``/insights`` and the Health page, so silent
  avoids eight duplicate runs a day; ``delivery`` stays editable via ``update_routine``.
- **HealthHub-conditional ``enabled`` defaults** (``want_morning_brief``, ``want_evening_review``,
  cycle tracking active, Life Hub data, journal entries) need a client read, so
  ``ensure_profile`` inserts the Biflok-side default and accepts an optional ``conditions``
  mapping that HB-21/HB-22 pass once resolved (those tickets cannot edit this file); later
  changes go through ``update_routine``. **Interim semantics (lead ruling 2026-12-20):** the
  five conditional routines — ``morning``, ``evening``, ``cycle``, ``lifehub_insights``,
  ``journal_summary`` — insert ``enabled=True`` from ``ROUTINE_DEFAULTS`` where 05 §5.1's
  Default column conditions them on HealthHub/Life Hub state, and ``ensure_profile`` never
  touches existing rows, so until conditions are resolved those routines would run for people
  who opted out or lack the data. Every ``ensure_profile`` caller must therefore pass resolved
  conditions for those five in the mapping, passing explicit ``False`` when a condition cannot
  be resolved; already-inserted rows are reconciled via ``update_routine``.
- **`mediterranean`** is activated at position 0, firm, on the first ``ensure_profile``
  only — when that call creates the profile row and the person has no active principles
  (04 §4.4's default active set; lead ruling 2026-12-20: a re-ensure never re-adds it, so
  an explicit clear-all is not undone by the worker's next tick). The activation's FK needs
  the principle row: HB-12's :func:`seed_builtin_principles` upserts the
  built-in library there, filling a builtin row whose ``seeded_rev IS NULL`` (the minimal
  stub earlier releases inserted) per the migration's rev pattern.
- Worker bookkeeping (:func:`record_routine_result`) does not bump ``version`` — the
  optimistic lock guards console edits (the ``mailtriage`` poll-result precedent).

Partner visibility (06 §6.2, 07 §7.2): the data owner's ``health_profiles`` row names
``partner_person_key``; that partner reads the owner's ``partner``-visible facts and
documents only and cannot write them (:class:`PartnerReadOnly`); anyone else gets
:class:`NotFound` (the API answers 404, never 403). ``viewer_key=None`` means the owner's
own context for internal callers; the console API always passes the authenticated person
and does its own admin check.
"""

from __future__ import annotations

import base64
import json
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ..memory import format_embedding
from .models import (
    MAX_ACTIVE_PRINCIPLES, ROUTINE_DEFAULTS, ActivePrincipleInput, DocumentMime,
    DocumentSource, DocumentStatus, DocumentVisibility, FactCreate, FactSource, FactUpdate,
    GoalCreate, GoalUpdate, HealthDocument, HealthFact, HealthGoal, HealthPrinciple,
    HealthProfile, HealthRoutine, KnowledgeChunk, PersonPrinciple, PrincipleCreate,
    PrincipleUpdate, ProfileUpdate, RoutineLastStatus, RoutineRun, RoutineUpdate, RunStatus,
    parse_routine_config,
)
from .journal import (
    About, AboutRevision, AboutUpdate, Accomplishment, AccomplishmentCreate, JournalCreate, JournalEntry,
    JournalUpdate,
)
from .principles import BUILTINS, SEED_REV

STALE_CLAIM_MINUTES = 15  # 03 §3.2: a ``running`` claim older than this may be reclaimed
RUN_RETENTION_DAYS = 180  # 07 §7.6: routine runs are kept this long; documents until deleted
MAX_PAGE = 100
DEFAULT_PAGE = 50
# 04 §4.6 knowledge search: cosine similarity + ts_rank, and the k bounds.
SEARCH_VECTOR_WEIGHT = 0.7
SEARCH_TEXT_WEIGHT = 0.3
MAX_SEARCH_K = 20

# SELECT/RETURNING lists: exactly the fields of the matching model (extra="forbid").
PROFILE_COLS = ("person_key, enabled, healthhub_account_id, lifehub_account_id, healthhub_subject, "
                "partner_person_key, matrix_room, coach_tone, reply_length, share_with_partner, "
                "quiet_start, quiet_end, notes, version, created_at, updated_at")
ROUTINE_COLS = ("id, person_key, routine, enabled, at_time, weekday, config, delivery, "
                "last_run_at, last_ok_at, last_status, last_error, failures, version")
RUN_FIELDS = ("id", "routine_id", "slot", "status", "reason", "trace_id", "message_md",
              "job_id", "started_at", "finished_at")
PRINCIPLE_COLS = ("id, kind, owner_person, title, summary, category, rules, targets, scoring, "
                  "sources, source_document_id, seeded_rev, rev, created_at, updated_at, deleted_at")
PERSON_PRINCIPLE_COLS = "person_key, principle_id, position, strictness, note"
FACT_COLS = ("id, person_key, kind, title, detail, value_num, unit, observed_on, valid_until, "
             "severity, visibility, source, confirmed_at, version, created_at, updated_at, deleted_at")
GOAL_COLS = ("id, person_key, metric, title, start_value, target_value, start_on, target_on, "
             "status, version, created_at, updated_at")
DOCUMENT_COLS = ("id, person_key, title, mime, bytes, text, visibility, status, error, "
                 "chunk_count, source, created_at, updated_at, deleted_at")
CHUNK_COLS = "id, document_id, ord, text"
JOURNAL_COLS = ("id, person_key, entry_on, entry, positives, negatives, symptoms, mood, energy, "
                "visibility, created_at")
ACCOMPLISHMENT_COLS = "id, person_key, text, achieved_on, created_at"
ABOUT_COLS = "person_key, text, rev, updated_by, updated_at"
ABOUT_REVISION_COLS = ("id, person_key, rev, text, updated_by, reason, reverted_from, created_at, "
                       "previous_text")

# ProfileUpdate fields that belong to HealthHub, not to health_profiles (06 §6.2: the API
# splits the PUT and patches HealthHub through the client).
HEALTHHUB_PROFILE_FIELDS = frozenset({
    "want_morning_brief", "want_evening_review", "kcal_target", "protein_floor_g",
    "goal_weight_kg", "target_rate_kg_wk",
})
PROFILE_EDITABLE = ("enabled", "partner_person_key", "matrix_room", "coach_tone", "reply_length",
                    "share_with_partner", "quiet_start", "quiet_end", "notes")
ROUTINE_EDITABLE = ("enabled", "at_time", "weekday", "config", "delivery")
FACT_EDITABLE = ("title", "detail", "value_num", "unit", "observed_on", "valid_until",
                 "severity", "visibility")
GOAL_EDITABLE = ("title", "start_value", "target_value", "start_on", "target_on", "status")
JOURNAL_EDITABLE = ("entry_on", "entry", "positives", "negatives", "symptoms", "mood", "energy",
                    "visibility")
PRINCIPLE_EDITABLE = ("title", "summary", "category", "rules", "targets", "sources")
JSONB_FIELDS = frozenset({"config", "rules", "targets", "sources"})
RUN_RESULT_STATUSES = frozenset({"ok", "skipped", "failed"})


class VersionConflict(Exception):  # the row moved since the caller read it; API answers 409
    """The row changed since the caller read it; the API answers 409 with the current row."""


class NotFound(Exception):  # the row is absent or invisible to the caller; API answers 404
    """The row does not exist, or the caller may not see it (404, never 403)."""


class PartnerReadOnly(Exception):  # 07 §7.2: the partner reads ``partner`` rows, never writes
    """The partner may read ``partner``-visible rows but never write them (07 §7.2)."""


class BuiltinPrinciple(Exception):  # built-in packs are read-only through the console (403)
    """Built-in principle packs are read-only through the console (403)."""


class BadCursor(Exception):  # the keyset cursor is not one this store wrote
    """The keyset cursor is not one this store wrote."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _bounded(value: str | None, limit: int) -> str | None:
    """Clip text to a column's CHECK so a row is never refused for length."""
    return None if value is None else value[:limit]


def encode_cursor(at: datetime, run_id: int) -> str:
    """An opaque ``(started_at, id)`` keyset cursor (06 §6.2 GET /activity)."""
    payload = json.dumps({"t": at.isoformat(), "i": run_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_cursor(value: str | None) -> tuple[datetime, int] | None:
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        at, run_id = datetime.fromisoformat(data["t"]), data["i"]
        if not isinstance(run_id, int) or at.tzinfo is None:
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise BadCursor("The cursor is not valid") from None
    return at, run_id


def _assignments(given: Mapping[str, Any], editable: tuple[str, ...]) -> tuple[str, dict[str, Any]]:
    """SET fragments and bound values for the fields present in ``given`` (unset keeps stored)."""
    parts, values = [], {}
    for field in editable:
        if field not in given:
            continue
        values[field] = _json(given[field]) if field in JSONB_FIELDS else given[field]
        parts.append(f"{field} = " + (f"CAST(:{field} AS jsonb)" if field in JSONB_FIELDS
                                      else f":{field}"))
    return ", ".join(parts), values


async def _scope(connection: AsyncConnection, person_key: str, viewer_key: str | None) -> str | None:
    """``owner``, ``partner`` or None: what ``viewer_key`` may see of ``person_key``'s data."""
    if viewer_key is None or viewer_key == person_key:
        return "owner"
    partner = await connection.scalar(text(
        "SELECT partner_person_key FROM health_profiles WHERE person_key = :person"),
        {"person": person_key})
    return "partner" if partner == viewer_key else None


async def _versioned(
    connection: AsyncConnection, *, table: str, pk_where: str, pk_values: dict[str, Any],
    version: int, set_sql: str, set_values: dict[str, Any], returning: str,
) -> RowMapping | None:
    """One optimistic UPDATE; VersionConflict when the row exists but the version moved.

    ``table``, ``pk_where``, ``set_sql`` and ``returning`` are code constants built by the
    callers; only the values are bound parameters.
    """
    assignments = f"{set_sql}, version = version + 1" if set_sql else "version = version + 1"
    row = (await connection.execute(text(f"""
        UPDATE {table} SET {assignments} WHERE {pk_where} AND version = :version
        RETURNING {returning}
    """), {**pk_values, **set_values, "version": version})).mappings().first()
    if row is not None:
        return row
    if await connection.scalar(text(f"SELECT 1 FROM {table} WHERE {pk_where}"), pk_values):
        raise VersionConflict("This row changed since you loaded it")
    return None


@dataclass(frozen=True)
class ActivityEntry:
    """One activity row (06 §6.2 GET /activity): a routine run with its routine's name."""

    routine: str
    run: RoutineRun


async def ensure_profile(
    engine: AsyncEngine, person_key: str, *, conditions: Mapping[str, bool | None] | None = None,
) -> HealthProfile:
    """The person's profile, 15 routine rows and default principle, idempotently (HB-03).

    Inserts ``health_profiles``, one ``health_routines`` row per ``ROUTINE_DEFAULTS`` entry
    (05 §5.1 defaults; ``config`` stays ``{}`` — config models apply defaults at read) and,
    only when this call creates the profile row and the person has no active principles yet,
    ``mediterranean`` at position 0 firm (04 §4.4's default active set). The activation is
    first-ensure-only (lead ruling 2026-12-20): a re-ensure never re-adds it, so an explicit
    clear-all is not undone by the worker's next tick. Existing rows are never touched, so
    a second call creates no duplicates. ``conditions`` overrides
    ``enabled`` for the named routines at insert time only; per the lead ruling every caller
    must pass resolved conditions for the five HealthHub-conditional routines (``morning``,
    ``evening``, ``cycle``, ``lifehub_insights``, ``journal_summary``), ``False`` or
    ``None`` (stored as disabled) when a condition cannot be resolved, and reconcile already-inserted rows via
    ``update_routine``. Unknown routine names raise ValueError.
    """
    unknown = set(conditions or ()) - set(ROUTINE_DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown routine names in conditions: {sorted(unknown)}")
    defaults = [
        {"routine": name, "enabled": bool((conditions or {}).get(name, d.enabled)),
         "at_time": d.at_time.isoformat() if d.at_time else None,
         "weekday": d.weekday, "delivery": d.delivery}
        for name, d in ROUTINE_DEFAULTS.items()
    ]
    async with engine.begin() as connection:
        created = await connection.scalar(text(
            "INSERT INTO health_profiles (person_key) VALUES (:person) "
            "ON CONFLICT (person_key) DO NOTHING RETURNING person_key"), {"person": person_key})
        await connection.execute(text("""
            INSERT INTO health_routines (person_key, routine, enabled, at_time, weekday, delivery)
            SELECT :person, r.routine, r.enabled, CAST(r.at_time AS time), r.weekday, r.delivery
            FROM jsonb_to_recordset(CAST(:defaults AS jsonb))
                AS r(routine text, enabled boolean, at_time text, weekday smallint, delivery text)
            ON CONFLICT (person_key, routine) DO NOTHING
        """), {"person": person_key, "defaults": _json(defaults)})
        # HB-12: upsert the built-in library (fills a seeded_rev NULL stub) so the
        # activation's FK holds; a current library costs one count query.
        await seed_builtin_principles(connection, BUILTINS, SEED_REV)
        if created is not None:
            # First ensure only: the default active set is written when this call creates the
            # profile row, never on a re-ensure — an explicit clear-all must stick (HB-21's
            # worker tick calls ensure_profile for every healthhub person on every tick).
            await connection.execute(text("""
                INSERT INTO health_person_principles (person_key, principle_id, position, strictness)
                SELECT :person, 'mediterranean', 0, 'firm'
                WHERE NOT EXISTS (SELECT 1 FROM health_person_principles WHERE person_key = :person)
                ON CONFLICT (person_key, principle_id) DO NOTHING
            """), {"person": person_key})
        row = (await connection.execute(text(
            f"SELECT {PROFILE_COLS} FROM health_profiles WHERE person_key = :person"),
            {"person": person_key})).mappings().one()
    return HealthProfile.model_validate(dict(row))


async def get_profile(engine: AsyncEngine, person_key: str) -> HealthProfile | None:
    """One profile row, or None."""
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {PROFILE_COLS} FROM health_profiles WHERE person_key = :person"),
            {"person": person_key})).mappings().first()
    return HealthProfile.model_validate(dict(row)) if row is not None else None


async def list_connected_profiles(engine: AsyncEngine) -> list[HealthProfile]:
    """Enabled profiles with a HealthHub account linked — the worker's tick set (05 §5.1)."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {PROFILE_COLS} FROM health_profiles
            WHERE enabled AND healthhub_account_id IS NOT NULL ORDER BY person_key
        """))
        return [HealthProfile.model_validate(dict(row)) for row in rows.mappings()]


async def list_profiles_with_rooms(engine: AsyncEngine) -> list[HealthProfile]:
    """Profiles with a stored Matrix health room, regardless of enabled or connection."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {PROFILE_COLS} FROM health_profiles
            WHERE matrix_room IS NOT NULL ORDER BY person_key
        """))
        return [HealthProfile.model_validate(dict(row)) for row in rows.mappings()]


async def has_matrix_room(engine: AsyncEngine, person_key: str) -> bool:
    """Whether the person can talk to Hale on Matrix: Hale's own room, or a room set by hand."""
    async with engine.connect() as connection:
        return bool(await connection.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM bee_matrix_rooms
                           WHERE bee_id = 'health' AND person_key = :person AND state = 'open')
                OR EXISTS (SELECT 1 FROM health_profiles
                           WHERE person_key = :person AND matrix_room IS NOT NULL)
        """), {"person": person_key}))


async def update_profile(
    engine: AsyncEngine, person_key: str, data: ProfileUpdate,
) -> HealthProfile | None:
    """Apply a profile PUT with its optimistic ``version``; None when the profile is absent.

    HealthHub-subset fields (``want_*``, targets) raise ValueError: the API patches those
    through the HealthHub client, never here (06 §6.2).
    """
    given = data.model_dump(exclude_unset=True, exclude={"version"})
    if HEALTHHUB_PROFILE_FIELDS & given.keys():
        raise ValueError("HealthHub profile fields go through the HealthHub client, not the store")
    set_sql, set_values = _assignments(given, PROFILE_EDITABLE)
    if set_values:
        set_sql += ", updated_at = now()"
    async with engine.begin() as connection:
        row = await _versioned(
            connection, table="health_profiles", pk_where="person_key = :person",
            pk_values={"person": person_key}, version=data.version, set_sql=set_sql,
            set_values=set_values, returning=PROFILE_COLS)
    return HealthProfile.model_validate(dict(row)) if row is not None else None


async def set_connection(
    engine: AsyncEngine, person_key: str, *, healthhub_account_id: int | None = None,
    lifehub_account_id: int | None = None, healthhub_subject: str | None = None,
    partner_person_key: str | None = None,
) -> HealthProfile | None:
    """Store a connection test's outcome (06 §6.2): account links, HealthHub subject and the
    partner derived from ``/people``. None keeps the stored value; the version is not bumped."""
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            UPDATE health_profiles SET
                healthhub_account_id = coalesce(CAST(:hh AS bigint), healthhub_account_id),
                lifehub_account_id = coalesce(CAST(:lh AS bigint), lifehub_account_id),
                healthhub_subject = coalesce(CAST(:subj AS text), healthhub_subject),
                partner_person_key = coalesce(CAST(:partner AS text), partner_person_key),
                updated_at = now()
            WHERE person_key = :person RETURNING {PROFILE_COLS}
        """), {"person": person_key, "hh": healthhub_account_id, "lh": lifehub_account_id,
               "subj": healthhub_subject, "partner": partner_person_key})).mappings().first()
    return HealthProfile.model_validate(dict(row)) if row is not None else None


async def find_person_by_matrix_id(engine: AsyncEngine, mxid: str) -> str | None:
    """The local person key for a verified Matrix id (identity link or a profile subject)."""
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT p.key FROM people p WHERE p.enabled AND (
                EXISTS (SELECT 1 FROM person_identities i WHERE i.person_key = p.key
                        AND i.kind = 'matrix' AND i.trust = 'verified' AND i.value = :mxid)
                OR EXISTS (SELECT 1 FROM health_profiles hp WHERE hp.person_key = p.key
                           AND hp.healthhub_subject = :mxid))
            ORDER BY p.key LIMIT 1
        """), {"mxid": mxid})


async def list_routines(engine: AsyncEngine, person_key: str) -> list[HealthRoutine]:
    """The person's routine rows, by name."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {ROUTINE_COLS} FROM health_routines WHERE person_key = :person ORDER BY routine
        """), {"person": person_key})
        return [HealthRoutine.model_validate(dict(row)) for row in rows.mappings()]


async def update_routine(
    engine: AsyncEngine, person_key: str, routine: str, data: RoutineUpdate,
) -> HealthRoutine | None:
    """Apply a routine PUT with its optimistic ``version``; ``config`` is validated first."""
    if routine not in ROUTINE_DEFAULTS:
        raise ValueError("Unknown routine")
    given = data.model_dump(exclude_unset=True, exclude={"version"})
    if "config" in given:
        parse_routine_config(routine, given["config"])  # ValueError on an invalid shape
    set_sql, set_values = _assignments(given, ROUTINE_EDITABLE)
    async with engine.begin() as connection:
        row = await _versioned(
            connection, table="health_routines", pk_where="person_key = :person AND routine = :routine",
            pk_values={"person": person_key, "routine": routine}, version=data.version,
            set_sql=set_sql, set_values=set_values, returning=ROUTINE_COLS)
    return HealthRoutine.model_validate(dict(row)) if row is not None else None


async def claim_slot(
    engine: AsyncEngine, routine_id: int, slot: str, *,
    now: datetime | None = None, stale_minutes: int = STALE_CLAIM_MINUTES,
) -> int | None:
    """Claim a routine slot by inserting its run row; None when the slot is already claimed.

    The UNIQUE(routine_id, slot) conflict means the slot ran or is running; only a stale
    ``running`` row — older than ``stale_minutes`` (03 §3.2: 15) — is reclaimed in place and
    returned. ``now`` fixes the clock for tests.
    """
    async with engine.begin() as connection:
        claimed = await connection.scalar(text("""
            INSERT INTO health_routine_runs (routine_id, slot, status, started_at)
            VALUES (:routine, :slot, 'running', coalesce(CAST(:now AS timestamptz), now()))
            ON CONFLICT (routine_id, slot) DO UPDATE SET status = 'running',
                started_at = coalesce(CAST(:now AS timestamptz), now()), finished_at = NULL,
                reason = NULL, trace_id = NULL, message_md = NULL, job_id = NULL
            WHERE health_routine_runs.status = 'running' AND health_routine_runs.started_at
                < coalesce(CAST(:now AS timestamptz), now()) - make_interval(mins => :stale)
            RETURNING id
        """), {"routine": routine_id, "slot": slot, "now": now, "stale": stale_minutes})
    return None if claimed is None else int(claimed)


async def finish_run(
    engine: AsyncEngine, run_id: int, status: RunStatus, *, reason: str | None = None,
    trace_id: int | None = None, message_md: str | None = None, job_id: int | None = None,
    now: datetime | None = None,
) -> bool:
    """Finish a claimed run (ok/skipped/failed); False when it is not ``running`` any more."""
    if status not in RUN_RESULT_STATUSES:
        raise ValueError("A run finishes ok, skipped or failed")
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE health_routine_runs SET status = :status, reason = :reason,
                trace_id = CAST(:trace_id AS bigint), message_md = :message_md,
                job_id = CAST(:job_id AS bigint),
                finished_at = coalesce(CAST(:now AS timestamptz), now())
            WHERE id = :id AND status = 'running' RETURNING id
        """), {"id": run_id, "status": status, "reason": _bounded(reason, 500),
               "trace_id": trace_id, "message_md": message_md, "job_id": job_id,
               "now": now}) is not None


async def record_routine_result(
    engine: AsyncEngine, routine_id: int, status: RoutineLastStatus, *,
    error: str | None = None, now: datetime | None = None,
) -> bool:
    """Bookkeep a finished run on the routine row (05 §5.1); the version is not bumped.

    ``ok`` resets the consecutive-failure counter and stamps ``last_ok_at``; ``failed``
    increments it and keeps a bounded ``last_error``; ``skipped`` leaves the counter
    untouched. The pause at 3 failures and its alert are the worker's decision (HB-21).
    """
    if status not in RUN_RESULT_STATUSES:
        raise ValueError("A routine result is ok, skipped or failed")
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE health_routines SET last_run_at = coalesce(CAST(:now AS timestamptz), now()),
                last_status = CAST(:status AS text),
                last_error = CASE WHEN CAST(:status AS text) = 'failed'
                    THEN CAST(:error AS text) ELSE NULL END,
                last_ok_at = CASE WHEN CAST(:status AS text) = 'ok'
                    THEN coalesce(CAST(:now AS timestamptz), now()) ELSE last_ok_at END,
                failures = CASE WHEN CAST(:status AS text) = 'ok' THEN 0
                    WHEN CAST(:status AS text) = 'failed' THEN failures + 1 ELSE failures END
            WHERE id = :id RETURNING id
        """), {"id": routine_id, "status": status, "error": _bounded(error, 500),
               "now": now}) is not None


async def list_activity(
    engine: AsyncEngine, person_key: str, *, cursor: str | None = None, limit: int = DEFAULT_PAGE,
) -> tuple[list[ActivityEntry], str | None]:
    """One page of the person's routine runs, newest first, with the next keyset cursor.

    Chat turns live in HealthHub and are merged API-side (HB-22); this is the Biflok half
    of 06 §6.2 GET /activity.
    """
    if not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"The limit must be between 1 and {MAX_PAGE}")
    where, values = "r.person_key = :person", {"person": person_key, "limit": limit}
    after = decode_cursor(cursor)
    if after is not None:
        where += " AND (u.started_at, u.id) < (:after_at, :after_id)"
        values["after_at"], values["after_id"] = after
    columns = ", ".join(f"u.{field}" for field in RUN_FIELDS)
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT r.routine, {columns} FROM health_routine_runs u
            JOIN health_routines r ON r.id = u.routine_id
            WHERE {where} ORDER BY u.started_at DESC, u.id DESC LIMIT :limit
        """), values)
        entries = [ActivityEntry(routine=row["routine"], run=RoutineRun.model_validate(
            {field: row[field] for field in RUN_FIELDS})) for row in rows.mappings()]
    following = None
    if len(entries) == limit:
        last = entries[-1].run
        following = encode_cursor(last.started_at or datetime.now(UTC), last.id)
    return entries, following


async def list_recent_runs(
    engine: AsyncEngine, person_key: str, since: datetime,
    routines: Sequence[str] | None = None, limit: int = 200,
) -> list[ActivityEntry]:
    """Routine runs for a person since ``since`` (overview next-due state), optionally
    restricted to the given routine names so busy interval routines cannot crowd them out."""
    columns = ", ".join(f"u.{field}" for field in RUN_FIELDS)
    where = "r.person_key = :person AND u.started_at >= :since"
    values: dict[str, Any] = {"person": person_key, "since": since, "limit": limit}
    if routines is not None:
        where += " AND r.routine = ANY(CAST(:routines AS text[]))"
        values["routines"] = list(routines)
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT r.routine, {columns} FROM health_routine_runs u
            JOIN health_routines r ON r.id = u.routine_id
            WHERE {where} ORDER BY u.started_at DESC, u.id DESC LIMIT :limit
        """), values)
        return [ActivityEntry(routine=row["routine"], run=RoutineRun.model_validate(
            {field: row[field] for field in RUN_FIELDS})) for row in rows.mappings()]


async def seed_builtin_principles(
    connection: AsyncConnection, builtins: Sequence[HealthPrinciple], seed_rev: int,
) -> int:
    """Upsert the built-in principle library (HB-12); returns the number of rows written.

    A built-in row is rewritten only when its ``seeded_rev`` is NULL (HB-03's stub) or older
    than ``seed_rev``; a current library costs one count query. Never a conflicting INSERT:
    ``ON CONFLICT (id) DO UPDATE ... WHERE`` the stored row is an outdated built-in, so a
    custom row is never touched (``kind = 'builtin'`` guard).
    """
    current = await connection.scalar(text("""
        SELECT count(*) FROM health_principles
        WHERE id = ANY(CAST(:ids AS text[])) AND kind = 'builtin' AND seeded_rev >= :rev
    """), {"ids": [p.id for p in builtins], "rev": seed_rev})
    if current == len(builtins):
        return 0
    written = 0
    for pack in builtins:
        done = await connection.scalar(text("""
            INSERT INTO health_principles (id, kind, title, summary, category, rules, targets,
                scoring, sources, seeded_rev, rev)
            VALUES (:id, 'builtin', :title, :summary, :category, CAST(:rules AS jsonb),
                CAST(:targets AS jsonb), CAST(:scoring AS jsonb), CAST(:sources AS jsonb), :rev, 1)
            ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, summary = EXCLUDED.summary,
                category = EXCLUDED.category, rules = EXCLUDED.rules, targets = EXCLUDED.targets,
                scoring = EXCLUDED.scoring, sources = EXCLUDED.sources,
                seeded_rev = EXCLUDED.seeded_rev, rev = health_principles.rev + 1,
                deleted_at = NULL, updated_at = now()
            WHERE health_principles.kind = 'builtin' AND (health_principles.seeded_rev IS NULL
                OR health_principles.seeded_rev < EXCLUDED.seeded_rev)
            RETURNING id
        """), {"id": pack.id, "title": pack.title, "summary": pack.summary,
               "category": pack.category, "rev": seed_rev,
               "rules": json.dumps([r.model_dump() for r in pack.rules]),
               "targets": json.dumps(pack.targets),
               "scoring": None if pack.scoring is None else json.dumps(pack.scoring),
               "sources": json.dumps([s.model_dump(exclude_none=True) for s in pack.sources])})
        written += done is not None
    return written


async def list_principles(
    engine: AsyncEngine, person_key: str,
) -> tuple[list[HealthPrinciple], list[PersonPrinciple]]:
    """The library (built-ins plus the person's own customs) and the active set, in order."""
    async with engine.connect() as connection:
        library = await connection.execute(text(f"""
            SELECT {PRINCIPLE_COLS} FROM health_principles
            WHERE deleted_at IS NULL AND (kind = 'builtin' OR owner_person = :person)
            ORDER BY kind, id
        """), {"person": person_key})
        active = await connection.execute(text(f"""
            SELECT {PERSON_PRINCIPLE_COLS} FROM health_person_principles
            WHERE person_key = :person ORDER BY position, principle_id
        """), {"person": person_key})
    return ([HealthPrinciple.model_validate(dict(row)) for row in library.mappings()],
            [PersonPrinciple.model_validate(dict(row)) for row in active.mappings()])


_SLUG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def _ascii_fold(char: str) -> str:
    """One character's ASCII base letters under NFKD (é → e, å → a); '' when it has none."""
    return unicodedata.normalize("NFKD", char).encode("ascii", "ignore").decode("ascii").lower()


def _new_principle_id(title: str) -> str:
    """A custom pack's slug (03 §3.2 pattern): the title slugified plus a unique suffix.

    Migration 0073 constrains the id with CHECK (id ~ '^[a-z][a-z0-9-]{1,47}$') — ASCII
    only, a leading letter, 2-48 chars — while ``PrincipleCreate.title`` allows any 1-80
    chars (HB-02), so the slug is built to conform: each character is NFKD-folded to its
    ASCII base letters when it has them (é → e, å → a) and mapped to '-' otherwise (æ, ø,
    punctuation, spaces); leading digits and dashes are stripped, falling back to 'pack',
    and the unique suffix keeps the total within 2-48 chars.
    """
    slug = "".join(
        folded if folded and all(ch in _SLUG_CHARS for ch in folded) else "-"
        for folded in (_ascii_fold(c) for c in title.lower())
    )
    slug = "-".join(part for part in slug.split("-") if part)
    slug = slug.lstrip("-0123456789")[:30].strip("-")
    return f"{slug or 'pack'}-{uuid4().hex[:8]}"[:48]


async def create_principle(
    engine: AsyncEngine, person_key: str, data: PrincipleCreate,
) -> HealthPrinciple:
    """Insert a custom pack owned by the person; the id is generated from the title."""
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO health_principles (id, kind, owner_person, title, summary, category,
                rules, targets, sources)
            VALUES (:id, 'custom', :person, :title, :summary, :category,
                CAST(:rules AS jsonb), CAST(:targets AS jsonb), CAST(:sources AS jsonb))
            RETURNING {PRINCIPLE_COLS}
        """), {"id": _new_principle_id(data.title), "person": person_key, "title": data.title,
               "summary": data.summary, "category": data.category,
               "rules": _json([r.model_dump() for r in data.rules]),
               "targets": _json(data.targets),
               "sources": _json([s.model_dump() for s in data.sources])})).mappings().one()
    return HealthPrinciple.model_validate(dict(row))


async def duplicate_principle(
    engine: AsyncEngine, person_key: str, principle_id: str,
) -> HealthPrinciple | None:
    """POST /principles/{id}/duplicate (06 §6.2): a custom copy of a visible pack (built-in
    or the person's own), owned by the person and not activated; None when not visible."""
    async with engine.begin() as connection:
        source = (await connection.execute(text(
            "SELECT title FROM health_principles WHERE id = :id AND deleted_at IS NULL "
            "AND (kind = 'builtin' OR owner_person = :person)"),
            {"id": principle_id, "person": person_key})).mappings().first()
        if source is None:
            return None
        title = f"Copy of {source['title']}"[:80]  # bound as :title below, never in SQL text
        row = (await connection.execute(text(f"""
            INSERT INTO health_principles (id, kind, owner_person, title, summary, category,
                rules, targets, scoring, sources)
            SELECT :new_id, 'custom', :person, :title, summary, category, rules, targets,
                scoring, sources FROM health_principles WHERE id = :id
            RETURNING {PRINCIPLE_COLS}
        """), {"new_id": _new_principle_id(title), "person": person_key, "title": title,
               "id": principle_id})).mappings().one()
    return HealthPrinciple.model_validate(dict(row))


async def _own_principle(
    connection: AsyncConnection, person_key: str, principle_id: str,
) -> RowMapping | None:
    """The stored custom pack, or None; built-ins raise BuiltinPrinciple (403, not 404)."""
    stored = (await connection.execute(text(
        "SELECT kind, owner_person FROM health_principles WHERE id = :id AND deleted_at IS NULL"),
        {"id": principle_id})).mappings().first()
    if stored is None:
        return None
    if stored["kind"] == "builtin":
        raise BuiltinPrinciple("Built-in principle packs are read-only")
    return stored if stored["owner_person"] == person_key else None


async def update_principle(
    engine: AsyncEngine, person_key: str, principle_id: str, data: PrincipleUpdate,
) -> HealthPrinciple | None:
    """Apply a custom-pack PUT with its ``rev`` lock; built-ins raise BuiltinPrinciple."""
    given = data.model_dump(exclude_unset=True, exclude={"rev"})
    set_sql, set_values = _assignments(given, PRINCIPLE_EDITABLE)
    if set_values:
        set_sql += ", updated_at = now()"
    async with engine.begin() as connection:
        if await _own_principle(connection, person_key, principle_id) is None:
            return None
        row = (await connection.execute(text(f"""
            UPDATE health_principles SET {set_sql}{', ' if set_sql else ''}rev = rev + 1
            WHERE id = :id AND rev = :rev RETURNING {PRINCIPLE_COLS}
        """), {**set_values, "id": principle_id, "rev": data.rev})).mappings().first()
        if row is None:
            raise VersionConflict("This principle changed since you loaded it")
    return HealthPrinciple.model_validate(dict(row))


async def delete_principle(engine: AsyncEngine, person_key: str, principle_id: str) -> bool:
    """Soft-delete a custom pack and drop it from every active set; built-ins are refused."""
    async with engine.begin() as connection:
        if await _own_principle(connection, person_key, principle_id) is None:
            return False
        await connection.execute(text(
            "DELETE FROM health_person_principles WHERE principle_id = :id"), {"id": principle_id})
        return await connection.scalar(text("""
            UPDATE health_principles SET deleted_at = now(), updated_at = now()
            WHERE id = :id RETURNING id
        """), {"id": principle_id}) is not None


async def set_active_principles(
    engine: AsyncEngine, person_key: str, items: list[ActivePrincipleInput],
) -> list[PersonPrinciple]:
    """Replace the person's ordered active set (06 §6.2 PUT /principles/active), at most 6."""
    if len(items) > MAX_ACTIVE_PRINCIPLES:
        raise ValueError(f"At most {MAX_ACTIVE_PRINCIPLES} active principles")
    ids = [item.principle_id for item in items]
    if len(set(ids)) != len(ids):
        raise ValueError("A principle may appear only once in the active set")
    async with engine.begin() as connection:
        if ids:
            visible = await connection.scalar(text("""
                SELECT count(*) FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))
                  AND deleted_at IS NULL AND (kind = 'builtin' OR owner_person = :person)
            """), {"ids": ids, "person": person_key})
            if visible != len(ids):
                raise NotFound("Every active principle must be a visible pack")
        await connection.execute(text(
            "DELETE FROM health_person_principles WHERE person_key = :person"),
            {"person": person_key})
        for item in items:
            await connection.execute(text(f"""
                INSERT INTO health_person_principles ({PERSON_PRINCIPLE_COLS})
                VALUES (:person, :principle, :position, :strictness, :note)
            """), {"person": person_key, "principle": item.principle_id, "position": item.position,
                   "strictness": item.strictness, "note": item.note})
        rows = await connection.execute(text(f"""
            SELECT {PERSON_PRINCIPLE_COLS} FROM health_person_principles
            WHERE person_key = :person ORDER BY position, principle_id
        """), {"person": person_key})
        return [PersonPrinciple.model_validate(dict(row)) for row in rows.mappings()]


async def list_facts(
    engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None,
    confirmed_only: bool = False,
) -> list[HealthFact]:
    """The person's facts; a partner sees the ``partner``-visible ones only (07 §7.2).
    ``confirmed_only`` drops unconfirmed Hale proposals for prompt/principle use (03 §3.2)."""
    async with engine.connect() as connection:
        scope = await _scope(connection, person_key, viewer_key)
        if scope is None:
            raise NotFound("That person's facts are not visible to you")
        where = "person_key = :person AND deleted_at IS NULL"
        if scope == "partner":
            where += " AND visibility = 'partner'"
        if confirmed_only:
            where += " AND confirmed_at IS NOT NULL"
        rows = await connection.execute(text(f"""
            SELECT {FACT_COLS} FROM health_facts WHERE {where} ORDER BY created_at DESC, id DESC
        """), {"person": person_key})
        return [HealthFact.model_validate(dict(row)) for row in rows.mappings()]


async def create_fact(
    engine: AsyncEngine, person_key: str, data: FactCreate, *, source: FactSource = "user",
) -> HealthFact:
    """Insert a fact; ``user`` rows are confirmed on insert, ``hale`` proposals are not (03 §3.2)."""
    if source not in ("user", "hale"):
        raise ValueError("A fact's source is user or hale")
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO health_facts (person_key, kind, title, detail, value_num, unit,
                observed_on, valid_until, severity, visibility, source, confirmed_at)
            VALUES (:person, :kind, :title, :detail, CAST(:value_num AS numeric), :unit,
                CAST(:observed_on AS date), CAST(:valid_until AS date), :severity, :visibility,
                CAST(:source AS text),
                CASE WHEN CAST(:source AS text) = 'user' THEN now() ELSE NULL END)
            RETURNING {FACT_COLS}
        """), {"person": person_key, "source": source, **data.model_dump()})).mappings().one()
    return HealthFact.model_validate(dict(row))


async def _own_fact(
    connection: AsyncConnection, person_key: str, viewer_key: str | None,
) -> None:
    """Guard a fact write: owner only; the partner is read-only, others get NotFound."""
    scope = await _scope(connection, person_key, viewer_key)
    if scope == "partner":
        raise PartnerReadOnly("Shared facts are read-only for the partner")
    if scope is None:
        raise NotFound("That fact is not yours")


async def update_fact(
    engine: AsyncEngine, person_key: str, fact_id: int, data: FactUpdate, *,
    viewer_key: str | None = None,
) -> HealthFact | None:
    """Apply a fact PUT with its optimistic ``version``; the partner cannot write (07 §7.2)."""
    given = data.model_dump(exclude_unset=True, exclude={"version"})
    set_sql, set_values = _assignments(given, FACT_EDITABLE)
    if set_values:
        set_sql += ", updated_at = now()"
    async with engine.begin() as connection:
        await _own_fact(connection, person_key, viewer_key)
        row = await _versioned(
            connection, table="health_facts",
            pk_where="id = :id AND person_key = :person AND deleted_at IS NULL",
            pk_values={"id": fact_id, "person": person_key}, version=data.version,
            set_sql=set_sql, set_values=set_values, returning=FACT_COLS)
    return HealthFact.model_validate(dict(row)) if row is not None else None


async def confirm_fact(
    engine: AsyncEngine, person_key: str, fact_id: int, *, viewer_key: str | None = None,
) -> HealthFact | None:
    """Confirm a ``hale``-proposed fact so it may enter the prompt (03 §3.2); owner only."""
    async with engine.begin() as connection:
        await _own_fact(connection, person_key, viewer_key)
        row = (await connection.execute(text(f"""
            UPDATE health_facts SET confirmed_at = now(), version = version + 1, updated_at = now()
            WHERE id = :id AND person_key = :person AND deleted_at IS NULL RETURNING {FACT_COLS}
        """), {"id": fact_id, "person": person_key})).mappings().first()
    return HealthFact.model_validate(dict(row)) if row is not None else None


async def delete_fact(
    engine: AsyncEngine, person_key: str, fact_id: int, *, viewer_key: str | None = None,
) -> bool:
    """Soft-delete a fact; owner only."""
    async with engine.begin() as connection:
        await _own_fact(connection, person_key, viewer_key)
        return await connection.scalar(text("""
            UPDATE health_facts SET deleted_at = now(), version = version + 1, updated_at = now()
            WHERE id = :id AND person_key = :person AND deleted_at IS NULL RETURNING id
        """), {"id": fact_id, "person": person_key}) is not None


async def list_goals(
    engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None,
) -> list[HealthGoal]:
    """The person's goals; owner-only — goals carry no visibility column (03 §3.2)."""
    async with engine.connect() as connection:
        if await _scope(connection, person_key, viewer_key) != "owner":
            raise NotFound("That person's goals are not visible to you")
        rows = await connection.execute(text(f"""
            SELECT {GOAL_COLS} FROM health_goals WHERE person_key = :person ORDER BY created_at, id
        """), {"person": person_key})
        return [HealthGoal.model_validate(dict(row)) for row in rows.mappings()]


async def create_goal(engine: AsyncEngine, person_key: str, data: GoalCreate) -> HealthGoal:
    """Insert a goal (06 §6.2 POST /goals)."""
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO health_goals (person_key, metric, title, start_value, target_value,
                start_on, target_on)
            VALUES (:person, :metric, :title, CAST(:start_value AS numeric),
                CAST(:target_value AS numeric), :start_on, :target_on)
            RETURNING {GOAL_COLS}
        """), {"person": person_key, **data.model_dump()})).mappings().one()
    return HealthGoal.model_validate(dict(row))


async def update_goal(
    engine: AsyncEngine, person_key: str, goal_id: int, data: GoalUpdate, *,
    viewer_key: str | None = None,
) -> HealthGoal | None:
    """Apply a goal PUT with its optimistic ``version``; owner only."""
    given = data.model_dump(exclude_unset=True, exclude={"version"})
    set_sql, set_values = _assignments(given, GOAL_EDITABLE)
    if set_values:
        set_sql += ", updated_at = now()"
    async with engine.begin() as connection:
        if await _scope(connection, person_key, viewer_key) != "owner":
            raise NotFound("That goal is not yours")
        row = await _versioned(
            connection, table="health_goals", pk_where="id = :id AND person_key = :person",
            pk_values={"id": goal_id, "person": person_key}, version=data.version,
            set_sql=set_sql, set_values=set_values, returning=GOAL_COLS)
    return HealthGoal.model_validate(dict(row)) if row is not None else None


async def delete_goal(
    engine: AsyncEngine, person_key: str, goal_id: int, *, viewer_key: str | None = None,
) -> bool:
    """Delete a goal; owner only. Goals have no deleted_at column (03 §3.2), so it is final."""
    async with engine.begin() as connection:
        if await _scope(connection, person_key, viewer_key) != "owner":
            raise NotFound("That goal is not yours")
        return await connection.scalar(text(
            "DELETE FROM health_goals WHERE id = :id AND person_key = :person RETURNING id"),
            {"id": goal_id, "person": person_key}) is not None


# --- HG-02: journal, accomplishments and about (migration 0076, 11 §11.5) -----------------

async def _own_journal(connection: AsyncConnection, person_key: str, viewer_key: str | None) -> None:
    scope = await _scope(connection, person_key, viewer_key)
    if scope == "partner":
        raise PartnerReadOnly("Shared journal entries are read-only for the partner")
    if scope is None:
        raise NotFound("That journal is not yours")


async def _owner_only(connection: AsyncConnection, person_key: str, viewer_key: str | None, message: str) -> None:
    if await _scope(connection, person_key, viewer_key) != "owner":
        raise NotFound(message)


async def _dated_list(connection: AsyncConnection, *, table: str, cols: str, date_col: str,
                      model: Any, clauses: list[str], params: dict[str, Any]) -> list[Any]:
    rows = await connection.execute(text(
        f"SELECT {cols} FROM {table} WHERE {' AND '.join(clauses)} "
        f"ORDER BY {date_col} DESC, id DESC LIMIT :limit"), params)
    return [model.model_validate(dict(row)) for row in rows.mappings()]


async def create_journal(engine: AsyncEngine, person_key: str, data: JournalCreate, *,
                         viewer_key: str | None = None) -> JournalEntry:
    async with engine.begin() as connection:
        await _own_journal(connection, person_key, viewer_key)
        row = (await connection.execute(text(f"""
            INSERT INTO health_journal (person_key, entry_on, entry, positives, negatives,
                symptoms, mood, energy, visibility)
            VALUES (:person, :entry_on, :entry, CAST(:positives AS text[]),
                CAST(:negatives AS text[]), CAST(:symptoms AS text[]), :mood, :energy, :visibility)
            RETURNING {JOURNAL_COLS}"""), {"person": person_key, **data.model_dump()})).mappings().one()
    return JournalEntry.model_validate(dict(row))


async def list_journal(engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None,
                       date_from: date | None = None, date_to: date | None = None,
                       limit: int = 100, before: tuple[date, int] | None = None) -> list[JournalEntry]:
    """Owner sees all entries; a linked partner sees ``partner``-visible entries only.

    ``before`` is a keyset ``(entry_on, id)``: only older entries are returned (HG-05 paging)."""
    if not 1 <= limit <= 500:
        raise ValueError("The journal limit must be 1-500")
    async with engine.connect() as connection:
        scope = await _scope(connection, person_key, viewer_key)
        if scope is None:
            raise NotFound("That person's journal is not visible to you")
        clauses, params = ["person_key = :person"], {"person": person_key, "limit": limit}
        if scope == "partner":
            clauses.append("visibility = 'partner'")
        if date_from is not None:
            clauses.append("entry_on >= CAST(:date_from AS date)")
            params["date_from"] = date_from
        if date_to is not None:
            clauses.append("entry_on <= CAST(:date_to AS date)")
            params["date_to"] = date_to
        if before is not None:
            clauses.append("(entry_on, id) < (CAST(:before_on AS date), :before_id)")
            params["before_on"], params["before_id"] = before
        return await _dated_list(connection, table="health_journal", cols=JOURNAL_COLS,
                                 date_col="entry_on", model=JournalEntry, clauses=clauses, params=params)


async def update_journal(engine: AsyncEngine, person_key: str, entry_id: int, data: JournalUpdate, *,
                         viewer_key: str | None = None) -> JournalEntry | None:
    given = data.model_dump(exclude_unset=True)
    params: dict[str, Any] = {"id": entry_id, "person": person_key}
    casts = {"entry_on": "date", "positives": "text[]", "negatives": "text[]", "symptoms": "text[]"}
    parts = []
    for field in JOURNAL_EDITABLE:
        if field in given:
            params[field] = given[field]
            parts.append(f"{field} = CAST(:{field} AS {casts[field]})" if field in casts
                         else f"{field} = :{field}")
    async with engine.begin() as connection:
        await _own_journal(connection, person_key, viewer_key)
        sql = (f"UPDATE health_journal SET {', '.join(parts)} "
               f"WHERE id = :id AND person_key = :person RETURNING {JOURNAL_COLS}" if parts
               else f"SELECT {JOURNAL_COLS} FROM health_journal WHERE id = :id AND person_key = :person")
        row = (await connection.execute(text(sql), params)).mappings().first()
    return JournalEntry.model_validate(dict(row)) if row is not None else None


async def delete_journal(engine: AsyncEngine, person_key: str, entry_id: int, *,
                         viewer_key: str | None = None) -> bool:
    async with engine.begin() as connection:
        await _own_journal(connection, person_key, viewer_key)
        return await connection.scalar(text(
            "DELETE FROM health_journal WHERE id = :id AND person_key = :person RETURNING id"),
            {"id": entry_id, "person": person_key}) is not None


async def create_accomplishment(engine: AsyncEngine, person_key: str, data: AccomplishmentCreate, *,
                                viewer_key: str | None = None) -> Accomplishment:
    async with engine.begin() as connection:
        await _owner_only(connection, person_key, viewer_key, "That accomplishment is not yours")
        row = (await connection.execute(text(f"""
            INSERT INTO health_accomplishments (person_key, text, achieved_on)
            VALUES (:person, :text, :achieved_on) RETURNING {ACCOMPLISHMENT_COLS}"""),
            {"person": person_key, **data.model_dump()})).mappings().one()
    return Accomplishment.model_validate(dict(row))


async def list_accomplishments(engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None,
                               date_from: date | None = None, date_to: date | None = None,
                               limit: int = 100) -> list[Accomplishment]:
    """Owner only: accomplishments carry no visibility column (0076)."""
    if not 1 <= limit <= 500:
        raise ValueError("The accomplishment limit must be 1-500")
    async with engine.connect() as connection:
        await _owner_only(connection, person_key, viewer_key, "That person's accomplishments are not yours")
        clauses, params = ["person_key = :person"], {"person": person_key, "limit": limit}
        if date_from is not None:
            clauses.append("achieved_on >= CAST(:date_from AS date)")
            params["date_from"] = date_from
        if date_to is not None:
            clauses.append("achieved_on <= CAST(:date_to AS date)")
            params["date_to"] = date_to
        return await _dated_list(connection, table="health_accomplishments",
                                 cols=ACCOMPLISHMENT_COLS, date_col="achieved_on",
                                 model=Accomplishment, clauses=clauses, params=params)


async def delete_accomplishment(engine: AsyncEngine, person_key: str, accomplishment_id: int, *,
                                viewer_key: str | None = None) -> bool:
    async with engine.begin() as connection:
        await _owner_only(connection, person_key, viewer_key, "That accomplishment is not yours")
        return await connection.scalar(text(
            "DELETE FROM health_accomplishments WHERE id = :id AND person_key = :person RETURNING id"),
            {"id": accomplishment_id, "person": person_key}) is not None


async def get_about(engine: AsyncEngine, person_key: str, *, viewer_key: str | None = None) -> About:
    """Owner only; an absent row is empty text at rev 0."""
    async with engine.connect() as connection:
        await _owner_only(connection, person_key, viewer_key, "That person's about text is not visible to you")
        row = (await connection.execute(text(
            f"SELECT {ABOUT_COLS} FROM health_about WHERE person_key = :person"),
            {"person": person_key})).mappings().first()
    return About.model_validate(dict(row)) if row is not None else About(
        person_key=person_key, text="", rev=0, updated_by=None, updated_at=None)


async def set_about(engine: AsyncEngine, person_key: str, data: AboutUpdate, *,
                    viewer_key: str | None = None, reverted_from: int | None = None) -> About:
    """Owner only; a write increments ``rev`` and appends a revision (HG-04).

    ``expected_rev`` guards overwrites. Text identical to the stored text writes nothing and
    returns the current row, so a reflection or import that changes nothing causes no churn.
    """
    async with engine.begin() as connection:
        await _owner_only(connection, person_key, viewer_key, "That person's about text is not yours")
        return await _write_about(connection, person_key, data, reverted_from=reverted_from)


async def _write_about(connection: AsyncConnection, person_key: str, data: AboutUpdate, *,
                       reverted_from: int | None = None) -> About:
    current = (await connection.execute(text(
        f"SELECT {ABOUT_COLS} FROM health_about WHERE person_key = :person FOR UPDATE"),
        {"person": person_key})).mappings().first()
    current_rev = current["rev"] if current is not None else 0
    if data.expected_rev is not None and data.expected_rev != current_rev:
        raise VersionConflict("The about text changed since you loaded it")
    if current is not None and current["text"] == data.text:
        return About.model_validate(dict(current))
    params: dict[str, Any] = {"person": person_key, "text": data.text, "author": data.updated_by,
                              "rev": current_rev + 1}
    if current is None:
        row = (await connection.execute(text(
            "INSERT INTO health_about (person_key, text, rev, updated_by, updated_at) "
            "VALUES (:person, :text, :rev, :author, now()) ON CONFLICT (person_key) DO NOTHING "
            f"RETURNING {ABOUT_COLS}"), params)).mappings().first()
    else:
        row = (await connection.execute(text(
            "UPDATE health_about SET text = :text, rev = :rev, updated_by = :author, "
            "updated_at = now() WHERE person_key = :person AND rev = :rev - 1 "
            f"RETURNING {ABOUT_COLS}"), params)).mappings().first()
    if row is None:
        raise VersionConflict("The about text changed since you loaded it")
    await connection.execute(text(
        "INSERT INTO health_about_revisions (person_key, rev, text, updated_by, reason, "
        "reverted_from, created_at) VALUES (:person, :rev, :text, :author, :reason, "
        ":reverted_from, :at)"),
        {**params, "reason": _bounded(data.reason, 500), "reverted_from": reverted_from,
         "at": row["updated_at"]})
    return About.model_validate(dict(row))


async def list_about_revisions(engine: AsyncEngine, person_key: str, *,
                               viewer_key: str | None = None, limit: int = 50) -> list[AboutRevision]:
    """Owner only; newest first, each with the previous revision's text for a diff."""
    if not 1 <= limit <= 500:
        raise ValueError("The revision limit must be 1-500")
    async with engine.connect() as connection:
        await _owner_only(connection, person_key, viewer_key, "That person's about text is not visible to you")
        rows = await connection.execute(text(f"""
            SELECT {ABOUT_REVISION_COLS} FROM (
                SELECT *, lag(text) OVER (ORDER BY rev) AS previous_text
                FROM health_about_revisions WHERE person_key = :person) r
            ORDER BY rev DESC LIMIT :limit"""), {"person": person_key, "limit": limit})
        return [AboutRevision.model_validate(dict(row)) for row in rows.mappings()]


async def about_activity(engine: AsyncEngine, person_key: str, *,
                         after: tuple[datetime, int] | None = None,
                         limit: int = DEFAULT_PAGE) -> list[AboutRevision]:
    """About revisions for the Activity feed, keyed by ``(created_at, id)`` like runs."""
    where, values = "", {"person": person_key, "limit": limit}
    if after is not None:
        where = "WHERE (r.created_at, r.id) < (:after_at, :after_id)"
        values["after_at"], values["after_id"] = after
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {ABOUT_REVISION_COLS} FROM (
                SELECT *, lag(text) OVER (ORDER BY rev) AS previous_text
                FROM health_about_revisions WHERE person_key = :person) r
            {where} ORDER BY r.created_at DESC, r.id DESC LIMIT :limit"""), values)
        return [AboutRevision.model_validate(dict(row)) for row in rows.mappings()]


async def revert_about(engine: AsyncEngine, person_key: str, rev: int, *,
                       viewer_key: str | None = None, expected_rev: int | None = None,
                       actor: str | None = None) -> About:
    """Owner only: append a new revision copying ``rev`` (``reverted_from``).

    ``expected_rev`` guards against a revision written since the caller listed them;
    ``actor`` (an admin acting for the person) is named in the reason."""
    async with engine.begin() as connection:
        await _owner_only(connection, person_key, viewer_key, "That person's about text is not yours")
        old = await connection.scalar(text(
            "SELECT text FROM health_about_revisions WHERE person_key = :person AND rev = :rev"),
            {"person": person_key, "rev": rev})
        if old is None:
            raise NotFound("That about revision does not exist")
        return await _write_about(connection, person_key, AboutUpdate(
            text=old, updated_by="user", expected_rev=expected_rev,
            reason=f"Reverted to revision {rev}" + (f" by {actor}" if actor and actor != person_key else "")),
            reverted_from=rev)


async def list_documents(
    engine: AsyncEngine, person_key: str | None, *, viewer_key: str | None = None,
) -> list[HealthDocument]:
    """The person's documents; a partner sees ``partner``-visible ones only.

    ``person_key=None`` lists the household corpus: ``household``-visibility rows (03 §3.2).
    """
    async with engine.connect() as connection:
        if person_key is None:
            rows = await connection.execute(text(f"""
                SELECT {DOCUMENT_COLS} FROM health_documents
                WHERE person_key IS NULL AND deleted_at IS NULL AND visibility = 'household'
                ORDER BY created_at DESC, id DESC
            """))
            return [HealthDocument.model_validate(dict(row)) for row in rows.mappings()]
        scope = await _scope(connection, person_key, viewer_key)
        if scope is None:
            raise NotFound("That person's documents are not visible to you")
        where = "person_key = :person AND deleted_at IS NULL"
        if scope == "partner":
            where += " AND visibility = 'partner'"
        rows = await connection.execute(text(f"""
            SELECT {DOCUMENT_COLS} FROM health_documents WHERE {where}
            ORDER BY created_at DESC, id DESC
        """), {"person": person_key})
        return [HealthDocument.model_validate(dict(row)) for row in rows.mappings()]


async def pending_documents(
    engine: AsyncEngine, limit: int | None = 3,
) -> list[HealthDocument]:
    """The oldest ``pending`` documents the indexing worker picks up (HB-23); None = all."""
    limit_sql = "" if limit is None else " LIMIT :limit"
    params = {} if limit is None else {"limit": max(0, limit)}
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {DOCUMENT_COLS} FROM health_documents
            WHERE status = 'pending' AND deleted_at IS NULL
            ORDER BY created_at, id{limit_sql}
        """), params)
        return [HealthDocument.model_validate(dict(row)) for row in rows.mappings()]


async def create_document(
    engine: AsyncEngine, person_key: str | None, *, title: str, mime: DocumentMime,
    visibility: DocumentVisibility = "private", text_content: str = "", bytes_: int = 0,
    source: DocumentSource = "upload",
) -> HealthDocument:
    """Insert a document row; ``person_key=None`` is the household corpus (03 §3.2)."""
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO health_documents (person_key, title, mime, bytes, text, visibility, source)
            VALUES (:person, :title, :mime, :bytes, :text, :visibility, :source)
            RETURNING {DOCUMENT_COLS}
        """), {"person": person_key, "title": title, "mime": mime, "bytes": bytes_,
               "text": text_content, "visibility": visibility, "source": source})).mappings().one()
    return HealthDocument.model_validate(dict(row))


async def set_document_status(
    engine: AsyncEngine, document_id: int, status: DocumentStatus, *,
    error: str | None = None, chunk_count: int | None = None,
) -> bool:
    """The indexing worker's status transition (pending → indexed/failed; HB-13/HB-23)."""
    if status not in ("pending", "indexed", "failed"):
        raise ValueError("A document status is pending, indexed or failed")
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE health_documents SET status = :status, error = :error,
                chunk_count = coalesce(CAST(:chunks AS integer), chunk_count), updated_at = now()
            WHERE id = :id AND deleted_at IS NULL RETURNING id
        """), {"id": document_id, "status": status, "error": error,
               "chunks": chunk_count}) is not None


async def delete_document(
    engine: AsyncEngine, person_key: str | None, document_id: int, *,
    viewer_key: str | None = None,
) -> bool:
    """Soft-delete a document (chunks cascade); owner only, partner read-only."""
    async with engine.begin() as connection:
        if person_key is not None:
            scope = await _scope(connection, person_key, viewer_key)
            if scope == "partner":
                raise PartnerReadOnly("Shared documents are read-only for the partner")
            if scope is None:
                raise NotFound("That document is not yours")
        return await connection.scalar(text("""
            UPDATE health_documents SET deleted_at = now(), updated_at = now()
            WHERE id = :id AND person_key IS NOT DISTINCT FROM :person AND deleted_at IS NULL
            RETURNING id
        """), {"id": document_id, "person": person_key}) is not None


async def replace_chunks(
    engine: AsyncEngine, document_id: int, texts: list[str],
    embeddings: Sequence[Sequence[float]] | None = None,
) -> int:
    """Replace a document's knowledge chunks with ``texts`` in order (HB-13 indexing).

    ``embeddings``, when given, holds one 384-value vector per text, stored in ``embedding``.
    """
    for chunk in texts:
        if not 1 <= len(chunk) <= 2000:
            raise ValueError("A chunk's text must be 1-2000 characters")
    if embeddings is not None and len(embeddings) != len(texts):
        raise ValueError("Every chunk needs exactly one embedding")
    vectors = [format_embedding(e) for e in embeddings] if embeddings is not None else None
    async with engine.begin() as connection:
        await connection.execute(text(
            "DELETE FROM health_knowledge_chunks WHERE document_id = :doc"), {"doc": document_id})
        if texts:
            await connection.execute(text("""
                INSERT INTO health_knowledge_chunks (document_id, ord, text, embedding)
                SELECT :doc, r.ord, r.text, CAST(r.embedding AS vector)
                FROM jsonb_to_recordset(CAST(:chunks AS jsonb))
                    AS r(ord integer, text text, embedding text)
            """), {"doc": document_id, "chunks": _json([
                {"ord": i, "text": t, "embedding": vectors[i] if vectors else None}
                for i, t in enumerate(texts)])})
    return len(texts)


async def list_chunks(engine: AsyncEngine, document_id: int) -> list[KnowledgeChunk]:
    """A document's chunks in order."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {CHUNK_COLS} FROM health_knowledge_chunks WHERE document_id = :doc ORDER BY ord
        """), {"doc": document_id})
        return [KnowledgeChunk.model_validate(dict(row)) for row in rows.mappings()]


@dataclass(frozen=True)
class ChunkMatch:
    """One visible knowledge chunk and its hybrid score (HB-14, 04 §4.6)."""

    document_id: int
    title: str
    ord: int
    text: str
    score: float


async def search_chunks(
    engine: AsyncEngine, person_key: str, *, viewer_key: str | None,
    query: str, k: int = 5, query_vector: Sequence[float] | None = None,
) -> list[ChunkMatch]:
    """Top ``k`` visible chunks for ``query``: cosine 0.7 + ``ts_rank`` 0.3 (04 §4.6).

    ``viewer_key`` sees the person's documents as owner or linked partner (07 §7.2);
    every viewer also sees the household corpus (``person_key IS NULL`` and
    ``visibility='household'``). Deleted, pending and failed documents are excluded.
    Without ``query_vector`` a chunk matches on any word of the query that is not an English
    stop word, also as another form of it (digestion, digestive); chunks holding every word
    come first, then ``ts_rank`` decides. ``query`` and the vector ride as bound parameters only.
    """
    limit = max(1, min(int(k), MAX_SEARCH_K))
    vector = None if query_vector is None else format_embedding(query_vector)
    async with engine.connect() as connection:
        scope = await _scope(connection, person_key, viewer_key)
        if scope is None:
            raise NotFound("That person's documents are not visible to you")
        rows = await connection.execute(text("""
            WITH words AS (
                SELECT lexeme, (ts_lexize('english_stem', lexeme))[1] AS stem
                FROM unnest(to_tsvector('simple', CAST(:query AS text)))
                WHERE lexeme ~ '^[[:alnum:]]+$'
            ), q AS (
                SELECT plainto_tsquery('simple', CAST(:query AS text)) AS tsq,
                    (SELECT CAST(string_agg(lexeme || CASE WHEN length(stem) >= 4
                        THEN ' | ' || stem || ':*' ELSE '' END, ' | ') AS tsquery)
                     FROM words WHERE stem IS NOT NULL) AS any_word
            )
            SELECT c.document_id, d.title, c.ord, c.text,
                CASE WHEN CAST(:vector AS text) IS NULL THEN
                    ts_rank(c.tsv, q.any_word) + CASE WHEN c.tsv @@ q.tsq THEN 1 ELSE 0 END
                ELSE
                    :vw * (CASE WHEN c.embedding IS NULL THEN 0.0
                                ELSE 1.0 - (c.embedding <=> CAST(CAST(:vector AS text) AS vector))
                           END)
                    + :tw * ts_rank(c.tsv, q.tsq)
                END AS score
            FROM health_knowledge_chunks c
            JOIN health_documents d ON d.id = c.document_id
            CROSS JOIN q
            WHERE d.deleted_at IS NULL AND d.status = 'indexed'
                AND (
                    (d.person_key IS NULL AND d.visibility = 'household')
                    OR (CAST(:scope AS text) = 'owner' AND (
                        d.person_key = :person
                        OR (d.visibility = 'partner' AND CAST(:viewer AS text) IS NOT NULL
                            AND EXISTS (
                                SELECT 1 FROM health_profiles p
                                WHERE p.person_key = d.person_key
                                    AND p.partner_person_key = CAST(:viewer AS text)
                            ))
                    ))
                    OR (CAST(:scope AS text) = 'partner'
                        AND d.person_key = :person AND d.visibility = 'partner')
                )
                AND (
                    (CAST(:vector AS text) IS NULL AND c.tsv @@ q.any_word)
                    OR (CAST(:vector AS text) IS NOT NULL
                        AND (c.embedding IS NOT NULL OR c.tsv @@ q.tsq))
                )
            ORDER BY score DESC, d.id ASC, c.ord ASC, c.id ASC
            LIMIT :limit
        """), {"query": query, "vector": vector, "scope": scope, "person": person_key,
               "viewer": viewer_key, "vw": SEARCH_VECTOR_WEIGHT, "tw": SEARCH_TEXT_WEIGHT,
               "limit": limit})
        return [ChunkMatch(document_id=int(row["document_id"]), title=row["title"],
                           ord=int(row["ord"]), text=row["text"], score=float(row["score"]))
                for row in rows.mappings()]


async def purge_runs(
    engine: AsyncEngine, *, now: datetime | None = None, keep_days: int = RUN_RETENTION_DAYS,
) -> int:
    """Delete routine runs older than ``keep_days`` (07 §7.6: 180); returns the count."""
    if keep_days < 0:
        raise ValueError("keep_days must not be negative")
    async with engine.begin() as connection:
        result = await connection.execute(text("""
            DELETE FROM health_routine_runs WHERE started_at
                < coalesce(CAST(:now AS timestamptz), now()) - make_interval(days => :keep)
        """), {"now": now, "keep": keep_days})
        return result.rowcount or 0
