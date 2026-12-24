"""Every database read and write of the mail-triage pipeline, API and housekeeping (MT-03).

The store follows the repo's SQL conventions (``sqlalchemy.text`` over an ``AsyncEngine``, as
``accounts.py`` and ``db.py`` do) and answers the shapes in :mod:`biflok.mailtriage.models`.
The table and column names, states, actions and bounds are those of
``mail-bee-plan/02-data-model.md``; the claim statement is the one in 03 §3.2, verbatim.

Mail is untrusted data (06 §6.1). A header, subject or body excerpt only ever travels as a
bound parameter; it is never part of a SQL string, a log line or a format string. Nothing in
this module logs. Event details are built from ids, counts, states and timings, never body
text, alert text or secrets.

The profile is read from the row, not from the caller's argument, wherever a step needs it:
the API re-reads a profile before it writes, and the pipeline's loop derives its work from the
same rows, so a stale in-memory copy cannot leak into the database.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .models import (
    CLAIM_STALE_MINUTES,
    EXCERPT_CHARS,
    Action,
    Classification,
    Decision,
    DecisionKind,
    ExtractedMail,
    ItemDetail,
    ItemEvent,
    ItemSummary,
    Overview,
    OverviewProfile,
    OverviewRange,
    OverviewTotals,
    Profile,
    ProfileCreate,
    ProfileStatus,
    ProfileUpdate,
    RetryPhase,
    ScoreBucket,
    SenderCount,
    SkipReason,
    State,
    TimelineBucket,
    UserVerdict,
    computed_decision,
)

# 05 §5.1: the items list pages at most 100 rows at a time.
MAX_PAGE = 100
DEFAULT_PAGE = 50
# 03 §3.9: the classifier sees this many of the profile's latest corrections.
RECENT_CORRECTIONS = 8
# 03 §3.8 and 02 §2.4: the event kinds the pipeline writes.
EVENT_KINDS = frozenset({
    "queued", "claimed", "extracted", "rule_matched", "model_called", "model_invalid",
    "classified", "upgraded", "marked_read", "notified", "notify_failed", "retry_scheduled",
    "deferred", "skipped", "corrected", "rerun_requested", "marked_unread", "poll_failed",
    "uidvalidity_changed", "outage_alerted",
})
# 05 §5.1: the overview's three ranges, in hours, and their timeline buckets.
RANGE_HOURS = {"24h": 24, "7d": 24 * 7, "30d": 24 * 30}
# The literal the SQL embeds: bucket steps and their label format (a fixed table, never user input).
# The bucket is the local wall clock's corner (timestamptz AT TIME ZONE gives a naive local
# timestamp), so to_char labels it in the person's zone, not the session's UTC.
RANGE_BUCKET = {
    "24h": "date_trunc('hour', i.created_at AT TIME ZONE :zone)",
    "7d": "date_trunc('day', i.created_at AT TIME ZONE :zone)",
    "30d": "date_trunc('day', i.created_at AT TIME ZONE :zone)",
}
RANGE_FORMAT = {"24h": "YYYY-MM-DD HH24:00", "7d": "YYYY-MM-DD", "30d": "YYYY-MM-DD"}
# 05 §5.1: how many senders the overview names, and how many rows the attention list holds.
TOP_SENDERS = 10
ATTENTION_ROWS = 10

# A timestamp parameter whose absence may keep the stored value: a bare NULL would leave
# asyncpg unable to infer the parameter type, so the cast is explicit.
KEEP_TS = "coalesce(CAST(:{} AS timestamptz), {})"

# Every column the console's Profile reads (02 §2.1), plus what 05 computes around it.
PROFILE_FIELDS = """
    p.id, p.person_key, p.account_id, p.name, p.folder, p.enabled, p.dry_run, p.poll_seconds,
    p.backfill_unread_days, p.trusted_senders, p.important_rules, p.not_important_rules,
    p.extra_instructions, p.offer_interests, p.rules, p.uncertain_threshold,
    p.mark_important_read, p.skip_if_read, p.fetch_images, p.trusted_always_important,
    p.max_attempts, p.retry_seconds, p.max_body_chars, p.model_role, p.channels,
    p.retention_days, p.excerpt_retention_days, p.uidvalidity, p.last_seen_uid, p.last_poll_at,
    p.next_poll_at, p.last_error, p.error_since, p.outage_alerted, p.version, p.created_at,
    p.updated_at, p.created_by,
    a.id AS account_row_id, a.label AS account_label, a.config ->> 'username' AS account_username,
    a.config ->> 'host' AS account_host
"""
PROFILE_SOURCE = "mail_triage_profiles p LEFT JOIN person_accounts a ON a.id = p.account_id"
# What a PUT may change; everything else is the pipeline's or the cascade's.
PROFILE_EDITABLE = (
    "account_id", "name", "folder", "enabled", "dry_run", "poll_seconds", "backfill_unread_days",
    "trusted_senders", "important_rules", "not_important_rules", "extra_instructions",
    "offer_interests", "rules", "uncertain_threshold", "mark_important_read", "skip_if_read",
    "fetch_images", "trusted_always_important", "max_attempts", "retry_seconds",
    "max_body_chars", "model_role", "channels", "retention_days", "excerpt_retention_days",
)
# A decision's fields, copied onto the item whenever one is applied.
DECISION_FIELDS = (
    "important", "confidence", "category", "reason", "notification", "suspicious", "upgraded",
    "decided_by", "model_name",
)
ITEM_SUMMARY_FIELDS = """
    i.id, i.profile_id, i.uid, i.created_at, i.sent_at, i.from_name, i.from_addr, i.subject, i.state,
    i.important, i.upgraded, i.confidence, i.category, i.action, i.decided_by, i.model_name,
    (i.user_verdict IS NOT NULL) AS corrected, i.user_verdict
