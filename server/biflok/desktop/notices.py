"""Notifications for Desktop Bee: the `desktop` channel of a person's notification routes.

The worker delivers reminders, but the sockets live in the API process. The two meet in the
database:

* The API refreshes ``desktop_sessions.seen_at`` for every open Desktop Bee socket
  (:func:`run`), so the worker can tell a computer that is on from a row a crash left open.
* The worker's ``desktop`` route asks :func:`reachable`, and when a session was seen in the
  last :data:`SEEN_SECONDS` it :func:`queue` s the notice and counts it sent; otherwise the next
  channel in the person's order gets its turn.
* The API pushes queued notices to every open session of that person as a `notice` message
  and marks them delivered. A notice nobody picked up within :data:`EXPIRE_SECONDS` is dropped.

Nothing here logs a notice's text.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import protocol
from .registry import registry_for

LOGGER = logging.getLogger("biflok.desktop.notices")

#: How often the API looks for queued notices, and refreshes `seen_at`.
POLL_SECONDS = 2.0
TOUCH_SECONDS = 20.0
#: A session seen this recently counts as a computer that is on.
SEEN_SECONDS = 75
#: A notice no session picked up in this long is dropped.
EXPIRE_SECONDS = 600
BATCH = 20


async def reachable(engine: AsyncEngine, person_key: str) -> bool:
    """Whether one of this person's Desktop Bee sessions is open and was seen just now."""
    async with engine.connect() as connection:
        found = await connection.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM desktop_sessions
                WHERE person_key = :person AND ended_at IS NULL
                  AND seen_at > now() - make_interval(secs => :seen)
            )
        """), {"person": person_key, "seen": SEEN_SECONDS})
    return bool(found)


async def queue(
    engine: AsyncEngine, person_key: str, title: str, body: str, job_id: int | None = None,
) -> int:
    """Queue one notice for this person's Desktop Bee; the API pushes it within seconds."""
    async with engine.begin() as connection:
        notice_id = await connection.scalar(text("""
            INSERT INTO desktop_notices (person_key, job_id, title, body)
            VALUES (:person, :job, :title, :body) RETURNING id
        """), {"person": person_key, "job": job_id,
               "title": (title or "")[:protocol.NOTICE_TITLE_MAX],
               "body": (body or "")[:protocol.NOTICE_TEXT_MAX] or "(empty)"})
    return int(notice_id)


async def touch(engine: AsyncEngine, session_ids: list[str]) -> None:
    """Mark these open sessions as seen now."""
    if not session_ids:
        return
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE desktop_sessions SET seen_at = now()
            WHERE id = ANY(CAST(:ids AS uuid[])) AND ended_at IS NULL
        """), {"ids": session_ids})


async def deliver_pending(engine: AsyncEngine, sessions: dict[str, list[Any]]) -> int:
    """Push the queued notices of the people with an open session here; return how many."""
    if not sessions:
        return 0
    delivered = 0
    async with engine.begin() as connection:
        rows = (await connection.execute(text("""
            SELECT id, person_key, title, body FROM desktop_notices
            WHERE delivered_at IS NULL AND person_key = ANY(:people)
              AND created_at > now() - make_interval(secs => :expire)
            ORDER BY id LIMIT :batch FOR UPDATE SKIP LOCKED
        """), {"people": list(sessions), "expire": EXPIRE_SECONDS, "batch": BATCH})).mappings().all()
        for row in rows:
            message = protocol.Notice(id=str(row["id"]), title=row["title"] or "", text=row["body"])
            sent = False
            for live in sessions.get(row["person_key"], ()):
                try:
                    await live.session.send(message)
                    sent = True
                except Exception as error:  # noqa: BLE001 - one closed socket must not stop the rest
                    LOGGER.info("A desktop notice could not be sent: %s", type(error).__name__)
            if sent:
                await connection.execute(text(
                    "UPDATE desktop_notices SET delivered_at = now() WHERE id = :id"
                ), {"id": row["id"]})
                delivered += 1
    return delivered


async def run(app: Any, stop: asyncio.Event) -> None:
    """The API's side: keep `seen_at` fresh and push queued notices, until `stop` is set."""
    engine = app.state.db
    since_touch = TOUCH_SECONDS
    while not stop.is_set():
        try:
            registry = registry_for(app)
            live = [item for item in registry.sessions.values() if not item.session.closed]
            since_touch += POLL_SECONDS
            if since_touch >= TOUCH_SECONDS:
                await touch(engine, [item.session_id for item in live])
                since_touch = 0.0
            by_person: dict[str, list[Any]] = {}
            for item in live:
                by_person.setdefault(item.person_key, []).append(item)
            await deliver_pending(engine, by_person)
        except Exception as error:  # noqa: BLE001 - the loop outlives a database hiccup
            LOGGER.warning("Desktop notices could not be checked: %s", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), POLL_SECONDS)
        except TimeoutError:
            pass


__all__ = ["EXPIRE_SECONDS", "SEEN_SECONDS", "deliver_pending", "queue", "reachable", "run", "touch"]
