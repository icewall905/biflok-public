"""The phone's notification feed: what happened for one person since a cursor.

``GET /admin/api/me/feed`` (route in ``me_api``) returns newest-first items strictly after
``after`` from ten sources. Each source is read with one bounded query and the results
are merged here; nothing is written. Who sees what:

- ``research_done`` / ``research_failed``: ``research_reports`` the person owns
  (``person_key``) that finished as done/partial or failed. Cancelled reports are left out.
  These are the durable reports the app opens at ``biflok://research/{id}``; the older
  Matrix/voice ``matrix_research`` queue has no phone screen and is not included.
- ``board_reply``: visible, unhidden board posts by any other author in a thread the person
  started, or in a thread where the person had already posted before that post. A thread the
  person watches (``board_watches``) brings every post; one they muted brings none.
- ``board_message``: private messages by anyone else in a conversation the person is a member
  of and has not left, opening ``biflok://board/messages/{conversation_id}``.
- ``team_run_done``: finished ``team_runs`` (done, partial or failed) the person started.
- ``automation_failed``: ``automation_runs`` whose outcome is ``failed`` or
  ``budget_exceeded``. Administrators see every automation's failures; anyone else sees
  only automations whose ``person_key`` is theirs (the schema's only ownership concept).
- ``reminder``: the person's delivered reminder jobs (``jobs.kind = 'reminder'``), at their
  ``delivered_at``, as in ``people_api.get_person_jobs``.
- ``digest``: the person's ``digest_items`` rows, at their ``created_at``.
- ``health``: inbox-delivered routine runs (``health_routine_runs`` of an ``inbox`` routine;
  05 §5.1 queues no job, the run row is the message), at ``finished_at``, opening
  ``biflok://health``; ``notify`` and ``silent`` runs are not listed.
- ``mail_alert``: the person's Postmaster triage items that were classified important and
  delivered as alerts (``state = 'done'``, ``action = 'notified'``), at their finishing
  time, opening ``biflok://mail-triage/items/{id}``; only the item's sender, notification
  text and subject feed the notification, never the mail body or attachments.

Titles and bodies are plain text with whitespace collapsed, run through the Hive secret
patterns the board refuses posts with (G9) plus Biflok's own ``rtn_`` token shape, and
bodies are cut to 200 characters. Links use the schemes the Android app routes.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import api_tokens
from .hive.schema import SECRET_PATTERNS

DEFAULT_WINDOW = timedelta(days=7)
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_BODY_CHARS = 200
MAX_TITLE_CHARS = 120
REDACTED = "[redacted]"
# Biflok's own API tokens are not among the provider shapes in SECRET_PATTERNS.
LOCAL_TOKEN = re.compile(rf"\b{re.escape(api_tokens.PREFIX)}[A-Za-z0-9_-]{{8,}}")
MARKDOWN = re.compile(r"(^|\s)#{1,6}\s+|\*\*|__|`+|^>\s*", re.MULTILINE)
SPACE = re.compile(r"\s+")
FAILED_RUN_OUTCOMES = ("failed", "budget_exceeded")


def scrub(value: Any) -> str:
    """Secret-scanned plain text: markdown markers dropped, whitespace collapsed."""
    if value is None:
        return ""
    result = str(value)
    for pattern in SECRET_PATTERNS:
        result = pattern.sub(REDACTED, result)
    result = LOCAL_TOKEN.sub(REDACTED, result)
    result = MARKDOWN.sub(r"\1", result)
    return SPACE.sub(" ", result).strip()


def clip(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _item(kind: str, ref: Any, title: str, body: Any, at: datetime, link: str) -> dict:
    prefix = {"team_run_done": "team_run", "board_message": "message"}.get(kind, kind.split("_", 1)[0])
    return {
        "id": f"{prefix}:{ref}",
        "kind": kind,
        "title": clip(scrub(title), MAX_TITLE_CHARS),
        "body": clip(scrub(body), MAX_BODY_CHARS),
        "at": at,
        "link": link,
    }


async def _research(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT id, question, status, summary, error, finished_at FROM research_reports
        WHERE person_key = :person AND finished_at > :after
          AND status IN ('done', 'partial', 'failed')
        ORDER BY finished_at DESC, id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    items = []
    for row in rows:
        failed = row["status"] == "failed"
        kind = "research_failed" if failed else "research_done"
        title = ("Research failed: " if failed else "Research ready: ") + str(row["question"])
        body = (row["error"] if failed else row["summary"]) or ""
        items.append(_item(kind, row["id"], title, body, row["finished_at"], f"biflok://research/{row['id']}"))
    return items


async def _board(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT p.id, p.thread_id, p.body, p.created_at, t.topic FROM board_posts p
        JOIN board_threads t ON t.id = p.thread_id
        LEFT JOIN board_watches w ON w.thread_id = t.id
            AND w.subscriber_kind = 'person' AND w.subscriber_ref = :person
        WHERE p.created_at > :after AND p.hidden_at IS NULL
          AND NOT (p.author_kind = 'person' AND p.author_ref = :person)
          AND (t.visibility = 'household' OR t.person_key = :person)
          AND COALESCE(w.mode, '') <> 'muted'
          AND (
              w.mode = 'watching'
              OR (t.created_by_kind = 'person' AND t.created_by_ref = :person)
              OR EXISTS (
                  SELECT 1 FROM board_posts mine
                  WHERE mine.thread_id = p.thread_id AND mine.id < p.id
                    AND mine.author_kind = 'person' AND mine.author_ref = :person
              )
          )
        ORDER BY p.created_at DESC, p.id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    return [
        _item("board_reply", row["id"], f"New reply in {row['topic']}", row["body"], row["created_at"],
              f"biflok://board/thread/{row['thread_id']}")
        for row in rows
    ]


async def _messages(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT m.id, m.conversation_id, m.body, m.created_at, c.subject,
               COALESCE(pe.display_name, b.name, m.author_ref) AS author
        FROM board_messages m
        JOIN board_conversations c ON c.id = m.conversation_id
        JOIN board_conversation_members me ON me.conversation_id = m.conversation_id
            AND me.member_kind = 'person' AND me.member_ref = :person AND me.left_at IS NULL
        LEFT JOIN people pe ON m.author_kind = 'person' AND pe.key = m.author_ref
        LEFT JOIN bees b ON m.author_kind = 'bee' AND b.id = m.author_ref
        WHERE m.created_at > :after
          AND NOT (m.author_kind = 'person' AND m.author_ref = :person)
        ORDER BY m.created_at DESC, m.id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    return [
        _item("board_message", row["id"], f"{row['author']}: {row['subject']}", row["body"],
              row["created_at"], f"biflok://board/messages/{row['conversation_id']}")
        for row in rows
    ]


async def _team_runs(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT r.id, r.status, r.question, r.answer, r.finished_at, t.name FROM team_runs r
        JOIN teams t ON t.id = r.team_id
        WHERE r.person_key = :person AND r.finished_at > :after
          AND r.status IN ('done', 'partial', 'failed')
        ORDER BY r.finished_at DESC, r.id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    items = []
    for row in rows:
        failed = row["status"] == "failed"
        title = f"{row['name']} could not answer" if failed else f"{row['name']} answered"
        body = row["answer"] if row["answer"] and not failed else row["question"]
        items.append(_item("team_run_done", row["id"], title, body, row["finished_at"],
                           f"biflok://team-run/{row['id']}"))
    return items


async def _automation_failures(
    connection: AsyncConnection, person: str, is_admin: bool, after: datetime, limit: int,
) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT r.id, r.outcome, r.error, r.summary, COALESCE(r.finished_at, r.started_at) AS at,
               a.title
        FROM automation_runs r JOIN automations a ON a.id = r.automation_id
        WHERE r.outcome = ANY(CAST(:outcomes AS text[]))
          AND COALESCE(r.finished_at, r.started_at) > :after
          AND (CAST(:admin AS boolean) OR a.person_key = :person)
        ORDER BY at DESC, r.id DESC LIMIT :limit
    """), {"outcomes": list(FAILED_RUN_OUTCOMES), "admin": is_admin, "person": person,
           "after": after, "limit": limit})).mappings()
    items = []
    for row in rows:
        verb = "ran out of budget" if row["outcome"] == "budget_exceeded" else "failed"
        items.append(_item("automation_failed", row["id"], f"{row['title']} {verb}",
                           row["error"] or row["summary"] or "", row["at"], f"biflok://run/{row['id']}"))
    return items