"""
# The decisions an item filter may narrow on (05 §5.1), in terms the database reads.
# These follow models.computed_decision exactly: a NULL ``important`` is not important.
DECISION_WHERE = {
    "important": "i.state = 'done' AND i.important IS TRUE AND NOT i.upgraded",
    "not_important": "i.state = 'done' AND i.important IS NOT TRUE AND NOT i.upgraded",
    "upgraded": "i.state = 'done' AND i.upgraded",
    "deferred": "i.state = 'deferred'",
    "skipped": "i.state = 'skipped'",
    "pending": "i.state IN ('new', 'processing', 'retry_wait', 'classified')",
}
ACTION_VALUES = frozenset({"marked_read", "notified", "notified_failed", "dry_run", "none"})
STATE_VALUES = frozenset({"new", "processing", "retry_wait", "classified", "done", "deferred", "skipped"})
TEXTADAPTER = TypeAdapter(Classification)


# --- Errors --------------------------------------------------------------------------------


class VersionConflict(Exception):
    """The profile changed since the console read it; the caller answered with a 409."""


class ProfileNameTaken(Exception):
    """Another profile of the same person already carries this name (02 §2.1 UNIQUE)."""


class AccountNotOwned(Exception):
    """The account is missing, not an IMAP account, or belongs to someone else."""


class BadCursor(Exception):
    """The keyset cursor is not one this store wrote."""


class ItemNotFound(Exception):
    """The item the caller named does not exist."""


# The name 08 uses for the version conflict; both spellings resolve to one error.
ProfileVersionConflict = VersionConflict


# --- Pure helpers --------------------------------------------------------------------------


def range_hours(value: str) -> int:
    """The hours an overview range spans (05 §5.1), refusing anything else."""
    try:
        return RANGE_HOURS[value]
    except KeyError:
        raise ValueError("The range must be 24h, 7d or 30d") from None


def zone(name: str | None):
    """The zone the overview buckets in, falling back to UTC for an unknown name."""
    try:
        return ZoneInfo(name) if name else ZoneInfo("UTC")
    except (KeyError, ValueError):
        return ZoneInfo("UTC")


def encode_cursor(at: datetime, item_id: int) -> str:
    """An opaque ``(created_at, id)`` keyset cursor, so a client cannot be tempted to alter it."""
    payload = json.dumps({"t": at.astimezone(UTC).isoformat(), "i": item_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_cursor(value: str | None) -> tuple[datetime, int] | None:
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        if not isinstance(data, dict) or not {"t", "i"} <= data.keys():
            raise ValueError
        at = datetime.fromisoformat(data["t"])
        item_id = data["i"]
        if not isinstance(item_id, int) or not isinstance(data["t"], str) or at.tzinfo is None:
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise BadCursor("The cursor is not valid") from None
    return at, item_id


def _link_hosts(hosts: list[str], limit: int = 20) -> list[str]:
    """Distinct hosts, in order, at most the 02 §2.2 cap (so the column's array element type holds)."""
    return list(dict.fromkeys(str(host) for host in hosts))[:limit]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _like(value: str) -> str:
    """Escape LIKE's own wildcards so a search reads a subject as text, not as a pattern."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _bounded(value: str | None, limit: int) -> str | None:
    """Clip text to a column's CHECK so a row is never refused for length."""
    if value is None:
        return None
    return value[:limit]


# The aliases PROFILE_SOURCE joins in beside the profile's own columns; only those are dropped
# from a profile mapping, so the profile's own ``account_id`` survives.
ACCOUNT_ALIASES = frozenset({"account_row_id", "account_label", "account_username", "account_host"})


def _mapping(row: Any) -> dict[str, Any]:
    return {key: value for key, value in dict(row).items() if key not in ACCOUNT_ALIASES}


def _profile_status(enabled: bool, dry_run: bool, last_error: str | None) -> ProfileStatus:
    if last_error:
        return "error"
    if not enabled:
        return "paused"
    return "dry_run" if dry_run else "active"


def _profile_row(row: Any) -> Profile:
    data = _mapping(row)
    cursor = {"uidvalidity": data.pop("uidvalidity"), "last_seen_uid": data.pop("last_seen_uid")}
    account = None
    if row["account_row_id"] is not None:
        account = {"id": row["account_row_id"], "label": row["account_label"],
                   "username": row["account_username"], "host": row["account_host"]}
    data["cursor"] = cursor
    data["account"] = account
    data["status"] = _profile_status(data["enabled"], data["dry_run"], data["last_error"])
    return Profile.model_validate(data)


def _summary(row: Any) -> ItemSummary:
    data = _mapping(row)
    data["received_at"] = data.pop("created_at")
    return ItemSummary.model_validate(
        {**data, "decision": computed_decision({"state": data["state"], "upgraded": data["upgraded"],
                                                "important": data["important"]})})


def _event_row(row: Any) -> ItemEvent:
    return ItemEvent.model_validate(dict(row))


def _decision_row(row: Any) -> Decision:
    return Decision.model_validate(dict(row))


def _address(value: Any) -> tuple[str | None, str | None]:
    """One ``From`` header split into display name and address; nothing when it is empty."""
    if not isinstance(value, str) or not value.strip():
        return None, None
    name, address = parseaddr(value)
    return name.strip() or None, address.strip() or None


def _sent_at(value: Any) -> datetime | None:
    """A ``Date`` header's text as the instant it names, or None when it cannot be read.

    A malformed date must never fail a poll (02 §2.2 stores it as null); a date without a zone
    is read as UTC.
    """
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        sent = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    return sent


def _header_time(value: Any) -> Any:
    """Keep a timestamp header (or its ISO text) as a timestamp parameter, or nothing."""
    if value is None or isinstance(value, (datetime, str)):
        return value
    return None


def extracted_fields(values: dict[str, Any]) -> dict[str, Any]:
    """The item header columns an extraction fact supplies (03 §3.3.4), as a plain dict.

    The extractor (MT-06) answers an :class:`~biflok.mailtriage.models.ExtractedMail`; this
    names the fields of it that :func:`save_extract` writes. It is a separate function so the
    items half of the store does not depend on the extractor's model.

    It also takes the shape ``mail.headers_of`` answers (03 §3.1.5) as it is: one ``from``
    address header split into a name and an address, and the ``date`` header's text read as
    the sent timestamp (or dropped when it cannot be read), so the poller needs no adapter.
    """
    from_name, from_addr = _address(values.get("from"))
    return {
        "message_id": _bounded(values.get("message_id"), 998),
        "from_addr": _bounded(values.get("from_addr") or from_addr, 998),
        "from_name": _bounded(values.get("from_name") or from_name, 998),
        "reply_to": _bounded(values.get("reply_to"), 998),
        "to_addr": _bounded(values.get("to") or values.get("to_addr"), 998),
        "subject": _bounded(values.get("subject"), 998),
        "sent_at": _header_time(values.get("sent_at") or _sent_at(values.get("date"))),
        "has_attachments": bool(values.get("has_attachments")),
        "body_source": values.get("body_source"),
        "body_excerpt": _bounded(values.get("text") or "", EXCERPT_CHARS),
        "link_hosts": _link_hosts(values.get("link_hosts") or []),
    }


async def _account_owned(connection: AsyncConnection, person_key: str, account_id: int | None) -> bool:
    """Whether the account is this person's enabled IMAP account (02 §2.1)."""
    if account_id is None:
        return True
    return bool(await connection.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM person_accounts
                       WHERE id = :id AND person_key = :person AND kind = 'imap')
    """), {"id": account_id, "person": person_key}))


# --- Profiles ------------------------------------------------------------------------------


async def list_profiles(engine: AsyncEngine, person: str | None = None) -> list[Profile]:
    """Every profile, or one person's, oldest first."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {PROFILE_FIELDS} FROM {PROFILE_SOURCE}
            WHERE CAST(:person AS text) IS NULL OR p.person_key = :person
            ORDER BY p.person_key, p.id
        """), {"person": person})
        return [_profile_row(row) for row in rows.mappings()]


async def get_profile(engine: AsyncEngine, profile_id: int) -> Profile | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {PROFILE_FIELDS} FROM {PROFILE_SOURCE} WHERE p.id = :id
        """), {"id": profile_id})).mappings().first()
        return _profile_row(row) if row is not None else None


