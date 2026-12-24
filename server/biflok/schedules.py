"""Keep a person's schedules and turn the due ones into jobs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import json
import logging
from functools import cache
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import available_timezones

from pydantic import AwareDatetime, BaseModel, StringConstraints, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import recurrence
from .jobs import JobConflict, JobQueue, NewJob, ORIGIN_SATELLITE, playback_origin

LOGGER = logging.getLogger(__name__)
ScheduleKind = Literal["reminder", "calendar_alarm", "watch", "digest", "routine", "automation"]
CreatedBy = Literal["voice", "console", "agent"]
FIELDS = (
    "id, person_key, kind, title, message, rrule, dtstart, timezone, next_run_at, until, "
    "channel, area_id, origin_satellite, enabled, paused_until, created_by, source_turn_id, "
    "created_at, updated_at, external_uid"
)
EXPAND_LIMIT = 50
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


@cache
def _canonical_zones() -> dict[str, str]:
    return {name.lower(): name for name in available_timezones()}


def zone_name(value: str) -> str:
    """Keep the person's timezone as the IANA name it names, in its own spelling."""
    canonical = _canonical_zones().get(str(value).strip().lower())
    if canonical is None:
        raise ValueError(f"I do not know the timezone {value!r}")
    return canonical


def first_run(rrule: str | None, dtstart: datetime, timezone_name: str) -> datetime:
    """Say when a schedule fires first, in UTC; a one-shot fires at what it was given."""
    if rrule is None:
        return dtstart.astimezone(timezone.utc)
    following = recurrence.next_after(rrule, dtstart, timezone_name, after=dtstart - timedelta(seconds=1))
    if following is None:
        raise ValueError("This schedule never fires")
    return following


def first_run_after(
    rrule: str | None, dtstart: datetime, timezone_name: str, now: datetime,
) -> datetime:
    """The first occurrence strictly after ``now``, in the schedule's timezone, in UTC.

    New schedules and a changed trigger start at the next occurrence; one-shots keep
    their explicit instant. Resuming an old schedule uses :func:`upcoming` instead.
    """
    if rrule is None:
        return dtstart.astimezone(timezone.utc)
    after = max(_utc(dtstart) - timedelta(seconds=1), _utc(now))
    following = recurrence.next_after(rrule, dtstart, timezone_name, after=after)
    if following is None:
        raise ValueError("This schedule never fires again")
    return following


def upcoming(rrule: str | None, dtstart: datetime, timezone_name: str, now: datetime) -> datetime:
    """The next firing from now on, so a resumed or edited schedule never replays the past."""
    if rrule is None:
        return dtstart.astimezone(timezone.utc)
    after = max(dtstart - timedelta(seconds=1), now - timedelta(seconds=1))
    following = recurrence.next_after(rrule, dtstart, timezone_name, after=after)
    if following is None:
        raise ValueError("This schedule never fires again")
    return following


def occurrence_key(schedule_id: int, occurrence: datetime) -> UUID:
    """Name one firing as the UUID that a job's idempotency key column holds."""
    return uuid5(NAMESPACE_URL, f"sched:{schedule_id}:{_utc(occurrence).isoformat()}")


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc)


class Schedule(BaseModel):
    id: int
    person_key: str
    kind: ScheduleKind
    title: str
    message: str
    rrule: str | None = None
    dtstart: datetime
    timezone: str
    next_run_at: datetime
    until: datetime | None = None
    channel: str | None = None
    area_id: str | None = None
    origin_satellite: str | None = None
    enabled: bool = True
    paused_until: datetime | None = None
    created_by: CreatedBy
    source_turn_id: int | None = None
    created_at: datetime
    updated_at: datetime
    external_uid: str | None = None


