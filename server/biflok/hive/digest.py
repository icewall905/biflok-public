"""Pending agent digest items: queue, read, format and mark delivered.

``notify.decide`` with level ``digest`` (and the probe default) writes a row to
``digest_items``. The Morning brief picks up a person's pending rows, or the daily
what-changed digest does when the person has no Morning brief, and marks the rows it
included as delivered in the same transaction as that delivery.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

MAX_ITEMS = 10
TEXT_LIMIT = 400
SECTION_TITLE = "From your agents"
FALLBACK_TEXT = "Something happened."
ITEM_COLUMNS = "id, bee_id, automation_id, text, created_at"


def clip_text(value: Any, limit: int = TEXT_LIMIT) -> str:
    """The stored text, trimmed at the ends and capped to the column's 400 characters."""
    return str(value or "").strip()[:limit]


async def pending(
    connection: AsyncConnection, person_key: str, *, limit: int | None = None,
) -> list[dict[str, Any]]:
    """One person's undelivered digest items, oldest first."""
    params: dict[str, Any] = {"person": person_key}
    bound = ""
    if limit is not None:
        params["limit"] = max(0, int(limit))
        bound = " LIMIT :limit"
    rows = (await connection.execute(text(f"""
        SELECT {ITEM_COLUMNS}
        FROM digest_items
        WHERE person_key = :person AND delivered_at IS NULL
        ORDER BY created_at, id{bound}
    """), params)).mappings().all()
    return [dict(row) for row in rows]


async def pending_with_more(
    connection: AsyncConnection, person_key: str,
) -> tuple[list[dict[str, Any]], int]:
    """Up to ``MAX_ITEMS`` pending items oldest first, and how many further rows wait."""
    total = int(await connection.scalar(text("""
        SELECT count(*) FROM digest_items
        WHERE person_key = :person AND delivered_at IS NULL
    """), {"person": person_key}) or 0)
    items = await pending(connection, person_key, limit=MAX_ITEMS)
    return items, max(0, total - len(items))


def format_section(items: Sequence[Mapping[str, Any]], more: int = 0) -> str | None:
    """The "From your agents" section, or None when there is nothing pending."""
    if not items:
        return None
    parts = [str(item.get("text") or "") for item in items]
    if more > 0:
        parts.append(f"and {more} more")
    return f"{SECTION_TITLE} — " + "; ".join(parts)


def append_section(message: str, section: str | None) -> str:
    """Append a section to a message, keeping the sentence punctuation tidy."""
    if not section:
        return message
    base = str(message or "").strip()
    if base and not base.endswith((".", "!", "?")):
        base += "."
    return f"{base} {section}.".strip() if base else f"{section}."


async def attach_to_message(
    connection: AsyncConnection, person_key: str, message: str,
) -> tuple[str, list[int]]:
    """Append the pending section to ``message`` and return the shown item ids."""
    items, more = await pending_with_more(connection, person_key)
    section = format_section(items, more)
    if section is None:
        return message, []
    return append_section(message, section), [int(item["id"]) for item in items]


async def enqueue(
    connection: AsyncConnection,
    *,
    person_key: str,
    automation_id: int | None,
    run_id: int | None,
    bee_id: str | None,
    text_value: Any,
) -> int:
    """Insert one undelivered digest item and return its id."""
    stored = clip_text(text_value) or FALLBACK_TEXT
    return int(await connection.scalar(text("""
        INSERT INTO digest_items (person_key, automation_id, run_id, bee_id, text)
        VALUES (:person, :automation, :run, :bee, :text)
        RETURNING id
    """), {
        "person": person_key, "automation": automation_id, "run": run_id,
        "bee": bee_id, "text": stored,
    }))


async def mark_delivered(
    connection: AsyncConnection, item_ids: Iterable[int],
) -> int:
    """Mark the shown items delivered in the caller's transaction."""
    ids: list[int] = []
    for item in item_ids:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    if not ids:
        return 0
    result = await connection.execute(text("""
        UPDATE digest_items SET delivered_at = now()
        WHERE id = ANY(CAST(:ids AS bigint[])) AND delivered_at IS NULL
    """), {"ids": ids})
    return int(result.rowcount or 0)


async def list_pending(engine: AsyncEngine, person_key: str) -> list[dict[str, Any]]:
    """Read every pending item for one person (used by the read action)."""
    async with engine.connect() as connection:
        return await pending(connection, person_key)
