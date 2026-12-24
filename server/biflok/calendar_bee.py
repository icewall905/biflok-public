"""The calendar bee: a morning note about the day and a ping before each event, in the chat.

A person turns both on from the Calendar settings page; the choice is kept as the
``calendar_bee`` preference (``person_preferences``), so there is no table of its own.

- **Morning note.** At the chosen local time the bee reads the day's events, finds clashes,
  back-to-back meetings and the longest free stretch (:func:`calendar_api.analyse`), lets the
  local model add a sentence or two and a tip when it answers, and queues the note.
- **Before an event.** Every few minutes the bee looks at the next events and queues one ping
  per timed event, due the chosen number of minutes before it starts.

Both go out as ``intention`` jobs, so ``notify`` routes them to the person's channels (Matrix,
phone, console) with their quiet hours, and writes them into the person's own chat thread.
A reply in the chat is an ordinary turn, and chat turns carry the calendar tools, so the
person can ask about any event right there. Each note has an idempotency key per person and
day (and per event occurrence and lead time), so a restart never sends one twice.

Calendar text is data from the person's calendar server: the model is told so, and the note
the person gets is built from the events themselves, with the model's words added only when
they are a JSON answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from . import caldav
from .admin import User
from .caldav import CalendarClient
from .calendar_api import (
    BRIEFING_SYSTEM,
    ModelUnavailable,
    _line,
    _now_line,
    _parse,
    _strings,
    _text,
    analyse,
    model_json,
    profile_of,
)
from .jobs import JobConflict, JobQueue, SystemJob
from .mailsend.api import own_person
from .tools.calendar import sort_key

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/api/calendar", tags=["calendar"])

PREFERENCE_KEY = "calendar_bee"
BEE_ID = "planner"
JOB_KIND = "intention"
TICK_SECONDS = 120
# A morning note is still sent this long after its time (a restart, a late opt-in), not later.
MORNING_GRACE = timedelta(hours=2)
# How far ahead each tick looks for events to ping about.
LOOKAHEAD = timedelta(minutes=20)
MAX_LEAD_MINUTES = 240
MESSAGE_CHARS = 1000
MAX_LISTED = 10
CLOCK = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
USAGE_KIND = "bee"
USAGE_AGENT = "calendar"


class MorningSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    time: str = "07:30"
    weekends: bool = True
    skip_empty: bool = False
    use_model: bool = True

    @field_validator("time")
    @classmethod
    def _clock(cls, value: str) -> str:
        value = str(value or "").strip()
        if len(value) == 4 and value[1] == ":":
            value = "0" + value
        if not CLOCK.fullmatch(value):
            raise ValueError("Use a time such as 07:30.")
        return value


class BeforeSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    minutes: Annotated[int, Field(ge=1, le=MAX_LEAD_MINUTES)] = 10


class BeeSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    morning: MorningSettings = Field(default_factory=MorningSettings)
    before: BeforeSettings = Field(default_factory=BeforeSettings)

    @property
    def active(self) -> bool:
        return self.morning.enabled or self.before.enabled


def settings_of(value: Any) -> BeeSettings:
    """Saved settings, with defaults for anything missing or unreadable."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    if not isinstance(value, Mapping):
        return BeeSettings()
    try:
        return BeeSettings.model_validate(value)
    except ValueError:
        morning = value.get("morning") if isinstance(value.get("morning"), Mapping) else {}
        before = value.get("before") if isinstance(value.get("before"), Mapping) else {}
        result = BeeSettings()
        try:
            result.morning = MorningSettings.model_validate(morning)
        except ValueError:
            pass
        try:
            result.before = BeforeSettings.model_validate(before)
        except ValueError:
            pass
        return result


async def load(engine: AsyncEngine, person: str) -> BeeSettings:
    async with engine.connect() as connection:
        value = await connection.scalar(text("""
            SELECT value FROM person_preferences WHERE person_key = :person AND key = :key
        """), {"person": person, "key": PREFERENCE_KEY})
    return settings_of(value)


