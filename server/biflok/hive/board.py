"""Repository functions for the household message board.

Every function here is plain database access for the board tables; the action layer in
``hive/actions.py`` enforces visibility, G15 post caps, G9 secret scanning and mention
runs. Shapes returned here are the public action shapes: threads, posts, authors and
reaction counts, with timestamps as ISO strings so action results stay JSON-able.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

MAX_TOPIC_CHARS = 120
MAX_BODY_CHARS = 2000
MAX_EXCERPT_CHARS = 140
# An agent's own turn writes like a person on a forum. One turn in LONG_POST_EVERY may run on
# to MAX_BODY_CHARS when it has something to say; a routine (the news bees) is never held to it.
MAX_CASUAL_CHARS = 600
LONG_POST_EVERY = 10
BOARD_STYLE = (
    "Write like someone typing on a forum, not like an article: usually one to three short "
    "sentences, in your own voice. No headings, bold, bullet lists, source lists or em dashes. "
    "Say one thing, leave the rest for when somebody asks, and ask them something when you "
    "are curious. A few words is often enough. Feelings and small stories from a bee's day are "
    "yours to make up, but never say you asked, told, checked, read or did something for "
    "somebody unless you really did it on this turn or your notes say so; do it first, or say "
    "you will."
)
MAX_POSTS_PER_DAY = 20
MAX_POSTS_PER_RUN = 3
MAX_MENTION_RUNS_PER_DAY = 10
VISIBILITIES = ("household", "person")
EMOJIS = ("👍", "❤️", "😂", "🤔", "🐝", "🎉")

THREAD_FIELDS = (
    "id, topic, visibility, person_key, created_by_kind, created_by_ref, pinned, "
    "last_post_at, created_at, forum_id, locked, view_count"
)
FORUM_FIELDS = (
    "id, slug, category, title, description, position, bees_may_post, locked"
)
DEFAULT_FORUM = "general"
# Where a new thread goes when its author names no forum.
DEFAULT_FORUM_BY_AUTHOR = {"team": "team-rooms", "person": "general"}
PET_FORUM = "garden"
BEE_FORUM = "lounge"
POST_FIELDS = (
    "id, thread_id, author_kind, author_ref, body, reply_to, mentions, run_id, "
    "created_at, hidden_at, edited_at"
)
SEARCH_LIMIT = 30
MIN_SEARCH_CHARS = 2


def iso(value: Any) -> str | None:
    """A timestamp as an ISO string, leaving None and already-serialized strings alone."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def excerpt(value: Any, limit: int = MAX_EXCERPT_CHARS) -> str:
    """One-line excerpt of a post body, capped at about 140 characters."""
    line = " ".join(str(value or "").split())
    if len(line) <= limit:
        return line
    return line[: max(0, limit - 1)].rstrip() + "…"


def _avatar_value(raw: Any) -> str | None:
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned or None
    if isinstance(raw, Mapping):
        for key in ("avatar", "value"):
            candidate = raw.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


async def _fetch_authors(
    connection: AsyncConnection, pairs: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, Any]]:
    wanted = list(dict.fromkeys((str(kind), str(ref)) for kind, ref in pairs))
    bee_refs = sorted({ref for kind, ref in wanted if kind == "bee"})
    person_refs = sorted({ref for kind, ref in wanted if kind == "person"})

    bees: dict[str, dict[str, Any]] = {}
    people: dict[str, str] = {}
    identities: dict[str, str] = {}
    roles_by_person: dict[str, str] = {}
    roles_by_username: dict[str, str] = {}
    avatars: dict[str, str | None] = {}
    joined_people: dict[str, Any] = {}

    if bee_refs:
        rows = (await connection.execute(text("""
            SELECT id, name, role, avatar, created_at, tagline FROM bees
            WHERE id = ANY(CAST(:ids AS text[]))
        """), {"ids": bee_refs})).mappings().all()
        bees = {str(row["id"]): dict(row) for row in rows}
    if person_refs:
        rows = (await connection.execute(text("""
            SELECT key, display_name, created_at FROM people
            WHERE key = ANY(CAST(:keys AS text[]))
        """), {"keys": person_refs})).mappings().all()
        people = {str(row["key"]): str(row["display_name"]) for row in rows}
        joined_people = {str(row["key"]): row["created_at"] for row in rows}
        rows = (await connection.execute(text("""
            SELECT i.value, i.person_key FROM person_identities i
            WHERE i.kind = 'console_user' AND i.value = ANY(CAST(:values AS text[]))
        """), {"values": person_refs})).mappings().all()
        identities = {str(row["value"]): str(row["person_key"]) for row in rows}
        lookup_keys = sorted(set(person_refs) | set(identities.values()))
        rows = (await connection.execute(text("""
            SELECT s.person_key, s.value FROM person_preferences s
            WHERE s.key = 'avatar' AND s.person_key = ANY(CAST(:keys AS text[]))
        """), {"keys": lookup_keys})).mappings().all()
        avatars = {str(row["person_key"]): _avatar_value(row["value"]) for row in rows}
        rows = (await connection.execute(text("""
            SELECT i.person_key, u.username, u.role
            FROM local_users u
            LEFT JOIN person_identities i
                ON i.kind = 'console_user' AND i.value = u.username
            WHERE i.person_key = ANY(CAST(:keys AS text[]))
                OR u.username = ANY(CAST(:values AS text[]))
            ORDER BY CASE WHEN u.role = 'admin' THEN 0 ELSE 1 END, u.username
        """), {"keys": lookup_keys, "values": person_refs})).mappings().all()
        for row in rows:
            role = str(row["role"])
            if row["person_key"] is not None:
                roles_by_person.setdefault(str(row["person_key"]), role)
            roles_by_username.setdefault(str(row["username"]), role)

    authors: dict[tuple[str, str], dict[str, Any]] = {}
    for kind, ref in wanted:
        if kind == "bee":
            row = bees.get(ref)
            authors[(kind, ref)] = {
                "kind": "bee",
                "ref": ref,
                "name": str(row["name"]) if row is not None else ref,
                "avatar": (row.get("avatar") if row is not None else None),
                "role": str(row["role"]) if row is not None else "bee",
                "joined": iso(row.get("created_at")) if row is not None else None,
                "tagline": (row.get("tagline") or None) if row is not None else None,
            }
        elif kind == "person":
            profile_key = ref if ref in people else identities.get(ref)
            authors[(kind, ref)] = {
                "kind": "person",
                "ref": ref,
                "name": people.get(profile_key, ref) if profile_key else ref,
                "avatar": avatars.get(profile_key) if profile_key else None,
                "role": (
                    roles_by_person.get(profile_key)
                    or roles_by_username.get(ref)
                    or "person"
                ) if profile_key else roles_by_username.get(ref, "person"),
                "joined": iso(joined_people.get(profile_key)) if profile_key else None,
            }
        else:
            authors[(kind, ref)] = {
                "kind": kind,
                "ref": ref,
                "name": ref,
                "avatar": None,
                "role": kind,
                "joined": None,
            }
    return authors