class NewSchedule(BaseModel):
    person_key: str
    kind: ScheduleKind = "reminder"
    title: Title
    message: Message
    rrule: str | None = None

    @field_validator("rrule")
    @classmethod
    def _not_too_frequent(cls, value: str | None) -> str | None:
        return recurrence.check_frequency(value)
    dtstart: AwareDatetime
    timezone: str = "UTC"
    until: AwareDatetime | None = None
    channel: str | None = None
    area_id: str | None = None
    origin_satellite: str | None = None
    enabled: bool = True
    paused_until: AwareDatetime | None = None
    created_by: CreatedBy = "agent"
    source_turn_id: int | None = None
    # The UID of the CalDAV event a calendar alarm mirrors, and nothing else.
    external_uid: str | None = None

    @field_validator("origin_satellite")
    @classmethod
    def _satellite_origin(cls, value: str | None) -> str | None:
        return playback_origin(value, ORIGIN_SATELLITE)

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        return zone_name(value)


class ScheduleChange(BaseModel):
    """What a person may change; fields left unset keep their stored value."""

    title: Title | None = None
    message: Message | None = None
    rrule: str | None = None

    @field_validator("rrule")
    @classmethod
    def _not_too_frequent(cls, value: str | None) -> str | None:
        return recurrence.check_frequency(value)
    dtstart: AwareDatetime | None = None
    timezone: str | None = None
    until: AwareDatetime | None = None
    channel: str | None = None
    area_id: str | None = None
    enabled: bool | None = None
    paused_until: AwareDatetime | None = None
    external_uid: str | None = None

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str | None) -> str | None:
        return None if value is None else zone_name(value)


