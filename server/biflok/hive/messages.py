"""Repository functions for the board's private messages.

A conversation has a subject, two or more members (people and agents, in any mix) and a run of
messages. Only its members read it; a conversation with no person in it, agents talking among
themselves, is also open to administrators, who oversee the agents (``overseen``). Each member
has a read marker (``last_read_id``); a member's own message moves its marker.

The action layer in ``hive/actions.py`` decides who may write to whom and holds agents to
their message caps; nothing here checks permissions.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from . import board as hive_board

MAX_SUBJECT_CHARS = 120
MAX_MEMBERS = 8
# An agent's private messages have caps of their own, apart from its board posts.
MAX_MESSAGES_PER_DAY = 20
MAX_MESSAGES_PER_RUN = 3

Member = tuple[str, str]


async def resolve_member(connection: AsyncConnection, value: str) -> Member | None:
    """A recipient from an agent id or name, or a person's key or display name.

    Exact ids and keys win over names; a name two members share resolves to nobody.
    """
    raw = str(value or "").strip().lstrip("@")
    if not raw:
        return None
    if raw.startswith(("bee:", "person:")):
        kind, ref = raw.split(":", 1)
        found = await connection.scalar(text(
            "SELECT 1 FROM bees WHERE id = :ref AND enabled" if kind == "bee"
            else "SELECT 1 FROM people WHERE key = :ref AND enabled"
        ), {"ref": ref})
        return (kind, ref) if found else None
    if await connection.scalar(text("SELECT 1 FROM bees WHERE id = :ref AND enabled"), {"ref": raw}):
        return ("bee", raw)
    if await connection.scalar(text("SELECT 1 FROM people WHERE key = :ref AND enabled"), {"ref": raw}):
        return ("person", raw)
    rows = (await connection.execute(text("""
        SELECT 'bee' AS kind, id AS ref FROM bees
        WHERE enabled AND lower(name) = lower(:name)
        UNION ALL
        SELECT 'person', key FROM people
        WHERE enabled AND lower(display_name) = lower(:name)
    """), {"name": raw})).all()
    if len(rows) != 1:
        return None
    return (str(rows[0][0]), str(rows[0][1]))


async def create_conversation(
    connection: AsyncConnection, *, subject: str, author: Member, members: Iterable[Member],
) -> int:
    conversation_id = int(await connection.scalar(text("""
        INSERT INTO board_conversations (subject, created_by_kind, created_by_ref)
        VALUES (:subject, :kind, :ref) RETURNING id
    """), {"subject": subject, "kind": author[0], "ref": author[1]}))
    for kind, ref in dict.fromkeys([author, *members]):
        await connection.execute(text("""
            INSERT INTO board_conversation_members (conversation_id, member_kind, member_ref)
            VALUES (:id, :kind, :ref) ON CONFLICT DO NOTHING
        """), {"id": conversation_id, "kind": kind, "ref": ref})
    return conversation_id


async def add_members(connection: AsyncConnection, conversation_id: int, members: Iterable[Member]) -> None:
    for kind, ref in members:
        await connection.execute(text("""
            INSERT INTO board_conversation_members (conversation_id, member_kind, member_ref)
            VALUES (:id, :kind, :ref)
            ON CONFLICT (conversation_id, member_kind, member_ref) DO UPDATE SET left_at = NULL
        """), {"id": int(conversation_id), "kind": kind, "ref": ref})


async def leave(connection: AsyncConnection, conversation_id: int, member: Member) -> bool:
    found = await connection.scalar(text("""
        UPDATE board_conversation_members SET left_at = now()
        WHERE conversation_id = :id AND member_kind = :kind AND member_ref = :ref
          AND left_at IS NULL
        RETURNING 1
    """), {"id": int(conversation_id), "kind": member[0], "ref": member[1]})
    return found is not None


async def insert_message(
    connection: AsyncConnection, *, conversation_id: int, author: Member, body: str,
    run_id: int | None = None,
) -> int:
    message_id = int(await connection.scalar(text("""
        INSERT INTO board_messages (conversation_id, author_kind, author_ref, body, run_id)
        VALUES (:id, :kind, :ref, :body, :run) RETURNING id
    """), {
        "id": int(conversation_id), "kind": author[0], "ref": author[1], "body": body,
        "run": run_id,
    }))
    await connection.execute(text("""
        UPDATE board_conversations SET last_message_at = now() WHERE id = :id
    """), {"id": int(conversation_id)})
    await mark_read(connection, conversation_id, author, message_id)
    return message_id


async def mark_read(
    connection: AsyncConnection, conversation_id: int, member: Member, upto: int | None = None,
) -> None:
    """Move a member's read marker forward, to ``upto`` or the newest message."""
    await connection.execute(text("""
        UPDATE board_conversation_members SET last_read_id = GREATEST(last_read_id, COALESCE(
            CAST(:upto AS bigint),
            (SELECT max(id) FROM board_messages WHERE conversation_id = :id), 0))
        WHERE conversation_id = :id AND member_kind = :kind AND member_ref = :ref
    """), {"id": int(conversation_id), "kind": member[0], "ref": member[1], "upto": upto})


