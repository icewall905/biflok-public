"""The speaker's calendar: what is coming up, and adding, moving or removing an event.

C3 of the personal-assistant plan. Every tool here speaks to the calendar the person
connected in their accounts, through :mod:`biflok.caldav`; a person without one is told
so in words instead of being shown an empty day. The tools read the person's timezone and
preferences at most once per call, resolve the words they were given with
:mod:`biflok.timeparse` and :mod:`biflok.recurrence`, and write under the same policy
and ledger as every other write: the actor in the context is the owner, never an argument.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta, timezone
import re
from typing import Annotated, Any, Literal, Protocol
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field, StringConstraints, model_validator

from .. import caldav, lists, recurrence, timeparse
from ..caldav import CalendarClient
from ..schedules import first_run
from .registry import PreparedConfirmation, Refusal, Tool, ToolArguments, ToolOutput
from .scheduling import rule_of

Range = Literal["today", "tomorrow", "week", "month", "all"]
# The days each range covers from midnight today in the person's own timezone.
WINDOWS = {"today": (0, 1), "tomorrow": (1, 2), "week": (0, 7), "month": (0, 30)}
MAX_DURATION = 10080
MAX_EVENTS = 200
TITLE_CHARS = 200
KEYWORDS = ("calendar", "calendars", "agenda", "appointment", "appointments", "meeting", "meetings",
            "event", "events", "schedule", "busy", "free", "plans", "what's on", "whats on",
            "what's coming up", "birthday", "birthdays", "anniversary", "deadline", "diary",
            "itinerary", "invitation", "invite", "rsvp", "what's next")
DESCRIPTION_CHARS = 2000
# What a search covers when it is given no dates: a month back and a year ahead.
SEARCH_BACK, SEARCH_AHEAD = 30, 365
MAX_MATCHES = 25
LABEL_CHARS = 60
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_CHARS)]
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Place = Annotated[str, StringConstraints(strip_whitespace=True, max_length=TITLE_CHARS)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, max_length=DESCRIPTION_CHARS)]


class Profile(Protocol):
    """The part of identity.PersonSettings that the calendar tools read."""

    @property
    def timezone(self) -> str: ...

    @property
    def preferences(self) -> dict[str, Any]: ...


LoadProfile = Callable[[], Awaitable[Profile | None]]
OpenCalendar = Callable[[], Awaitable[CalendarClient | None]]
ReadSharedAgenda = Callable[[datetime | None, datetime | None], Awaitable[list[dict]]]


async def read_ha_events(client: httpx.AsyncClient, entity: str, start: datetime, end: datetime) -> list[dict]:
    try:
        response = await client.get(
            f"/api/calendars/{entity}", params={"start": start.isoformat(), "end": end.isoformat()},
        )
        response.raise_for_status()
        rows = response.json()
    except (httpx.HTTPError, ValueError):
        raise LookupError("The household calendar is unavailable.") from None
    if not isinstance(rows, list):
        raise LookupError("The household calendar returned an unreadable agenda.")
    return [{
        "uid": row.get("uid"), "summary": row.get("summary"), "location": row.get("location"),
        "start": ha_event_time(row.get("start")), "end": ha_event_time(row.get("end")),
    } for row in rows[:MAX_EVENTS] if isinstance(row, dict)]


def ha_event_time(value) -> str | None:
    if not isinstance(value, dict):
        return None
    moment = value.get("dateTime") or value.get("date")
    return moment if isinstance(moment, str) else None


def shared_agenda(state) -> ReadSharedAgenda | None:
    entity = getattr(state.settings, "ha_calendar_entity", None)
    if entity is None:
        return None

    async def read(start: datetime | None, end: datetime | None) -> list[dict]:
        if start is None or end is None:
            raise LookupError("Choose a date range for the household calendar.")
        settings = await lists.read_connection(state.db, getattr(state, "secret_box", None))
        async with lists.client_for(settings) as client:
            return await read_ha_events(client, entity, start, end)

    return read


def _parseable_when(value: str) -> None:
    try:
        timeparse.resolve_when(value)
    except ValueError as error:
        raise ValueError(str(error)) from error


def _parseable_repeat(value: str) -> None:
    try:
        recurrence.next_after(rule_of(value), datetime.now(timezone.utc))
    except (TypeError, ValueError) as error:
        raise ValueError(f"I could not tell how often {value!r} repeats") from error


def window(range_: str, zone: str, now: datetime) -> tuple[datetime | None, datetime | None]:
    """The two instants a spoken range covers, in UTC; "all" covers the whole calendar."""
    if range_ == "all":
        return None, None
    days, span = WINDOWS[range_]
    place = ZoneInfo(zone)
    first = datetime.combine(now.astimezone(place).date() + timedelta(days=days),
                             time(0, 0), tzinfo=place)
    return first.astimezone(timezone.utc), (first + timedelta(days=span - days)).astimezone(timezone.utc)


def day_of(value: str, today: date) -> date | None:
    """The day a bound names when it names a whole day, such as "friday" or "2026-12-24".

    Unlike a spoken time, a day bound never rolls forward: "today" is today even in the
    evening, and a weekday is the next one counting today.
    """
    text = " ".join(str(value).replace(",", " ").lower().split()).rstrip(".")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    match = timeparse.DAY.fullmatch(text)
    if match is None or match[3] is not None or match[1] == "tonight":
        return None
    word, weekday = match[1], match[2]
    if word == "today":
        return today
    if word == "tomorrow":
        return today + timedelta(days=1)
    if word == "next week":
        return today + timedelta(days=7 - today.weekday())
    return today + timedelta(days=(timeparse.WEEKDAYS.index(weekday) - today.weekday()) % 7)


def day_only(value: str) -> bool:
    return day_of(value, date.today()) is not None


def bound(value: str, zone: str, now: datetime, prefs: dict[str, Any], *, last: bool) -> datetime:
    """One end of a range: a whole day starts at its midnight, and as the end includes it."""
    place = ZoneInfo(zone)
    day = day_of(value, now.astimezone(place).date())
    if day is None:
        return timeparse.resolve_when(value, zone, now, prefs).at.astimezone(timezone.utc)
    if last:
        day += timedelta(days=1)
    return datetime.combine(day, time(0, 0), tzinfo=place).astimezone(timezone.utc)


def span(start: str | None, end: str | None, range_: str | None, zone: str, now: datetime,
         prefs: dict[str, Any], *, default: tuple[int, int] | None = None,
         ) -> tuple[datetime | None, datetime | None]:
    """The instants a request covers, from ``from``/``to`` words or else a named range.

    With only ``from``, the range runs a week from it; with only ``to``, from the start of
    today. ``default`` is the days before and after today to cover when nothing is named.
    """
    if start is None and end is None:
        if range_ is not None:
            return window(range_, zone, now)
        if default is None:
            return None, None
        today, _ = window("today", zone, now)
        return today - timedelta(days=default[0]), today + timedelta(days=default[1])
    first = (bound(start, zone, now, prefs, last=False) if start is not None
             else window("today", zone, now)[0])
    last = (bound(end, zone, now, prefs, last=True) if end is not None
            else first + timedelta(days=7))
    if last <= first:
        raise ValueError("The end of the range comes before its start")
    return first, last


def matching(events: list[dict], words: str,
             fields: tuple[str, ...] = ("summary",)) -> list[dict]:
    """The events whose fields hold the words, as a phrase or every word somewhere."""
    wanted = " ".join(words.casefold().split())
    parts = wanted.split()
    found = []
    for event in events:
        haystack = " ".join(str(event.get(field) or "") for field in fields).casefold()
        if wanted in haystack or (parts and all(part in haystack for part in parts)):
            found.append(event)
    return found


def sort_key(value: str | None, zone: str) -> str:
    """Order timed and all-day events together, an all-day one at its local midnight."""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(zone))
    return moment.astimezone(timezone.utc).isoformat()


def minutes_between(event: dict) -> int | None:
    """How long a stored event lasts, when its two moments say so."""
    try:
        start = datetime.fromisoformat(event["start"])
        end = datetime.fromisoformat(event["end"])
    except (KeyError, TypeError, ValueError):
        return None
    minutes = int((end - start).total_seconds() // 60)
    return minutes if minutes > 0 else None


def at_of(event: dict, zone: str = "UTC") -> datetime | None:
    try:
        moment = datetime.fromisoformat(event["start"])
    except (KeyError, TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=ZoneInfo(zone))


def spoken_event(event: dict, zone: str) -> str | None:
    """Name one event for a spoken confirmation, never by its uid, address or stored instant."""
    moment = at_of(event, zone)
    title = str(event.get("summary") or "")[:LABEL_CHARS].strip()
    if moment is None or not title:
        return None
    when = ", all day" if event.get("all_day") else f" at {moment:%H:%M}"
    # A year that is not this one has to be said, or a booking a year out reads as now.
    try:
        this_year = datetime.now(ZoneInfo(zone)).year
    except Exception:
        this_year = moment.year
    year = "" if moment.year == this_year else f" {moment.year}"
    # Deleting a repeating event removes the series, so the words say so rather than
    # naming one date the person would expect to keep.
    repeating = bool(event.get("rrule") or event.get("recurring"))
    return (f'the {"repeating " if repeating else ""}calendar event "{title}" '
            f'{"starting" if repeating else "on"} {moment:%A} {moment.day} {moment:%B}{year}{when}')


def _parseable_bound(value: str | None) -> None:
    if value is not None and not day_only(value):
        _parseable_when(value)


class RangeArguments(ToolArguments):
    """An optional span of time, said in words or as ISO dates."""

    start: Words | None = Field(
        default=None, alias="from",
        description="Start of the span: spoken (\"friday\", \"tomorrow at 9\") or ISO; "
                    "a day alone starts at its midnight",
    )
    to: Words | None = Field(
        default=None,
        description="End of the span, spoken or ISO; a day alone includes that whole day",
    )

    @model_validator(mode="after")
    def parseable_span(self):
        _parseable_bound(self.start)
        _parseable_bound(self.to)
        return self


class AgendaArguments(RangeArguments):
    range: Range = "week"


class SearchArguments(RangeArguments):
    text: Words = Field(description="Words from the event's title, place or notes")


class CreateArguments(ToolArguments):
    title: Text
    when: Words
    duration: Annotated[int, Field(ge=1, le=MAX_DURATION, description="Length in minutes")] | None = None
    repeat: Words | None = None
    alarm: Annotated[int, Field(ge=0, le=MAX_DURATION,
                               description="Minutes before the event to remind the person")] | None = None
    location: Place | None = None
    description: Notes | None = None
    all_day: bool = Field(default=False, description="An event for the whole day, with no time")

    @model_validator(mode="after")
    def parseable(self):
        _parseable_when(self.when)
        if self.repeat is not None:
            _parseable_repeat(self.repeat)
        return self


class CalendarSelectArguments(ToolArguments):
    """Pick one event by its UID or by words from its summary."""

    uid: Words | None = None
    title: Words | None = None

    @model_validator(mode="after")
    def names_one(self):
        if self.uid is None and self.title is None:
            raise ValueError("Say which event, by uid or by words from its title")
        return self


class UpdateArguments(CalendarSelectArguments):
    """Pick the event by ``uid`` or ``title`` words; only the fields given change."""

    new_title: Text | None = Field(default=None, description="Rename the event to this")
    when: Words | None = None
    duration: Annotated[int, Field(ge=1, le=MAX_DURATION, description="Length in minutes")] | None = None
    repeat: Words | None = None
    alarm: Annotated[int, Field(ge=0, le=MAX_DURATION,
                               description="Minutes before the event to remind the person; "
                                           "omit to keep the alarm it has")] | None = None
    location: Place | None = Field(default=None, description="New place; empty clears it")
    description: Notes | None = Field(default=None, description="New notes; empty clears them")

    @model_validator(mode="after")
    def changes_something(self):
        if all(value is None for value in (self.new_title, self.when, self.duration, self.repeat,
                                           self.alarm, self.location, self.description)):
            raise ValueError("Say what to change, as new_title, when, duration, repeat, alarm, "
                             "location or description")
        if self.when is not None:
            _parseable_when(self.when)
        if self.repeat is not None:
            _parseable_repeat(self.repeat)
        return self


class DeleteArguments(CalendarSelectArguments):
    confirm: bool = False


def calendar_tools(
    calendar: OpenCalendar, *, owner: str, settings: LoadProfile | None = None,
    fallback: ReadSharedAgenda | None = None,
) -> list[Tool]:
    """Bind one person's calendar to the five calendar tools.

    ``calendar`` is asked for a client on every call, so a person who connects or removes
    an account does not have to wait for the next turn to see it.
    """

    async def profile() -> tuple[str, dict[str, Any]]:
        person = await settings() if settings is not None else None
        if person is None:
            return "UTC", {}
        return person.timezone or "UTC", dict(person.preferences or {})

    async def open_calendar() -> CalendarClient:
        client = await calendar() if calendar is not None else None
        if client is None:
            raise LookupError(caldav.MISSING)
        return client

    def unavailable(error: LookupError) -> ToolOutput:
        return ToolOutput({"outcome": "calendar_unavailable", "message": str(error),
                           "echo": str(error)}, verified=False)

    async def locate(client: CalendarClient, arguments: CalendarSelectArguments,
                     zone: str = "UTC") -> dict | ToolOutput:
        """Find the one event meant, or the reply that says why there is none."""
        events = await client.agenda(zone=zone)
        if arguments.uid is not None:
            for event in events:
                if event["uid"] == arguments.uid:
                    return event
            return ToolOutput({"outcome": "not_found", "uid": arguments.uid}, verified=False)
        matches = matching(events, arguments.title or "")
        # One series is one resource, however many of its occurrences the words match.
        unique: dict[str, dict] = {}
        for event in matches:
            unique.setdefault(event["uid"], event)
        if len(unique) > 1:
            # "Delete the event test" means the event called Test, not every title with
            # "test" somewhere in it.
            wanted = " ".join((arguments.title or "").casefold().split())
            exact = {uid: event for uid, event in unique.items()
                     if " ".join(str(event.get("summary") or "").casefold().split()) == wanted}
            if len(exact) == 1:
                unique = exact
        if len(unique) == 1:
            return next(iter(unique.values()))
        if not unique:
            return ToolOutput({"outcome": "not_found", "title": arguments.title}, verified=False)
        return ToolOutput({
            "outcome": "ambiguous",
            "title": arguments.title,
            "candidates": [
                {"uid": event["uid"], "summary": event["summary"], "start": event["start"]}
                for event in list(unique.values())[:10]
            ],
        }, verified=False)

    async def read_events(start: datetime | None, end: datetime | None, zone: str) -> list[dict]:
        client = await calendar()
        if client is not None:
            events = await client.agenda(start, end, zone)
        elif fallback is not None:
            events = await fallback(start, end)
        else:
            raise LookupError(caldav.MISSING)
        events.sort(key=lambda event: (sort_key(event.get("start"), zone), event["summary"] or ""))
        return events

    def bad_range(error: ValueError) -> ToolOutput:
        return ToolOutput({"outcome": "invalid_range", "message": str(error),
                           "echo": str(error)}, verified=False)

    def not_settled(data: dict, zone: str) -> str:
        """Say why no single event could be read back, so the person can name it better."""
        title = data.get("title") or "that"
        if data.get("outcome") == "ambiguous":
            names = []
            for candidate in data.get("candidates", [])[:4]:
                moment = at_of({"start": candidate["start"]}, zone)
                names.append(f'"{candidate["summary"]}"' + (f" on {moment:%A} {moment.day} {moment:%B}" if moment else ""))
            return (f'I found {len(data.get("candidates", []))} events matching "{title}": '
                    + "; ".join(names) + ". Which one should I delete? Nothing was deleted.")
        return f'I could not find a calendar event called "{title}". Nothing was deleted.'

    async def prepare_delete(arguments: DeleteArguments) -> PreparedConfirmation | Refusal | None:
        zone, _ = await profile()
        client = await open_calendar()
        uid = arguments.uid
        if uid is None:
            # The words that name the event for calendar.search name it here too, so the
            # confirmation reads back the event rather than refusing what it can find.
            found = await locate(client, arguments, zone)
            if isinstance(found, ToolOutput):
                return Refusal(not_settled(found.data, zone))
            uid = found["uid"]
        event = await client.deletion_target(uid, zone)
        if event is None or (label := spoken_event(event, zone)) is None:
            return None
        if event["recurring"]:
            label = label.replace("the repeating calendar event", "every occurrence of the calendar event", 1)

        async def apply() -> ToolOutput:
            try:
                return await delete_resource(client, event, arguments, etag=event["etag"])
            except LookupError as error:
                return unavailable(error)

        return PreparedConfirmation(label, apply)

    async def agenda_events(arguments: AgendaArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        try:
            start, end = span(arguments.start, arguments.to, arguments.range, zone, now, prefs)
        except ValueError as error:
            return bad_range(error)
        try:
            events = await read_events(start, end, zone)
        except LookupError as error:
            return unavailable(error)
        named = arguments.start is not None or arguments.to is not None
        return ToolOutput({
            "range": "custom" if named else arguments.range,
            "timezone": zone,
            "from": start.isoformat() if start is not None else None,
            "to": end.isoformat() if end is not None else None,
            "count": len(events),
            "events": events[:MAX_EVENTS],
        })

    async def search_events(arguments: SearchArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        try:
            start, end = span(arguments.start, arguments.to, None, zone, now, prefs,
                              default=(SEARCH_BACK, SEARCH_AHEAD))
        except ValueError as error:
            return bad_range(error)
        try:
            events = await read_events(start, end, zone)
        except LookupError as error:
            return unavailable(error)
        found = matching(events, arguments.text, ("summary", "location", "description"))
        return ToolOutput({
            "text": arguments.text,
            "timezone": zone,
            "from": start.isoformat() if start is not None else None,
            "to": end.isoformat() if end is not None else None,
            "count": len(found),
            "events": found[:MAX_MATCHES],
        })

    async def create_event(arguments: CreateArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        place = ZoneInfo(zone)
        when = timeparse.resolve_when(arguments.when, zone, now, prefs)
        rule = rule_of(arguments.repeat, prefs) if arguments.repeat is not None else None
        start: datetime | date = first_run(rule, when.at, zone).astimezone(place)
        if arguments.all_day:
            days = -(-(arguments.duration or 1440) // 1440)
            start = start.date()
            end: datetime | date = start + timedelta(days=days)
            minutes = days * 1440
            alarm = arguments.alarm
        else:
            minutes = arguments.duration or caldav.DEFAULT_DURATION
            end = start + timedelta(minutes=minutes)
            alarm = caldav.DEFAULT_ALARM if arguments.alarm is None else arguments.alarm
        try:
            created = await (await open_calendar()).create_event(
                title=arguments.title, start=start, end=end, rrule=rule, alarm_minutes=alarm,
                location=arguments.location or None, description=arguments.description or None,
            )
        except LookupError as error:
            return unavailable(error)
        words = f"on {start:%A} {start.day} {start:%B}, all day" if arguments.all_day else when.echo
        if rule is not None:
            words = f"{words}, repeating {recurrence.describe(rule)}"
        echo = f"Added {arguments.title} to the calendar {words}"
        if arguments.location:
            echo = f"{echo}, at {arguments.location}"
        if alarm:
            echo = f"{echo}, with a reminder {alarm} minutes before"
        return ToolOutput({
            "outcome": "created",
            "uid": created["uid"],
            "href": created["href"],
            "title": arguments.title,
            "when": words,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "all_day": arguments.all_day,
            "duration_minutes": minutes,
            "rrule": rule,
            "repeats": recurrence.describe(rule) if rule is not None else None,
            "alarm_minutes": alarm,
            "location": arguments.location or None,
            "description": arguments.description or None,
            "echo": f"{echo}.",
        }, verified=True)

    async def change_event(arguments: UpdateArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        place = ZoneInfo(zone)
        try:
            client = await open_calendar()
            event = await locate(client, arguments, zone)
            if isinstance(event, ToolOutput):
                return event
            start = end = None
            minutes = minutes_between(event)
            if arguments.when is not None or arguments.duration is not None:
                start = (timeparse.resolve_when(arguments.when, zone, now, prefs).at.astimezone(place)
                         if arguments.when is not None else at_of(event, zone)) or now
                minutes = arguments.duration or minutes or caldav.DEFAULT_DURATION
                end = start + timedelta(minutes=minutes)
            rule = (rule_of(arguments.repeat, prefs) if arguments.repeat is not None
                    else caldav.KEEP)
            alarm = caldav.KEEP if arguments.alarm is None else arguments.alarm
            title = arguments.new_title or event["summary"] or arguments.title or "Appointment"
            updated = await client.update_event(
                event["href"], uid=event["uid"], title=arguments.new_title, start=start, end=end,
                rrule=rule, alarm_minutes=alarm, location=arguments.location,
                description=arguments.description,
            )
        except LookupError as error:
            return unavailable(error)
        kept_rule = event["rrule"] if rule is caldav.KEEP else rule
        moved = start if start is not None else at_of(event, zone)
        words = (timeparse.resolve_when(moved.astimezone(place).isoformat(), zone, now).echo
                 if moved is not None and not event.get("all_day") else event.get("start"))
        changes = []
        if arguments.new_title and arguments.new_title != event["summary"]:
            changes.append(f"renamed {event['summary'] or 'it'} to {arguments.new_title}")
        if arguments.when is not None:
            changes.append(f"moved it to {words}")
        elif arguments.duration is not None:
            changes.append(f"made it {minutes} minutes long")
        if arguments.repeat is not None:
            changes.append(f"set it repeating {recurrence.describe(rule)}")
        if arguments.alarm is not None:
            changes.append(f"set a reminder {arguments.alarm} minutes before")
        if arguments.location is not None:
            changes.append(f"set the place to {arguments.location}" if arguments.location
                           else "cleared the place")
        if arguments.description is not None:
            changes.append("updated the notes" if arguments.description else "cleared the notes")
        echo = f"Updated {title}: " + ", ".join(changes) if changes else f"Updated {title}"
        return ToolOutput({
            "outcome": "updated",
            "uid": updated["uid"],
            "href": updated["href"],
            "title": title,
            "when": words,
            "start": start.isoformat() if start is not None else event.get("start"),
            "end": end.isoformat() if end is not None else event.get("end"),
            "duration_minutes": minutes,
            "rrule": kept_rule,
            "repeats": recurrence.describe(kept_rule) if kept_rule is not None else None,
            "alarm_minutes": arguments.alarm,
            "alarm_kept": arguments.alarm is None,
            "location": event.get("location") if arguments.location is None else (arguments.location or None),
            "echo": f"{echo}.",
        }, verified=True)

    async def remove_event(arguments: DeleteArguments) -> ToolOutput:
        try:
            client = await open_calendar()
            event = await locate(client, arguments)
            if isinstance(event, ToolOutput):
                return event
            return await delete_resource(client, event, arguments)
        except LookupError as error:
            return unavailable(error)

    async def delete_resource(client: CalendarClient, event: dict, arguments: DeleteArguments,
                              *, etag: str | None = None) -> ToolOutput:
        removed = await client.delete_event(event["href"], etag=etag)
        summary = event["summary"] or arguments.title or "the event"
        echo = (f"Removed {summary} from the calendar." if removed["deleted"]
                else f"{summary} was already gone from the calendar.")
        return ToolOutput({
            "outcome": "deleted",
            "uid": event["uid"],
            "href": removed["href"],
            "title": summary,
            "deleted": removed["deleted"],
            "echo": echo,
        }, verified=True)

    roles = frozenset({"child", "adult"})
    return [
        Tool("calendar.agenda",
             "Read the speaker's calendar for today, tomorrow, the next week, the next thirty "
             "days or everything on it, or for any span given as from/to (spoken or ISO), with "
             "the times in their own timezone. Repeating events come back as each occurrence; "
             "all-day events carry all_day and dates only.",
             AgendaArguments, agenda_events, "read", roles, target_source="context",
             keywords=KEYWORDS),
        Tool("calendar.create",
             "Add an appointment to the speaker's calendar at a spoken time, optionally "
             "all day, repeating, with a place, notes and an alarm before it. The reply says "
             "the time in plain words.",
             CreateArguments, create_event, "write", roles, target_source="context",
             keywords=KEYWORDS),
        Tool("calendar.update",
             "Change one calendar event, named by its UID or by words from its title: rename "
             "it (new_title), move or lengthen it, repeat it, change its alarm, place or notes. "
             "Anything not given is kept as it is, attendees and alarm included.",
             UpdateArguments, change_event, "write", roles, target_source="context",
             keywords=KEYWORDS),
        Tool("calendar.delete",
             "Remove one event from the speaker's calendar, named by its UID or by words from "
             "its title. Either names the event: the title is resolved to the exact event before "
             "anything is deleted.",
             DeleteArguments, remove_event, "write", roles, target_source="context",
             confirmation=True, prepare_confirmation=prepare_delete, keywords=KEYWORDS),
        Tool("calendar.search",
             "Find events on the speaker's calendar by words from their title, place or notes, "
             "such as when the dentist is. Searches a month back and a year ahead unless "
             "from/to say otherwise.",
             SearchArguments, search_events, "read", roles, target_source="context",
             keywords=KEYWORDS),
    ]