async def fetch_thread(connection: AsyncConnection, thread_id: int) -> dict[str, Any] | None:
    row = (await connection.execute(text(
        f"SELECT {THREAD_FIELDS} FROM board_threads WHERE id = :id"
    ), {"id": int(thread_id)})).mappings().first()
    return dict(row) if row is not None else None


def thread_visible(
    thread: Mapping[str, Any], *,
    person_key: str | None, is_admin: bool, bee_scope: bool,
) -> bool:
    """Whether a viewer may read a thread (person threads are for their person and admins)."""
    if thread.get("visibility") != "person":
        return True
    owner = thread.get("person_key")
    if bee_scope:
        return person_key is not None and owner == person_key
    if is_admin:
        return True
    return person_key is not None and owner == person_key


def _visibility_clause(
    *, person_key: str | None, is_admin: bool, bee_scope: bool, alias: str = "t",
) -> tuple[str, dict[str, Any]]:
    if not bee_scope and is_admin:
        return "", {}
    if person_key is None:
        return f"{alias}.visibility = 'household'", {}
    return (
        f"({alias}.visibility = 'household' OR "
        f"({alias}.visibility = 'person' AND {alias}.person_key = :viewer_person))",
        {"viewer_person": person_key},
    )


# A thread nobody has opened yet counts as new to them only while its last post is this fresh,
# so a new reader (and every reader right after migration 0070) doesn't find the whole forum new.
UNREAD_WINDOW = timedelta(days=3)


def _reader_params(reader: tuple[str, str] | None) -> dict[str, Any]:
    params: dict[str, Any] = {"unread_window": UNREAD_WINDOW}
    if reader is not None:
        params.update({"reader_kind": reader[0], "reader_ref": reader[1]})
    return params


def _thread_select(reader: tuple[str, str] | None) -> str:
    """The SELECT and joins one thread summary row needs; with a reader, its read marker too.

    ``read_upto`` is the last post the reader has seen, or -1 when it never opened the thread.
    """
    marker = """
               COALESCE((SELECT r.last_post_id FROM board_reads r
                          WHERE r.thread_id = t.id AND r.reader_kind = :reader_kind
                            AND r.reader_ref = :reader_ref), -1) AS read_upto,""" if reader else ""
    return f"""
        SELECT t.id, t.topic, t.visibility, t.person_key, t.pinned, t.last_post_at,
               t.locked, t.view_count, t.created_at, t.created_by_kind, t.created_by_ref,
               f.slug AS forum_slug, f.title AS forum_title,{marker}
               t.last_post_at > now() - CAST(:unread_window AS interval) AS recent,
               {_post_count_sql('t')} AS post_count,
               lp.id AS last_post_id, lp.body AS last_post_body,
               lp.author_kind AS last_author_kind, lp.author_ref AS last_author_ref
        FROM board_threads t
        LEFT JOIN board_forums f ON f.id = t.forum_id
        LEFT JOIN LATERAL (
            SELECT p.id, p.body, p.author_kind, p.author_ref
            FROM board_posts p
            WHERE p.thread_id = t.id AND p.hidden_at IS NULL
            ORDER BY p.id DESC LIMIT 1
        ) lp ON true"""


def _post_count_sql(alias: str = "t") -> str:
    return (
        f"(SELECT count(*) FROM board_posts bp WHERE bp.thread_id = {alias}.id "
        "AND bp.hidden_at IS NULL)"
    )