async def create_profile(
    engine: AsyncEngine, person_key: str, data: ProfileCreate, *, created_by: str | None = None,
) -> Profile:
    """Add one profile for one person; the account must be that person's IMAP account."""
    async with engine.begin() as connection:
        if not await _account_owned(connection, person_key, data.account_id):
            raise AccountNotOwned("That is not your IMAP account")
        try:
            row = (await connection.execute(text("""
                INSERT INTO mail_triage_profiles (
                    person_key, account_id, name, folder, enabled, dry_run, poll_seconds,
                    backfill_unread_days, trusted_senders, important_rules, not_important_rules,
                    extra_instructions, offer_interests, rules, uncertain_threshold,
                    mark_important_read, skip_if_read, fetch_images, trusted_always_important,
                    max_attempts, retry_seconds, max_body_chars, model_role, channels,
                    retention_days, excerpt_retention_days, created_by
                ) VALUES (
                    :person_key, :account_id, :name, :folder, :enabled, :dry_run, :poll_seconds,
                    :backfill_unread_days, :trusted_senders, :important_rules, :not_important_rules,
                    :extra_instructions, :offer_interests, CAST(:rules AS jsonb), :uncertain_threshold,
                    :mark_important_read, :skip_if_read, :fetch_images, :trusted_always_important,
                    :max_attempts, :retry_seconds, :max_body_chars, :model_role,
                    CAST(:channels AS text[]), :retention_days, :excerpt_retention_days, :created_by
                ) RETURNING id
            """), {
                "person_key": person_key,
                "rules": _json([rule.model_dump(by_alias=True) for rule in data.rules]),
                "channels": list(data.channels),
                "created_by": created_by,
                **data.model_dump(exclude={"rules", "channels"}),
            })).scalar()
        except IntegrityError as error:
            if _unique_violation(error, "mail_triage_profiles_person_key_name_key"):
                raise ProfileNameTaken("You already have a profile with that name") from None
            raise
        created = await _profile_on(connection, row)
    if created is None:  # pragma: no cover - the row was just written in this transaction
        raise ItemNotFound("The profile vanished as it was written")
    return created


def _unique_violation(error: Exception, constraint: str) -> bool:
    """Whether a PostgreSQL integrity error is a unique-index violation of ``constraint``."""
    original = getattr(error, "orig", error)
    sqlstate = getattr(original, "sqlstate", None) or str(getattr(original, "pgcode", "") or "")
    named = getattr(original, "constraint_name", None) or str(original)
    return sqlstate == "23505" and constraint in named


async def _profile_on(connection: AsyncConnection, profile_id: int) -> Profile | None:
    row = (await connection.execute(text(f"""
        SELECT {PROFILE_FIELDS} FROM {PROFILE_SOURCE} WHERE p.id = :id
    """), {"id": profile_id})).mappings().first()
    return _profile_row(row) if row is not None else None


async def update_profile(
    engine: AsyncEngine, profile_id: int, data: ProfileUpdate,
) -> Profile | None:
    """Apply a PUT with its optimistic ``version``; a stale version raises :class:`VersionConflict`.

    Only the fields the caller sent change (``exclude_unset``), so an unset field keeps its
    stored value. ``account_id`` sent as null clears the link.
    """
    given = data.model_dump(exclude_unset=True, exclude={"version"})
    async with engine.begin() as connection:
        stored = (await connection.execute(text("""
            SELECT person_key, account_id, folder FROM mail_triage_profiles WHERE id = :id FOR UPDATE
        """), {"id": profile_id})).mappings().first()
        if stored is None:
            return None
        if "account_id" in given and not await _account_owned(
                connection, stored["person_key"], given["account_id"]):
            raise AccountNotOwned("That is not your IMAP account")
        values: dict[str, Any] = {"id": profile_id, "version": data.version}
        casts = {"rules": "CAST(:rules AS jsonb)", "channels": "CAST(:channels AS text[])"}
        assignments = []
        for field in PROFILE_EDITABLE:
            if field not in given:
                continue
            value = given[field]
            if field == "rules":
                value = _json([rule.model_dump(by_alias=True) if hasattr(rule, "model_dump") else rule
                               for rule in value])
            elif field == "channels":
                value = list(value)
            values[field] = value
            assignments.append(f"{field} = {casts.get(field, ':' + field)}")
        moved = (("folder" in given and given["folder"] != stored["folder"])
                 or ("account_id" in given and given["account_id"] != stored["account_id"]))
        if moved:
            # Another mailbox: the old UID sequence means nothing there, so the next poll
            # rebases like a first run (03 §3.1.2).
            assignments += ["uidvalidity = NULL", "last_seen_uid = NULL"]
        assignments += ["version = version + 1", "updated_at = now()"]
        try:
            row = (await connection.execute(text(f"""
                UPDATE mail_triage_profiles SET {', '.join(assignments)}
                WHERE id = :id AND version = :version
                RETURNING id
            """), values)).scalar()
        except IntegrityError as error:
            if _unique_violation(error, "mail_triage_profiles_person_key_name_key"):
                raise ProfileNameTaken("You already have a profile with that name") from None
            raise
        if row is None:
            raise VersionConflict("This profile changed since you loaded it")
        if moved:
            await _skip_moved(connection, profile_id)
        updated = await _profile_on(connection, profile_id)
    return updated


