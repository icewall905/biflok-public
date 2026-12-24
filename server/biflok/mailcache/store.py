"""Database statements, preference helpers and local search for the mail cache.

The cache is a local copy of a person's recent mail: headers and the cleaned words of each
message's text part, never attachments, for the chosen window of months (3, 6, 12 or 24;
default 12). ``mail_cache_state`` records each folder's last synced UIDVALIDITY and time;
``mail_cache_messages`` holds the rows. Everything is a bound parameter over
``sqlalchemy.text``; nothing here logs mail content, addresses or secrets.
"""

from __future__ import annotations

import calendar
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import mail

PREFERENCE_KEY = "mail_cache_months"
CACHE_MONTH_CHOICES = (3, 6, 12, 24)
DEFAULT_CACHE_MONTHS = 12
MAX_CACHE_BODY_CHARS = 100_000
CACHE_BATCH_SIZE = 50
CACHE_TICK_SECONDS = 300
CACHE_BUSY_DELAY_SECONDS = 2
CACHE_READ_TIMEOUT = 120
CACHE_ACCOUNT_COOLDOWN_SECONDS = 300

SEARCH_FIELDS = (
    "uid, folder, uidvalidity, date_text, from_name, from_addr, to_text, subject, "
    "unread, has_attachments"
)


def valid_months(value: Any) -> int:
    """A month count from :data:`CACHE_MONTH_CHOICES`, else :data:`DEFAULT_CACHE_MONTHS`.

    Only a real integer (not a bool) that is one of the choices is accepted; a string,
    float or unknown number from the preference row falls back to the default.
    """
    if isinstance(value, int) and not isinstance(value, bool) and value in CACHE_MONTH_CHOICES:
        return value
    return DEFAULT_CACHE_MONTHS


def months_cutoff(now: datetime, months: int) -> datetime:
    """``now`` minus ``months`` calendar months, clamping the day to the target month.

    The time of day and timezone of ``now`` are preserved; ``months`` is validated with
    :func:`valid_months`. For example 2026-03-31 minus one month is 2026-02-28.
    """
    count = valid_months(months)
    total = now.year * 12 + (now.month - 1) - count
    year, month_index = divmod(total, 12)
    month = month_index + 1
    day = min(now.day, calendar.monthrange(year, month)[1])
    return now.replace(year=year, month=month, day=day)


async def get_cache_months(engine: AsyncEngine, person_key: str) -> int:
    """The person's saved cache window in months, or the default when unset or invalid."""
    async with engine.connect() as connection:
        value = await connection.scalar(text("""
            SELECT value FROM person_preferences
            WHERE person_key = :person AND key = :key
        """), {"person": person_key, "key": PREFERENCE_KEY})
    return valid_months(value)


async def set_cache_months(engine: AsyncEngine, person_key: str, months: Any) -> int:
    """Save the person's cache window as an explicit preference and return the stored choice."""
    choice = valid_months(months)
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, :key, CAST(:value AS jsonb), 'explicit', 1)
            ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value,
                source = 'explicit', confidence = 1, source_turn_id = NULL,
                updated_at = clock_timestamp()
        """), {"person": person_key, "key": PREFERENCE_KEY, "value": json.dumps(choice)})
    return choice


async def prune_person_cache(
    engine: AsyncEngine, person_key: str, cutoff: datetime,
) -> int:
    """Delete the person's cached messages older than ``cutoff``; return how many went.

    A message's age is its parsed Date header when it has one, else when it was cached.
    Every imap account of the person is included, enabled or not.
    """
    async with engine.begin() as connection:
        deleted = await connection.execute(text("""
            DELETE FROM mail_cache_messages
            WHERE account_id IN (
                SELECT id FROM person_accounts
                WHERE person_key = :person AND kind = 'imap'
            )
              AND COALESCE(sent_at, cached_at) < CAST(:cutoff AS timestamptz)
        """), {"person": person_key, "cutoff": cutoff})
        return deleted.rowcount or 0


async def accounts_to_sync(engine: AsyncEngine) -> list[dict]:
    """Every enabled imap account with a person, in id order."""
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, person_key FROM person_accounts
            WHERE kind = 'imap' AND enabled AND person_key IS NOT NULL
            ORDER BY id
        """))
        return [{"id": int(row["id"]), "person_key": row["person_key"]}
                for row in rows.mappings()]


