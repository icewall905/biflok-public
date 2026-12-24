"""Append-only revision history for Hive definitions.

Every write to a bee, automation or prompt is a new row in ``definition_revisions``.
Optimistic concurrency uses ``base_rev``: a save must name the revision it based its
change on. A transaction-scoped advisory lock serialises writers for one ``(kind, ref)``
so the first create cannot race another create, and the latest row is locked ``FOR
UPDATE`` as well.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

VALID_KINDS = frozenset({"bee", "automation", "prompt", "pack", "team"})
VALID_OPS = frozenset({"create", "update", "pause", "resume", "delete", "revert", "seed", "reset"})
VALID_AUTHOR_KINDS = frozenset({"person", "bee", "run", "token", "system"})
VALID_VIA = frozenset({"console", "chat", "voice", "mcp", "migration"})


@dataclass(frozen=True)
class Author:
    """Who made a change; ``kind`` is one of the revision author kinds."""

    kind: str
    ref: str

    def __post_init__(self) -> None:
        if self.kind not in VALID_AUTHOR_KINDS:
            raise ValueError(f"Unknown author kind {self.kind!r}")
        if not isinstance(self.ref, str) or not 1 <= len(self.ref) <= 128:
            raise ValueError("An author ref must be 1..128 characters")


@dataclass(frozen=True)
class Saved:
    """A revision written successfully."""

    kind: str
    ref: str
    rev: int
    id: int
    body: dict[str, Any]
    op: str


@dataclass(frozen=True)
class Conflict:
    """A stale ``base_rev``; carries the current revision and its author."""

    kind: str
    ref: str
    rev: int
    updated_by: dict[str, Any] | None = None


def _author(author: Author | Mapping[str, Any] | Any) -> Author:
    if isinstance(author, Author):
        return author
    if isinstance(author, Mapping):
        kind = author.get("author_kind", author.get("kind"))
        ref = author.get("author_ref", author.get("ref"))
        if kind is not None and ref is not None:
            return Author(str(kind), str(ref))
    kind = getattr(author, "author_kind", getattr(author, "kind", None))
    ref = getattr(author, "author_ref", getattr(author, "ref", None))
    if kind is None or ref is None:
        raise ValueError("author must name kind and ref")
    return Author(str(kind), str(ref))


def _validate(kind: str, ref: str, body: Mapping[str, Any], op: str | None,
              via: str, reason: str | None, author: Author) -> None:
    if kind not in VALID_KINDS:
        raise ValueError(f"Unknown revision kind {kind!r}")
    if not isinstance(ref, str) or not 1 <= len(ref) <= 128:
        raise ValueError("A revision ref must be 1..128 characters")
    if not isinstance(body, Mapping):
        raise ValueError("A revision body must be a JSON object")
    if op is not None and op not in VALID_OPS:
        raise ValueError(f"Unknown revision op {op!r}")
    if via not in VALID_VIA:
        raise ValueError(f"Unknown revision via {via!r}")
    if author.kind != "person":
        if reason is None or not str(reason).strip():
            raise ValueError("A reason is required when the author is not a person")
    if reason is not None and not 1 <= len(str(reason).strip()) <= 1000:
        raise ValueError("A reason must be 1..1000 characters")


async def _lock(connection, kind: str, ref: str) -> None:
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"hive:{kind}:{ref}"}
    )


async def _current(connection, kind: str, ref: str) -> Mapping[str, Any] | None:
    result = await connection.execute(text("""
        SELECT id, kind, ref, rev, body, op, author_kind, author_ref, via, reason,
               turn_id, reverted_from, created_at
        FROM definition_revisions
        WHERE kind = :kind AND ref = :ref
        ORDER BY rev DESC LIMIT 1
        FOR UPDATE
    """), {"kind": kind, "ref": ref})
    return result.mappings().first()


async def save(
    engine: AsyncEngine,
    kind: str,
    ref: str,
    body: Mapping[str, Any],
    base_rev: int,
    author: Author | Mapping[str, Any] | Any,
    via: str,
    reason: str | None = None,
    turn_id: int | None = None,
    *,
    op: str | None = None,
    reverted_from: int | None = None,
) -> Saved | Conflict:
    """Write the next revision if ``base_rev`` matches the current one.

    ``base_rev`` is 0 for a new definition. Returns :class:`Conflict` with the
    current revision and author when another writer got there first.
    """
    who = _author(author)
    _validate(kind, ref, body, op, via, reason, who)
    if not isinstance(base_rev, int) or base_rev < 0:
        raise ValueError("base_rev must be a non-negative integer")
    if reverted_from is not None and (not isinstance(reverted_from, int) or reverted_from < 1):
        raise ValueError("reverted_from must be a positive revision")
    payload = json.dumps(dict(body), default=str)
    async with engine.begin() as connection:
        await _lock(connection, kind, ref)
        current = await _current(connection, kind, ref)
        current_rev = int(current["rev"]) if current is not None else 0
        if current_rev != base_rev:
            updated = None
            if current is not None:
                updated = {
                    "author_kind": current["author_kind"],
                    "author_ref": current["author_ref"],
                    "via": current["via"],
                    "rev": current_rev,
                    "created_at": current["created_at"],
                }
            return Conflict(kind=kind, ref=ref, rev=current_rev, updated_by=updated)
        new_rev = current_rev + 1
        if op is None:
            op = "create" if current_rev == 0 else "update"
        row = (await connection.execute(text("""
            INSERT INTO definition_revisions
                (kind, ref, rev, body, op, author_kind, author_ref, via, reason, turn_id, reverted_from)
            VALUES
                (:kind, :ref, :rev, CAST(:body AS jsonb), :op, :author_kind, :author_ref, :via,
                 :reason, :turn_id, :reverted_from)
            RETURNING id
        """), {
            "kind": kind, "ref": ref, "rev": new_rev, "body": payload, "op": op,
            "author_kind": who.kind, "author_ref": who.ref, "via": via,
            "reason": reason.strip() if isinstance(reason, str) else reason,
            "turn_id": turn_id, "reverted_from": reverted_from,
        })).scalar_one()
        return Saved(kind=kind, ref=ref, rev=new_rev, id=int(row), body=dict(body), op=op)


async def history(engine: AsyncEngine, kind: str, ref: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Revisions for one definition, newest first."""
    if kind not in VALID_KINDS:
        raise ValueError(f"Unknown revision kind {kind!r}")
    sql = """
        SELECT id, kind, ref, rev, body, op, author_kind, author_ref, via, reason,
               turn_id, reverted_from, created_at
        FROM definition_revisions
        WHERE kind = :kind AND ref = :ref
        ORDER BY rev DESC
    """
    params: dict[str, Any] = {"kind": kind, "ref": ref}
    if limit is not None:
        sql += " LIMIT :limit"
        params["limit"] = limit
    async with engine.connect() as connection:
        rows = await connection.execute(text(sql), params)
        return [dict(row) for row in rows.mappings()]


