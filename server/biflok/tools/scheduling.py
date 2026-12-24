"""Schedule durable reminders and timers for the authenticated speaker."""

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Annotated, Any, Literal, Protocol
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from pydantic import Field, StringConstraints, model_validator

from .. import caldav, recurrence, timeparse
from ..caldav import CalendarClient
from ..jobs import Job, JobConflict, JobKind, JobStatus, NewJob
from ..schedules import NewSchedule, Schedule, ScheduleChange, ScheduleKind, first_run
from .registry import Tool, ToolArguments, ToolOutput

Channel = Literal["phone", "speaker", "matrix", "console", "desktop"]
Range = Literal["today", "upcoming", "recurring", "all"]
TITLE_CHARS = 80
UPCOMING_DAYS = 7
LIST_LIMIT = 50
SNOOZE_DEFAULT = 10
# A reminder kept on the calendar is a mirror of one event, and only these two kinds are
# a person's own reminders in Biflok.
CALENDAR_KINDS: tuple[ScheduleKind, ...] = ("reminder", "calendar_alarm")
REMINDER_KINDS: tuple[ScheduleKind, ...] = ("reminder",)
LABEL_CHARS = 60
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Profile(Protocol):
    """The part of identity.PersonSettings that the reminder tools read."""

    @property
    def timezone(self) -> str: ...

    @property
    def preferences(self) -> dict[str, Any]: ...


LoadProfile = Callable[[], Awaitable[Profile | None]]
OpenCalendar = Callable[[], Awaitable[CalendarClient | None]]


class ScheduleLibrary(Protocol):
    """The ScheduleStore calls the reminder tools make."""

    async def create(self, data: NewSchedule) -> Schedule: ...

    async def get(self, schedule_id: int, *, person_key: str | None = None) -> Schedule | None: ...

    async def list(
        self, person_key: str, *, kinds: Sequence[ScheduleKind] | None = None, limit: int = LIST_LIMIT,
    ) -> list[Schedule]: ...

    async def update(
        self, schedule_id: int, change: ScheduleChange, *, person_key: str | None = None,
    ) -> Schedule | None: ...

    async def set_enabled(
        self, schedule_id: int, enabled: bool, *, person_key: str | None = None,
    ) -> Schedule | None: ...


class ReminderHistory(Protocol):
    """The JobQueue calls a snooze makes."""

    async def create(self, owner: str, data: NewJob) -> tuple[Job, bool]: ...

    async def list(
        self, owner: str, *, before: int, limit: int, kind: JobKind | None = None,
        status: JobStatus | None = None, search: str | None = None,
    ) -> list[Job]: ...


class Scheduler(Protocol):
    async def create(self, owner: str, data: NewJob) -> tuple[Job, bool]: ...


class TimerScheduler(Scheduler, Protocol):
    async def pending_timers(self, owner: str, *, after: int, limit: int,
                             household: bool = False, satellite: str | None = None) -> list[Job]: ...
    async def finished_timer(self, owner: str, *, since: datetime, household: bool = False,
                             satellite: str | None = None) -> Job | None: ...
    async def change(self, owner: str, job_id: int, *, kind: JobKind,
                     satellite: str | None = None) -> Job | None: ...


def rule_of(repeat: str, prefs: dict[str, Any] | None = None) -> str:
    """Take an RRULE the model wrote out as it is, or turn a spoken repetition into one."""
    phrase = repeat.strip()
    return phrase if "FREQ=" in phrase.upper() else recurrence.from_phrase(phrase, prefs)


def snooze_key(owner: str, job_id: int, minutes: int, due_at: datetime, turn: UUID | None) -> UUID:
    """Name one snooze so a repeated request in the same turn makes no second job."""
    return uuid5(NAMESPACE_URL, f"snooze:{owner}:{job_id}:{minutes}:{turn}:{due_at.isoformat()}")


def _local(moment: datetime, zone: str) -> datetime:
    return moment.astimezone(ZoneInfo(zone))