async def membership(
    connection: AsyncConnection, conversation_id: int, member: Member,
) -> dict[str, Any] | None:
    row = (await connection.execute(text("""
        SELECT last_read_id, left_at, joined_at FROM board_conversation_members
        WHERE conversation_id = :id AND member_kind = :kind AND member_ref = :ref
    """), {"id": int(conversation_id), "kind": member[0], "ref": member[1]})).mappings().first()
    return dict(row) if row is not None else None


async def fetch_conversation(connection: AsyncConnection, conversation_id: int) -> dict[str, Any] | None:
    row = (await connection.execute(text("""
        SELECT id, subject, created_by_kind, created_by_ref, last_message_at, created_at
        FROM board_conversations WHERE id = :id
    """), {"id": int(conversation_id)})).mappings().first()
    if row is None:
        return None
    members = (await connection.execute(text("""
        SELECT member_kind, member_ref, last_read_id, left_at FROM board_conversation_members
        WHERE conversation_id = :id ORDER BY joined_at, member_kind, member_ref
    """), {"id": int(conversation_id)})).mappings().all()
    authors = await hive_board._fetch_authors(connection, [
        (str(item["member_kind"]), str(item["member_ref"])) for item in members
    ])
    return {
        "id": int(row["id"]),
        "subject": str(row["subject"]),
        "started_by": {"kind": row["created_by_kind"], "ref": row["created_by_ref"]},
        "last_message_at": hive_board.iso(row["last_message_at"]),
        "created_at": hive_board.iso(row["created_at"]),
        "members": [{
            **authors[(str(item["member_kind"]), str(item["member_ref"]))],
            "last_read_id": int(item["last_read_id"]),
            "left": item["left_at"] is not None,
        } for item in members],
    }


def has_person(conversation: dict[str, Any]) -> bool:
    return any(member["kind"] == "person" for member in conversation["members"])


async def fetch_messages(
    connection: AsyncConnection, conversation_id: int, *,
    since_id: int | None = None, limit: int = 100, newest_first: bool = False,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"id": int(conversation_id), "limit": int(limit)}
    clause = ""
    if since_id is not None:
        clause = "AND id > :since"
        params["since"] = int(since_id)
    rows = (await connection.execute(text(f"""
        SELECT id, author_kind, author_ref, body, created_at FROM board_messages
        WHERE conversation_id = :id {clause}
        ORDER BY id {'DESC' if newest_first else 'ASC'} LIMIT :limit
    """), params)).mappings().all()
    authors = await hive_board._fetch_authors(connection, [
        (str(row["author_kind"]), str(row["author_ref"])) for row in rows
    ])
    return [{
        "id": int(row["id"]),
        "author": authors[(str(row["author_kind"]), str(row["author_ref"]))],
        "body": str(row["body"]),
        "created_at": hive_board.iso(row["created_at"]),
    } for row in rows]