async def _skip_moved(connection: AsyncConnection, profile_id: int) -> int:
    """Skip a profile's unfinished items after its folder or account changed.

    Their UIDs belong to the old mailbox, so acting on them could flag a different message in
    the new one. Queued, running, waiting and classified items, and done items whose alert is
    still being settled (the mark-read step), are finished as ``skipped``
    (``uidvalidity_changed``, the reason for "this UID no longer names that message"), each
    with a ``skipped`` event, and the profile gets one ``uidvalidity_changed`` event.
    """
    rows = (await connection.execute(text("""
        UPDATE mail_triage_items SET state = 'skipped', skip_reason = 'uidvalidity_changed',
            retry_at = NULL, retry_phase = NULL, finished_at = now(), updated_at = now(),
            last_error = NULL
        WHERE profile_id = :id
          AND (state IN ('new', 'processing', 'retry_wait', 'classified')
               OR (state = 'done' AND job_id IS NOT NULL AND (action IS NULL OR action = 'none')))
        RETURNING id
    """), {"id": profile_id})).scalars().all()
    for item_id in rows:
        await connection.execute(text("""
            INSERT INTO mail_triage_events (profile_id, item_id, kind, detail)
            VALUES (:profile, :item, 'skipped', CAST(:detail AS jsonb))
        """), {"profile": profile_id, "item": item_id,
               "detail": _json({"reason": "uidvalidity_changed", "cause": "mailbox_changed"})})
    await connection.execute(text("""
        INSERT INTO mail_triage_events (profile_id, item_id, kind, detail)
        VALUES (:profile, NULL, 'uidvalidity_changed', CAST(:detail AS jsonb))
    """), {"profile": profile_id,
           "detail": _json({"cause": "mailbox_changed", "skipped": len(rows)})})
    return len(rows)


async def delete_profile(engine: AsyncEngine, profile_id: int) -> bool:
    """Delete a profile and, by cascade, its items, decisions and events."""
    async with engine.begin() as connection:
        return await connection.scalar(text(
            "DELETE FROM mail_triage_profiles WHERE id = :id RETURNING id"), {"id": profile_id}) is not None


async def due_profiles(engine: AsyncEngine, now: datetime, limit: int = 50) -> list[Profile]:
    """The enabled profiles whose next poll is due, soonest first."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {PROFILE_FIELDS} FROM {PROFILE_SOURCE}
            WHERE p.enabled AND p.next_poll_at <= CAST(:now AS timestamptz)
            ORDER BY p.next_poll_at, p.id LIMIT :limit
        """), {"now": now, "limit": limit})
        return [_profile_row(row) for row in rows.mappings()]


async def set_cursor(
    engine: AsyncEngine, profile_id: int, uidvalidity: int, last_seen_uid: int,
) -> None:
    """Keep the mailbox position a poll reached (03 §3.1); the version is not a user edit."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_profiles SET uidvalidity = :uidvalidity, last_seen_uid = :last_seen_uid
            WHERE id = :id
        """), {"id": profile_id, "uidvalidity": uidvalidity, "last_seen_uid": last_seen_uid})


async def set_poll_result(
    engine: AsyncEngine, profile_id: int, *, ok: bool, error: str | None = None,
    next_poll_at: datetime | None = None, outage_alerted: bool | None = None,
) -> None:
    """Record a poll's outcome (03 §3.1).

    A success clears ``last_error`` and the outage; a failure keeps the first ``error_since`` of
    the running outage so the 30-minute alert is sent once. ``next_poll_at`` is the caller's
    backoff decision, and ``outage_alerted`` records whether the outage alert went out.
    """
    assignments = ["last_poll_at = now()", "next_poll_at = coalesce(CAST(:next_poll_at AS timestamptz), now())"]
    if ok:
        assignments += ["last_error = NULL", "error_since = NULL", "outage_alerted = false"]
    else:
        assignments += ["last_error = :error", "error_since = coalesce(error_since, now())"]
        if outage_alerted is not None:
            assignments.append("outage_alerted = :outage_alerted")
    async with engine.begin() as connection:
        await connection.execute(text(f"""
            UPDATE mail_triage_profiles SET {', '.join(assignments)} WHERE id = :id
        """), {"id": profile_id, "error": _bounded(error, 500) if not ok else None,
               "next_poll_at": next_poll_at, "outage_alerted": outage_alerted})


# --- Items ---------------------------------------------------------------------------------


