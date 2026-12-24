"""Create and keep the standing tasks a person asks Biflok to carry out on its own.

A watch is one instruction ("check Hugging Face for a Qwen4 27B release") plus the tools
it may use and the schedule that fires it. The owner here is always the person the turn
was resolved to, exactly as the reminder tools bind theirs: a model may say what to watch,
never whose watch it is.

The tools and the default cadence come from the instruction with whole-word rules alone
(:mod:`biflok.watch_templates`), so a watch costs no second model call to create. A watch
about a page, a price, a parcel or something to search for checks daily at 09:00 with the
search pair a standing task has always used; a watch about mail reads the person's own
mailbox through ``mail.search`` and ``mail.read`` every fifteen minutes, because mail is
news within minutes rather than at the next morning's nine o'clock. A caller that names the
tools itself keeps exactly the list it named.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import Field, StringConstraints, model_validator

from .. import recurrence, timeparse
from ..schedules import CreatedBy, NewSchedule, Schedule
from ..watch_templates import (
    WatchTemplate, default_condition, default_rule, default_tools, pick,
)
from ..watches import NewWatch, Watch, WatchChange, WatchCondition, WatchStatus
from .registry import Tool, ToolArguments, ToolOutput
from .scheduling import TITLE_CHARS, LoadProfile, rule_of

DEFAULT_TOOLS: tuple[str, ...] = default_tools(None)
# "Daily 09:00 in the person's own timezone" is what a watch does when nobody says otherwise.
DEFAULT_RULE = default_rule(None)
LIST_LIMIT = 50
MAX_WATCH_TOOLS = 8
DEFAULT_CONDITION: WatchCondition = default_condition(None)
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Instruction = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ScheduleLibrary(Protocol):
    """The ScheduleStore calls the watch tools make."""

    async def create(self, data: NewSchedule) -> Schedule: ...

    async def get(self, schedule_id: int, *, person_key: str | None = None) -> Schedule | None: ...

    async def set_enabled(
        self, schedule_id: int, enabled: bool, *, person_key: str | None = None,
    ) -> Schedule | None: ...

    async def bring_forward(
        self, schedule_id: int, *, person_key: str | None = None, now: datetime | None = None,
    ) -> Schedule | None: ...

    async def delete(self, schedule_id: int, *, person_key: str | None = None) -> bool: ...


class WatchLibrary(Protocol):
    """The WatchStore calls the watch tools make."""

    async def create(self, data: NewWatch) -> Watch: ...

    async def get(self, watch_id: int, *, person_key: str | None = None) -> Watch | None: ...

    async def list(
        self, person_key: str, *, statuses: Sequence[WatchStatus] | None = None, limit: int = LIST_LIMIT,
    ) -> list[Watch]: ...

    async def set_status(
        self, watch_id: int, status: WatchStatus, *, person_key: str | None = None,
    ) -> Watch | None: ...

    async def delete(self, watch_id: int, *, person_key: str | None = None) -> bool: ...

    async def update(
        self, watch_id: int, change: WatchChange, *, person_key: str | None = None,
    ) -> Watch | None: ...


def tool_allowlist(instruction: str) -> list[str]:
    """Pick the tools a watch may use from its instruction, without asking a model.

    The template the words pick carries the list (:func:`biflok.watch_templates.pick`), so a
    watch about mail reads the mailbox and everything else keeps the search pair. A caller
    that passed its own tools never comes through here.
    """
    return list(default_tools(pick(instruction)))


def first_start(rule: str, now: datetime, zone: str) -> datetime:
    """The first firing of a new watch: the rule's next whole minute, never the moment itself.

    A rule names the hour and minute but not the second, so the start is taken from the
    whole minute the watch was created in: a watch made at 08:11:47 for a 09:00 rule first
    fires at 09:00:00, and one for an hourly rule at 09:11:00 rather than at 09:11:47.
    """
    following = recurrence.next_after(
        rule, now.replace(second=0, microsecond=0), zone, after=now,
    )
    if following is None:
        raise ValueError("This watch never fires")
    return following


def words_of(moment: datetime, zone: str, now: datetime) -> str:
    """Say a stored instant in the words the parser would have used for it."""
    return timeparse.resolve_when(moment.astimezone(ZoneInfo(zone)).isoformat(), zone, now).echo


def local_iso(moment: datetime, zone: str) -> str:
    """Show an instant at the person's own offset."""
    return moment.astimezone(ZoneInfo(zone)).isoformat()