class ScheduleStore:
    """Read and write schedules; a person only ever sees their own."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def create(
        self, data: NewSchedule, *, strictly_after: datetime | None = None,
    ) -> Schedule:
        """Add a schedule; with ``strictly_after`` start at the first firing past it."""
        moment = (
            first_run_after(data.rrule, data.dtstart, data.timezone, strictly_after)
            if strictly_after is not None
            else first_run(data.rrule, data.dtstart, data.timezone)
        )
        async with self.engine.begin() as connection:
            owner = {"person_key": data.person_key}
            await connection.execute(text("SELECT key FROM people WHERE key = :person_key FOR UPDATE"), owner)
            count = await connection.scalar(text("SELECT count(*) FROM schedules WHERE person_key = :person_key"), owner)
            if count >= 200:
                raise ValueError("This profile already has 200 schedules. Remove one before adding another.")
            row = (await connection.execute(text(f"""
                INSERT INTO schedules (person_key, kind, title, message, rrule, dtstart, timezone,
                    next_run_at, until, channel, area_id, origin_satellite, enabled, paused_until,
                    created_by, source_turn_id, external_uid)
                VALUES (:person_key, :kind, :title, :message, :rrule, :dtstart, :timezone,
                    :next_run_at, :until, :channel, :area_id, :origin_satellite, :enabled,
                    :paused_until, :created_by, :source_turn_id, :external_uid)
                RETURNING {FIELDS}
            """), {**data.model_dump(), "next_run_at": moment})).mappings().one()
            return Schedule.model_validate(row)

    async def get(self, schedule_id: int, *, person_key: str | None = None) -> Schedule | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(f"""
                SELECT {FIELDS} FROM schedules
                WHERE id = :id AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
            """), {"id": schedule_id, "person_key": person_key})).mappings().first()
            return Schedule.model_validate(row) if row is not None else None

    async def list(
        self, person_key: str, *, kinds: Sequence[ScheduleKind] | None = None, limit: int = 50,
    ) -> list[Schedule]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {FIELDS} FROM schedules
                WHERE person_key = :person_key
                    AND (CAST(:kinds AS text[]) IS NULL OR kind = ANY(CAST(:kinds AS text[])))
                ORDER BY id DESC LIMIT :limit
            """), {"person_key": person_key, "kinds": list(kinds) if kinds is not None else None,
                   "limit": limit})
            return [Schedule.model_validate(row) for row in rows.mappings()]

    async def update(
        self, schedule_id: int, change: ScheduleChange, *, person_key: str | None = None,
        now: datetime | None = None,
    ) -> Schedule | None:
        values = change.model_dump(exclude_unset=True)
        if not values:
            return await self.get(schedule_id, person_key=person_key)
        moment = _utc(now or datetime.now(timezone.utc))
        async with self.engine.begin() as connection:
            current = await self._locked(connection, schedule_id, person_key)
            if current is None:
                return None
            merged = current.model_copy(update=values)
            trigger_changed = any(
                getattr(merged, field) != getattr(current, field)
                for field in ("rrule", "dtstart", "timezone")
            )
            resumed = values.get("enabled") is True or ("paused_until" in values and not values["paused_until"])
            if trigger_changed:
                values["next_run_at"] = first_run_after(
                    merged.rrule, merged.dtstart, merged.timezone, moment,
                )
                # An occurrence that was already due and never fired (the worker was down)
                # still fires once: moving the rule must not skip today's run (18 Dec digests).
                if (current.enabled and merged.enabled and current.next_run_at <= moment
                        and not values.get("paused_until") and not current.paused_until):
                    values["next_run_at"] = min(values["next_run_at"], moment)
            elif resumed:
                values["next_run_at"] = upcoming(merged.rrule, merged.dtstart, merged.timezone, moment)
            return await self._write(connection, schedule_id, values)

    async def delete(self, schedule_id: int, *, person_key: str | None = None) -> bool:
        async with self.engine.begin() as connection:
            deleted = await connection.scalar(text("""
                DELETE FROM schedules WHERE id = :id
                    AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
                RETURNING id
            """), {"id": schedule_id, "person_key": person_key})
            return deleted is not None

    async def set_enabled(
        self, schedule_id: int, enabled: bool, *, person_key: str | None = None,
    ) -> Schedule | None:
        async with self.engine.begin() as connection:
            values: dict = {"enabled": enabled}
            if enabled and (current := await self._locked(connection, schedule_id, person_key)) is not None:
                values["next_run_at"] = upcoming(current.rrule, current.dtstart, current.timezone,
                                                 datetime.now(timezone.utc))
            return await self._write(connection, schedule_id, values, person_key)

    async def bring_forward(
        self, schedule_id: int, *, person_key: str | None = None, now: datetime | None = None,
    ) -> Schedule | None:
        """Make a schedule due now, leaving the rule it repeats on as it was.

        The worker turns it into its next firing within a tick and moves the schedule on
        as it always does, so a watch runs now and keeps its regular cadence. The schedule
        is switched on so the tick can see it; a hold set with ``paused_until`` still
        holds, because a hold is the person's own instruction and not this call's to lift.
        """
        moment = _utc(now or datetime.now(timezone.utc))
        async with self.engine.begin() as connection:
            return await self._write(
                connection, schedule_id, {"next_run_at": moment, "enabled": True}, person_key,
            )

    async def pause(
        self, schedule_id: int, until: datetime | None, *, person_key: str | None = None,
    ) -> Schedule | None:
        """Hold a schedule's firings until a moment; None lifts the hold."""
        async with self.engine.begin() as connection:
            return await self._write(connection, schedule_id, {"paused_until": until}, person_key)

    async def _locked(
        self, connection: AsyncConnection, schedule_id: int, person_key: str | None,
    ) -> Schedule | None:
        row = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM schedules
            WHERE id = :id AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
            FOR UPDATE
        """), {"id": schedule_id, "person_key": person_key})).mappings().first()
        return Schedule.model_validate(row) if row is not None else None

    async def _write(
        self, connection: AsyncConnection, schedule_id: int, values: dict,
        person_key: str | None = None,
    ) -> Schedule | None:
        assignments = ", ".join(f"{field} = :{field}" for field in values)
        row = (await connection.execute(text(f"""
            UPDATE schedules SET {assignments}, updated_at = now()
            WHERE id = :id AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
            RETURNING {FIELDS}
        """), {**values, "id": schedule_id, "person_key": person_key})).mappings().first()
        return Schedule.model_validate(row) if row is not None else None


async def expand_due(engine: AsyncEngine, now: datetime | None = None, *, dispatch=None) -> int:
    """Turn each due schedule into its job and move it on; returns the firings.

    Due rows are claimed FOR NO KEY UPDATE SKIP LOCKED, so several workers may tick together.
    Each job is created before next_run_at advances: the idempotency key names the
    occurrence, so a crash in between replays into the same job instead of a second one.
    After downtime only the oldest missed occurrence fires, once; the schedule then moves
    to its next occurrence after now.

    A reminder, calendar alarm, digest or routine becomes a reminder job as it always has.
    An automation occurrence, including a legacy watch schedule, is handed to the automation
    runner after commit in the same transaction that advances its schedule; dispatch can
    resume from that queue after a restart.
    """
    moment = _utc(now or datetime.now(timezone.utc))
    queue = JobQueue(engine)
    fired = 0
    automation_occurrences: list[tuple[int, datetime]] = []
    async with engine.begin() as connection:
        rows = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM schedules
            WHERE enabled AND next_run_at <= :now
                AND NOT (kind = 'calendar_alarm' AND external_uid IS NOT NULL)
                AND EXISTS (SELECT 1 FROM people WHERE key = schedules.person_key AND enabled)
                AND (paused_until IS NULL OR paused_until <= :now)
                AND (until IS NULL OR next_run_at <= until)
            ORDER BY next_run_at, id
            FOR NO KEY UPDATE SKIP LOCKED LIMIT {EXPAND_LIMIT}
        """), {"now": moment})).mappings().all()
        for row in rows:
            schedule = Schedule.model_validate(row)
            occurrence = schedule.next_run_at
            if schedule.kind in ("automation", "watch"):
                # The Hive runner owns automation and legacy watch schedules: it is handed
                # the occurrence after commit instead of the schedule becoming a reminder job.
                automation_occurrences.append((schedule.id, occurrence))
            else:
                try:
                    await queue.create(schedule.person_key, NewJob(
                        kind="reminder", message=schedule.message, due_at=occurrence,
                        idempotency_key=occurrence_key(schedule.id, occurrence),
                        schedule_id=schedule.id, origin_satellite=schedule.origin_satellite,
                        origin_area=schedule.area_id if schedule.origin_satellite else None,
                    ), connection=connection)
                except JobConflict:
                    LOGGER.warning("Schedule %s already fired %s with other words; keeping that job",
                                   schedule.id, occurrence.isoformat())
            # Fire a missed occurrence once, then move past now: never replay a backlog.
            await _advance(connection, schedule, max(occurrence, moment))
            fired += 1
    if dispatch is not None:
        enqueue = getattr(dispatch, "enqueue_automation", None)
        if enqueue is not None:
            for schedule_id, occurrence in automation_occurrences:
                enqueue(schedule_id, occurrence)
        dispatch.pump()
    if fired:
        LOGGER.info(json.dumps({"event": "biflok.schedule", "firings": fired}))
    return fired


async def _advance(connection: AsyncConnection, schedule: Schedule, occurrence: datetime) -> None:
    """Move a schedule past one firing, or switch it off when nothing follows."""
    following = (recurrence.next_after(schedule.rrule, schedule.dtstart, schedule.timezone, after=occurrence)
                 if schedule.rrule is not None else None)
    if following is not None and schedule.until is not None and following > schedule.until:
        following = None
    if following is None:
        await connection.execute(text("""
            UPDATE schedules SET enabled = false, updated_at = now() WHERE id = :id
        """), {"id": schedule.id})
        return
    await connection.execute(text("""
        UPDATE schedules SET next_run_at = :next_run_at, updated_at = now() WHERE id = :id
    """), {"id": schedule.id, "next_run_at": following})