async def insert_new(
    engine: AsyncEngine, profile_id: int, uidvalidity: int, uid: int, headers: dict[str, Any] | None,
) -> int | None:
    """Insert one new item; None when the ``(profile, uidvalidity, uid)`` row already exists."""
    values = extracted_fields(headers or {})
    values["body_excerpt"] = None  # headers come before the body is read (03 §3.1.5)
    values["body_source"] = None
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            INSERT INTO mail_triage_items (
                profile_id, uidvalidity, uid, message_id, from_addr, from_name, reply_to,
                to_addr, subject, sent_at, has_attachments
            ) VALUES (
                :profile_id, :uidvalidity, :uid, :message_id, :from_addr, :from_name, :reply_to,
                :to_addr, :subject, CAST(:sent_at AS timestamptz), :has_attachments
            ) ON CONFLICT (profile_id, uidvalidity, uid) DO NOTHING
            RETURNING id
        """), {"profile_id": profile_id, "uidvalidity": uidvalidity, "uid": uid,
               "message_id": values["message_id"], "from_addr": values["from_addr"],
               "from_name": values["from_name"], "reply_to": values["reply_to"],
               "to_addr": values["to_addr"], "subject": values["subject"],

               "sent_at": values["sent_at"], "has_attachments": values["has_attachments"]})


async def claim(engine: AsyncEngine, item_id: int) -> bool:
    """Take an item for this worker; False when someone else has it (03 §3.2).

    Besides the statement of 03 §3.2, a row left in ``classified`` for 30 minutes (its decision
    was stored but the act step never finished: a worker stopped, or recording the failure
    itself failed) is reclaimed with ``retry_phase='act'``, so it resumes at act and the
    message is never classified a second time.
    """
    async with engine.begin() as connection:
        claimed = await connection.scalar(text("""
            UPDATE mail_triage_items
               SET state='processing', claimed_at=now(), attempts=attempts+1,
                   retry_phase = CASE WHEN state = 'classified' THEN 'act' ELSE retry_phase END
             WHERE id = :id
               AND (state IN ('new','retry_wait') AND coalesce(retry_at, now()) <= now()
                    OR state='processing' AND claimed_at < now() - interval '30 minutes'
                    OR state='classified'
                       AND coalesce(updated_at, claimed_at, created_at) < now() - interval '30 minutes')
            RETURNING id
        """), {"id": item_id})
        return claimed is not None


async def due_items(engine: AsyncEngine, limit: int = 10) -> list[int]:
    """The ids of items a tick may claim, oldest first (03 §3.2).

    New items and retries whose ``retry_at`` has come are due; so is a ``processing`` item whose
    claim is stale, or a ``classified`` one whose act step never finished (the same 30 minutes
    :data:`CLAIM_STALE_MINUTES` names). Items of a paused profile, or of one without a mailbox
    account, are not due: they keep their place and attempts until the profile can run again.
    """
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT i.id FROM mail_triage_items i
            JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE p.enabled AND p.account_id IS NOT NULL
              AND ((i.state IN ('new', 'retry_wait') AND coalesce(i.retry_at, now()) <= now())
               OR (i.state = 'processing' AND i.claimed_at < now() - make_interval(mins => :stale))
               OR (i.state = 'classified'
                   AND coalesce(i.updated_at, i.claimed_at, i.created_at)
                       < now() - make_interval(mins => :stale)))
            ORDER BY coalesce(i.retry_at, i.created_at), i.id
            LIMIT :limit
        """), {"stale": CLAIM_STALE_MINUTES, "limit": max(0, limit)})
        return [row[0] for row in rows]


async def get_item(engine: AsyncEngine, item_id: int) -> ItemDetail | None:
    """One item in full, with its decision history and event trail (05 §5.1 ItemDetail)."""
    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {ITEM_SUMMARY_FIELDS}, i.message_id, i.reply_to, i.to_addr, i.has_attachments,
                   i.body_source, i.body_excerpt, i.link_hosts, i.images, i.suspicious, i.reason,
                   i.notification, i.model_important, i.model_role, i.notify_detail, i.job_id,
                   i.skip_reason, i.attempts, i.retry_phase, i.last_error, i.latency_ms,
                   i.user_note, i.corrected_at
            FROM mail_triage_items i WHERE i.id = :id
        """), {"id": item_id})).mappings().first()
        if row is None:
            return None
        decisions = await connection.execute(text("""
            SELECT id, item_id, at, kind, applied, important, confidence, category, reason,
                   notification, suspicious, upgraded, decided_by, model_name
            FROM mail_triage_decisions WHERE item_id = :id ORDER BY at, id
        """), {"id": item_id})
        events = await connection.execute(text("""
            SELECT id, at, kind, detail FROM mail_triage_events
            WHERE item_id = :id ORDER BY at, id
        """), {"id": item_id})
    data = _mapping(row)
    data["received_at"] = data.pop("created_at")
    data["decisions"] = [_decision_row(entry) for entry in decisions.mappings()]
    data["events"] = [_event_row(entry) for entry in events.mappings()]
    return ItemDetail.model_validate({**data, "decision": computed_decision(data)})


async def save_extract(
    engine: AsyncEngine, item_id: int, extracted: ExtractedMail | dict[str, Any], *,
    images: dict[str, Any] | None = None,
) -> None:
    """Keep what the extraction read (03 §3.3.4): the excerpt, the hosts, the image summary.

    ``extracted`` is an :class:`ExtractedMail` or a dict of its fields; a dict already mapped by
    :func:`extracted_fields` (it carries ``body_excerpt``) is written as it stands.
    """
    if isinstance(extracted, ExtractedMail):
        values = extracted_fields(extracted.model_dump())
    elif "body_excerpt" in extracted:
        values = dict(extracted)
    else:
        values = extracted_fields(extracted)
    values["images"] = _json(images or {})
    async with engine.begin() as connection:
        # Bind under distinct names: asyncpg types each parameter once, and an item that already
        # holds NULL subject would otherwise make the reused name ambiguous between statements.
        await connection.execute(text("""
            UPDATE mail_triage_items SET message_id = :message_id, from_addr = :from_addr,
                from_name = :from_name, reply_to = :reply_to, to_addr = :to_addr,
                subject = coalesce(CAST(:subject AS text), subject),
                sent_at = """ + KEEP_TS.format("sent_at", "sent_at") + """,
                has_attachments = :has_attachments, body_source = :body_source,
                body_excerpt = :body_excerpt,
                link_hosts = CAST(:link_hosts AS text[]),
                images = CAST(:images AS jsonb), updated_at = now()
            WHERE id = :id
        """), {**values, "link_hosts": values["link_hosts"], "id": item_id})


async def save_classification(
    engine: AsyncEngine, item_id: int, classification: Classification | Decision | dict[str, Any], *,
    model_important: bool | None = None, model_role: str | None = None,
    latency_ms: int | None = None, tokens_in: int | None = None, tokens_out: int | None = None,
    model_raw: str | None = None, state: State = "classified",
) -> None:
    """Store the validated decision on the item (03 §3.5); ``model_raw`` only when invalid."""
    if isinstance(classification, Decision):
        fields = Classification.model_fields
        classification = {key: getattr(classification, key) for key in fields}
    decision = (classification if isinstance(classification, Classification)
                else TEXTADAPTER.validate_python(classification))
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET
                important = :important, confidence = :confidence, category = :category,
                reason = :reason, notification = :notification, suspicious = :suspicious,
                upgraded = :upgraded, decided_by = :decided_by,
                model_name = coalesce(:model_name, model_name),
                model_important = coalesce(:model_important, model_important),
                model_role = coalesce(:model_role, model_role),
                latency_ms = coalesce(:latency_ms, latency_ms),
                tokens_in = coalesce(:tokens_in, tokens_in),
                tokens_out = coalesce(:tokens_out, tokens_out),
                model_raw = :model_raw,
                state = :state, retry_at = NULL, retry_phase = NULL, last_error = NULL,
                updated_at = now()
            WHERE id = :id
        """), {
            "id": item_id, "state": state, "model_important": model_important,
            "model_role": model_role, "latency_ms": latency_ms, "tokens_in": tokens_in,
            "tokens_out": tokens_out, "model_raw": _bounded(model_raw, EXCERPT_CHARS),
            **decision.model_dump(),
        })