async def cached_uids(
    engine: AsyncEngine, account_id: int, folder: str, uidvalidity: int,
) -> set[int]:
    """The UIDs already cached for one folder and UIDVALIDITY."""
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT uid FROM mail_cache_messages
            WHERE account_id = :account AND folder = :folder AND uidvalidity = :uidvalidity
        """), {"account": account_id, "folder": folder, "uidvalidity": uidvalidity})
        return {int(row[0]) for row in rows}


def _text(value: Any) -> str:
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return text.replace("\x00", "")


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text.replace("\x00", "")


def _sent_time(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _cache_entry_values(
    entry: dict, account_id: int, folder: str, uidvalidity: int, now: datetime,
) -> dict[str, Any] | None:
    uid = entry.get("uid")
    if not mail.positive_uid(uid):
        return None
    body = entry.get("body_text")
    body_text = _text(body)
    return {
        "account_id": account_id,
        "folder": folder,
        "uidvalidity": uidvalidity,
        "uid": int(uid),
        "message_id": _optional_text(entry.get("message_id")),
        "date_text": _optional_text(entry.get("date_text")),
        "sent_at": _sent_time(entry.get("sent_at")),
        "from_name": _text(entry.get("from_name")),
        "from_addr": _optional_text(entry.get("from_addr")) or None,
        "to_text": _text(entry.get("to_text")),
        "subject": _text(entry.get("subject")),
        "body_text": body_text[:MAX_CACHE_BODY_CHARS],
        "has_attachments": bool(entry.get("has_attachments")),
        "unread": bool(entry.get("unread")),
        "now": now,
    }


async def replace_folder_cache(
    engine: AsyncEngine, account_id: int, folder: str, uidvalidity: int,
    uids: list[int], entries: list[dict], *, now: datetime,
) -> int:
    """Replace one folder's cache contents in a single transaction and return its row count.

    Rows of another UIDVALIDITY or with a UID no longer in ``uids`` (expunged, or outside the
    retention window) are removed; the given ``entries`` are upserted; the folder's state row
    records ``uidvalidity``, ``now`` and the count of rows now cached for the folder. An
    empty ``uids`` removes every row of the folder.
    """
    clean_uids = sorted({int(uid) for uid in uids if mail.positive_uid(uid)}, reverse=True)
    allowed = set(clean_uids)
    clean_entries: dict[int, dict[str, Any]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        values = _cache_entry_values(entry, account_id, folder, uidvalidity, now)
        if values is not None and values["uid"] in allowed:
            clean_entries[values["uid"]] = values
    async with engine.begin() as connection:
        await connection.execute(text("""
            DELETE FROM mail_cache_messages
            WHERE account_id = :account AND folder = :folder
              AND (uidvalidity <> :uidvalidity
                   OR NOT (uid = ANY(CAST(:uids AS bigint[]))))
        """), {"account": account_id, "folder": folder, "uidvalidity": uidvalidity,
               "uids": clean_uids})
        for values in clean_entries.values():
            await connection.execute(text("""
                INSERT INTO mail_cache_messages (
                    account_id, folder, uidvalidity, uid, message_id, date_text, sent_at,
                    from_name, from_addr, to_text, subject, body_text, has_attachments,
                    unread, cached_at, updated_at
                ) VALUES (
                    :account_id, :folder, :uidvalidity, :uid,
                    CAST(:message_id AS text), CAST(:date_text AS text),
                    CAST(:sent_at AS timestamptz), :from_name,
                    CAST(:from_addr AS text), :to_text, :subject, :body_text,
                    CAST(:has_attachments AS boolean), CAST(:unread AS boolean),
                    CAST(:now AS timestamptz), CAST(:now AS timestamptz)
                )
                ON CONFLICT (account_id, folder, uidvalidity, uid) DO UPDATE SET
                    message_id = excluded.message_id,
                    date_text = excluded.date_text,
                    sent_at = excluded.sent_at,
                    from_name = excluded.from_name,
                    from_addr = excluded.from_addr,
                    to_text = excluded.to_text,
                    subject = excluded.subject,
                    body_text = excluded.body_text,
                    has_attachments = excluded.has_attachments,
                    unread = excluded.unread,
                    cached_at = excluded.cached_at,
                    updated_at = excluded.updated_at
            """), values)
        count = await connection.scalar(text("""
            SELECT count(*) FROM mail_cache_messages
            WHERE account_id = :account AND folder = :folder AND uidvalidity = :uidvalidity
        """), {"account": account_id, "folder": folder, "uidvalidity": uidvalidity})
        cached_count = int(count or 0)
        await connection.execute(text("""
            INSERT INTO mail_cache_state (
                account_id, folder, uidvalidity, synced_at, cached_count
            ) VALUES (
                :account, :folder, :uidvalidity, CAST(:now AS timestamptz), :cached_count
            )
            ON CONFLICT (account_id, folder) DO UPDATE SET
                uidvalidity = excluded.uidvalidity,
                synced_at = excluded.synced_at,
                cached_count = excluded.cached_count
        """), {"account": account_id, "folder": folder, "uidvalidity": uidvalidity,
               "now": now, "cached_count": cached_count})
        return cached_count


async def search_cached_messages(
    engine: AsyncEngine, account_id: int, folder: str, q: str | None, unread: bool,
    offset: int, limit: int,
) -> tuple[list[dict], bool]:
    """One page of cached rows for the account and folder, newest UID first.

    INBOX matches whatever its case. With ``unread`` only unread rows are returned. Every
    whitespace-separated term of ``q`` must occur case-insensitively in at least one of the
    sender name, sender address, To text, subject or cached body words; no LIKE wildcards are
    interpreted. Answers ``(rows, has_more)``, selecting one extra row to detect a next page.
    """
    start = offset if isinstance(offset, int) and not isinstance(offset, bool) and offset > 0 else 0
    size = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else 1
    params: dict[str, Any] = {
        "account": account_id, "folder": folder, "offset": start, "limit": size + 1,
    }
    clauses = [
        "account_id = :account",
        "(folder = :folder OR (upper(folder) = 'INBOX' AND upper(:folder) = 'INBOX'))",
    ]
    if unread:
        clauses.append("unread")
    terms = [term for term in (q or "").split() if term]
    for index, term in enumerate(terms):
        name = f"t{index}"
        params[name] = term
        match = " OR ".join(
            f"strpos(lower(coalesce({column}, '')), lower(:{name})) > 0"
            for column in ("from_name", "from_addr", "to_text", "subject", "body_text")
        )
        clauses.append(f"({match})")
    where = " AND ".join(clauses)
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {SEARCH_FIELDS} FROM mail_cache_messages
            WHERE {where}
            ORDER BY uid DESC
            OFFSET :offset LIMIT :limit
        """), params)
        found = [dict(row) for row in rows.mappings()]
    has_more = len(found) > size
    return found[:size], has_more


