"""Delivery of a finished routine run (05 §5.1, HB-05).

The worker decides what the person sees by the routine's ``delivery``: ``notify`` queues one
``health_message`` job (:func:`queue_message`) — the text's first 950 characters plus a
pointer to the Health page (``NewJob.message`` caps at 1 000), idempotency key from
``(routine_id, slot)``, so the same slot never queues twice (an identical retry returns the
existing job, a :class:`JobConflict` keeps the first); ``inbox`` queues no job — the run row
is shown on Health › Activity and in the phone feed (``phone_feed``'s ``health`` source);
``silent`` stores the text only. Quiet hours (``health_profiles.quiet_start``/``quiet_end``,
the person's ``people.timezone``) delay the job's ``due_at`` to their end. Routine output is
untrusted (07 §7.3): bound as a parameter or clipped into the message, never interpolated
into SQL, a URL or a log line; this module logs nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..jobs import JobConflict, JobQueue, SystemJob

# The job message is the first 950 characters plus this pointer: 980 <= the 1 000 cap.
MESSAGE_CHARS = 950
FULL_TEXT_NOTE = " — full text on the Health page"


def message_key(routine_id: int, slot: str) -> UUID:
    """The idempotency key of one slot's message: the same (routine, slot) never queues twice."""
    return uuid5(NAMESPACE_URL, f"health:{routine_id}:{slot}")


def job_message(text_value: str) -> str:
    """The job's message: the run text's first 950 characters and the full-text pointer."""
    return text_value[:MESSAGE_CHARS] + FULL_TEXT_NOTE


def append_message_text(message: str, line: str) -> str:
    base = message[:-len(FULL_TEXT_NOTE)] if message.endswith(FULL_TEXT_NOTE) else message
    if line in base:
        return message
    suffix = "\n\n" + line
    room = MESSAGE_CHARS - len(suffix)
    return job_message(base[:room] + suffix if room > 0 else line)


async def deliver_dinner_line(
    engine: AsyncEngine, person_key: str, routine_id: int, slot: str, line: str, *,
    day: str, now: datetime | None = None,
) -> int:
    """Append today's dinner line to the still-queued evening DM, else send its own line."""
    line = " ".join(str(line or "").split())
    if not line:
        raise ValueError("A dinner line is required")
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT u.id, u.job_id, u.message_md, j.status, j.message
            FROM health_routine_runs u JOIN health_routines r ON r.id = u.routine_id
            LEFT JOIN jobs j ON j.id = u.job_id
            WHERE r.person_key = :person AND r.routine = 'evening' AND u.status = 'ok'
                AND u.job_id IS NOT NULL AND u.slot LIKE :prefix
            ORDER BY u.started_at DESC NULLS LAST, u.id DESC LIMIT 1
        """), {"person": person_key, "prefix": f"{day}%"} )).mappings().first()
        if row is not None and row["status"] == "queued":
            new = append_message_text(row["message"] or "", line)
            if new != row["message"]:
                await connection.execute(text(
                    "UPDATE jobs SET message = :message WHERE id = :id AND status = 'queued'"),
                    {"id": row["job_id"], "message": new})
            md = row["message_md"] or ""
            if line not in md:
                await connection.execute(text(
                    "UPDATE health_routine_runs SET message_md = :md WHERE id = :id"),
                    {"id": row["id"], "md": f"{md}\n\n{line}" if md else line})
            return int(row["job_id"])
    return await queue_message(engine, person_key, routine_id, slot, line, now=now)


def in_quiet_hours(start: time | None, end: time | None, local: time) -> bool:
    """Whether the quiet window — which may cross midnight — covers the local time."""
    if start is None or end is None:
        return False
    return start <= local < end if start <= end else local >= start or local < end


def due_at_for(now: datetime, zone: str, start: time | None, end: time | None) -> datetime:
    """When a message queued at ``now`` (UTC) may send: quiet hours push it to their end."""
    try:
        tz = ZoneInfo(zone)
    except (KeyError, ValueError):
        tz = ZoneInfo("UTC")
    local_now = now.astimezone(tz)
    if not in_quiet_hours(start, end, local_now.time()):
        return now
    assert end is not None  # in_quiet_hours is False unless both bounds are set
    candidate = local_now.replace(hour=end.hour, minute=end.minute, second=end.second,
                                 microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC)


async def from_hale(engine: AsyncEngine, job_id: int) -> None:
    """Name Hale as the job's bee, so on Matrix it arrives in Hale's own room (opened with the
    first message), where an answer reaches Hale instead of the household bot."""
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE jobs SET bee_id = 'health'
            WHERE id = :id AND EXISTS (SELECT 1 FROM bees WHERE id = 'health')
        """), {"id": job_id})


async def queue_message(
    engine: AsyncEngine, person_key: str, routine_id: int, slot: str, text_value: str, *,
    now: datetime | None = None,
) -> int:
    """Queue the run's ``health_message`` job for ``person_key``; return the job id.

    The idempotency key derives from ``(routine_id, slot)`` (05 §5.1): the same slot never
    queues twice — an identical retry returns the existing job, a moved text or due time
    (:class:`JobConflict`) keeps the first. Quiet hours delay ``due_at`` to their end.
    ``now`` fixes the clock for tests.
    """
    moment = now or datetime.now(UTC)
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.timezone, h.quiet_start, h.quiet_end FROM people p
            LEFT JOIN health_profiles h ON h.person_key = p.key WHERE p.key = :person
        """), {"person": person_key})).mappings().first()
    zone = str(row["timezone"]) if row is not None else "UTC"
    start = row["quiet_start"] if row is not None else None
    end = row["quiet_end"] if row is not None else None
    key = message_key(routine_id, slot)
    job = SystemJob(kind="health_message", message=job_message(text_value),
                    due_at=due_at_for(moment, zone, start, end), idempotency_key=key)
    try:
        created, _ = await JobQueue(engine).create(person_key, job)
        await from_hale(engine, created.id)
        return created.id
    except JobConflict:
        # The key belongs to a job whose text or due time differs (a retried slot); the
        # first job still covers the same (routine, slot).
        async with engine.connect() as connection:
            existing = await connection.scalar(text("""
                SELECT id FROM jobs WHERE owner = :owner AND idempotency_key = :key
            """), {"owner": person_key, "key": str(key)})
        if existing is None:
            raise
        return int(existing)