def _worded(moment: datetime, zone: str, now: datetime) -> str:
    """Say a stored instant in the words the parser would have used for it."""
    return timeparse.resolve_when(_local(moment, zone).isoformat(), zone, now).echo


def _delay_words(seconds: int) -> str:
    """Say a delay the way the parser echoes a spoken one."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds % size == 0:
            count = seconds // size
            return f"in {count} {unit}" + ("" if count == 1 else "s")
    return f"in {seconds} seconds"


def _delay(seconds: int, now: datetime) -> timeparse.When:
    """Map the old duration argument onto the new instant and its words."""
    return timeparse.When(now + timedelta(seconds=seconds), _delay_words(seconds))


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


async def edit_calendar_alarm(client: CalendarClient, schedule: Schedule, change: dict) -> None:
    merged = schedule.model_copy(update=change)
    start = first_run(merged.rrule, merged.dtstart, merged.timezone).astimezone(ZoneInfo(merged.timezone))
    await client.update_event(
        client.event_href(schedule.external_uid), uid=schedule.external_uid, title=merged.title,
        start=start, end=start + timedelta(minutes=caldav.DEFAULT_DURATION),
        rrule=merged.rrule, alarm_minutes=caldav.DEFAULT_ALARM,
    )


class ReminderCreateArguments(ToolArguments):
    """A reminder to schedule; the words are the ones the person would hear back."""

    text: Text | None = None
    message: Text | None = None
    when: Words | None = None
    duration_seconds: Annotated[int, Field(ge=60, le=604800)] | None = None
    repeat: Words | None = None
    channel: Channel | None = None
    calendar: bool | None = None

    @model_validator(mode="after")
    def schedules_something(self):
        if self.body is None:
            raise ValueError("Say what the reminder is about, as text or as message")
        if self.when is None and self.duration_seconds is None:
            raise ValueError("Say when it is due, as when or as duration_seconds")
        if self.when is not None:
            _parseable_when(self.when)
        if self.repeat is not None:
            _parseable_repeat(self.repeat)
        return self

    @property
    def body(self) -> str | None:
        """Read the new name for the reminder text, falling back to the old one."""
        return self.text or self.message


class ReminderListArguments(ToolArguments):
    range: Range = "upcoming"


class ReminderSelectArguments(ToolArguments):
    """Pick one of the speaker's reminders by its ID or by words from it."""

    id: Annotated[int, Field(ge=1, le=2**63 - 1)] | None = None
    match: Words | None = None

    @model_validator(mode="after")
    def names_one(self):
        if self.id is None and self.match is None:
            raise ValueError("Say which reminder, by id or by words from it")
        return self


class ReminderCancelArguments(ReminderSelectArguments):
    """The same selection; kept apart so the tool schema is named for cancelling."""


class ReminderUpdateArguments(ReminderSelectArguments):
    when: Words | None = None
    repeat: Words | None = None
    text: Text | None = None

    @model_validator(mode="after")
    def changes_something(self):
        if self.when is None and self.repeat is None and self.text is None:
            raise ValueError("Say what to change, as when, repeat or text")
        if self.when is not None:
            _parseable_when(self.when)
        if self.repeat is not None:
            _parseable_repeat(self.repeat)
        return self


class ReminderSnoozeArguments(ToolArguments):
    minutes: Annotated[int, Field(ge=1, le=1440)] = SNOOZE_DEFAULT