async def create_pair(
    schedules: ScheduleLibrary, watches: WatchLibrary, *, person_key: str, instruction: str,
    rrule: str | None, dtstart: datetime, timezone_name: str, until: datetime | None = None,
    tools: Sequence[str] = DEFAULT_TOOLS, condition: WatchCondition = DEFAULT_CONDITION,
    match_hint: str | None = None, created_by: CreatedBy = "voice", state: dict | None = None,
) -> tuple[Schedule, Watch]:
    """Add the schedule and the watch it fires, as one thing: no schedule without a watch."""
    schedule = await schedules.create(NewSchedule(
        person_key=person_key, kind="automation", title=instruction[:TITLE_CHARS],
        message=instruction, rrule=rrule, dtstart=dtstart, timezone=timezone_name, until=until,
        created_by=created_by,
    ))
    try:
        watch = await watches.create(NewWatch(
            person_key=person_key, title=instruction[:TITLE_CHARS], instruction=instruction,
            schedule_id=schedule.id, tools=list(tools), condition=condition, match_hint=match_hint,
            state=state or {},
        ))
    except Exception:
        # A watch and its schedule are one thing, so a watch that could not be kept takes
        # its schedule with it rather than leaving a firing that runs nothing.
        await schedules.delete(schedule.id, person_key=person_key)
        raise
    return schedule, watch


async def change_status(
    schedules: ScheduleLibrary, watches: WatchLibrary, watch: Watch, status: WatchStatus,
) -> Watch | None:
    """Set a watch's status and keep the schedule in charge of it in step.

    Only an active watch has a schedule that fires; a paused or finished one keeps its
    schedule switched off, so nothing runs it behind the person's back.
    """
    changed = await watches.set_status(watch.id, status, person_key=watch.person_key)
    if changed is None:
        return None
    if watch.schedule_id is not None:
        await schedules.set_enabled(
            watch.schedule_id, status == "active", person_key=watch.person_key,
        )
    return changed


async def remove_pair(
    schedules: ScheduleLibrary, watches: WatchLibrary, watch: Watch,
) -> bool:
    """Delete a watch and the schedule in charge of it; its runs go with the watch."""
    deleted = await watches.delete(watch.id, person_key=watch.person_key)
    if deleted and watch.schedule_id is not None:
        await schedules.delete(watch.schedule_id, person_key=watch.person_key)
    return deleted


async def due_now(
    schedules: ScheduleLibrary, watch: Watch, *, now: datetime | None = None,
) -> Schedule | None:
    """Make the schedule in charge of a watch due now, so the worker picks the watch up."""
    if watch.schedule_id is None:
        return None
    return await schedules.bring_forward(watch.schedule_id, person_key=watch.person_key, now=now)


def _parseable_when(value: str) -> None:
    try:
        timeparse.resolve_when(value)
    except ValueError as error:
        raise ValueError(str(error)) from error


def _parseable_every(value: str) -> None:
    try:
        recurrence.next_after(rule_of(value), datetime.now(timezone.utc))
    except (TypeError, ValueError) as error:
        raise ValueError(f"I could not tell how often {value!r} repeats") from error


class WatchCreateArguments(ToolArguments):
    """A standing task, in the person's own words, with how often it should run."""

    instruction: Instruction
    every: Text | None = None
    until: Text | None = None

    @model_validator(mode="after")
    def parseable(self):
        if self.every is not None:
            _parseable_every(self.every)
        if self.until is not None:
            _parseable_when(self.until)
        return self