async def item_for_alert_event(
    engine: AsyncEngine, person_key: str, event_id: str | None,
) -> dict[str, Any] | None:
    """The person's item whose Matrix alert was delivered as ``event_id``, or None (MC-10).

    MC-11 calls this with the ``m.in_reply_to.event_id`` of a Matrix reply: an item matches
    only when its ``notify_detail.matrix_event_id`` equals ``event_id`` and its profile belongs
    to ``person_key``. Another person's alert, an unknown id and an empty or missing id match
    nothing. The answer is a plain mapping of the ids and display fields the turn context
    needs: ``id``, ``profile_id``, ``uid``, ``uidvalidity``, ``from_name``, ``from_addr`` and
    ``subject``.
    """
    if not isinstance(event_id, str) or not event_id.strip():
        return None
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT i.id, i.profile_id, i.uid, i.uidvalidity, i.from_name, i.from_addr,
                   i.subject
            FROM mail_triage_items i
            JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE p.person_key = :person
              AND i.notify_detail ->> 'matrix_event_id' = :event_id
            ORDER BY i.id
            LIMIT 1
        """), {"person": person_key, "event_id": event_id})).mappings().first()
    return dict(row) if row is not None else None


async def save_action(
    engine: AsyncEngine, item_id: int, action: Action, *, job_id: int | None = None,
    notify_detail: dict[str, Any] | None = None,
) -> None:
    """Finish an item (03 §3.6): its action, the alert job and the per-channel result."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET action = :action,
                job_id = coalesce(CAST(:job_id AS bigint), job_id),
                notify_detail = coalesce(CAST(:notify_detail AS jsonb), notify_detail),
                state = 'done', finished_at = now(), updated_at = now(), last_error = NULL
            WHERE id = :id
        """), {"id": item_id, "action": action, "job_id": job_id,
               "notify_detail": _json(notify_detail) if notify_detail is not None else None})


async def schedule_retry(
    engine: AsyncEngine, item_id: int, phase: RetryPhase, due_at: datetime, error: str | None,
) -> None:
    """Wait before the next attempt (03 §3.7); ``phase`` says which step is retried."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET state = 'retry_wait', retry_at = :due_at,
                retry_phase = :phase, last_error = :error, updated_at = now()
            WHERE id = :id
        """), {"id": item_id, "phase": phase, "due_at": due_at, "error": _bounded(error, 500)})


async def skip(engine: AsyncEngine, item_id: int, reason: SkipReason) -> None:
    """Finish an item without a decision (03 §3.3.2, 3.3.3, 3.6)."""
    if reason not in ("message_gone", "already_read", "uidvalidity_changed"):
        raise ValueError("The skip reason must be message_gone, already_read or uidvalidity_changed")
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET state = 'skipped', skip_reason = :reason,
                finished_at = now(), updated_at = now(), last_error = NULL
            WHERE id = :id
        """), {"id": item_id, "reason": reason})


async def defer(engine: AsyncEngine, item_id: int, error: str | None) -> None:
    """Give up after the retry budget and leave the message unread (03 §3.7)."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_triage_items SET state = 'deferred', retry_at = NULL, last_error = :error,
                updated_at = now()
            WHERE id = :id
        """), {"id": item_id, "error": _bounded(error, 500)})


async def reset_item(engine: AsyncEngine, item_id: int) -> bool:
    """A manual "Retry now" (03 §3.7): back to ``new`` with a fresh attempt budget.

    Only an item waiting on a retry or given up on is reset; the state is re-checked in the
    update itself, so two callers racing cannot both reset an item (``False`` = nothing to do).
    """
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE mail_triage_items SET state = 'new', attempts = 0, retry_at = NULL,
                retry_phase = NULL, claimed_at = NULL, last_error = NULL, updated_at = now()
            WHERE id = :id AND state IN ('deferred', 'retry_wait') RETURNING id
        """), {"id": item_id}) is not None


async def list_items(
    engine: AsyncEngine,
    filters: dict[str, Any] | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE,
) -> tuple[list[ItemSummary], str | None]:
    """One page of items, newest first, with the cursor that reads the next page (05 §5.1).

    ``filters`` may name ``profile_id``, ``person``, ``decision``, ``category``, ``action``,
    ``state``, ``corrected``, ``q``, ``since`` and ``until``. The keyset is on
    ``(created_at, id)``, so concurrent writes never shift a page.
    """
    if not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"The limit must be between 1 and {MAX_PAGE}")
    filters = filters or {}
    decision = filters.get("decision")
    if decision is not None and decision not in DECISION_WHERE:
        raise ValueError("Unknown decision filter")
    action = filters.get("action")
    if action is not None and action not in ACTION_VALUES:
        raise ValueError("Unknown action filter")
    state = filters.get("state")
    if state is not None and state not in STATE_VALUES:
        raise ValueError("Unknown state filter")
    where = ["TRUE"]
    values: dict[str, Any] = {"limit": limit}
    if filters.get("profile_id") is not None:
        where.append("i.profile_id = :profile_id")
        values["profile_id"] = filters["profile_id"]
    if filters.get("person") is not None:
        where.append("p.person_key = :person")
        values["person"] = filters["person"]
    if decision is not None:
        where.append(DECISION_WHERE[decision])
    if filters.get("category") is not None:
        where.append("i.category = :category")
        values["category"] = filters["category"]
    if action is not None:
        where.append("i.action = :action")
        values["action"] = action
    if state is not None:
        where.append("i.state = :state")
        values["state"] = state
    if filters.get("corrected") is not None:
        where.append("(i.user_verdict IS NOT NULL) = :corrected")
        values["corrected"] = bool(filters["corrected"])
    if filters.get("since") is not None:
        where.append("i.created_at >= :since")
        values["since"] = filters["since"]
    if filters.get("until") is not None:
        where.append("i.created_at <= :until")
        values["until"] = filters["until"]
    if filters.get("q"):
        # Search reads the subject and the sender as text: LIKE's wildcards are escaped.
        where.append("(i.subject ILIKE :q OR i.from_addr ILIKE :q OR i.from_name ILIKE :q)")
        values["q"] = f"%{_like(str(filters['q']))}%"
    after = decode_cursor(cursor)
    if after is not None:
        where.append("(i.created_at, i.id) < (:after_at, :after_id)")
        values["after_at"], values["after_id"] = after
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {ITEM_SUMMARY_FIELDS}
            FROM mail_triage_items i JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE {' AND '.join(where)}
            ORDER BY i.created_at DESC, i.id DESC
            LIMIT :limit
        """), values)
        items = [_summary(row) for row in rows.mappings()]
        following = None
        if len(items) == limit:
            last = items[-1]
            following = encode_cursor(last.received_at or datetime.now(UTC), last.id)
        return items, following