def reminder_tools(
    store: ScheduleLibrary, *, owner: str, queue: ReminderHistory,
    settings: LoadProfile | None = None, turn: UUID | None = None,
    calendar: OpenCalendar | None = None, spoken: Callable[[], str] | None = None,
    origin_satellite: str | None = None, origin_area: str | None = None,
) -> list[Tool]:
    """Bind the speaker's identity, timezone and preferences to every reminder tool.

    ``settings`` is read at most once per call, so a missing person row simply means UTC
    and no preferences rather than an error. ``calendar`` and ``spoken`` are what a
    reminder uses to become a calendar event instead: the person's calendar, asked for on
    every call and answering ``None`` when they connected none, and the words they said,
    which name the calendar when it is to be used.
    """

    async def profile() -> tuple[str, dict[str, Any]]:
        person = await settings() if settings is not None else None
        if person is None:
            return "UTC", {}
        return person.timezone or "UTC", dict(person.preferences or {})

    def mirror(schedule: Schedule) -> bool:
        """A calendar alarm is still live while the event it mirrors is still on the calendar."""
        return schedule.kind == "calendar_alarm" and schedule.external_uid is not None

    def selectable(schedule: Schedule, calendar_rows: bool) -> bool:
        if schedule.kind == "reminder":
            return True
        return calendar_rows and mirror(schedule)

    async def choose(
        id: int | None, match: str | None, *, calendar_rows: bool = False,
    ) -> Schedule | ToolOutput:
        """Return the one reminder meant, or the reply that says why there is none.

        ``calendar_rows`` also offers the calendar alarms the person keeps.
        """
        if id is not None:
            found = await store.get(id, person_key=owner)
            if found is None or not selectable(found, calendar_rows):
                return ToolOutput({"outcome": "not_found", "id": id}, verified=False)
            return found
        text = (match or "").casefold()
        candidates = [
            schedule for schedule in await store.list(
                owner, kinds=CALENDAR_KINDS if calendar_rows else REMINDER_KINDS, limit=LIST_LIMIT)
            if selectable(schedule, calendar_rows) and (schedule.enabled or mirror(schedule))
            and (text in schedule.title.casefold() or text in schedule.message.casefold())
        ]
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            return ToolOutput({"outcome": "not_found", "match": match}, verified=False)
        return ToolOutput({
            "outcome": "ambiguous",
            "match": match,
            "candidates": [
                {"schedule_id": schedule.id, "title": schedule.title,
                 "next_run_at": schedule.next_run_at.isoformat()}
                for schedule in candidates
            ],
        }, verified=False)

    async def on_the_calendar(arguments: ReminderCreateArguments) -> CalendarClient | None:
        """The person's calendar, when this reminder belongs on it instead of in Biflok."""
        if calendar is None:
            return None
        words = spoken() if spoken is not None else ""
        if arguments.calendar is not True and "calendar" not in words.casefold():
            return None
        return await calendar()

    async def calendar_alarm(
        client: CalendarClient, arguments: ReminderCreateArguments, when: timeparse.When,
        rule: str | None, zone: str, body: str,
    ) -> ToolOutput:
        """Keep one reminder as a calendar event, mirrored here so it is still listed.

        The schedule row is switched off on purpose: the calendar raises the alarm, and
        Biflok's worker must not fire a second reminder for the same request.
        """
        start = first_run(rule, when.at, zone).astimezone(ZoneInfo(zone))
        try:
            event = await client.create_event(
                title=body[:TITLE_CHARS], start=start,
                end=start + timedelta(minutes=caldav.DEFAULT_DURATION), rrule=rule,
                alarm_minutes=caldav.DEFAULT_ALARM,
            )
        except LookupError as error:
            return ToolOutput({"outcome": "calendar_unavailable", "message": str(error),
                               "echo": str(error)}, verified=False)
        schedule = await store.create(NewSchedule(
            person_key=owner, kind="calendar_alarm", title=body[:TITLE_CHARS], message=body,
            rrule=rule, dtstart=start, timezone=zone, enabled=False,
            external_uid=event["uid"], created_by="voice",
        ))
        words = when.echo
        if rule is not None:
            words = f"{words}, repeating {recurrence.describe(rule)}"
        return ToolOutput({
            "outcome": "created",
            "calendar": True,
            "event_uid": event["uid"],
            "href": event["href"],
            "schedule_id": schedule.id,
            "title": schedule.title,
            "message": schedule.message,
            "when": when.echo,
            "when_iso": when.at.isoformat(),
            "rrule": rule,
            "repeats": recurrence.describe(rule) if rule is not None else None,
            "alarm_minutes": caldav.DEFAULT_ALARM,
            "echo": (f"Calendar reminder set {words}, with an alarm "
                     f"{caldav.DEFAULT_ALARM} minutes before."),
        }, verified=True)

    async def create_reminder(arguments: ReminderCreateArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        when = (timeparse.resolve_when(arguments.when, zone, now, prefs)
                if arguments.when is not None else _delay(arguments.duration_seconds, now))
        rule = rule_of(arguments.repeat, prefs) if arguments.repeat is not None else None
        body = arguments.body
        client = await on_the_calendar(arguments)
        if client is not None:
            return await calendar_alarm(client, arguments, when, rule, zone, body)
        schedule = await store.create(NewSchedule(
            person_key=owner, kind="reminder", title=body[:TITLE_CHARS], message=body, rrule=rule,
            dtstart=when.at, timezone=zone, channel=arguments.channel, created_by="voice",
            area_id=origin_area, origin_satellite=origin_satellite,
        ))
        words = when.echo
        if schedule.rrule is not None:
            words = f"{words}, repeating {recurrence.describe(schedule.rrule)}"
        return ToolOutput({
            "outcome": "created",
            "schedule_id": schedule.id,
            "title": schedule.title,
            "message": schedule.message,
            "when": when.echo,
            "when_iso": when.at.isoformat(),
            "next_run_at": _local(schedule.next_run_at, zone).isoformat(),
            "rrule": schedule.rrule,
            "repeats": recurrence.describe(schedule.rrule) if schedule.rrule is not None else None,
            "channel": schedule.channel,
            "echo": f"Reminder set {words}.",
        }, verified=True)

    async def list_reminders(arguments: ReminderListArguments) -> ToolOutput:
        zone, _ = await profile()
        now = datetime.now(timezone.utc)
        horizon = now + timedelta(days=UPCOMING_DAYS)
        listed = []
        for schedule in await store.list(owner, kinds=CALENDAR_KINDS, limit=LIST_LIMIT):
            # A calendar alarm is never enabled: the calendar raises it, so the row shows
            # for as long as the event it mirrors is still there.
            if arguments.range != "all" and not (schedule.enabled or mirror(schedule)):
                continue
            if arguments.range == "today" and (_local(schedule.next_run_at, zone).date()
                                               != _local(now, zone).date()):
                continue
            if arguments.range == "upcoming" and schedule.next_run_at > horizon:
                continue
            if arguments.range == "recurring" and schedule.rrule is None:
                continue
            listed.append(schedule)
        listed.sort(key=lambda schedule: schedule.next_run_at)
        return ToolOutput({
            "range": arguments.range,
            "timezone": zone,
            "count": len(listed),
            "reminders": [
                {
                    "id": schedule.id,
                    "kind": schedule.kind,
                    "title": schedule.title,
                    "message": schedule.message,
                    "next_run_at": _local(schedule.next_run_at, zone).isoformat(),
                    "when": _worded(schedule.next_run_at, zone, now),
                    "rrule": schedule.rrule,
                    "repeats": (recurrence.describe(schedule.rrule)
                                if schedule.rrule is not None else None),
                    "enabled": schedule.enabled,
                    "external_uid": schedule.external_uid,
                }
                for schedule in listed
            ],
        })

    async def cancel_calendar_alarm(
        chosen: Schedule, zone: str, now: datetime,
    ) -> ToolOutput:
        """Remove the event a calendar alarm mirrors, then stop listing it as live."""
        client = await calendar() if calendar is not None else None
        if client is None:
            return ToolOutput({"outcome": "calendar_unavailable", "message": caldav.MISSING,
                               "echo": caldav.MISSING}, verified=False)
        try:
            removed = await client.delete_event(client.event_href(chosen.external_uid))
        except LookupError as error:
            return ToolOutput({"outcome": "calendar_unavailable", "message": str(error),
                               "echo": str(error)}, verified=False)
        cancelled = await store.update(
            chosen.id, ScheduleChange(enabled=False, external_uid=None), person_key=owner,
        )
        if cancelled is None:
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        echo = (f"Cancelled {cancelled.title} and removed it from the calendar."
                if removed["deleted"]
                else f"Cancelled {cancelled.title}; it was already gone from the calendar.")
        return ToolOutput({
            "outcome": "cancelled",
            "schedule_id": cancelled.id,
            "kind": cancelled.kind,
            "title": cancelled.title,
            "message": cancelled.message,
            "external_uid": chosen.external_uid,
            "event_deleted": removed["deleted"],
            "when": _worded(chosen.next_run_at, zone, now),
            "when_iso": chosen.next_run_at.isoformat(),
            "echo": echo,
        }, verified=True)

    async def cancel_reminder(arguments: ReminderCancelArguments) -> ToolOutput:
        zone, _ = await profile()
        now = datetime.now(timezone.utc)
        chosen = await choose(arguments.id, arguments.match, calendar_rows=True)
        if isinstance(chosen, ToolOutput):
            return chosen
        if mirror(chosen):
            if arguments.id is None:
                return ToolOutput({
                    "outcome": "calendar_reminder_requires_id", "schedule_id": chosen.id,
                    "echo": f"Use reminder ID {chosen.id} to request calendar deletion.",
                }, verified=False)
            return await cancel_calendar_alarm(chosen, zone, now)
        cancelled = await store.set_enabled(chosen.id, False, person_key=owner)
        if cancelled is None:
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        return ToolOutput({
            "outcome": "cancelled",
            "schedule_id": cancelled.id,
            "title": cancelled.title,
            "message": cancelled.message,
            "when": _worded(chosen.next_run_at, zone, now),
            "when_iso": chosen.next_run_at.isoformat(),
            "echo": (f"Cancelled {cancelled.title}, which was due "
                     f"{_worded(chosen.next_run_at, zone, now)}."),
        }, verified=True)

    async def deleting_calendar_reminder(arguments: ReminderCancelArguments) -> bool:
        if arguments.id is None:
            return False
        chosen = await store.get(arguments.id, person_key=owner)
        return chosen is not None and mirror(chosen)

    async def cancel_label(arguments: ReminderCancelArguments) -> str | None:
        """Name the reminder a confirmation is about; anything else leaves the prompt plain."""
        try:
            chosen = await choose(arguments.id, arguments.match, calendar_rows=True)
        except Exception:
            return None
        if isinstance(chosen, ToolOutput):
            return None
        title = chosen.title[:LABEL_CHARS].strip()
        if not title:
            return None
        # A calendar reminder takes its event with it, so the words say that too.
        return f'the reminder "{title}" and its calendar event' if mirror(chosen) else f'the reminder "{title}"'

    async def update_reminder(arguments: ReminderUpdateArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        chosen = await choose(arguments.id, arguments.match, calendar_rows=True)
        if isinstance(chosen, ToolOutput):
            return chosen
        if not chosen.enabled and not mirror(chosen):
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        change: dict[str, Any] = {}
        if arguments.when is not None:
            change.update(dtstart=timeparse.resolve_when(arguments.when, zone, now, prefs).at,
                          timezone=zone)
        if arguments.repeat is not None:
            change["rrule"] = rule_of(arguments.repeat, prefs)
        if arguments.text is not None:
            change.update(title=arguments.text[:TITLE_CHARS], message=arguments.text)
        if mirror(chosen):
            try:
                client = await calendar() if calendar is not None else None
                if client is None:
                    raise LookupError(caldav.MISSING)
                await edit_calendar_alarm(client, chosen, change)
            except LookupError as error:
                return ToolOutput({"outcome": "calendar_unavailable", "echo": str(error)}, verified=False)
        updated = await store.update(chosen.id, ScheduleChange(**change), person_key=owner)
        if updated is None:
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        words = f"{updated.title} is now due {_worded(updated.next_run_at, zone, now)}"
        if updated.rrule is not None:
            words = f"{words}, repeating {recurrence.describe(updated.rrule)}"
        return ToolOutput({
            "outcome": "updated",
            "schedule_id": updated.id,
            "title": updated.title,
            "message": updated.message,
            "when": _worded(updated.next_run_at, zone, now),
            "when_iso": updated.next_run_at.isoformat(),
            "rrule": updated.rrule,
            "repeats": recurrence.describe(updated.rrule) if updated.rrule is not None else None,
            "echo": f"{words}.",
        }, verified=True)

    async def snooze(arguments: ReminderSnoozeArguments) -> ToolOutput:
        zone, _ = await profile()
        now = datetime.now(timezone.utc)
        history = await queue.list(owner, before=2**63 - 1, limit=1, kind="reminder",
                                   status="delivered")
        if not history:
            return ToolOutput({"outcome": "no_delivered_reminder"}, verified=False)
        last = history[0]
        due_at = now.replace(second=0, microsecond=0) + timedelta(minutes=arguments.minutes)
        job, created = await queue.create(owner, NewJob(
            kind="reminder", message=last.message, due_at=due_at,
            idempotency_key=snooze_key(owner, last.id, arguments.minutes, due_at, turn),
            origin_satellite=last.origin_satellite, origin_area=last.origin_area,
        ))
        return ToolOutput({
            "outcome": "snoozed" if created else "already_snoozed",
            "job_id": job.id,
            "message": job.message,
            "minutes": arguments.minutes,
            "due_at": _local(job.due_at, zone).isoformat(),
            "when": _worded(job.due_at, zone, now),
            "echo": f"Snoozed to {_worded(job.due_at, zone, now)}.",
        }, verified=True)

    roles = frozenset({"child", "adult"})
    return [
        Tool("reminders.create",
             "Create a reminder for the speaker at an absolute or spoken time, optionally every "
             "day, week or weekday. When the person asks for it on their calendar, or the words "
             "say calendar and they have one, it is kept as a repeating calendar event with an "
             "alarm instead. The reply says the resolved time in plain words.",
             ReminderCreateArguments, create_reminder, "write", roles, target_source="context"),
        Tool("reminders.list",
             "List the speaker's reminders and calendar reminders for today, the next seven days, "
             "the repeating ones, or all of them, with IDs for changing or cancelling them.",
             ReminderListArguments, list_reminders, "read", roles, target_source="context"),
        Tool("reminders.cancel",
             "Cancel one of the speaker's reminders or calendar reminders, named by its ID or by "
             "words from it, taking the calendar event with it when there is one. The history "
             "stays in Biflok. Use the reminder ID to request confirmation for calendar deletion.",
             ReminderCancelArguments, cancel_reminder, "write", roles, target_source="context",
             confirmation_check=deleting_calendar_reminder, confirmation_label=cancel_label),
        Tool("reminders.update",
             "Move, repeat or reword one of the speaker's reminders, named by its ID or by words "
             "from it. The reply says the new time and repetition in plain words.",
             ReminderUpdateArguments, update_reminder, "write", roles, target_source="context"),
        Tool("reminders.snooze",
             "Snooze the last reminder Biflok delivered to the speaker, ten minutes unless they "
             "said otherwise.",
             ReminderSnoozeArguments, snooze, "write", roles, target_source="context"),
    ]


class TimerStartArguments(ToolArguments):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] = "Timer"
    duration_seconds: Annotated[int, Field(ge=1, le=86400)]


class TimerListArguments(ToolArguments):
    after: Annotated[int, Field(ge=0, le=2**63 - 1)] = 0


class TimerCancelArguments(ToolArguments):
    timer_id: Annotated[int, Field(ge=1, le=2**63 - 1)]


# How long after a timer rings a question about it still means that timer.
FINISHED_TIMER_WINDOW_SECONDS = 30 * 60


def timer_tools(
    queue: TimerScheduler, *, owner: str,
    origin_satellite: str | None = None, origin_area: str | None = None, room: bool = False,
    zone: tzinfo = timezone.utc,
) -> list[Tool]:
    """A person's timers, or with ``room`` the timers of the room the voice is standing in.

    ``zone`` is the household's clock. A model reads the time in a result aloud as it stands:
    a three-hour timer set at 16:19 was said to go off at "eighteen nineteen", which was UTC
    (turn 2430).
    """
    def local(moment: datetime) -> str:
        return moment.astimezone(zone).isoformat(timespec="seconds")

    async def start(arguments: TimerStartArguments) -> ToolOutput:
        due_at = datetime.now(timezone.utc) + timedelta(seconds=arguments.duration_seconds)
        job, _ = await queue.create(owner, NewJob(
            kind="timer", message=arguments.label, due_at=due_at, idempotency_key=uuid4(),
            origin_satellite=origin_satellite, origin_area=origin_area,
        ))
        return ToolOutput({"timer_id": job.id, "due_at": local(job.due_at), "status": job.status}, verified=True)

    # A person also hears the rooms' timers; a room hears its own and every timer set at its
    # speaker, whoever set it.
    household = not owner.startswith("household:")
    room_extra = {"satellite": origin_satellite} if room and origin_satellite else {}

    async def list_pending(arguments: TimerListArguments) -> ToolOutput:
        page_size = 10
        pending = await queue.pending_timers(owner, after=arguments.after, limit=page_size + 1,
                                             household=household, **room_extra)
        output = {
            "timers": [
                {"timer_id": job.id, "label": job.message[:120], "due_at": local(job.due_at),
                 **({"room": job.origin_area} if household and job.origin_area else {})}
                for job in pending[:page_size]
            ],
            "next_after": pending[page_size - 1].id if len(pending) > page_size else None,
        }
        # "How long is left?" just after a timer rang is about that timer: say it went off
        # rather than that there is nothing.
        if not pending and arguments.after == 0:
            since = datetime.now(timezone.utc) - timedelta(seconds=FINISHED_TIMER_WINDOW_SECONDS)
            if (job := await queue.finished_timer(owner, since=since, household=household,
                                                  **room_extra)) and job.delivered_at:
                output["finished"] = {
                    "timer_id": job.id, "label": job.message[:120],
                    "duration_seconds": round((job.due_at - job.created_at).total_seconds()),
                    "went_off_at": local(job.delivered_at),
                }
        return ToolOutput(output)

    async def cancel(arguments: TimerCancelArguments) -> ToolOutput:
        try:
            job = await queue.change(owner, arguments.timer_id, kind="timer", **room_extra)
        except JobConflict:
            return ToolOutput({"outcome": "already_finished"}, verified=False)
        if job is None:
            return ToolOutput({"outcome": "timer_not_found"}, verified=False)
        return ToolOutput({"timer_id": job.id, "outcome": "cancelled"}, verified=True)

    roles = frozenset({"child", "adult"})
    whose = "this room's" if room else "the speaker's"
    # A room's timers are like the oven's: anyone standing there may use them, named or not.
    extra = {"house_control": True} if room else {}
    return [
        Tool("timers.start", f"Start a Biflok timer as one of {whose} timers. It appears in Jobs when due.",
             TimerStartArguments, start, "write", roles, target_source="context", **extra),
        Tool("timers.list", f"List {whose} pending Biflok timers, with IDs for cancelling, or the one that "
             "went off in the last half hour. Takes no arguments but an optional paging cursor.",
             TimerListArguments, list_pending, "read", roles, target_source="context", **extra),
        Tool("timers.cancel", f"Cancel one of {whose} Biflok timers by its ID from timers.list.",
             TimerCancelArguments, cancel, "write", roles, target_source="context", **extra),
    ]