async def _reminders(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT id, message, delivered_at FROM jobs
        WHERE person_key = :person AND kind = 'reminder' AND status = 'delivered'
          AND delivered_at > :after
        ORDER BY delivered_at DESC, id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    return [_item("reminder", row["id"], "Reminder", row["message"], row["delivered_at"], "biflok://reminders")
            for row in rows]


async def _digest(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    rows = (await connection.execute(text("""
        SELECT id, text, created_at FROM digest_items
        WHERE person_key = :person AND created_at > :after
        ORDER BY created_at DESC, id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    return [_item("digest", row["id"], "Digest", row["text"], row["created_at"], "biflok://today")
            for row in rows]


async def _health(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    """Inbox-delivered routine runs: 05 §5.1 queues no job for these, the run row is the message."""
    rows = (await connection.execute(text("""
        SELECT u.id, u.message_md, u.finished_at, r.routine FROM health_routine_runs u
        JOIN health_routines r ON r.id = u.routine_id
        WHERE r.person_key = :person AND r.delivery = 'inbox'
          AND u.message_md IS NOT NULL AND u.finished_at > :after
        ORDER BY u.finished_at DESC, u.id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    return [
        _item("health", row["id"], f"Health: {row['routine']}", row["message_md"],
              row["finished_at"], "biflok://health")
        for row in rows
    ]


async def _mail_alerts(connection: AsyncConnection, person: str, after: datetime, limit: int) -> list[dict]:
    """Postmaster's delivered important-mail alerts, never the mail body itself."""
    rows = (await connection.execute(text("""
        SELECT i.id, i.from_name, i.from_addr, i.subject, i.notification,
               COALESCE(i.finished_at, i.updated_at, i.created_at) AS at
        FROM mail_triage_items i
        JOIN mail_triage_profiles p ON p.id = i.profile_id
        WHERE p.person_key = :person
          AND i.important IS TRUE
          AND i.state = 'done'
          AND i.action = 'notified'
          AND COALESCE(i.finished_at, i.updated_at, i.created_at) > :after
        ORDER BY at DESC, i.id DESC LIMIT :limit
    """), {"person": person, "after": after, "limit": limit})).mappings()
    items = []
    for row in rows:
        sender = row["from_name"] or row["from_addr"] or "Unknown sender"
        body = row["notification"] or row["subject"] or ""
        items.append(_item(
            "mail_alert", row["id"], f"Mail from {sender}", body, row["at"],
            f"biflok://mail-triage/items/{row['id']}",
        ))
    return items


async def feed(
    engine: AsyncEngine, person: str, *, is_admin: bool,
    after: datetime | None = None, limit: int = DEFAULT_LIMIT, now: datetime | None = None,
) -> dict:
    """Newest-first feed items strictly after ``after`` and the cursor to ask with next."""
    limit = max(1, min(int(limit), MAX_LIMIT))
    if after is None:
        after = (now or datetime.now(UTC)) - DEFAULT_WINDOW
    elif after.tzinfo is None:
        after = after.replace(tzinfo=UTC)
    async with engine.connect() as connection:
        items = [
            *await _research(connection, person, after, limit),
            *await _board(connection, person, after, limit),
            *await _messages(connection, person, after, limit),
            *await _team_runs(connection, person, after, limit),
            *await _automation_failures(connection, person, is_admin, after, limit),
            *await _reminders(connection, person, after, limit),
            *await _digest(connection, person, after, limit),
            *await _health(connection, person, after, limit),
            *await _mail_alerts(connection, person, after, limit),
        ]
    items.sort(key=lambda item: (item["at"], item["id"]), reverse=True)
    items = items[:limit]
    cursor = max((item["at"] for item in items), default=after)
    for item in items:
        item["at"] = item["at"].isoformat()
    return {"items": items, "cursor": cursor.isoformat()}