# --- Decisions, events and corrections -----------------------------------------------------


async def add_decision(
    engine: AsyncEngine, item_id: int, decision: Classification | dict[str, Any], *,
    kind: DecisionKind = "initial", applied: bool = False,
) -> int:
    """Keep one classification in the item's history (02 §2.3); re-runs compare against it."""
    if kind not in ("initial", "rerun"):
        raise ValueError("The decision kind must be initial or rerun")
    found = decision if isinstance(decision, Classification) else TEXTADAPTER.validate_python(decision)
    fields = found.model_dump()
    async with engine.begin() as connection:
        decision_id = await connection.scalar(text("""
            INSERT INTO mail_triage_decisions (
                item_id, kind, applied, important, confidence, category, reason, notification,
                suspicious, upgraded, decided_by, model_name
            ) VALUES (
                :item_id, :kind, :applied, :important, :confidence, :category, :reason,
                :notification, :suspicious, :upgraded, :decided_by, :model_name
            ) RETURNING id
        """), {"item_id": item_id, "kind": kind, "applied": applied,
               **{field: fields[field] for field in DECISION_FIELDS}})
        if decision_id is None:
            raise ItemNotFound("That item does not exist")
        return decision_id


async def get_decision(
    engine: AsyncEngine, item_id: int, decision_id: int,
) -> Decision | None:
    """One stored decision of an item, or None when no such decision belongs to it (05 §5.1)."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, item_id, at, kind, applied, important, confidence, category, reason,
                   notification, suspicious, upgraded, decided_by, model_name
            FROM mail_triage_decisions WHERE id = :decision_id AND item_id = :item_id
        """), {"decision_id": decision_id, "item_id": item_id})).mappings().first()
    return _decision_row(row) if row is not None else None


async def mark_decision_applied(
    engine: AsyncEngine, item_id: int, decision_id: int,
) -> bool:
    """Mark one stored decision applied, leaving the item's other decisions as they are."""
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE mail_triage_decisions SET applied = true
            WHERE id = :decision_id AND item_id = :item_id RETURNING id
        """), {"decision_id": decision_id, "item_id": item_id}) is not None


async def add_event(
    engine: AsyncEngine, profile_id: int, item_id: int | None, kind: str, detail: dict[str, Any] | None = None,
) -> None:
    """One step of the trail (03 §3.8); ``detail`` is ids, counts, states and timings only."""
    if kind not in EVENT_KINDS:
        raise ValueError("Unknown event kind")
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO mail_triage_events (profile_id, item_id, kind, detail)
            VALUES (:profile_id, :item_id, :kind, CAST(:detail AS jsonb))
        """), {"profile_id": profile_id, "item_id": item_id, "kind": kind, "detail": _json(detail or {})})


async def add_correction(
    engine: AsyncEngine, item_id: int, verdict: UserVerdict, note: str | None, *,
    clear_note: bool = False,
) -> None:
    """Record the person's verdict on an item (03 §3.9).

    ``note`` replaces the stored note when it is given; ``None`` keeps an earlier note
    (``clear_note=False``, the default), and ``clear_note=True`` clears it.
    """
    if verdict not in ("important", "not_important"):
        raise ValueError("The verdict must be important or not_important")
    async with engine.begin() as connection:
        corrected = await connection.scalar(text("""
            UPDATE mail_triage_items SET user_verdict = :verdict,
                user_note = CASE WHEN CAST(:clear AS boolean) THEN NULL
                    ELSE coalesce(CAST(:note AS text), user_note) END,
                corrected_at = now(), updated_at = now()
            WHERE id = :id RETURNING id
        """), {"id": item_id, "verdict": verdict, "note": _bounded(note, 500),
               "clear": clear_note})
        if corrected is None:
            raise ItemNotFound("That item does not exist")


