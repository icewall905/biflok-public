"""Duties: what somebody has to do at a set time, and who can."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import text

from .. import recurrence
from .settings import Clock

State = Literal["assigned", "unconfirmed", "conflict", "proposed", "uncovered", "unknown", "skipped"]
# Somebody has to decide something.
PROBLEMS = frozenset({"conflict", "proposed", "uncovered"})
RULE_PARTS = frozenset({"FREQ", "INTERVAL", "BYDAY", "UNTIL", "COUNT", "WKST"})
Person = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]


class DutyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    rrule: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    starts_on: date
    start_time: Clock
    minutes: int = Field(ge=5, le=720)
    eligible: list[Person] = Field(min_length=1, max_length=10)
    usual: Person | None = None
    enabled: bool = True

    @field_validator("rrule")
    @classmethod
    def weekly(cls, value: str) -> str:
        """Days and weeks only: a duty happens at one time on a day."""
        try:
            rule = recurrence.parse(value)
            if rule.get("FREQ") not in {"DAILY", "WEEKLY"} or not set(rule) <= RULE_PARTS:
                raise ValueError
            rrulestr(f"RRULE:{value.removeprefix('RRULE:')}", dtstart=datetime(2026, 1, 1))
        except (TypeError, ValueError, KeyError):
            raise ValueError("Choose days of the week, or every so many days or weeks") from None
        return value.removeprefix("RRULE:")

    @model_validator(mode="after")
    def usual_is_eligible(self) -> "DutyIn":
        self.eligible = list(dict.fromkeys(self.eligible))
        if self.usual is not None and self.usual not in self.eligible:
            raise ValueError("The usual person must be one of those who can do it")
        return self


@dataclass(frozen=True)
class Duty:
    id: int
    title: str
    rrule: str
    starts_on: date
    start_time: time
    minutes: int
    eligible: tuple[str, ...]
    usual: str | None
    enabled: bool = True
    revision: int = 1

    def on(self, first: date, days: int, zone: ZoneInfo) -> list[tuple[date, datetime, datetime]]:
        """Each day it falls on in the window, at the same clock time summer and winter."""
        rule = rrulestr(f"RRULE:{self.rrule}", dtstart=datetime.combine(self.starts_on, self.start_time))
        last = datetime.combine(first + timedelta(days=days), time(0)) - timedelta(seconds=1)
        found = []
        for local in rule.between(datetime.combine(first, time(0)), last, inc=True):
            start = local.replace(tzinfo=zone)
            found.append((local.date(), start, start + timedelta(minutes=self.minutes)))
        return found


@dataclass(frozen=True)
class Decision:
    person: str | None
    skipped: bool = False
    despite: bool = False


@dataclass(frozen=True)
class DutyDay:
    duty: Duty
    day: date
    start: datetime
    end: datetime
    state: State
    person: str | None = None
    free: tuple[str, ...] = ()
    busy: tuple[str, ...] = ()
    unknown: tuple[str, ...] = field(default=())
    # Somebody took or skipped this day, so it can be given back.
    decided: bool = False

    @property
    def fingerprint(self) -> str:
        """Names this exact situation, so an answer to an older one is not used."""
        return digest([self.duty.id, self.duty.revision, self.start.astimezone(timezone.utc).isoformat(),
                       self.state, self.person, sorted(self.free), sorted(self.busy)])


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()[:32]


def settle(duty: Duty, day: date, start: datetime, end: datetime, decision: Decision | None,
           available: Mapping[str, bool | None]) -> DutyDay:
    """Who does it. ``available`` is None for someone whose calendar is not known."""
    free = tuple(p for p in duty.eligible if available.get(p) is True)
    busy = tuple(p for p in duty.eligible if available.get(p) is False)
    unknown = tuple(p for p in duty.eligible if available.get(p) is None)

    holds = decision is not None and (decision.skipped or decision.person in duty.eligible)

    def found(state: State, person: str | None = None) -> DutyDay:
        return DutyDay(duty, day, start, end, state, person, free, busy, unknown, holds)

    if decision is not None and decision.skipped:
        return found("skipped")
    if decision is not None and decision.person in duty.eligible:
        clash = decision.person in busy and not decision.despite
        return found("conflict" if clash else "assigned", decision.person)
    if duty.usual in free:
        return found("assigned", duty.usual)
    if duty.usual in unknown and duty.usual is not None:
        return found("unconfirmed", duty.usual)
    if free:
        return found("proposed", free[0])
    return found("unknown" if unknown else "uncovered")


def _duty(row: Mapping) -> Duty:
    return Duty(id=row["id"], title=row["title"], rrule=row["rrule"], starts_on=row["starts_on"],
                start_time=row["start_time"], minutes=row["minutes"], eligible=tuple(row["eligible"]),
                usual=row["usual"], enabled=row["enabled"], revision=row["revision"])


async def every(engine) -> list[Duty]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("SELECT * FROM week_duties ORDER BY start_time, id"))).mappings()
        return [_duty(row) for row in rows]


async def check_people(connection, people: Iterable[str]) -> None:
    named = sorted(set(people))
    known = await connection.scalar(text(
        "SELECT count(*) FROM people WHERE key = ANY(:keys) AND enabled AND kind = 'adult'"), {"keys": named})
    if known != len(named):
        raise ValueError("Only adults of the household can have a duty")


async def save(engine, author: str, data: DutyIn, duty_id: int | None = None) -> Duty | None:
    values = {**data.model_dump(), "start_time": time.fromisoformat(data.start_time), "author": author,
              "id": duty_id}
    async with engine.begin() as connection:
        await check_people(connection, data.eligible)
        if duty_id is None:
            row = (await connection.execute(text("""
                INSERT INTO week_duties (title, rrule, starts_on, start_time, minutes, eligible, usual, enabled,
                    updated_by)
                VALUES (:title, :rrule, :starts_on, :start_time, :minutes, :eligible, :usual, :enabled, :author)
                RETURNING *
            """), values)).mappings().one()
        else:
            row = (await connection.execute(text("""
                UPDATE week_duties SET title = :title, rrule = :rrule, starts_on = :starts_on,
                    start_time = :start_time, minutes = :minutes, eligible = :eligible, usual = :usual,
                    enabled = :enabled, revision = revision + 1, updated_by = :author, updated_at = now()
                WHERE id = :id RETURNING *
            """), values)).mappings().one_or_none()
            # What was asked and decided was about the duty as it used to be.
            await connection.execute(text("""
                UPDATE week_questions SET status = 'void', closed_at = now() WHERE duty_id = :id AND status = 'open'
            """), values)
    return _duty(row) if row is not None else None


async def delete(engine, duty_id: int) -> bool:
    async with engine.begin() as connection:
        return bool((await connection.execute(text("DELETE FROM week_duties WHERE id = :id"),
                                              {"id": duty_id})).rowcount)


async def decisions(engine, first: date, days: int) -> dict[tuple[int, date], Decision]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT duty_id, day, person_key, skipped, despite FROM week_assignments
            WHERE day >= :first AND day < :last
        """), {"first": first, "last": first + timedelta(days=days)})).all()
    return {(row[0], row[1]): Decision(row[2], row[3], row[4]) for row in rows}


async def decide(connection, duty_id: int, day: date, author: str, *, person: str | None = None,
                 despite: bool = False) -> None:
    """Keep who does one day of a duty; nobody means that day is skipped."""
    await connection.execute(text("""
        INSERT INTO week_assignments (duty_id, day, person_key, skipped, despite, decided_by)
        VALUES (:duty, :day, :person, CAST(:person AS text) IS NULL, :despite, :author)
        ON CONFLICT (duty_id, day) DO UPDATE SET person_key = EXCLUDED.person_key, skipped = EXCLUDED.skipped,
            despite = EXCLUDED.despite, decided_by = EXCLUDED.decided_by, decided_at = now()
    """), {"duty": duty_id, "day": day, "person": person, "despite": despite, "author": author})


async def undecide(connection, duty_id: int, day: date) -> None:
    await connection.execute(text("DELETE FROM week_assignments WHERE duty_id = :duty AND day = :day"),
                             {"duty": duty_id, "day": day})


def problems(items: Sequence[DutyDay], now: datetime) -> list[DutyDay]:
    return [item for item in items if item.state in PROBLEMS and item.start > now]