class WatchListArguments(ToolArguments):
    status: Literal["active", "paused", "done", "failed"] | None = None


class WatchSelectArguments(ToolArguments):
    """Pick one of the speaker's watches by its ID or by words from it."""

    id: Annotated[int, Field(ge=1, le=2**63 - 1)] | None = None
    match: Text | None = None

    @model_validator(mode="after")
    def names_one(self):
        if self.id is None and self.match is None:
            raise ValueError("Say which watch, by id or by words from it")
        return self


class WatchUpdateArguments(WatchSelectArguments):
    """Change what a standing task says, how often it runs or when it counts as news."""

    instruction: Instruction | None = None
    every: Text | None = None
    until: Text | None = None
    tools: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] | None = Field(
        default=None, max_length=MAX_WATCH_TOOLS,
    )
    condition: WatchCondition | None = None
    match_hint: Text | None = None

    @model_validator(mode="after")
    def parseable(self):
        if self.every is not None:
            _parseable_every(self.every)
        if self.until is not None:
            _parseable_when(self.until)
        if not (self.model_fields_set - {"id", "match"}):
            raise ValueError("Say what to change about the watch")
        return self


class WatchPauseArguments(WatchSelectArguments):
    """The same selection; kept apart so the tool schema is named for pausing."""


class WatchCancelArguments(WatchSelectArguments):
    """The same selection; kept apart so the tool schema is named for cancelling."""


class WatchRunNowArguments(WatchSelectArguments):
    """The same selection; kept apart so the tool schema is named for running now."""