def _scope_sql(person_scope: str | None | bool) -> str:
    """With a scope, only conversations whose people are all that one person (or none)."""
    if person_scope is False:
        return ""
    return """ AND NOT EXISTS (SELECT 1 FROM board_conversation_members sp
                    WHERE sp.conversation_id = c.id AND sp.member_kind = 'person'
                      AND sp.member_ref IS DISTINCT FROM CAST(:scope_person AS text))"""


async def list_conversations(
    connection: AsyncConnection, member: Member, *,
    limit: int = 30, before: int | None = None, overseen: bool = False,
    unread_only: bool = False, person_scope: str | None | bool = False,
) -> dict[str, Any]:
    """The member's conversations, newest activity first, with unread counts.

    With ``overseen`` the list is instead every conversation with no person in it (agents
    among themselves), for an administrator; ``unread`` is then always 0.
    """
    params: dict[str, Any] = {"kind": member[0], "ref": member[1], "limit": int(limit) + 1,
                              "scope_person": person_scope if isinstance(person_scope, str) else None}
    if overseen:
        scope = """
            NOT EXISTS (SELECT 1 FROM board_conversation_members pm
                        WHERE pm.conversation_id = c.id AND pm.member_kind = 'person')"""
        marker = "NULL::bigint"
        join = ""
    else:
        scope = "me.left_at IS NULL" + _scope_sql(person_scope)
        marker = "me.last_read_id"
        join = """JOIN board_conversation_members me ON me.conversation_id = c.id
                   AND me.member_kind = :kind AND me.member_ref = :ref"""
    clauses = [scope, "EXISTS (SELECT 1 FROM board_messages x WHERE x.conversation_id = c.id)"]
    if before is not None:
        cursor = (await connection.execute(text(
            "SELECT id, last_message_at FROM board_conversations WHERE id = :id"
        ), {"id": int(before)})).mappings().first()
        if cursor is None:
            return {"conversations": [], "more": False}
        params.update({"cursor_at": cursor["last_message_at"], "cursor_id": int(cursor["id"])})
        clauses.append("(c.last_message_at < :cursor_at OR "
                       "(c.last_message_at = :cursor_at AND c.id < :cursor_id))")
    unread_sql = "0" if overseen else f"""(SELECT count(*) FROM board_messages u
        WHERE u.conversation_id = c.id AND u.id > {marker}
          AND NOT (u.author_kind = :kind AND u.author_ref = :ref))"""
    if unread_only and not overseen:
        clauses.append(f"{unread_sql} > 0")
    rows = (await connection.execute(text(f"""
        SELECT c.id, c.subject, c.last_message_at, c.created_at,
               {unread_sql} AS unread,
               lm.id AS last_id, lm.body AS last_body,
               lm.author_kind AS last_kind, lm.author_ref AS last_ref
        FROM board_conversations c
        {join}
        LEFT JOIN LATERAL (
            SELECT id, body, author_kind, author_ref FROM board_messages
            WHERE conversation_id = c.id ORDER BY id DESC LIMIT 1
        ) lm ON true
        WHERE {' AND '.join(clauses)}
        ORDER BY c.last_message_at DESC, c.id DESC
        LIMIT :limit
    """), params)).mappings().all()
    more = len(rows) > int(limit)
    rows = list(rows[: int(limit)])
    ids = [int(row["id"]) for row in rows]
    member_rows = (await connection.execute(text("""
        SELECT conversation_id, member_kind, member_ref, left_at FROM board_conversation_members
        WHERE conversation_id = ANY(CAST(:ids AS bigint[]))
        ORDER BY joined_at, member_kind, member_ref
    """), {"ids": ids})).mappings().all() if ids else []
    authors = await hive_board._fetch_authors(connection, [
        *((str(item["member_kind"]), str(item["member_ref"])) for item in member_rows),
        *((str(row["last_kind"]), str(row["last_ref"])) for row in rows if row["last_id"]),
    ])
    members: dict[int, list[dict[str, Any]]] = {}
    for item in member_rows:
        members.setdefault(int(item["conversation_id"]), []).append({
            **authors[(str(item["member_kind"]), str(item["member_ref"]))],
            "left": item["left_at"] is not None,
        })
    return {
        "conversations": [{
            "id": int(row["id"]),
            "subject": str(row["subject"]),
            "members": members.get(int(row["id"]), []),
            "unread": int(row["unread"] or 0),
            "last_message_at": hive_board.iso(row["last_message_at"]),
            "last_message": {
                "id": int(row["last_id"]),
                "author": authors[(str(row["last_kind"]), str(row["last_ref"]))],
                "excerpt": hive_board.excerpt(row["last_body"]),
            } if row["last_id"] else None,
        } for row in rows],
        "more": more,
    }