async def get_rev(
    engine: AsyncEngine, kind: str, ref: str, rev: int | None = None,
) -> dict[str, Any] | None:
    """One revision by number, or the latest when ``rev`` is omitted."""
    if kind not in VALID_KINDS:
        raise ValueError(f"Unknown revision kind {kind!r}")
    async with engine.connect() as connection:
        if rev is None:
            row = (await connection.execute(text("""
                SELECT id, kind, ref, rev, body, op, author_kind, author_ref, via, reason,
                       turn_id, reverted_from, created_at
                FROM definition_revisions
                WHERE kind = :kind AND ref = :ref
                ORDER BY rev DESC LIMIT 1
            """), {"kind": kind, "ref": ref})).mappings().first()
        else:
            row = (await connection.execute(text("""
                SELECT id, kind, ref, rev, body, op, author_kind, author_ref, via, reason,
                       turn_id, reverted_from, created_at
                FROM definition_revisions
                WHERE kind = :kind AND ref = :ref AND rev = :rev
            """), {"kind": kind, "ref": ref, "rev": rev})).mappings().first()
        return dict(row) if row is not None else None


async def revert(
    engine: AsyncEngine,
    kind: str,
    ref: str,
    to_rev: int,
    author: Author | Mapping[str, Any] | Any,
    via: str,
    reason: str | None = None,
    turn_id: int | None = None,
    *,
    base_rev: int | None = None,
) -> Saved | Conflict:
    """Restore the body of ``to_rev`` as a new revision with ``op='revert'``."""
    target = await get_rev(engine, kind, ref, to_rev)
    if target is None:
        raise ValueError(f"Revision {to_rev} of {kind} {ref!r} does not exist")
    who = _author(author)
    _validate(kind, ref, target["body"], "revert", via, reason, who)
    if base_rev is None:
        latest = await get_rev(engine, kind, ref)
        base_rev = int(latest["rev"]) if latest is not None else 0
    return await save(
        engine, kind, ref, target["body"], base_rev, who, via, reason, turn_id,
        op="revert", reverted_from=to_rev,
    )