def watch_tools(
    schedules: ScheduleLibrary, watches: WatchLibrary, *, owner: str,
    settings: LoadProfile | None = None,
) -> list[Tool]:
    """Bind the speaker's identity, timezone and preferences to every watch tool.

    ``settings`` is read at most once per call, so a missing person row means UTC and no
    preferences rather than an error.
    """

    async def profile() -> tuple[str, dict[str, Any]]:
        person = await settings() if settings is not None else None
        if person is None:
            return "UTC", {}
        return person.timezone or "UTC", dict(person.preferences or {})

    async def choose(id: int | None, match: str | None) -> Watch | ToolOutput:
        """Return the one watch meant, or the reply that says why there is none."""
        if id is not None:
            found = await watches.get(id, person_key=owner)
            if found is None:
                return ToolOutput({"outcome": "not_found", "id": id}, verified=False)
            return found
        text = (match or "").casefold()
        candidates = [
            watch for watch in await watches.list(owner, limit=LIST_LIMIT)
            if watch.status != "done" and (text in watch.title.casefold()
                                           or text in watch.instruction.casefold())
        ]
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            return ToolOutput({"outcome": "not_found", "match": match}, verified=False)
        return ToolOutput({
            "outcome": "ambiguous",
            "match": match,
            "candidates": [
                {"watch_id": watch.id, "title": watch.title, "status": watch.status}
                for watch in candidates
            ],
        }, verified=False)

    async def create(arguments: WatchCreateArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        # The words decide the family, and the family decides the cadence and the tools when
        # the person named neither: their own "every" always wins over what a template says.
        template: WatchTemplate | None = pick(arguments.instruction)
        rule = (rule_of(arguments.every, prefs) if arguments.every is not None
                else default_rule(template))
        until = (timeparse.resolve_when(arguments.until, zone, now, prefs).at
                 if arguments.until is not None else None)
        try:
            schedule, watch = await create_pair(
                schedules, watches, person_key=owner, instruction=arguments.instruction,
                rrule=rule, dtstart=first_start(rule, now, zone), timezone_name=zone, until=until,
                tools=default_tools(template), condition=default_condition(template),
                created_by="voice",
            )
        except (TypeError, ValueError) as error:
            return ToolOutput({"outcome": "unusable_schedule", "reason": str(error)}, verified=False)
        repeats = recurrence.describe(schedule.rrule) if schedule.rrule is not None else None
        when = words_of(schedule.next_run_at, zone, now)
        return ToolOutput({
            "outcome": "created",
            "watch_id": watch.id,
            "schedule_id": schedule.id,
            "title": watch.title,
            "instruction": watch.instruction,
            "status": watch.status,
            "condition": watch.condition,
            "tools": watch.tools,
            "rrule": schedule.rrule,
            "repeats": repeats,
            "until": (local_iso(schedule.until, zone)
                      if schedule.until is not None else None),
            "next_run_at": local_iso(schedule.next_run_at, zone),
            "when": when,
            "echo": f"I'll check {repeats or 'when you ask'}, first {when}.",
        }, verified=True)

    async def list_watches(arguments: WatchListArguments) -> ToolOutput:
        zone, _ = await profile()
        listed = []
        for watch in await watches.list(
            owner, statuses=[arguments.status] if arguments.status is not None else None,
            limit=LIST_LIMIT,
        ):
            schedule = (await schedules.get(watch.schedule_id, person_key=owner)
                        if watch.schedule_id is not None else None)
            listed.append({
                "id": watch.id,
                "title": watch.title,
                "instruction": watch.instruction,
                "status": watch.status,
                "next_run_at": (local_iso(schedule.next_run_at, zone)
                                if schedule is not None else None),
                "enabled": schedule.enabled if schedule is not None else None,
                "last_run_at": (local_iso(watch.last_run_at, zone)
                                if watch.last_run_at is not None else None),
                "last_result": watch.last_result,
                "runs": watch.runs,
            })
        return ToolOutput({"status": arguments.status, "count": len(listed), "watches": listed})

    async def update_watch(arguments: WatchUpdateArguments) -> ToolOutput:
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        chosen = await choose(arguments.id, arguments.match)
        if isinstance(chosen, ToolOutput):
            return chosen
        if chosen.status == "done":
            return ToolOutput({"outcome": "already_finished", "watch_id": chosen.id},
                              verified=False)
        change: dict[str, Any] = {}
        if arguments.instruction is not None:
            change["instruction"] = arguments.instruction
            change["title"] = arguments.instruction[:TITLE_CHARS]
        if "every" in arguments.model_fields_set:
            if arguments.every is None:
                change["rrule"] = None
            else:
                try:
                    change["rrule"] = rule_of(arguments.every, prefs)
                except (TypeError, ValueError) as error:
                    return ToolOutput({"outcome": "unusable_schedule", "reason": str(error)},
                                      verified=False)
        if "until" in arguments.model_fields_set:
            if arguments.until is None:
                change["until"] = None
            else:
                try:
                    change["until"] = timeparse.resolve_when(
                        arguments.until, zone, now, prefs,
                    ).at
                except ValueError as error:
                    return ToolOutput({"outcome": "unusable_schedule", "reason": str(error)},
                                      verified=False)
        if arguments.tools is not None:
            change["tools"] = list(dict.fromkeys(arguments.tools))
        if arguments.condition is not None:
            change["condition"] = arguments.condition
        if "match_hint" in arguments.model_fields_set:
            change["match_hint"] = arguments.match_hint
        try:
            updated = await watches.update(
                chosen.id, WatchChange(**change), person_key=owner,
            )
        except (TypeError, ValueError) as error:
            return ToolOutput({"outcome": "unusable_watch", "reason": str(error)},
                              verified=False)
        if updated is None:
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        schedule = (await schedules.get(updated.schedule_id, person_key=owner)
                    if updated.schedule_id is not None else None)
        return ToolOutput({
            "outcome": "updated",
            "watch_id": updated.id,
            "schedule_id": updated.schedule_id,
            "title": updated.title,
            "instruction": updated.instruction,
            "status": updated.status,
            "condition": updated.condition,
            "tools": updated.tools,
            "match_hint": updated.match_hint,
            "trigger": updated.trigger,
            "next_run_at": (local_iso(schedule.next_run_at, zone)
                            if schedule is not None else None),
            "enabled": schedule.enabled if schedule is not None else None,
            "echo": f"Updated {updated.title}.",
        }, verified=True)

    async def pause(arguments: WatchPauseArguments) -> ToolOutput:
        chosen = await choose(arguments.id, arguments.match)
        if isinstance(chosen, ToolOutput):
            return chosen
        if chosen.status == "done":
            return ToolOutput({"outcome": "already_finished", "watch_id": chosen.id},
                              verified=False)
        paused = await change_status(schedules, watches, chosen, "paused")
        if paused is None:
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        return ToolOutput({
            "outcome": "paused",
            "watch_id": paused.id,
            "title": paused.title,
            "status": paused.status,
            "echo": f"Paused {paused.title}. Say the word when you want it back on.",
        }, verified=True)

    async def cancel(arguments: WatchCancelArguments) -> ToolOutput:
        chosen = await choose(arguments.id, arguments.match)
        if isinstance(chosen, ToolOutput):
            return chosen
        if chosen.status == "done":
            return ToolOutput({"outcome": "already_finished", "watch_id": chosen.id},
                              verified=False)
        cancelled = await change_status(schedules, watches, chosen, "done")
        if cancelled is None:
            return ToolOutput({"outcome": "not_found", "id": chosen.id}, verified=False)
        return ToolOutput({
            "outcome": "cancelled",
            "watch_id": cancelled.id,
            "title": cancelled.title,
            "status": cancelled.status,
            "echo": f"Cancelled {cancelled.title}. Its runs stay in Biflok.",
        }, verified=True)

    async def run_now(arguments: WatchRunNowArguments) -> ToolOutput:
        zone, _ = await profile()
        now = datetime.now(timezone.utc)
        chosen = await choose(arguments.id, arguments.match)
        if isinstance(chosen, ToolOutput):
            return chosen
        if chosen.status != "active":
            return ToolOutput({"outcome": "not_active", "watch_id": chosen.id,
                               "status": chosen.status}, verified=False)
        schedule = await due_now(schedules, chosen, now=now)
        if schedule is None:
            return ToolOutput({"outcome": "no_schedule", "watch_id": chosen.id}, verified=False)
        return ToolOutput({
            "outcome": "run_now",
            "watch_id": chosen.id,
            "schedule_id": schedule.id,
            "next_run_at": local_iso(schedule.next_run_at, zone),
            "enabled": schedule.enabled,
            "echo": f"I'll run {chosen.title} now and tell you what it finds.",
        }, verified=True)

    roles = frozenset({"child", "adult"})
    return [
        Tool("watches.create",
             "Create a standing task Biflok carries out on its own: check the instruction "
             "daily at 09:00 in the speaker's timezone, or every fifteen minutes when it is "
             "about their mail, unless they say how often, and tell them once the answer "
             "changes. Every run is kept.",
             WatchCreateArguments, create, "write", roles, target_source="context"),
        Tool("watches.list",
             "List the speaker's standing tasks with when each runs next, when it last ran and "
             "what it found.",
             WatchListArguments, list_watches, "read", roles, target_source="context"),
        Tool("watches.update",
             "Change one of the speaker's standing tasks, named by its ID or by words from it: "
             "its instruction, schedule, tools, condition or match hint.",
             WatchUpdateArguments, update_watch, "write", roles, target_source="context"),
        Tool("watches.pause",
             "Pause one of the speaker's standing tasks, named by its ID or by words from it, "
             "without forgetting what it was asked to do.",
             WatchPauseArguments, pause, "write", roles, target_source="context"),
        Tool("watches.cancel",
             "Cancel one of the speaker's standing tasks for good, named by its ID or by words "
             "from it. The history of its runs stays in Biflok.",
             WatchCancelArguments, cancel, "write", roles, target_source="context"),
        Tool("watches.run_now",
             "Run one of the speaker's standing tasks now instead of waiting for its next "
             "firing, and say when the next regular one is.",
             WatchRunNowArguments, run_now, "write", roles, target_source="context"),
    ]