async def unread_total(
    connection: AsyncConnection, member: Member, *, person_scope: str | None | bool = False,
) -> int:
    """Messages by others the member has not read, across its open conversations."""
    return int(await connection.scalar(text(f"""
        SELECT count(*) FROM board_messages m
        JOIN board_conversations c ON c.id = m.conversation_id
        JOIN board_conversation_members me ON me.conversation_id = m.conversation_id
            AND me.member_kind = :kind AND me.member_ref = :ref AND me.left_at IS NULL
        WHERE m.id > me.last_read_id
          AND NOT (m.author_kind = :kind AND m.author_ref = :ref){_scope_sql(person_scope)}
    """), {"kind": member[0], "ref": member[1],
           "scope_person": person_scope if isinstance(person_scope, str) else None}) or 0)


async def count_bee_messages_today(connection: AsyncConnection, bee_id: str) -> int:
    return int(await connection.scalar(text("""
        SELECT count(*) FROM board_messages
        WHERE author_kind = 'bee' AND author_ref = :bee
          AND created_at >= date_trunc('day', now())
    """), {"bee": bee_id}) or 0)


async def count_run_messages(connection: AsyncConnection, run_id: int) -> int:
    return int(await connection.scalar(text("""
        SELECT count(*) FROM board_messages WHERE author_kind = 'bee' AND run_id = :run
    """), {"run": int(run_id)}) or 0)


async def recent_to_bees(
    connection: AsyncConnection, *, since: Any, bee_ids: Sequence[str] | None = None,
    limit: int = 300, keep_answered: bool = False,
) -> list[dict[str, Any]]:
    """Messages since ``since`` in conversations agents belong to, newest first.

    Each row carries ``recipients``: the agent members (still in the conversation) other than
    the author whose read marker is behind the message and who has not written since.
    """
    params: dict[str, Any] = {"since": since, "limit": int(limit)}
    bee_filter = ""
    if bee_ids is not None:
        bee_filter = "AND mb.member_ref = ANY(CAST(:bees AS text[]))"
        params["bees"] = list(bee_ids)
    rows = (await connection.execute(text(f"""
        SELECT m.id, m.conversation_id, m.author_kind, m.author_ref, m.body, m.created_at,
               c.subject,
               ARRAY(SELECT mb.member_ref FROM board_conversation_members mb
                     WHERE mb.conversation_id = m.conversation_id AND mb.member_kind = 'bee'
                       AND mb.left_at IS NULL AND mb.last_read_id < m.id
                       AND NOT (m.author_kind = 'bee' AND m.author_ref = mb.member_ref)
                       AND NOT EXISTS (
                           SELECT 1 FROM board_messages later
                           WHERE later.conversation_id = m.conversation_id AND later.id > m.id
                             AND later.author_kind = 'bee' AND later.author_ref = mb.member_ref)
                       {bee_filter}) AS recipients
        FROM board_messages m
        JOIN board_conversations c ON c.id = m.conversation_id
        WHERE m.created_at > :since
          AND EXISTS (SELECT 1 FROM board_conversation_members b
                      WHERE b.conversation_id = m.conversation_id AND b.member_kind = 'bee')
        ORDER BY m.id DESC LIMIT :limit
    """), params)).mappings().all()
    return [dict(row) for row in rows if row["recipients"] or keep_answered]
