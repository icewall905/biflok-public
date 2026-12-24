"""The two things Week Desk may write, after a yes: a calendar event and a reminder, both the person's own.

A write is stored as ``pending`` before it is made. The event's name in the calendar comes from the
stored number, so asking the calendar again finds the same event and never makes a second one.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .. import caldav, locale_settings
from ..jobs import JobConflict, JobQueue, NewJob

LOGGER = logging.getLogger("biflok.week")
LEAD = timedelta(minutes=30)
STUCK = timedelta(minutes=5)


def event_uid(action_id: UUID) -> str:
    return f"{caldav.PREFIX}week-{action_id}{caldav.SUFFIX}"


async def plan(connection, question: dict, person: str, kind: str) -> UUID:
    minutes = await connection.scalar(text("SELECT minutes FROM week_duties WHERE id = :id"),
                                      {"id": question["duty_id"]})
    action_id = uuid4()
    await connection.execute(text("""
        INSERT INTO week_actions (id, question_id, person_key, kind, title, starts_at, ref)
        VALUES (:id, :question, :person, :kind, :title, :start, CAST(:ref AS jsonb))
    """), {"id": action_id, "question": question["id"], "person": person, "kind": kind, "title": question["title"],
           "start": question["start"], "ref": json.dumps({"minutes": minutes})})
    return action_id


async def _load(engine, action_id: UUID, person: str | None = None) -> dict | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT * FROM week_actions WHERE id = :id AND (CAST(:person AS text) IS NULL OR person_key = :person)
        """), {"id": action_id, "person": person})).mappings().first()
    return dict(row) if row is not None else None


async def _finish(engine, action: dict, status: str, *, error: str | None = None, **ref) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE week_actions SET status = :status, error = :error, ref = ref || CAST(:ref AS jsonb),
                updated_at = now() WHERE id = :id
        """), {"id": action["id"], "status": status, "error": error, "ref": json.dumps(ref)})


async def _calendar(state: Any, person: str) -> caldav.CalendarClient:
    account = await caldav.account_for(state.db, getattr(state, "secret_box", None), person)
    return caldav.CalendarClient(account, transport=getattr(state, "caldav_transport", None))


async def perform(state: Any, action_id: UUID, *, now: datetime | None = None) -> str:
    """Make one approved write and say what happened."""
    engine = state.db
    action = await _load(engine, action_id)
    assert action is not None
    moment = now or datetime.now(timezone.utc)
    if action["kind"] == "reminder":
        due = action["starts_at"] - LEAD
        if due <= moment:
            await _finish(engine, action, "failed", error="It starts in less than 30 minutes.")
            return "It starts in less than 30 minutes, so I set no reminder."
        zone = ZoneInfo((await locale_settings.get(engine)).timezone)
        job, _ = await JobQueue(engine).create(action["person_key"], NewJob(
            kind="reminder", message=f"{action['title']} at {action['starts_at'].astimezone(zone):%H:%M}", due_at=due,
            idempotency_key=uuid5(NAMESPACE_URL, f"week-action:{action['id']}")))
        await _finish(engine, action, "done", job_id=job.id)
        return "I'll remind you 30 minutes before."
    uid = event_uid(action["id"])
    try:
        client = await _calendar(state, action["person_key"])
        zone = ZoneInfo((await locale_settings.get(engine)).timezone)
        start = action["starts_at"].astimezone(zone)
        made = await client.create_event(title=action["title"], start=start, uid=uid,
                                         end=start + timedelta(minutes=action["ref"].get("minutes") or 30))
        etag = await _version(client, made["href"])
    except LookupError as error:
        return await verify(state, action, str(error))
    await _finish(engine, action, "done", href=made["href"], etag=etag)
    return "It's in your calendar."


async def _version(client: caldav.CalendarClient, href: str) -> str | None:
    """The written event's version. Without one the event stands, but cannot be undone from here."""
    try:
        return await client.etag(href)
    except LookupError:
        return None


async def verify(state: Any, action: dict, problem: str) -> str:
    """After a write that did not answer clearly: ask the calendar whether the event is there."""
    zone = (await locale_settings.get(state.db)).timezone
    try:
        client = await _calendar(state, action["person_key"])
        found = await client.deletion_target(event_uid(action["id"]), zone)
    except LookupError:
        await _finish(state.db, action, "unknown", error=problem)
        return "I couldn't confirm the calendar event. I'll check again."
    if found is None:
        await _finish(state.db, action, "failed", error=problem)
        return f"The calendar event was not added. {problem}"
    await _finish(state.db, action, "done", href=found["href"], etag=found["etag"])
    return "It's in your calendar."


async def settle_unclear(state: Any, now: datetime) -> int:
    """Look again at writes that a restart or a silent server left open."""
    async with state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT * FROM week_actions WHERE status IN ('pending', 'unknown') AND updated_at < :before
                AND created_at > :oldest ORDER BY created_at LIMIT 20
        """), {"before": now - STUCK, "oldest": now - timedelta(days=2)})).mappings().all()
    for row in rows:
        action = dict(row)
        if action["kind"] == "reminder":
            await perform(state, action["id"], now=now)  # The same key: it can only be made once.
        else:
            await verify(state, action, action["error"] or "Biflok stopped before it was confirmed.")
    return len(rows)


async def undo(state: Any, person: str, action_id: UUID) -> tuple[bool, str]:
    """Take back one write, unless the person has changed it since."""
    action = await _load(state.db, action_id, person)
    if action is None:
        return False, "There is nothing with that number to undo."
    if action["status"] == "undone":
        return True, "That was already undone."
    if action["status"] != "done":
        return False, "That was never added, so there is nothing to undo."
    if action["kind"] == "reminder":
        try:
            await JobQueue(state.db).change(person, int(action["ref"]["job_id"]), kind="reminder")
        except JobConflict:
            return False, "That reminder has already gone off."
    else:
        etag = action["ref"].get("etag")
        if not etag:
            return False, "I can't tell whether you changed the event, so I left it. Remove it in your calendar."
        try:
            client = await _calendar(state, person)
            await client.delete_event(action["ref"]["href"], etag=etag)
        except LookupError as error:
            return False, f"The event is still in your calendar. {error}"
    await _finish(state.db, action, "undone")
    return True, "The reminder is cancelled." if action["kind"] == "reminder" else "The event is out of your calendar."


async def recent(engine, person: str, limit: int = 20) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, kind, title, starts_at, status, error, created_at FROM week_actions
            WHERE person_key = :person AND starts_at > now() - interval '7 days'
            ORDER BY created_at DESC LIMIT :limit
        """), {"person": person, "limit": limit})).mappings().all()
    return [{**row, "id": str(row["id"])} for row in rows]