async def save(engine: AsyncEngine, person: str, settings: BeeSettings) -> BeeSettings:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, :key, CAST(:value AS jsonb), 'explicit', 1)
            ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value,
                source = 'explicit', confidence = 1, source_turn_id = NULL,
                updated_at = clock_timestamp()
        """), {"person": person, "key": PREFERENCE_KEY, "value": settings.model_dump_json()})
    return settings


async def opted_in(engine: AsyncEngine) -> list[tuple[str, BeeSettings]]:
    """Every enabled person who turned on the morning note or the event pings."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, pref.value FROM people p
            JOIN person_preferences pref ON pref.person_key = p.key AND pref.key = :key
            WHERE p.enabled
              AND (pref.value #>> '{morning,enabled}' = 'true'
                   OR pref.value #>> '{before,enabled}' = 'true')
            ORDER BY p.key
        """), {"key": PREFERENCE_KEY})).all()
    return [(str(key), settings_of(value)) for key, value in rows]


# --- keys --------------------------------------------------------------------------------


def morning_key(person: str, day: date) -> UUID:
    return uuid5(NAMESPACE_URL, f"calendar-bee:{person}:morning:{day.isoformat()}")


def ping_key(person: str, event: Mapping[str, Any], minutes: int) -> UUID:
    who = event.get("uid") or event.get("href") or event.get("summary") or ""
    return uuid5(NAMESPACE_URL, f"calendar-bee:{person}:before:{who}:{event.get('start')}:{minutes}")


async def queued(engine: AsyncEngine, person: str, key: UUID) -> bool:
    async with engine.connect() as connection:
        return bool(await connection.scalar(text("""
            SELECT 1 FROM jobs WHERE owner = :owner AND idempotency_key = :key
        """), {"owner": person, "key": str(key)}))


async def queue(engine: AsyncEngine, person: str, key: UUID, message: str, due_at: datetime) -> bool:
    """Queue one note; False when the key was already used."""
    body = message.strip()
    if len(body) > MESSAGE_CHARS:
        body = body[:MESSAGE_CHARS - 1].rstrip() + "…"
    job = SystemJob(kind=JOB_KIND, message=body, due_at=due_at, idempotency_key=key)
    try:
        _, created = await JobQueue(engine).create(person, job)
    except JobConflict:
        return False
    return bool(created)


# --- words -------------------------------------------------------------------------------


def _clock_of(moment: datetime | None) -> str:
    return f"{moment:%H:%M}" if moment else "?"


def event_line(event: Mapping[str, Any], zone: ZoneInfo) -> str:
    start, end = _parse(event.get("start"), zone), _parse(event.get("end"), zone)
    title = str(event.get("summary") or "(no title)")[:120]
    when = _clock_of(start) + (f"–{_clock_of(end)}" if end and start and end > start else "")
    place = f" ({str(event['location'])[:80]})" if event.get("location") else ""
    return f"• {when} {title}{place}"


def morning_text(events: list[dict], analysis: Mapping[str, Any], zone: ZoneInfo, day: date, *,
                 name: str | None = None, summary: str | None = None,
                 tips: list[str] | None = None) -> str:
    """The morning note, built from the events; the model's words only add to it."""
    greeting = f"Good morning{', ' + name if name else ''}!"
    all_day = [str(event.get("summary") or "(no title)") for event in events if event.get("all_day")]
    timed = [event for event in events if not event.get("all_day")]
    heading = f"{day:%A %-d %B}"
    if not events:
        return f"{greeting} Your calendar is clear today ({heading})."
    count = len(timed)
    lines = [f"{greeting} Today, {heading}: "
             + (f"{count} event{'s' if count != 1 else ''}." if count else "no timed events.")]
    lines += [event_line(event, zone) for event in timed[:MAX_LISTED]]
    if count > MAX_LISTED:
        lines.append(f"• and {count - MAX_LISTED} more")
    if all_day:
        lines.append("All day: " + ", ".join(all_day[:4]))
    for clash in list(analysis.get("conflicts") or [])[:2]:
        lines.append(f"Clash: {clash['a']['summary']} and {clash['b']['summary']} overlap "
                     f"by {clash['minutes']} min.")
    tight = list(analysis.get("back_to_back") or [])
    if tight:
        first = tight[0]
        lines.append(f"Back to back: {first['a']['summary']} → {first['b']['summary']}"
                     + (f" and {len(tight) - 1} more" if len(tight) > 1 else "") + ".")
    days = list(analysis.get("days") or [])
    free = days[0].get("longest_free") if days else None
    if free and free.get("minutes", 0) >= 30:
        start, end = _parse(free["start"], zone), _parse(free["end"], zone)
        lines.append(f"Longest free stretch: {_clock_of(start)}–{_clock_of(end)}.")
    if summary:
        lines.append(summary)
    for tip in (tips or [])[:3]:
        lines.append(f"Tip: {tip}")
    lines.append("Ask me here about any of it.")
    return "\n".join(lines)


def ping_text(event: Mapping[str, Any], zone: ZoneInfo, minutes: int, *, late: bool = False) -> str:
    start, end = _parse(event.get("start"), zone), _parse(event.get("end"), zone)
    title = str(event.get("summary") or "(no title)")[:160]
    lead = "Starting soon" if late else (
        f"In {minutes} minutes" if minutes < 60 or minutes % 60 else
        f"In {minutes // 60} hour{'s' if minutes >= 120 else ''}")
    when = _clock_of(start) + (f"–{_clock_of(end)}" if end and start and end > start else "")
    parts = [f"{lead}: {title} at {when}."]
    if event.get("location"):
        parts.append(f"Where: {str(event['location'])[:160]}.")
    if event.get("description"):
        note = " ".join(str(event["description"]).split())
        parts.append(f"Notes: {note[:200]}{'…' if len(note) > 200 else ''}")
    return " ".join(parts)


# --- reading the calendar ----------------------------------------------------------------


async def _client(state: Any, person: str) -> CalendarClient | None:
    try:
        account = await caldav.account_for(state.db, getattr(state, "secret_box", None), person)
    except LookupError:
        return None
    return CalendarClient(account, transport=getattr(state, "caldav_transport", None))


async def _agenda(client: CalendarClient, first: datetime, last: datetime, zone: ZoneInfo) -> list[dict]:
    events = await client.agenda(first.astimezone(timezone.utc), last.astimezone(timezone.utc),
                                 zone, details=True)
    events.sort(key=lambda event: (sort_key(event.get("start"), zone.key), event.get("summary") or ""))
    return events


async def compose_morning(state: Any, person: str, settings: BeeSettings, day: date) -> str | None:
    """The day's note, or None when there is no calendar (or nothing to say and that is the wish)."""
    zone, _, name = await profile_of(state, person)
    client = await _client(state, person)
    if client is None:
        return None
    first = datetime.combine(day, time(0), tzinfo=zone)
    events = await _agenda(client, first, first + timedelta(days=1), zone)
    if not events and settings.morning.skip_empty:
        return None
    found = analyse(events, zone, day, 1)
    summary, tips = None, []
    if events and settings.morning.use_model:
        lines = [_line(f"E{index + 1}", event, zone) for index, event in enumerate(events[:60])]
        try:
            answer = await model_json(
                state, BRIEFING_SYSTEM,
                f"{_now_line(zone)}\nPerson: {name or 'the person'}\nDays: {day.isoformat()} for 1 "
                "day(s), working hours 08:00-18:00. This is their morning chat message, so keep "
                "the summary to two sentences.\n\nEvents:\n" + "\n".join(lines)
                + "\n\nFound already: " + json.dumps(
                    {"conflicts": found["conflicts"], "back_to_back": found["back_to_back"],
                     "days": found["days"]}, ensure_ascii=False),
                detail="morning", max_tokens=500, usage_kind=USAGE_KIND, usage_agent=USAGE_AGENT,
            )
            summary = _text(answer.get("summary"), 400)
            tips = _strings(answer.get("tips"), 2, 160)
        except ModelUnavailable:
            LOGGER.info("Calendar bee: no model answer for %s's morning note; sending it plain", person)
    return morning_text(events, found, zone, day, name=name, summary=summary, tips=tips)


# --- the loop ----------------------------------------------------------------------------


def _morning_due(settings: MorningSettings, now: datetime) -> bool:
    if not settings.enabled:
        return False
    if not settings.weekends and now.weekday() >= 5:
        return False
    hour, minute = (int(part) for part in settings.time.split(":"))
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return at <= now < at + MORNING_GRACE


async def tick_person(state: Any, person: str, settings: BeeSettings, now: datetime) -> int:
    """Queue what is due for one person; returns how many notes were queued."""
    engine = state.db
    zone, _, _ = await profile_of(state, person)
    local = now.astimezone(zone)
    sent = 0
    if _morning_due(settings.morning, local):
        key = morning_key(person, local.date())
        if not await queued(engine, person, key):
            message = await compose_morning(state, person, settings, local.date())
            if message and await queue(engine, person, key, message, now):
                sent += 1
    if settings.before.enabled:
        client = await _client(state, person)
        if client is not None:
            lead = timedelta(minutes=settings.before.minutes)
            events = await _agenda(client, local, local + lead + LOOKAHEAD, zone)
            for event in events:
                if event.get("all_day"):
                    continue
                start = _parse(event.get("start"), zone)
                if start is None or start <= local:
                    continue
                ping_at = start - lead
                if ping_at > local + LOOKAHEAD:
                    continue
                late = ping_at < local - timedelta(seconds=TICK_SECONDS * 2)
                key = ping_key(person, event, settings.before.minutes)
                message = ping_text(event, zone, settings.before.minutes, late=late)
                if await queue(engine, person, key, message, max(ping_at, local).astimezone(timezone.utc)):
                    sent += 1
    return sent


async def tick(state: Any, now: datetime | None = None) -> int:
    moment = now or datetime.now(timezone.utc)
    total = 0
    for person, settings in await opted_in(state.db):
        try:
            total += await tick_person(state, person, settings, moment)
        except (LookupError, SQLAlchemyError, OSError, ValueError) as error:
            LOGGER.warning("Calendar bee could not check %s's calendar: %s", person, error)
    return total


async def run(engine: AsyncEngine, stopping: asyncio.Event, *, state: Any) -> None:
    """The worker loop: a look at every opted-in calendar each couple of minutes."""
    while not stopping.is_set():
        try:
            await tick(state)
        except SQLAlchemyError:
            LOGGER.warning("Calendar bee could not read its settings; retrying")
        except Exception:  # noqa: BLE001 - one bad pass must not stop the loop
            LOGGER.exception("Calendar bee pass failed")
        try:
            await asyncio.wait_for(stopping.wait(), timeout=TICK_SECONDS)
        except TimeoutError:
            pass


# --- routes ------------------------------------------------------------------------------


class TestNote(BaseModel):
    kind: str = Field(pattern="^(morning|event)$")


async def _bee(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, name, enabled FROM bees WHERE id = :id
        """), {"id": BEE_ID})).mappings().first()
    return {"id": BEE_ID, "name": (row or {}).get("name") or "Planner",
            "enabled": bool(row["enabled"]) if row else False}


async def _channels(engine: AsyncEngine, person: str) -> list[str]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT DISTINCT kind FROM person_channels WHERE person_key = :person AND enabled
            ORDER BY kind
        """), {"person": person})).all()
    return [str(row[0]) for row in rows]