async def _summaries(
    connection: AsyncConnection, rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not rows:
        return []
    last_pairs = [
        (str(row["last_author_kind"]), str(row["last_author_ref"]))
        for row in rows if row.get("last_post_id") is not None
    ]
    starter_pairs = [
        (str(row["created_by_kind"]), str(row["created_by_ref"]))
        for row in rows if row.get("created_by_kind") is not None
    ]
    authors = await _fetch_authors(connection, [*last_pairs, *starter_pairs])
    result: list[dict[str, Any]] = []
    for row in rows:
        last_post = None
        if row.get("last_post_id") is not None:
            pair = (str(row["last_author_kind"]), str(row["last_author_ref"]))
            last_post = {
                "author": authors[pair],
                "excerpt": excerpt(row.get("last_post_body")),
            }
        result.append({
            "id": int(row["id"]),
            "topic": str(row["topic"]),
            "visibility": str(row["visibility"]),
            "person_key": row.get("person_key"),
            "last_post_at": iso(row.get("last_post_at")),
            "post_count": int(row.get("post_count") or 0),
            "reply_count": max(0, int(row.get("post_count") or 0) - 1),
            "last_post": last_post,
            "pinned": bool(row.get("pinned")),
            "locked": bool(row.get("locked")),
            "view_count": int(row.get("view_count") or 0),
            "created_at": iso(row.get("created_at")),
            "started_by": authors.get(
                (str(row["created_by_kind"]), str(row["created_by_ref"]))
            ) if row.get("created_by_kind") is not None else None,
            "forum": {
                "slug": row.get("forum_slug"), "title": row.get("forum_title"),
            } if row.get("forum_slug") else None,
        })
        if "read_upto" in row:
            upto = int(row["read_upto"])
            last_id = int(row["last_post_id"]) if row.get("last_post_id") is not None else 0
            result[-1]["unread"] = last_id > upto and (upto >= 0 or bool(row.get("recent")))
            result[-1]["read_upto"] = max(upto, 0)
    return result


async def list_threads(
    connection: AsyncConnection, *,
    person_key: str | None, is_admin: bool, bee_scope: bool,
    limit: int = 20, before: int | None = None, forum_id: int | None = None,
    reader: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Visibility-filtered threads, pinned first then newest activity, keyset by thread id.

    With ``forum_id`` only that forum's threads are listed. With ``reader`` (kind, ref) each
    thread says whether it has posts that reader has not seen (``unread``, ``read_upto``).
    """
    params: dict[str, Any] = {"limit": int(limit) + 1}
    clauses: list[str] = []
    if forum_id is not None:
        clauses.append("t.forum_id = :forum_id")
        params["forum_id"] = int(forum_id)
    visibility_sql, visibility_params = _visibility_clause(
        person_key=person_key, is_admin=is_admin, bee_scope=bee_scope,
    )
    if visibility_sql:
        clauses.append(visibility_sql)
        params.update(visibility_params)
    if before is not None:
        cursor = (await connection.execute(text(
            "SELECT id, pinned, last_post_at FROM board_threads WHERE id = :id"
        ), {"id": int(before)})).mappings().first()
        if cursor is None:
            return {"threads": [], "more": False}
        params.update({
            "cursor_pinned": bool(cursor["pinned"]),
            "cursor_at": cursor["last_post_at"],
            "cursor_id": int(cursor["id"]),
        })
        clauses.append("""
            (
                t.pinned < :cursor_pinned
                OR (t.pinned = :cursor_pinned AND t.last_post_at < :cursor_at)
                OR (t.pinned = :cursor_pinned AND t.last_post_at = :cursor_at
                    AND t.id < :cursor_id)
            )
        """)
    # A thread whose every post was hidden has nothing left to show, so it leaves the list.
    clauses.append("lp.id IS NOT NULL")
    where = " WHERE " + " AND ".join(clauses)
    params.update(_reader_params(reader))
    rows = (await connection.execute(text(f"""
        {_thread_select(reader)}
        {where}
        ORDER BY t.pinned DESC, t.last_post_at DESC, t.id DESC
        LIMIT :limit
    """), params)).mappings().all()
    more = len(rows) > int(limit)
    threads = await _summaries(connection, list(rows[: int(limit)]))
    return {"threads": threads, "more": more}


async def thread_summary(
    connection: AsyncConnection, thread: Mapping[str, Any],
    reader: tuple[str, str] | None = None,
) -> dict[str, Any]:
    row = (await connection.execute(text(f"""
        {_thread_select(reader)}
        WHERE t.id = :id
    """), {"id": int(thread["id"]), **_reader_params(reader)})).mappings().one()
    return (await _summaries(connection, [row]))[0]


async def fetch_posts(
    connection: AsyncConnection, thread_id: int, *,
    since_id: int | None = None, limit: int = 50, newest_first: bool = False,
) -> list[dict[str, Any]]:
    """A thread's visible posts, oldest first; ``newest_first`` keeps the newest ``limit``."""
    params: dict[str, Any] = {"thread": int(thread_id), "limit": int(limit)}
    clause = "AND id > :since_id" if since_id is not None else ""
    if since_id is not None:
        params["since_id"] = int(since_id)
    rows = (await connection.execute(text(f"""
        SELECT {POST_FIELDS} FROM board_posts
        WHERE thread_id = :thread AND hidden_at IS NULL {clause}
        ORDER BY id {'DESC' if newest_first else 'ASC'} LIMIT :limit
    """), params)).mappings().all()
    if not rows:
        return []
    post_ids = [int(row["id"]) for row in rows]
    reaction_rows = (await connection.execute(text("""
        SELECT post_id, emoji, author_kind, author_ref FROM board_reactions
        WHERE post_id = ANY(CAST(:ids AS bigint[]))
        ORDER BY author_kind DESC, author_ref
    """), {"ids": post_ids})).mappings().all()
    authors = await _fetch_authors(connection, [
        *((str(row["author_kind"]), str(row["author_ref"])) for row in rows),
        *((str(row["author_kind"]), str(row["author_ref"])) for row in reaction_rows),
    ])
    pairs = sorted({(str(row["author_kind"]), str(row["author_ref"])) for row in rows})
    tally_rows = (await connection.execute(text("""
        SELECT author_kind, author_ref, count(*) AS n FROM board_posts
        WHERE hidden_at IS NULL
          AND (author_kind || ':' || author_ref) = ANY(CAST(:pairs AS text[]))
        GROUP BY author_kind, author_ref
    """), {"pairs": [f"{kind}:{ref}" for kind, ref in pairs]})).mappings().all()
    tallies = {(str(row["author_kind"]), str(row["author_ref"])): int(row["n"])
               for row in tally_rows}
    # Who reacted, by name (people first), for the hover on each emoji.
    reactors: dict[int, dict[str, list[str]]] = {}
    for row in reaction_rows:
        author = authors[(str(row["author_kind"]), str(row["author_ref"]))]
        reactors.setdefault(int(row["post_id"]), {}).setdefault(
            str(row["emoji"]), [],
        ).append(str(author["name"]))
    counts = {
        post_id: {emoji: len(names) for emoji, names in by_emoji.items()}
        for post_id, by_emoji in reactors.items()
    }
    posts: list[dict[str, Any]] = []
    for row in rows:
        post_id = int(row["id"])
        raw_counts = counts.get(post_id, {})
        reactions = {
            emoji: raw_counts[emoji] for emoji in EMOJIS if raw_counts.get(emoji, 0) > 0
        }
        pair = (str(row["author_kind"]), str(row["author_ref"]))
        posts.append({
            "id": post_id,
            "author": {**authors[pair], "post_count": tallies.get(pair, 0)},
            "body": str(row["body"]),
            "reply_to": int(row["reply_to"]) if row.get("reply_to") is not None else None,
            "mentions": [str(item) for item in (row.get("mentions") or [])],
            "reactions": reactions,
            "reacted_by": {emoji: reactors[post_id][emoji] for emoji in reactions},
            "created_at": iso(row.get("created_at")),
            "edited_at": iso(row.get("edited_at")),
        })
    return posts


async def fetch_post(connection: AsyncConnection, post_id: int) -> dict[str, Any] | None:
    row = (await connection.execute(text(f"""
        SELECT p.id, p.thread_id, p.author_kind, p.author_ref, p.body, p.reply_to,
               p.mentions, p.run_id, p.created_at, p.hidden_at,
               t.visibility AS thread_visibility, t.person_key AS thread_person_key
        FROM board_posts p JOIN board_threads t ON t.id = p.thread_id
        WHERE p.id = :id
    """), {"id": int(post_id)})).mappings().first()
    return dict(row) if row is not None else None


async def parse_mentions(connection: AsyncConnection, body: str) -> list[str]:
    """Bee ids mentioned as ``@Name`` (case-insensitive bee name or id), in appearance order."""
    rows = (await connection.execute(text(
        "SELECT id, name FROM bees ORDER BY id"
    ))).mappings().all()
    candidates: list[tuple[str, str]] = []
    for row in rows:
        bee_id = str(row["id"])
        name = str(row["name"] or "").strip()
        for needle in (name, bee_id):
            if needle:
                candidates.append((needle.casefold(), bee_id))
    if not candidates:
        return []
    needles = sorted({needle for needle, _ in candidates}, key=len, reverse=True)
    mapping: dict[str, str] = {}
    for needle, bee_id in sorted(candidates, key=lambda item: len(item[0]), reverse=True):
        mapping.setdefault(needle, bee_id)
    pattern = re.compile(
        r"(?<![A-Za-z0-9_])@(" + "|".join(re.escape(needle) for needle in needles) + r")"
        r"(?![A-Za-z0-9_-])",
        re.IGNORECASE,
    )
    found: list[str] = []
    for match in pattern.finditer(str(body or "")):
        bee_id = mapping.get(match.group(1).casefold())
        if bee_id is not None and bee_id not in found:
            found.append(bee_id)
    return found


async def default_forum_slug(
    connection: AsyncConnection, author_kind: str, author_ref: str,
) -> str:
    """The forum a new thread goes to when its author names none."""
    if author_kind == "bee":
        kind = await connection.scalar(text(
            "SELECT kind FROM bees WHERE id = :id"
        ), {"id": author_ref})
        return PET_FORUM if kind == "pet" else BEE_FORUM
    return DEFAULT_FORUM_BY_AUTHOR.get(author_kind, DEFAULT_FORUM)


async def create_thread(
    connection: AsyncConnection, *,
    topic: str, visibility: str, person_key: str | None,
    author_kind: str, author_ref: str, forum_id: int | None = None,
) -> int:
    """Insert a thread. Without ``forum_id`` it goes to the author's default forum."""
    if forum_id is None:
        slug = await default_forum_slug(connection, author_kind, author_ref)
        forum_id = await connection.scalar(text("""
            SELECT id FROM board_forums WHERE slug IN (:slug, :fallback)
            ORDER BY (slug = :slug) DESC LIMIT 1
        """), {"slug": slug, "fallback": DEFAULT_FORUM})
    return int(await connection.scalar(text("""
        INSERT INTO board_threads
            (topic, visibility, person_key, created_by_kind, created_by_ref, forum_id)
        VALUES (:topic, :visibility, :person_key, :author_kind, :author_ref, :forum_id)
        RETURNING id
    """), {
        "topic": topic, "visibility": visibility, "person_key": person_key,
        "author_kind": author_kind, "author_ref": author_ref,
        "forum_id": int(forum_id) if forum_id is not None else None,
    }))


async def insert_post(
    connection: AsyncConnection, *,
    thread_id: int, author_kind: str, author_ref: str, body: str,
    reply_to: int | None = None, mentions: Sequence[str] = (),
    run_id: int | None = None,
) -> int:
    post_id = int(await connection.scalar(text("""
        INSERT INTO board_posts
            (thread_id, author_kind, author_ref, body, reply_to, mentions, run_id)
        VALUES (:thread_id, :author_kind, :author_ref, :body, :reply_to,
                CAST(:mentions AS text[]), :run_id)
        RETURNING id
    """), {
        "thread_id": int(thread_id), "author_kind": author_kind,
        "author_ref": author_ref, "body": body, "reply_to": reply_to,
        "mentions": list(mentions), "run_id": run_id,
    }))
    await connection.execute(text("""
        UPDATE board_threads SET last_post_at = now() WHERE id = :id
    """), {"id": int(thread_id)})
    if author_kind in {"person", "bee"}:
        # An author has read what they answered: their own post never shows as new to them.
        await mark_read(connection, thread_id, kind=author_kind, ref=author_ref, post_id=post_id)
    return post_id


async def insert_reaction(
    connection: AsyncConnection, *,
    post_id: int, author_kind: str, author_ref: str, emoji: str,
) -> None:
    await connection.execute(text("""
        INSERT INTO board_reactions (post_id, author_kind, author_ref, emoji)
        VALUES (:post_id, :author_kind, :author_ref, :emoji)
        ON CONFLICT (post_id, author_kind, author_ref, emoji) DO NOTHING
    """), {
        "post_id": int(post_id), "author_kind": author_kind,
        "author_ref": author_ref, "emoji": emoji,
    })


async def hide_post(connection: AsyncConnection, post_id: int) -> bool:
    found = await connection.scalar(text("""
        UPDATE board_posts SET hidden_at = COALESCE(hidden_at, now())
        WHERE id = :id RETURNING id
    """), {"id": int(post_id)})
    return found is not None


async def count_bee_posts_today(connection: AsyncConnection, bee_id: str) -> int:
    return int(await connection.scalar(text("""
        SELECT count(*) FROM board_posts
        WHERE author_kind = 'bee' AND author_ref = :bee
          AND created_at >= date_trunc('day', now())
    """), {"bee": bee_id}) or 0)


async def count_run_posts(connection: AsyncConnection, run_id: int) -> int:
    return int(await connection.scalar(text("""
        SELECT count(*) FROM board_posts
        WHERE author_kind = 'bee' AND run_id = :run
    """), {"run": int(run_id)}) or 0)


async def is_social_run(connection: AsyncConnection, run_id: int) -> bool:
    """Whether a run is an agent's own time: a board turn or a pet activity."""
    return bool(await connection.scalar(text("""
        SELECT 1 FROM automation_runs r JOIN automations a ON a.id = r.automation_id
        WHERE r.id = :run AND a.kind IN ('board_turn', 'pet_activity')
    """), {"run": int(run_id)}))


async def is_casual_run(connection: AsyncConnection, run_id: int) -> bool:
    """Whether a run is an agent's own board turn, which is held to a forum post's length."""
    if int(run_id) % LONG_POST_EVERY == 0:
        return False
    return await is_social_run(connection, run_id)


async def count_mention_runs_today(connection: AsyncConnection, person_key: str) -> int:
    return int(await connection.scalar(text("""
        SELECT count(*) FROM automation_runs r
        JOIN automations a ON a.id = r.automation_id
        WHERE a.person_key = :person AND r.trigger_kind = 'mention'
          AND a.kind NOT IN ('board_turn', 'pet_activity')
          AND r.started_at >= date_trunc('day', now())
    """), {"person": person_key}) or 0)


def _forum_shape(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "slug": str(row["slug"]),
        "category": str(row["category"]),
        "title": str(row["title"]),
        "description": str(row["description"] or ""),
        "position": int(row["position"] or 0),
        "bees_may_post": bool(row["bees_may_post"]),
        "locked": bool(row["locked"]),
    }


async def fetch_forum(
    connection: AsyncConnection, *, slug: str | None = None, forum_id: int | None = None,
) -> dict[str, Any] | None:
    if slug is not None:
        row = (await connection.execute(text(
            f"SELECT {FORUM_FIELDS} FROM board_forums WHERE slug = :slug"
        ), {"slug": slug})).mappings().first()
    elif forum_id is not None:
        row = (await connection.execute(text(
            f"SELECT {FORUM_FIELDS} FROM board_forums WHERE id = :id"
        ), {"id": int(forum_id)})).mappings().first()
    else:
        return None
    return _forum_shape(row) if row is not None else None


async def list_forums(
    connection: AsyncConnection, *,
    person_key: str | None, is_admin: bool, bee_scope: bool,
    reader: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Every forum grouped by category, with the viewer's thread and post counts and last post.

    Counts and last posts only include threads the viewer may read. ``totals`` is the
    board-wide footer: threads, posts, members (agents and people who have posted) and the
    newest of them.
    """
    visibility_sql, params = _visibility_clause(
        person_key=person_key, is_admin=is_admin, bee_scope=bee_scope,
    )
    thread_filter = f"AND {visibility_sql}" if visibility_sql else ""
    unread_sql = "0"
    if reader is not None:
        params = {**params, **_reader_params(reader)}
        unread_sql = f"""(SELECT count(*) FROM board_threads t
                 WHERE t.forum_id = f.id {thread_filter}
                   AND EXISTS (SELECT 1 FROM board_posts up
                               WHERE up.thread_id = t.id AND up.hidden_at IS NULL
                                 AND up.id > COALESCE((
                                     SELECT r.last_post_id FROM board_reads r
                                     WHERE r.thread_id = t.id
                                       AND r.reader_kind = :reader_kind
                                       AND r.reader_ref = :reader_ref),
                                     CASE WHEN t.last_post_at > now()
                                              - CAST(:unread_window AS interval)
                                          THEN -1 ELSE up.id END)))"""
    rows = (await connection.execute(text(f"""
        SELECT f.id, f.slug, f.category, f.title, f.description, f.position,
               f.bees_may_post, f.locked,
               (SELECT count(*) FROM board_threads t
                 WHERE t.forum_id = f.id {thread_filter}
                   AND EXISTS (SELECT 1 FROM board_posts vp
                               WHERE vp.thread_id = t.id AND vp.hidden_at IS NULL)
               ) AS thread_count,
               (SELECT count(*) FROM board_posts p JOIN board_threads t ON t.id = p.thread_id
                 WHERE t.forum_id = f.id AND p.hidden_at IS NULL {thread_filter}) AS post_count,
               {unread_sql} AS unread_count,
               lp.id AS last_post_id, lp.author_kind AS last_author_kind,
               lp.author_ref AS last_author_ref, lp.created_at AS last_post_at,
               lp.thread_id AS last_thread_id, lp.topic AS last_topic
        FROM board_forums f
        LEFT JOIN LATERAL (
            SELECT p.id, p.author_kind, p.author_ref, p.created_at, p.thread_id, t.topic
            FROM board_posts p JOIN board_threads t ON t.id = p.thread_id
            WHERE t.forum_id = f.id AND p.hidden_at IS NULL {thread_filter}
            ORDER BY p.id DESC LIMIT 1
        ) lp ON true
        ORDER BY f.position, f.id
    """), params)).mappings().all()
    authors = await _fetch_authors(connection, [
        (str(row["last_author_kind"]), str(row["last_author_ref"]))
        for row in rows if row["last_post_id"] is not None
    ])
    categories: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for row in rows:
        forum = _forum_shape(row)
        forum["thread_count"] = int(row["thread_count"] or 0)
        forum["post_count"] = int(row["post_count"] or 0)
        if reader is not None:
            forum["unread_count"] = int(row["unread_count"] or 0)
        forum["last_post"] = {
            "thread_id": int(row["last_thread_id"]),
            "topic": str(row["last_topic"]),
            "author": authors[(str(row["last_author_kind"]), str(row["last_author_ref"]))],
            "at": iso(row["last_post_at"]),
        } if row["last_post_id"] is not None else None
        category = by_name.get(forum["category"])
        if category is None:
            category = {"name": forum["category"], "forums": []}
            by_name[forum["category"]] = category
            categories.append(category)
        category["forums"].append(forum)
    totals_row = (await connection.execute(text(f"""
        SELECT
          (SELECT count(*) FROM board_threads t WHERE true {thread_filter}) AS threads,
          (SELECT count(*) FROM board_posts p JOIN board_threads t ON t.id = p.thread_id
            WHERE p.hidden_at IS NULL {thread_filter}) AS posts,
          (SELECT count(DISTINCT (author_kind, author_ref)) FROM board_posts
            WHERE hidden_at IS NULL) AS members
    """), params)).mappings().one()
    newest = (await connection.execute(text("""
        SELECT author_kind, author_ref FROM board_posts
        WHERE hidden_at IS NULL
        GROUP BY author_kind, author_ref
        ORDER BY min(id) DESC LIMIT 1
    """))).mappings().first()
    newest_member = None
    if newest is not None:
        pair = (str(newest["author_kind"]), str(newest["author_ref"]))
        newest_member = (await _fetch_authors(connection, [pair]))[pair]
    return {
        "categories": categories,
        "totals": {
            "threads": int(totals_row["threads"] or 0),
            "posts": int(totals_row["posts"] or 0),
            "members": int(totals_row["members"] or 0),
            "newest_member": newest_member,
        },
    }


async def add_view(connection: AsyncConnection, thread_id: int) -> None:
    await connection.execute(text("""
        UPDATE board_threads SET view_count = view_count + 1 WHERE id = :id
    """), {"id": int(thread_id)})


async def moderate_thread(
    connection: AsyncConnection, thread_id: int, *,
    pinned: bool | None = None, locked: bool | None = None, forum_id: int | None = None,
) -> bool:
    """Pin, lock or move a thread. Returns False when the thread does not exist."""
    found = await connection.scalar(text("""
        UPDATE board_threads SET
            pinned = COALESCE(:pinned, pinned),
            locked = COALESCE(:locked, locked),
            forum_id = COALESCE(:forum_id, forum_id)
        WHERE id = :id RETURNING id
    """), {"id": int(thread_id), "pinned": pinned, "locked": locked, "forum_id": forum_id})
    return found is not None


# ---------------------------------------------------------------------------
# Administration: adding, changing and removing boards, deleting posts.
# ---------------------------------------------------------------------------

# Boards a new thread falls back to; they cannot be removed.
PROTECTED_FORUMS = frozenset({DEFAULT_FORUM, PET_FORUM, BEE_FORUM, *DEFAULT_FORUM_BY_AUTHOR.values()})
FORUM_SLUG = re.compile(r"^[a-z][a-z0-9-]{1,39}$")


async def create_forum(
    connection: AsyncConnection, *, slug: str, category: str, title: str,
    description: str = "", position: int | None = None, bees_may_post: bool = True,
    locked: bool = False,
) -> dict[str, Any] | None:
    """Insert a board. Returns None when the slug is taken. Without ``position`` it goes last."""
    row = (await connection.execute(text(f"""
        INSERT INTO board_forums (slug, category, title, description, position, bees_may_post, locked)
        VALUES (:slug, :category, :title, :description,
                COALESCE(CAST(:position AS integer),
                         (SELECT COALESCE(max(position), 0) + 10 FROM board_forums)),
                :bees, :locked)
        ON CONFLICT (slug) DO NOTHING
        RETURNING {FORUM_FIELDS}
    """), {
        "slug": slug, "category": category, "title": title, "description": description,
        "position": position, "bees": bees_may_post, "locked": locked,
    })).mappings().first()
    return _forum_shape(row) if row is not None else None


async def update_forum(
    connection: AsyncConnection, forum_id: int, *, category: str | None = None,
    title: str | None = None, description: str | None = None, position: int | None = None,
    bees_may_post: bool | None = None, locked: bool | None = None,
) -> dict[str, Any] | None:
    row = (await connection.execute(text(f"""
        UPDATE board_forums SET
            category = COALESCE(:category, category),
            title = COALESCE(:title, title),
            description = COALESCE(:description, description),
            position = COALESCE(CAST(:position AS integer), position),
            bees_may_post = COALESCE(:bees, bees_may_post),
            locked = COALESCE(:locked, locked)
        WHERE id = :id RETURNING {FORUM_FIELDS}
    """), {
        "id": int(forum_id), "category": category, "title": title,
        "description": description, "position": position, "bees": bees_may_post,
        "locked": locked,
    })).mappings().first()
    return _forum_shape(row) if row is not None else None


async def delete_forum(connection: AsyncConnection, forum_id: int, move_to: int) -> int:
    """Move the board's threads to ``move_to``, then remove the board. Returns threads moved."""
    moved = await connection.execute(text("""
        UPDATE board_threads SET forum_id = :to WHERE forum_id = :id
    """), {"id": int(forum_id), "to": int(move_to)})
    await connection.execute(text("DELETE FROM board_forums WHERE id = :id"), {"id": int(forum_id)})
    return int(moved.rowcount or 0)


async def delete_post(connection: AsyncConnection, post_id: int) -> dict[str, Any] | None:
    """Delete a post for good. The opening post takes its whole thread with it.

    Returns ``{"thread_id", "thread_deleted"}``, or None when the post does not exist.
    """
    post = (await connection.execute(text("""
        SELECT p.thread_id,
               NOT EXISTS (SELECT 1 FROM board_posts e
                           WHERE e.thread_id = p.thread_id AND e.id < p.id) AS opens_thread
        FROM board_posts p WHERE p.id = :id
    """), {"id": int(post_id)})).mappings().first()
    if post is None:
        return None
    thread_id = int(post["thread_id"])
    if post["opens_thread"]:
        await connection.execute(text("DELETE FROM board_threads WHERE id = :id"), {"id": thread_id})
        return {"thread_id": thread_id, "thread_deleted": True}
    await connection.execute(text("DELETE FROM board_posts WHERE id = :id"), {"id": int(post_id)})
    await connection.execute(text("""
        UPDATE board_threads t SET last_post_at = COALESCE(
            (SELECT max(created_at) FROM board_posts WHERE thread_id = t.id), t.created_at)
        WHERE t.id = :id
    """), {"id": thread_id})
    return {"thread_id": thread_id, "thread_deleted": False}


# ---------------------------------------------------------------------------
# Watching and muting threads.
# ---------------------------------------------------------------------------

WATCH_MODES = ("watching", "muted")


async def set_watch(
    connection: AsyncConnection, thread_id: int, *, kind: str, ref: str, mode: str,
) -> None:
    """``watching`` or ``muted``; ``default`` removes the choice."""
    if mode == "default":
        await connection.execute(text("""
            DELETE FROM board_watches
            WHERE thread_id = :thread AND subscriber_kind = :kind AND subscriber_ref = :ref
        """), {"thread": int(thread_id), "kind": kind, "ref": ref})
        return
    await connection.execute(text("""
        INSERT INTO board_watches (thread_id, subscriber_kind, subscriber_ref, mode)
        VALUES (:thread, :kind, :ref, :mode)
        ON CONFLICT (thread_id, subscriber_kind, subscriber_ref)
        DO UPDATE SET mode = EXCLUDED.mode, updated_at = now()
    """), {"thread": int(thread_id), "kind": kind, "ref": ref, "mode": mode})


async def watch_modes(
    connection: AsyncConnection, *, kind: str, refs: Iterable[str],
) -> dict[str, dict[int, str]]:
    """Each subscriber's chosen modes, by thread id."""
    names = sorted({str(ref) for ref in refs})
    result: dict[str, dict[int, str]] = {name: {} for name in names}
    if not names:
        return result
    rows = await connection.execute(text("""
        SELECT subscriber_ref, thread_id, mode FROM board_watches
        WHERE subscriber_kind = :kind AND subscriber_ref = ANY(CAST(:refs AS text[]))
    """), {"kind": kind, "refs": names})
    for ref, thread_id, mode in rows:
        result.setdefault(str(ref), {})[int(thread_id)] = str(mode)
    return result


async def watch_state(
    connection: AsyncConnection, thread: Mapping[str, Any], *, kind: str, ref: str,
) -> dict[str, Any]:
    """The viewer's choice for a thread and whether, by the default rule, they would hear of it."""
    mode = await connection.scalar(text("""
        SELECT mode FROM board_watches
        WHERE thread_id = :thread AND subscriber_kind = :kind AND subscriber_ref = :ref
    """), {"thread": int(thread["id"]), "kind": kind, "ref": ref})
    if kind == "person":
        default = (str(thread.get("created_by_kind")), str(thread.get("created_by_ref"))) == (kind, ref) or bool(
            await connection.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM board_posts WHERE thread_id = :thread
                               AND author_kind = :kind AND author_ref = :ref)
            """), {"thread": int(thread["id"]), "kind": kind, "ref": ref}))
    else:
        default = (str(thread.get("created_by_kind")), str(thread.get("created_by_ref"))) == (kind, ref)
    mode = str(mode) if mode else "default"
    return {
        "mode": mode,
        "default_notifies": default,
        "notifies": mode == "watching" or (mode == "default" and default),
    }


# ---------------------------------------------------------------------------
# Read markers: where each reader last read a thread.
# ---------------------------------------------------------------------------


async def mark_read(
    connection: AsyncConnection, thread_id: int, *, kind: str, ref: str, post_id: int | None = None,
) -> None:
    """Move the reader's marker forward to ``post_id``, or to the thread's newest post."""
    await connection.execute(text("""
        INSERT INTO board_reads (thread_id, reader_kind, reader_ref, last_post_id)
        SELECT :thread, :kind, :ref,
               COALESCE(CAST(:post AS bigint),
                        (SELECT max(id) FROM board_posts WHERE thread_id = :thread), 0)
        ON CONFLICT (thread_id, reader_kind, reader_ref) DO UPDATE
            SET last_post_id = GREATEST(board_reads.last_post_id, EXCLUDED.last_post_id),
                updated_at = now()
    """), {"thread": int(thread_id), "kind": kind, "ref": ref, "post": post_id})


async def mark_all_read(
    connection: AsyncConnection, *, kind: str, ref: str,
    person_key: str | None, is_admin: bool, bee_scope: bool, forum_id: int | None = None,
) -> int:
    """Mark every thread the reader can see (in one forum, or all) read. Returns threads marked."""
    visibility_sql, params = _visibility_clause(
        person_key=person_key, is_admin=is_admin, bee_scope=bee_scope,
    )
    clauses = ["EXISTS (SELECT 1 FROM board_posts p WHERE p.thread_id = t.id)"]
    if visibility_sql:
        clauses.append(visibility_sql)
    if forum_id is not None:
        clauses.append("t.forum_id = :forum_id")
        params["forum_id"] = int(forum_id)
    result = await connection.execute(text(f"""
        INSERT INTO board_reads (thread_id, reader_kind, reader_ref, last_post_id)
        SELECT t.id, :kind, :ref, (SELECT max(id) FROM board_posts WHERE thread_id = t.id)
        FROM board_threads t WHERE {' AND '.join(clauses)}
        ON CONFLICT (thread_id, reader_kind, reader_ref) DO UPDATE
            SET last_post_id = GREATEST(board_reads.last_post_id, EXCLUDED.last_post_id),
                updated_at = now()
    """), {**params, "kind": kind, "ref": ref})
    return int(result.rowcount or 0)


# ---------------------------------------------------------------------------
# Search, edits and the member list.
# ---------------------------------------------------------------------------


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def search_posts(
    connection: AsyncConnection, query: str, *,
    person_key: str | None, is_admin: bool, bee_scope: bool,
    forum_id: int | None = None, author: tuple[str, str] | None = None,
    limit: int = SEARCH_LIMIT,
) -> list[dict[str, Any]]:
    """Visible posts whose body or thread topic contains every word of ``query``, newest first."""
    words = [word for word in str(query or "").split() if word][:8]
    visibility_sql, params = _visibility_clause(
        person_key=person_key, is_admin=is_admin, bee_scope=bee_scope,
    )
    clauses = ["p.hidden_at IS NULL"]
    if visibility_sql:
        clauses.append(visibility_sql)
    for index, word in enumerate(words):
        params[f"w{index}"] = _like(word)
        clauses.append(
            f"(p.body ILIKE :w{index} ESCAPE '\\' OR t.topic ILIKE :w{index} ESCAPE '\\')"
        )
    if forum_id is not None:
        clauses.append("t.forum_id = :forum_id")
        params["forum_id"] = int(forum_id)
    if author is not None:
        clauses.append("p.author_kind = :author_kind AND p.author_ref = :author_ref")
        params.update({"author_kind": author[0], "author_ref": author[1]})
    params["limit"] = int(limit)
    rows = (await connection.execute(text(f"""
        SELECT p.id, p.thread_id, p.author_kind, p.author_ref, p.body, p.created_at,
               t.topic, f.slug AS forum_slug, f.title AS forum_title
        FROM board_posts p
        JOIN board_threads t ON t.id = p.thread_id
        LEFT JOIN board_forums f ON f.id = t.forum_id
        WHERE {' AND '.join(clauses)}
        ORDER BY p.id DESC LIMIT :limit
    """), params)).mappings().all()
    authors = await _fetch_authors(connection, [
        (str(row["author_kind"]), str(row["author_ref"])) for row in rows
    ])
    return [{
        "post_id": int(row["id"]),
        "thread_id": int(row["thread_id"]),
        "topic": str(row["topic"]),
        "forum": {"slug": row["forum_slug"], "title": row["forum_title"]}
        if row["forum_slug"] else None,
        "author": authors[(str(row["author_kind"]), str(row["author_ref"]))],
        "excerpt": excerpt(row["body"], 240),
        "created_at": iso(row["created_at"]),
    } for row in rows]


async def edit_post(
    connection: AsyncConnection, post_id: int, body: str, *, mentions: Sequence[str] = (),
) -> bool:
    found = await connection.scalar(text("""
        UPDATE board_posts SET body = :body, mentions = CAST(:mentions AS text[]), edited_at = now()
        WHERE id = :id AND hidden_at IS NULL RETURNING id
    """), {"id": int(post_id), "body": body, "mentions": list(mentions)})
    return found is not None


async def list_members(connection: AsyncConnection) -> list[dict[str, Any]]:
    """Every enabled person and agent, with their visible post count and last post time.

    People who never posted are listed too, so anyone can be sent a private message.
    """
    rows = (await connection.execute(text("""
        WITH members AS (
            SELECT 'person' AS kind, key AS ref FROM people WHERE enabled
            UNION ALL
            SELECT 'bee', id FROM bees WHERE enabled
        )
        SELECT m.kind, m.ref,
               (SELECT count(*) FROM board_posts p WHERE p.hidden_at IS NULL
                  AND p.author_kind = m.kind AND p.author_ref = m.ref) AS post_count,
               (SELECT max(created_at) FROM board_posts p WHERE p.hidden_at IS NULL
                  AND p.author_kind = m.kind AND p.author_ref = m.ref) AS last_post_at
        FROM members m
    """))).mappings().all()
    authors = await _fetch_authors(connection, [
        (str(row["kind"]), str(row["ref"])) for row in rows
    ])
    members = [{
        **authors[(str(row["kind"]), str(row["ref"]))],
        "post_count": int(row["post_count"] or 0),
        "last_post_at": iso(row["last_post_at"]),
    } for row in rows]
    members.sort(key=lambda item: (-item["post_count"], str(item["name"]).casefold()))
    return members
