"""Every database statement of sending mail and its retention (MC-07).

Implements the store half of ``mail-client-plan/03-sending-and-safety.md`` §3.4 and §3.6:

- account ownership and the person's own addresses (D9, 03 §3.2);
- the rolling-window rate-limit counts (D10: 20 per hour, 100 per day, ``sent`` rows only);
- the ``mail_sent`` row of a send attempt and, for a delivered reply, the ``replied`` event
  on its triage item (nothing else on the item is touched);
- the retention statements: ``body_excerpt`` and ``instruction`` are cleared after the
  profile's ``excerpt_retention_days`` (default 30) and rows are deleted after
  ``retention_days`` (default 365). A row with no triage item left to read a profile from
  uses the defaults.

Everything is a bound parameter over ``sqlalchemy.text``, as the repo's other stores are.
Nothing here logs, and nothing here puts mail content, addresses or secrets into a SQL
string; ``detail`` on the ``replied`` event carries ids, kinds and counts only.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..accounts import smtp_from_address
from .models import MAX_EXCERPT_CHARS

# 03 §3.6: the retention defaults when no triage profile can be read for a row.
DEFAULT_EXCERPT_RETENTION_DAYS = 30
DEFAULT_RETENTION_DAYS = 365

# The ``mail_sent`` columns a send attempt writes, in migration 0074's order after id.
ROW_FIELDS = (
    "person_key", "account_id", "item_id", "kind", "origin", "composed_by",
    "instruction", "in_reply_to", "original_uid", "original_folder", "original_uidvalidity",
    "to_addrs", "cc_addrs", "bcc_addrs", "subject", "body_excerpt", "body_chars",
    "message_id", "status", "error", "saved_to_sent", "model_name", "latency_ms",
    "created_by",
)

_INSERT_SQL = """
    INSERT INTO mail_sent (
        person_key, account_id, item_id, kind, origin, composed_by, instruction,
        in_reply_to, original_uid, original_folder, original_uidvalidity,
        to_addrs, cc_addrs, bcc_addrs, subject, body_excerpt, body_chars,
        message_id, status, error, saved_to_sent, model_name, latency_ms, created_by
    ) VALUES (
        CAST(:person_key AS text), CAST(:account_id AS bigint), CAST(:item_id AS bigint),
        CAST(:kind AS text), CAST(:origin AS text), CAST(:composed_by AS text),
        CAST(:instruction AS text), CAST(:in_reply_to AS text),
        CAST(:original_uid AS bigint), CAST(:original_folder AS text),
        CAST(:original_uidvalidity AS bigint),
        CAST(:to_addrs AS text[]), CAST(:cc_addrs AS text[]), CAST(:bcc_addrs AS text[]),
        CAST(:subject AS text), CAST(:body_excerpt AS text), :body_chars,
        CAST(:message_id AS text), CAST(:status AS text), CAST(:error AS text),
        CAST(:saved_to_sent AS boolean), CAST(:model_name AS text),
        CAST(:latency_ms AS integer), CAST(:created_by AS text)
    )
    RETURNING id, created_at
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def owned_account(
    engine: AsyncEngine, person_key: str, account_id: int,
) -> dict[str, Any] | None:
    """One enabled imap account of the person, with its config and sealed secret (D9).

    A foreign, unknown, disabled or non-imap account answers ``None``, so a caller can
    report "not found" without revealing which of those it was. The secret stays sealed
    here; the service decrypts it through :func:`biflok.mail.account_by_id`.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, config, secret, enabled FROM person_accounts
            WHERE id = :id AND person_key = :person AND kind = 'imap' AND enabled
        """), {"id": account_id, "person": person_key})).mappings().first()
        return dict(row) if row is not None else None


async def own_addresses(engine: AsyncEngine, person_key: str) -> list[str]:
    """Every address of the person's imap accounts, switched-off ones included (03 §3.2).

    For each imap row both the saved ``from_address`` (else a username that is an address)
    and the raw username are kept; the reply-all target builder compares them
    case-insensitively and drops them from the recipients.
    """
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT config FROM person_accounts
            WHERE person_key = :person AND kind = 'imap'
            ORDER BY id
        """), {"person": person_key})
        configs = [dict(row["config"] or {}) for row in rows.mappings()]
    found: list[str] = []
    for config in configs:
        found.extend([smtp_from_address(config), str(config.get("username") or "")])
    return [value for value in found if value and value.strip()]


async def rate_counts(
    engine: AsyncEngine, person_key: str, now: datetime,
) -> tuple[int, int]:
    """How many ``sent`` rows the person has in the rolling hour and day before ``now``.

    Refused and failed rows never count (03 §3.4 step 3). One indexed query reads both
    windows from the ``mail_sent`` rows of the person.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT
                count(*) FILTER (
                    WHERE created_at >= CAST(:now AS timestamptz) - interval '1 hour'
                ) AS hour,
                count(*) FILTER (
                    WHERE created_at >= CAST(:now AS timestamptz) - interval '1 day'
                ) AS day
            FROM mail_sent
            WHERE person_key = :person AND status = 'sent'
        """), {"person": person_key, "now": now})).mappings().one()
    return int(row["hour"] or 0), int(row["day"] or 0)


async def item_source(
    engine: AsyncEngine, item_id: int, person_key: str,
) -> dict[str, Any] | None:
    """A triage item of the person: its profile, uid, uidvalidity (``None`` if not theirs)."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT i.id, i.uid, i.uidvalidity, i.profile_id, p.account_id, p.folder
            FROM mail_triage_items i
            JOIN mail_triage_profiles p ON p.id = i.profile_id
            WHERE i.id = :id AND p.person_key = :person
        """), {"id": item_id, "person": person_key})).mappings().first()
        return dict(row) if row is not None else None


def _values(values: dict[str, Any]) -> dict[str, Any]:
    """The bound parameters of one ``mail_sent`` row, clipped where the column checks."""
    row = {field: values.get(field) for field in ROW_FIELDS}
    excerpt = row.get("body_excerpt")
    row["body_excerpt"] = excerpt[:MAX_EXCERPT_CHARS] if isinstance(excerpt, str) else None
    for field in ("to_addrs", "cc_addrs", "bcc_addrs"):
        row[field] = list(row.get(field) or [])
    row["saved_to_sent"] = bool(row.get("saved_to_sent"))
    row["body_chars"] = int(row.get("body_chars") or 0)
    return row


def _detail(values: dict[str, Any], sent_id: int) -> str:
    """The ``replied`` event's detail: ids, kinds and counts only, never mail content."""
    return _json({
        "sent_id": sent_id,
        "kind": values.get("kind"),
        "origin": values.get("origin"),
        "composed_by": values.get("composed_by"),
    })