async def _state_of(request: Request, person: str, settings: BeeSettings) -> dict[str, Any]:
    state = request.app.state
    connected = await _client(state, person) is not None
    return {"settings": settings.model_dump(), "bee": await _bee(state.db),
            "connected": connected, "channels": await _channels(state.db, person),
            "lead_choices": [5, 10, 15, 30, 60, 120]}


@router.get("/bee")
async def get_bee(request: Request, user: User) -> dict:
    """The person's calendar bee settings and what they need to work."""
    person = await own_person(request, user)
    return await _state_of(request, person, await load(request.app.state.db, person))


@router.put("/bee")
async def put_bee(request: Request, user: User, data: BeeSettings) -> dict:
    person = await own_person(request, user)
    saved = await save(request.app.state.db, person, data)
    return await _state_of(request, person, saved)


@router.post("/bee/test")
async def test_bee(request: Request, user: User, data: TestNote) -> dict:
    """Send one note now, so the person sees what it looks like and where it lands."""
    person = await own_person(request, user)
    state = request.app.state
    settings = await load(state.db, person)
    zone, _, _ = await profile_of(state, person)
    now = datetime.now(timezone.utc)
    local = now.astimezone(zone)
    if data.kind == "morning":
        message = await compose_morning(state, person, settings.model_copy(update={
            "morning": settings.morning.model_copy(update={"skip_empty": False})}), local.date())
    else:
        client = await _client(state, person)
        message = None
        if client is not None:
            events = [event for event in await _agenda(client, local, local + timedelta(days=7), zone)
                      if not event.get("all_day")]
            message = (ping_text(events[0], zone, settings.before.minutes) if events
                       else "No timed events in the next week, so here is a sample: "
                       "In 10 minutes: Dentist at 13:00–14:00. Where: the clinic.")
    if message is None:
        raise HTTPException(409, "Connect a calendar first, under Me › Accounts.")
    await queue(state.db, person, uuid4(), "(Test) " + message, now)
    return {"queued": True, "message": message}