async def update_cached_unread(
    engine: AsyncEngine, account_id: int, folder: str, uid: int, unread: bool,
) -> None:
    """Best-effort update of a cached row's unread flag after a live seen toggle."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE mail_cache_messages
            SET unread = CAST(:unread AS boolean), updated_at = now()
            WHERE account_id = :account AND uid = :uid
              AND (folder = :folder OR (upper(folder) = 'INBOX' AND upper(:folder) = 'INBOX'))
        """), {"account": account_id, "uid": uid, "unread": bool(unread), "folder": folder})


async def delete_cached_message(
    engine: AsyncEngine, account_id: int, folder: str, uid: int,
) -> None:
    """Best-effort drop of one cached row after a live move or delete."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            DELETE FROM mail_cache_messages
            WHERE account_id = :account AND uid = :uid
              AND (folder = :folder OR (upper(folder) = 'INBOX' AND upper(:folder) = 'INBOX'))
        """), {"account": account_id, "uid": uid, "folder": folder})


__all__ = [
    "CACHE_BATCH_SIZE",
    "CACHE_BUSY_DELAY_SECONDS",
    "CACHE_MONTH_CHOICES",
    "CACHE_TICK_SECONDS",
    "DEFAULT_CACHE_MONTHS",
    "MAX_CACHE_BODY_CHARS",
    "PREFERENCE_KEY",
    "accounts_to_sync",
    "cached_uids",
    "delete_cached_message",
    "get_cache_months",
    "months_cutoff",
    "prune_person_cache",
    "replace_folder_cache",
    "search_cached_messages",
    "set_cache_months",
    "update_cached_unread",
    "valid_months",
]