async def recent_corrections(engine: AsyncEngine, profile_id: int, n: int = RECENT_CORRECTIONS) -> list[dict[str, Any]]:
    """The profile's latest verdicts, newest first, as the few-shot lines of 03 §3.9.

    Each entry holds the sender, a clipped subject, the verdict and a clipped note -- no body.
    """
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT from_addr, from_name, left(subject, 120)::text AS subject,
                   user_verdict AS verdict, left(user_note, 200)::text AS note, corrected_at
            FROM mail_triage_items
            WHERE profile_id = :profile_id AND user_verdict IS NOT NULL
            ORDER BY corrected_at DESC NULLS LAST, id DESC
            LIMIT :n
        """), {"profile_id": profile_id, "n": max(0, n)})
        return [dict(row) for row in rows.mappings()]


# --- Overview ------------------------------------------------------------------------------


async def overview(
    engine: AsyncEngine, profile_ids: list[int], range: OverviewRange, tz: str | None,
) -> Overview:
    """The overview page's counts for these profiles in one range, bucketed in ``tz`` (05 §5.1).

    Every count is a live ``GROUP BY`` over indexed rows (02 §2.6). ``handled`` counts the items
    that reached ``done``; ``deferred`` and ``skipped`` count what never got a decision.
    """
    hours = range_hours(range)
    place = zone(tz)
    zone_name = getattr(place, "key", "UTC")
    async with engine.connect() as connection:
        profiles = await connection.execute(text(f"""
            SELECT {PROFILE_FIELDS} FROM {PROFILE_SOURCE}
            WHERE p.id = ANY(CAST(:ids AS bigint[])) ORDER BY p.id
        """), {"ids": profile_ids})
        scope = """
            FROM mail_triage_items i JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE i.profile_id = ANY(CAST(:ids AS bigint[]))
              AND i.created_at >= now() - make_interval(hours => :hours)
        """
        base = {"ids": profile_ids, "hours": hours}
        totals = (await connection.execute(
            text("SELECT " + _totals_sql() + scope), base)).mappings().one()
        by_category = await connection.execute(text("""
            SELECT category, count(*) FILTER (WHERE state = 'done' AND important) AS important,
                   count(*) FILTER (WHERE state = 'done' AND NOT important) AS not_important
            """ + scope + " AND category IS NOT NULL GROUP BY category ORDER BY category"), base)
        # The bucket is the local wall clock's corner: ``AT TIME ZONE`` yields a naive local
        # timestamp, date_trunc snaps it to the hour or day, and to_char labels it as it reads.
        timeline = await connection.execute(text("""
            SELECT to_char(""" + RANGE_BUCKET[range] + """, :format) AS bucket,
                   count(*) FILTER (WHERE important) AS important,
                   count(*) FILTER (WHERE NOT important) AS not_important
            """ + scope + """
              AND state = 'done' AND important IS NOT NULL
            GROUP BY 1 ORDER BY 1
        """), {**base, "zone": zone_name, "format": RANGE_FORMAT[range]})
        senders = await connection.execute(text("""
            SELECT coalesce(from_addr, '') AS from_addr, count(*) AS count,
                   count(*) FILTER (WHERE important) AS important
            """ + scope + " AND from_addr IS NOT NULL GROUP BY 1 ORDER BY count DESC, 1 LIMIT :top"),
            {**base, "top": TOP_SENDERS})
        attention = await connection.execute(text(f"""
            SELECT {ITEM_SUMMARY_FIELDS} FROM mail_triage_items i
            WHERE i.profile_id = ANY(CAST(:ids AS bigint[]))
              AND (i.state = 'deferred'
                   OR (i.state = 'done' AND i.important AND i.action = 'notified_failed'))
            ORDER BY i.created_at DESC, i.id DESC LIMIT :top
        """), {"ids": profile_ids, "top": ATTENTION_ROWS})
    profile_rows = list(profiles.mappings())
    return Overview(
        range=range,
        profiles=[_overview_profile(row) for row in profile_rows],
        totals=_totals(totals),
        by_category=[ScoreBucket.model_validate(dict(row)) for row in by_category.mappings()],
        timeline=[TimelineBucket.model_validate(dict(row)) for row in timeline.mappings()],
        top_senders=[SenderCount.model_validate(dict(row)) for row in senders.mappings()],
        attention=[_summary(row) for row in attention.mappings()],
    )


def _totals_sql() -> str:
    return """
        count(*) FILTER (WHERE state = 'done') AS handled,
        count(*) FILTER (WHERE state = 'done' AND important) AS important,
        count(*) FILTER (WHERE state = 'done' AND NOT important) AS not_important,
        count(*) FILTER (WHERE upgraded) AS upgraded,
        count(*) FILTER (WHERE state = 'deferred') AS deferred,
        count(*) FILTER (WHERE state = 'skipped') AS skipped,
        count(*) FILTER (WHERE action = 'notified_failed') AS alert_failed,
        count(*) FILTER (WHERE user_verdict IS NOT NULL) AS corrections,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms)
            FILTER (WHERE latency_ms IS NOT NULL) AS median_latency_ms
    """


def _totals(row: Any) -> OverviewTotals:
    data = dict(row)
    median = data.get("median_latency_ms")
    data["median_latency_ms"] = None if median is None else round(median)
    handled = data.get("handled") or 0
    data["agreement_rate"] = None if not handled else 1 - (data.get("corrections") or 0) / handled
    return OverviewTotals.model_validate(data)


def _overview_profile(row: Any) -> OverviewProfile:
    mailbox = f"{row['account_username'] or ''} / {row['folder']}".lstrip(" /")
    return OverviewProfile(
        id=row["id"], name=row["name"],
        status=_profile_status(row["enabled"], row["dry_run"], row["last_error"]),
        mailbox=mailbox, last_poll_at=row["last_poll_at"], next_poll_at=row["next_poll_at"],
        last_error=row["last_error"], dry_run=row["dry_run"],
    )


# --- Housekeeping --------------------------------------------------------------------------


async def clear_excerpts(engine: AsyncEngine, now: datetime) -> int:
    """Drop the body excerpts older than each profile's excerpt retention (03 §3.11, 06 §6.6).

    The excerpt is aged from the item's arrival (``created_at``), not its last write: a later
    correction, re-run or alert refresh never extends how long the mail's words are kept, and
    the decision, headers and alert stay for the row's own retention.
    """
    async with engine.begin() as connection:
        changed = await connection.execute(text("""
            UPDATE mail_triage_items i SET body_excerpt = NULL, updated_at = now()
            FROM mail_triage_profiles p
            WHERE p.id = i.profile_id AND i.body_excerpt IS NOT NULL
              AND i.created_at
                  < CAST(:now AS timestamptz) - make_interval(days => p.excerpt_retention_days)
        """), {"now": now})
        return changed.rowcount or 0


async def purge(engine: AsyncEngine, now: datetime) -> int:
    """The daily pass (03 §3.11): clear old excerpts first, then delete rows past retention.

    Deleting an item cascades to its decisions and events; profile-level events follow their
    profile and are left alone here.
    """
    await clear_excerpts(engine, now)
    async with engine.begin() as connection:
        deleted = await connection.execute(text("""
            DELETE FROM mail_triage_items i USING mail_triage_profiles p
            WHERE p.id = i.profile_id
              AND i.created_at < CAST(:now AS timestamptz) - make_interval(days => p.retention_days)
        """), {"now": now})
        return deleted.rowcount or 0