async def record_sent(engine: AsyncEngine, values: dict[str, Any]) -> tuple[int, Any]:
    """Insert one delivered ``mail_sent`` row; add the item's ``replied`` event if linked.

    The row and its event are written in one transaction. Nothing on the item itself is
    changed: no state, timestamp or counter moves (03 §3.4 step 8).
    """
    values = {**_values(values), "status": "sent", "error": None}
    async with engine.begin() as connection:
        found = (await connection.execute(text(_INSERT_SQL), values)).mappings().one()
        sent_id = int(found["id"])
        if values.get("item_id") is not None:
            await connection.execute(text("""
                INSERT INTO mail_triage_events (profile_id, item_id, kind, detail)
                SELECT i.profile_id, i.id, 'replied', CAST(:detail AS jsonb)
                FROM mail_triage_items i WHERE i.id = :item_id
            """), {"item_id": values["item_id"], "detail": _detail(values, sent_id)})
        return sent_id, found["created_at"]


async def record_unsent(engine: AsyncEngine, values: dict[str, Any]) -> tuple[int, Any]:
    """Insert one ``failed`` or ``refused`` row, with its fixed 03 §3.7 code."""
    values = {**_values(values), "saved_to_sent": False}
    async with engine.begin() as connection:
        found = (await connection.execute(text(_INSERT_SQL), values)).mappings().one()
        return int(found["id"]), found["created_at"]


async def clear_sent_content(engine: AsyncEngine, now: datetime) -> int:
    """Clear old ``body_excerpt`` and ``instruction`` values from ``mail_sent`` (03 §3.6).

    A row linked to a triage item follows that item's profile's ``excerpt_retention_days``;
    one without a profile left uses :data:`DEFAULT_EXCERPT_RETENTION_DAYS` (30).
    """
    async with engine.begin() as connection:
        changed = await connection.execute(text("""
            UPDATE mail_sent s SET body_excerpt = NULL, instruction = NULL
            WHERE (s.body_excerpt IS NOT NULL OR s.instruction IS NOT NULL)
              AND s.created_at < CAST(:now AS timestamptz) - make_interval(days => COALESCE(
                  (SELECT p.excerpt_retention_days
                   FROM mail_triage_items i
                   JOIN mail_triage_profiles p ON p.id = i.profile_id
                   WHERE i.id = s.item_id),
                  CAST(:default_days AS integer)))
        """), {"now": now, "default_days": DEFAULT_EXCERPT_RETENTION_DAYS})
        return changed.rowcount or 0


async def delete_sent(engine: AsyncEngine, now: datetime) -> int:
    """Delete ``mail_sent`` rows older than their profile's ``retention_days`` (03 §3.6).

    A row linked to a triage item follows that item's profile's ``retention_days``; one
    without a profile left uses :data:`DEFAULT_RETENTION_DAYS` (365).
    """
    async with engine.begin() as connection:
        deleted = await connection.execute(text("""
            DELETE FROM mail_sent s
            WHERE s.created_at < CAST(:now AS timestamptz) - make_interval(days => COALESCE(
                (SELECT p.retention_days
                 FROM mail_triage_items i
                 JOIN mail_triage_profiles p ON p.id = i.profile_id
                 WHERE i.id = s.item_id),
                CAST(:default_days AS integer)))
        """), {"now": now, "default_days": DEFAULT_RETENTION_DAYS})
        return deleted.rowcount or 0


async def purge(engine: AsyncEngine, now: datetime) -> tuple[int, int]:
    """The daily send-retention pass: clear old excerpts/instructions, then delete old rows.

    Called once from the mail triage purge loop (``mailtriage/worker.py``). Answers
    ``(cleared, deleted)`` so a caller may log counts only.
    """
    cleared = await clear_sent_content(engine, now)
    deleted = await delete_sent(engine, now)
    return cleared, deleted


__all__ = [
    "DEFAULT_EXCERPT_RETENTION_DAYS",
    "DEFAULT_RETENTION_DAYS",
    "ROW_FIELDS",
    "clear_sent_content",
    "delete_sent",
    "item_source",
    "own_addresses",
    "owned_account",
    "purge",
    "rate_counts",
    "record_sent",
    "record_unsent",
]
