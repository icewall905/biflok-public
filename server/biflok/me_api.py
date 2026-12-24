"""A signed-in person's own pages, served from people_api under /admin/api/me.

Every route resolves the caller's person once, through identity.console_account, and
then reuses the administrator handlers so one set of rules covers both callers. An
administrator may name another person with ``?person=``; anybody else asking for
another key is refused rather than quietly served their own data.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import (
    assistants, caldav, chat_history, conversation, db, identity, locations, overview, packages, people_api,
    persisted_keys, phone_feed, recurrence, timeparse,
)
from .admin import User
from .colony import policy as colony_policy
from .jobs import JobQueue, NewJob
from .memory import NewMemory
from .package_store import Package, PackageChange, PackageStore
from .schedules import NewSchedule, Schedule, ScheduleChange, ScheduleStore
from .tools.calendar import AgendaArguments, Range as AgendaRange, calendar_tools, shared_agenda
from .tools.scheduling import CALENDAR_KINDS, TITLE_CHARS, edit_calendar_alarm, rule_of
from .tools.packages import RemoveArguments, TrackArguments, package_tools
from .tools.watches import (
    MAX_WATCH_TOOLS, change_status, create_pair, due_now, first_start, remove_pair,
)
from .watch_templates import default_condition, default_rule, default_tools, pick
from .watches import Watch, WatchChange, WatchCondition, WatchStatus, WatchStore

router = APIRouter(prefix="/admin/api/me")
Person = Annotated[str, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$", max_length=64)]
JobID = Annotated[int, Path(ge=1, le=2**63 - 1)]
ScheduleID = Annotated[int, Path(ge=1, le=2**63 - 1)]
WatchID = Annotated[int, Path(ge=1, le=2**63 - 1)]
PackageID = Annotated[int, Path(ge=1, le=2**63 - 1)]
Instruction = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
MatchHint = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
ToolName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
WhenText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
RepeatText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
AreaID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
TrackNumber = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
ParcelLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
ParcelStatus = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
ParcelCarrier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Channel = Literal["phone", "speaker", "matrix", "console", "desktop"]
UNLINKED = "This account is not linked to a person yet. Ask an administrator to link your account."
NOT_YOURS = "You can only see your own pages."
NO_TRACKING_NUMBER = "That does not look like a tracking number. Name the carrier that has it."
# A standing task may be pointed at the research tools and at whatever this deployment's
# own tool sources expose, and no further than eight of them.
BASE_WATCH_TOOLS = frozenset({"web_search", "web.fetch", "hf.search_models"})
# What a person may change about themselves; the rest stays with an administrator.
SELF_EDIT = ("kind", "birthday", "enabled")
logger = logging.getLogger("biflok.me")
# The one line a skipped shadow observation leaves: no person, event, question, error or
# setting is named, because the research request itself already succeeded.
SHADOW_WARNING = "A colony shadow observation was not recorded"


async def person_for(request: Request, user: dict, person: str | None) -> str:
    """Say which person this request acts for, or refuse it."""
    principal = await identity.console_account(request.app.state, user["username"])
    own = principal.person_key if principal is not None else None
    if person is None:
        if own is None:
            raise HTTPException(404, UNLINKED)
        return own
    if user["role"] != "admin":
        if own is None:
            raise HTTPException(404, UNLINKED)
        if person != own:
            raise HTTPException(403, NOT_YOURS)
        return own
    async with request.app.state.db.connect() as connection:
        if not await connection.scalar(text("SELECT 1 FROM people WHERE key = :key"), {"key": person}):
            raise HTTPException(404, "Person not found")
    return person


async def person_context(request: Request, key: str) -> tuple[str, dict]:
    """Read the timezone and preferences the parser needs, once per request."""
    settings = await identity.person_settings(request.app.state, key)
    if settings is None:
        raise HTTPException(404, "Person not found")
    return settings.timezone or "UTC", dict(settings.preferences or {})


def parsed_when(value: str, zone: str, now: datetime, prefs: dict) -> timeparse.When:
    try:
        return timeparse.resolve_when(value, zone, now, prefs)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


def parsed_rule(value: str, prefs: dict) -> str:
    try:
        return rule_of(value, prefs)
    except ValueError:
        raise HTTPException(422, f"I could not tell how often {value!r} repeats") from None


def represent(schedule: Schedule, zone: str, now: datetime) -> dict:
    """Show a schedule with its next firing in the person's own timezone and words."""
    local = schedule.next_run_at.astimezone(ZoneInfo(zone))
    repeats = recurrence.describe(schedule.rrule) if schedule.rrule is not None else None
    when = timeparse.resolve_when(local.isoformat(), zone, now).echo
    echo = f"{schedule.title} is due {when}"
    return {
        "id": schedule.id,
        "kind": schedule.kind,
        "calendar_managed": schedule.kind == "calendar_alarm" and schedule.external_uid is not None,
        "title": schedule.title,
        "message": schedule.message,
        "rrule": schedule.rrule,
        "repeats": repeats,
        "dtstart": schedule.dtstart.astimezone(ZoneInfo(schedule.timezone)).isoformat(),
        "timezone": schedule.timezone,
        "next_run_at": local.isoformat(),
        "until": (schedule.until.astimezone(ZoneInfo(zone)).isoformat()
                  if schedule.until is not None else None),
        "channel": schedule.channel,
        "area_id": schedule.area_id,
        "enabled": schedule.enabled,
        "paused_until": (schedule.paused_until.astimezone(ZoneInfo(zone)).isoformat()
                         if schedule.paused_until is not None else None),
        "created_by": schedule.created_by,
        "created_at": schedule.created_at.isoformat(),
        "updated_at": schedule.updated_at.isoformat(),
        "echo": f"{echo}, repeating {repeats}." if repeats else f"{echo}.",
    }


class ScheduleDraft(BaseModel):
    """The fields a person may set on one of their own schedules."""

    model_config = ConfigDict(extra="forbid")

    message: Message | None = None
    when: WhenText | None = None
    title: Title | None = None
    repeat: RepeatText | None = None
    channel: Channel | None = None
    area_id: AreaID | None = None

    @field_validator("channel", mode="before")
    @classmethod
    def blank_channel_is_no_channel(cls, value):
        word = "" if value is None else str(value).strip().lower()
        return word or None


class NewPersonSchedule(ScheduleDraft):
    message: Message
    when: WhenText


class ChangePersonSchedule(ScheduleDraft):
    enabled: bool | None = None


class Pause(BaseModel):
    model_config = ConfigDict(extra="forbid")
    until: AwareDatetime | None = None


class NewPersonWatch(BaseModel):
    """A standing task of the person's own: what to check, how often, and with which tools."""

    model_config = ConfigDict(extra="forbid")

    instruction: Instruction
    every: RepeatText | None = None
    until: WhenText | None = None
    tools: list[ToolName] | None = Field(default=None, max_length=MAX_WATCH_TOOLS)
    condition: WatchCondition | None = None
    match_hint: MatchHint | None = None


class NewPersonPackage(BaseModel):
    """A parcel to start tracking: its number, and the carrier when the person names one."""

    model_config = ConfigDict(extra="forbid")

    number: TrackNumber
    carrier: ParcelCarrier | None = None
    label: ParcelLabel | None = None


class ChangePersonPackage(BaseModel):
    """What a person may change about a parcel they are tracking."""

    model_config = ConfigDict(extra="forbid")

    label: ParcelLabel | None = None
    status: ParcelStatus | None = None


class ChangePersonWatch(BaseModel):
    """What a person may change about a standing task they already have."""

    model_config = ConfigDict(extra="forbid")

    instruction: Instruction | None = None
    tools: list[ToolName] | None = Field(default=None, max_length=MAX_WATCH_TOOLS)
    condition: WatchCondition | None = None
    match_hint: MatchHint | None = None
    status: WatchStatus | None = None


def known_watch_tools(request: Request) -> frozenset[str]:
    """The tool ids a standing task may name: the research ones and this deployment's own."""
    configured = getattr(request.app.state, "configured_tools", None) or []
    return BASE_WATCH_TOOLS | {tool.id for tool in configured}


def checked_watch_tools(request: Request, tools: list[str]) -> list[str]:
    """Keep the tools in the order they were named, refuse an unknown name, and drop repeats."""
    ordered = list(dict.fromkeys(tools))
    unknown = sorted(set(ordered) - known_watch_tools(request))
    if unknown:
        raise HTTPException(422, f"Biflok has no tool called {unknown[0]!r}.")
    return ordered


async def schedule_of(request: Request, watch: Watch) -> Schedule | None:
    """The schedule in charge of a watch, read as the person who owns it."""
    if watch.schedule_id is None:
        return None
    return await ScheduleStore(request.app.state.db).get(
        watch.schedule_id, person_key=watch.person_key,
    )


def represent_package(parcel: Package, zone: str) -> dict:
    """Show one parcel, with its expected and delivered times at the person's offset."""
    local = ZoneInfo(zone)
    return {
        "id": parcel.id,
        "carrier": parcel.carrier,
        "number": parcel.number,
        "label": parcel.label,
        "status": parcel.status,
        "last_event": parcel.last_event,
        "eta": (parcel.eta.astimezone(local).isoformat()
                if parcel.eta is not None else None),
        "delivered_at": (parcel.delivered_at.astimezone(local).isoformat()
                         if parcel.delivered_at is not None else None),
        "source": parcel.source,
        "created_at": parcel.created_at.isoformat(),
        "url": packages.tracking_url(parcel.carrier, parcel.number),
    }


def represent_watch(watch: Watch, schedule: Schedule | None, zone: str, now: datetime) -> dict:
    """Show a watch with the firing of the schedule in charge of it, in the person's time."""
    local = ZoneInfo(zone)
    repeats = (recurrence.describe(schedule.rrule)
               if schedule is not None and schedule.rrule is not None else None)
    return {
        "id": watch.id,
        "title": watch.title,
        "instruction": watch.instruction,
        "status": watch.status,
        "condition": watch.condition,
        "tools": watch.tools,
        "match_hint": watch.match_hint,
        "runs": watch.runs,
        "last_run_at": (watch.last_run_at.astimezone(local).isoformat()
                        if watch.last_run_at is not None else None),
        "last_result": watch.last_result,
        "schedule_id": watch.schedule_id,
        "rrule": schedule.rrule if schedule is not None else None,
        "repeats": repeats,
        "next_run_at": (schedule.next_run_at.astimezone(local).isoformat()
                        if schedule is not None else None),
        "enabled": schedule.enabled if schedule is not None else None,
        "until": (schedule.until.astimezone(local).isoformat()
                  if schedule is not None and schedule.until is not None else None),
        "created_at": watch.created_at.isoformat(),
        "updated_at": watch.updated_at.isoformat(),
    }


@router.get("/profile")
async def get_profile(request: Request, user: User, person: Person | None = None) -> dict:
    key = await person_for(request, user, person)
    async with request.app.state.db.connect() as connection:
        return await people_api.profile(connection, key)


@router.put("/profile")
async def put_profile(
    data: people_api.UpdateProfile, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    if user["role"] != "admin":
        async with request.app.state.db.connect() as connection:
            current = await people_api.profile(connection, key)
        if any(getattr(data, field) != current[field] for field in SELF_EDIT):
            raise HTTPException(403, "Ask an administrator to change these parts of your profile.")
    return await people_api.update_person(key, data, request, user)


@router.get("/preferences")
async def get_preferences(request: Request, user: User, person: Person | None = None) -> dict:
    return await people_api.get_preferences(await person_for(request, user, person), request, user)


@router.put("/preferences")
async def put_preferences(
    data: people_api.PreferenceUpdate, request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.put_preferences(await person_for(request, user, person), data, request, user)


class AssistantPick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)]
    conversation_id: Annotated[str, StringConstraints(max_length=255)] | None = None
    history: list[conversation.HistoryMessage] = Field(default_factory=list, max_length=40)
    # Pictures attached in the console, as base64 data: URLs (checked again by the turn).
    images: list[Annotated[str, StringConstraints(max_length=8 * 1024 * 1024)]] = Field(
        default_factory=list, max_length=4)


@router.get("/assistant")
async def get_assistant(request: Request, user: User, person: Person | None = None) -> dict:
    """The assistant this person hears, and the ones they may pick instead."""
    key = await person_for(request, user, person)
    engine = request.app.state.db
    config = await db.active_config(engine)
    return {
        "choice": await assistants.chosen(engine, key),
        "options": await assistants.available_assistants(engine, config.get("assistant_name") or "Biflok"),
    }


@router.put("/assistant")
async def put_assistant(
    data: AssistantPick, request: Request, user: User, person: Person | None = None,
) -> dict:
    """Keep the assistant this person wants to hear; their own preferences still come first."""
    key = await person_for(request, user, person)
    choice = data.choice
    if choice != assistants.DEFAULT_ASSISTANT and await assistants.describe(request.app.state.db, choice) is None:
        raise HTTPException(404, "Assistant profile not found")
    await assistants.choose(request.app.state.db, key, choice)
    return {"choice": choice}


@router.post("/chat")
async def chat(data: ChatMessage, request: Request, user: User):
    """One chat turn for the signed-in person, through the pipeline Home Assistant reaches.

    The caller's own person decides the memories, the preferences and the assistant; the
    turn is a console turn, so it is traced and it never borrows another person's context.
    """
    principal = await identity.console_account(request.app.state, user["username"])
    if principal is None:
        raise HTTPException(404, UNLINKED)
    try:
        turn = conversation.Turn(text=data.text, conversation_id=data.conversation_id, history=data.history,
                                 images=data.images)
    except ValidationError as error:
        raise HTTPException(422, "A picture must be a JPEG, PNG, WebP or GIF under 5 MB.") from error
    turn._principal = principal
    allow_control = principal.kind == "adult" and principal.allows("device_writes")
    state = request.app.state
    if conversation.wants_stream(request):
        return StreamingResponse(
            overview.counted(state, await conversation.stream_turn(
                turn, request, source="console", allow_home_control=allow_control)),
            media_type="text/event-stream", headers={"X-Accel-Buffering": "no"},
        )
    async with overview.tracking(state):
        reply, trace_id = await conversation.run_turn(turn, request, "console", allow_home_control=allow_control)
    return {"reply": reply, "trace_id": trace_id}


@router.get("/chat/history")
async def get_chat_history(
    request: Request, user: User,
    limit: Annotated[int, Query(ge=1, le=chat_history.MAX_LIMIT)] = chat_history.DEFAULT_LIMIT,
    before: Annotated[int | None, Query(ge=1)] = None,
    since: AwareDatetime | None = None,
) -> dict:
    """The signed-in person's own thread: typed and recognised voice turns, oldest first."""
    principal = await identity.console_account(request.app.state, user["username"])
    if principal is None or not principal.person_key:
        raise HTTPException(404, UNLINKED)
    return await chat_history.recent(request.app.state.db, principal.person_key,
                                     limit=limit, before=before, since=since)


@router.get("/memories")
async def get_memories(
    request: Request, user: User, person: Person | None = None,
    status: Literal["active", "pending", "rejected", "forgotten"] | None = None,
    query: Annotated[str, StringConstraints(max_length=128)] = "",
) -> list[dict]:
    return await people_api.get_memories(await person_for(request, user, person), request, user,
                                         status, query)


@router.post("/memories", status_code=201)
async def add_memory(
    data: NewMemory, request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.add_person_memory(await person_for(request, user, person), data, request, user)


@router.put("/memories")
async def edit_memory(
    data: people_api.MemoryEdit, request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.edit_person_memory(await person_for(request, user, person), data, request, user)


@router.post("/memories/{action}")
async def change_memory(
    action: Literal["approve", "reject", "forget", "restore"], data: people_api.MemoryChange,
    request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.change_memory(await person_for(request, user, person), action, data,
                                          request, user)


@router.get("/rules")
async def get_rules(
    request: Request, user: User, person: Person | None = None,
    kind: people_api.RuleKind | None = None, status: people_api.RuleStatus | None = None,
) -> list[dict]:
    """The rules this person told Biflok to keep, newest first."""
    key = await person_for(request, user, person)
    return await people_api.get_rules(key, request, user, kind, status)


@router.post("/rules", status_code=201)
async def add_rule(
    data: people_api.NewPersonRule, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    return await people_api.add_person_rule(key, data, request, user)


@router.put("/rules/{rule_id}")
async def edit_rule(
    rule_id: people_api.PersonRuleID, data: people_api.RuleChange, request: Request, user: User,
    person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    return await people_api.edit_person_rule(key, rule_id, data, request, user)


@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(
    rule_id: people_api.PersonRuleID, request: Request, user: User, person: Person | None = None,
) -> None:
    key = await person_for(request, user, person)
    await people_api.delete_person_rule(key, rule_id, request, user)


@router.get("/channels")
async def get_channels(request: Request, user: User, person: Person | None = None) -> dict:
    return await people_api.get_channels(await person_for(request, user, person), request, user)


@router.get("/channels/plan")
async def get_channels_plan(request: Request, user: User, person: Person | None = None) -> dict:
    """Where this person's reminders would go, as the delivery code itself sees it."""
    return await people_api.get_channels_plan(await person_for(request, user, person), request, user)


@router.put("/channels")
async def put_channels(
    data: people_api.Channels, request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.put_channels(await person_for(request, user, person), data, request, user)


@router.post("/channels/test")
async def test_channel(
    data: people_api.ChannelTest, request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.test_person_channel(await person_for(request, user, person), data,
                                                request, user)


@router.get("/activity")
async def activity(request: Request, user: User, person: Person | None = None) -> list[dict]:
    return await people_api.person_activity(await person_for(request, user, person), request, user)


@router.get("/history")
async def history(request: Request, user: User, before: AwareDatetime | None = None,
                  limit: Annotated[int, Query(ge=1, le=200)] = 50,
                  person: Person | None = None) -> list[dict]:
    """This person's own conversations with their assistant, newest first."""
    key = await person_for(request, user, person)
    async with request.app.state.db.connect() as connection:
        return await people_api.timeline(connection, key, before=before, limit=limit,
                                         thread=f"p:{key}:")


@router.get("/calendar")
async def agenda(request: Request, user: User, range: AgendaRange = "today",
                 person: Person | None = None) -> dict:
    key = await person_for(request, user, person)
    state = request.app.state
    tool, *_ = calendar_tools(
        caldav.calendar_for(state.db, state.secret_box, key), owner=key,
        settings=lambda: identity.person_settings(state, key),
        fallback=shared_agenda(state),
    )
    return (await tool.handler(AgendaArguments(range=range))).data


AccountID = Annotated[int, Path(ge=1, le=2**63 - 1)]


@router.get("/accounts")
async def get_accounts(request: Request, user: User, person: Person | None = None) -> list[dict]:
    """The services this person connected, without any secret."""
    return await people_api.get_accounts(await person_for(request, user, person), request, user)


@router.post("/accounts", status_code=201)
async def add_account(
    data: people_api.AccountDraft, request: Request, user: User, person: Person | None = None,
) -> dict:
    """Connect one account of this person's; its secret is sealed and never echoed."""
    return await people_api.add_account(await person_for(request, user, person), data, request, user)


@router.put("/accounts/{account_id}")
async def update_account(
    account_id: AccountID, data: people_api.AccountChange, request: Request, user: User,
    person: Person | None = None,
) -> dict:
    return await people_api.update_account(await person_for(request, user, person), account_id,
                                           data, request, user)


@router.delete("/accounts/{account_id}", status_code=204)
async def delete_account(
    account_id: AccountID, request: Request, user: User, person: Person | None = None,
) -> None:
    await people_api.delete_account(await person_for(request, user, person), account_id,
                                    request, user)


@router.post("/accounts/{account_id}/test")
async def test_account(
    account_id: AccountID, request: Request, user: User, person: Person | None = None,
) -> dict:
    return await people_api.test_account(await person_for(request, user, person), account_id,
                                         request, user)


def planner_snooze_key(owner: str, job_id: int) -> UUID:
    # One new occurrence per delivered reminder, including retries from a different browser.
    return uuid5(NAMESPACE_URL, f"{persisted_keys.PLANNER_SNOOZE}{owner}:{job_id}")


@router.get("/jobs")
async def jobs(request: Request, user: User, person: Person | None = None, history: bool = False) -> list[dict]:
    key = await person_for(request, user, person)
    rows = await people_api.get_person_jobs(key, request, user, history=history)
    if not history:
        return rows
    reminders = {planner_snooze_key(key, row["id"]): row for row in rows
                 if row["kind"] == "reminder" and row["status"] == "delivered"}
    if reminders:
        async with request.app.state.db.connect() as connection:
            occurrences = (await connection.execute(text("""
                SELECT idempotency_key, due_at, status FROM jobs
                WHERE person_key = :person AND idempotency_key = ANY(CAST(:keys AS uuid[]))
            """), {"person": key, "keys": list(reminders)})).mappings()
            for occurrence in occurrences:
                row = reminders[occurrence["idempotency_key"]]
                row["snoozed_due_at"] = occurrence["due_at"]
                row["snoozed_status"] = occurrence["status"]
    return rows


@router.post("/jobs/{job_id}/acknowledge")
async def acknowledge_job(job_id: JobID, request: Request, user: User, person: Person | None = None) -> dict:
    key = await person_for(request, user, person)
    async with request.app.state.db.begin() as connection:
        acknowledged_at = await connection.scalar(text("""
            UPDATE jobs SET acknowledged_at = COALESCE(acknowledged_at, now())
            WHERE id = :id AND person_key = :person AND status = 'delivered'
              AND kind IN ('reminder', 'timer')
            RETURNING acknowledged_at
        """), {"id": job_id, "person": key})
    if acknowledged_at is None:
        raise HTTPException(404, "Delivered reminder or timer not found.")
    return {"id": job_id, "acknowledged_at": acknowledged_at}


class SnoozeReminder(BaseModel):
    minutes: Annotated[int, Field(strict=True, ge=1, le=1440)] = 10


@router.post("/jobs/{job_id}/snooze")
async def snooze_reminder(
    job_id: JobID, data: SnoozeReminder, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    engine = request.app.state.db
    idempotency_key = planner_snooze_key(key, job_id)
    async with engine.begin() as connection:
        message = await connection.scalar(text("""
            SELECT message FROM jobs
            WHERE id = :id AND person_key = :person AND kind = 'reminder' AND status = 'delivered'
            FOR UPDATE
        """), {"id": job_id, "person": key})
        if message is None:
            raise HTTPException(404, "Delivered reminder not found.")
        existing = (await connection.execute(text("""
            SELECT id, due_at, status FROM jobs WHERE owner = :person AND idempotency_key = :key
        """), {"person": key, "key": idempotency_key})).mappings().first()
        if existing is not None:
            return dict(existing)
        # A personal console action uses the person's usual delivery route.
        job, _ = await JobQueue(engine).create(key, NewJob(
            kind="reminder", message=message, due_at=datetime.now(timezone.utc) + timedelta(minutes=data.minutes),
            idempotency_key=idempotency_key,
        ), connection=connection)
        return {"id": job.id, "due_at": job.due_at, "status": job.status}


ResearchID = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
RESEARCH_COLUMNS = """
    md5(event_id) AS id, instruction, created_at, finished_at, delivery,
    CASE WHEN finished_at IS NULL THEN
        CASE WHEN reply IS NOT NULL THEN 'delivering'
             WHEN attempts > 0 THEN 'running' ELSE 'queued' END
        ELSE COALESCE(outcome, 'failed') END AS status,
    CASE WHEN homeserver <> '' THEN 'matrix'
         WHEN event_id LIKE 'voice:%' THEN 'voice' ELSE 'web' END AS source
"""


@router.get("/research")
async def list_research(request: Request, user: User, q: Annotated[str, Query(max_length=180)] = "") -> list[dict]:
    owner = await person_for(request, user, None)
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text(f"""
            SELECT {RESEARCH_COLUMNS}
            FROM matrix_research WHERE person_key=:owner
              AND (:query = '' OR strpos(lower(instruction), lower(:query)) > 0)
            ORDER BY created_at DESC, event_id DESC LIMIT 50
        """), {"owner": owner, "query": q.strip()})).mappings()
        return [dict(row) for row in rows]


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Instruction
    request_id: UUID


def web_research_event(owner: str, request_id: UUID) -> str:
    return "web:" + str(uuid5(NAMESPACE_URL, f"{persisted_keys.WEB_RESEARCH}{owner}:{request_id}"))


@router.post("/research", status_code=202)
async def submit_research(data: ResearchRequest, request: Request, user: User) -> dict:
    from . import matrix_research

    state = request.app.state
    principal = await identity.console_account(state, user["username"])
    if principal is None or principal.kind != "adult" or not principal.person_key:
        raise HTTPException(403, "Link your adult profile before starting private research.")
    owner = principal.person_key
    event_id = web_research_event(owner, data.request_id)
    if not await matrix_research.enqueue(
        state.db, event_id=event_id, person_key=owner, homeserver="", bot_user="", room_id="",
        sender=user["username"], instruction=data.question,
    ):
        raise HTTPException(429, "You have four unfinished research requests. Wait for one or cancel it.")
    async with state.db.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {RESEARCH_COLUMNS} FROM matrix_research WHERE event_id=:event AND person_key=:owner
        """), {"event": event_id, "owner": owner})).mappings().one()
    if row["instruction"] != data.question:
        raise HTTPException(409, "That request ID is already in use for a different question.")
    # The research request is queued and verified, so the response is already the one below.
    # Bound this optional metadata write without changing the research response.
    if state.settings.colony_planning and colony_policy.may_admit(principal):
        from .colony import shadow

        try:
            async with asyncio.timeout(0.05):
                await shadow.observe_research(
                    state.db, owner_key=owner, event_id=event_id,
                    retention_days=state.settings.trace_retention_days,
                )
        except (TimeoutError, SQLAlchemyError, ValueError):
            # A timeout, a refused write or a conflicting key all mean the same to the caller:
            # the research request already succeeded, so the answer does not change.
            logger.warning(SHADOW_WARNING)
    return dict(row)


def research_sources(evidence: object) -> list[dict]:
    """Show opened pages before search results, without exposing tool payloads."""
    sources: dict[str, dict] = {}
    for entry in evidence if isinstance(evidence, list) else ():
        if not isinstance(entry, dict) or not isinstance(data := entry.get("data"), dict):
            continue
        opened = entry.get("tool") in {"web.fetch", "browser.open"}
        results = data.get("results")
        for candidate in [data, *(results if isinstance(results, list) else [])]:
            if not isinstance(candidate, dict):
                continue
            url = candidate.get("final_url") or candidate.get("url")
            if not isinstance(url, str) or len(url) > 2048:
                continue
            try:
                parsed = urlsplit(url)
                if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
                    continue
            except ValueError:
                continue
            title = candidate.get("title")
            if url not in sources or (opened and not sources[url]["opened"]):
                sources[url] = {"url": url, "title": title[:300] if isinstance(title, str) and title else parsed.hostname,
                                "opened": opened}
    return sorted(sources.values(), key=lambda item: not item["opened"])[:25]


@router.get("/research/{research_id}")
async def research_result(research_id: ResearchID, request: Request, user: User) -> dict:
    owner = await person_for(request, user, None)
    async with request.app.state.db.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT {RESEARCH_COLUMNS}, reply, evidence
            FROM matrix_research WHERE person_key=:owner AND md5(event_id)=:id
        """), {"owner": owner, "id": research_id})).mappings().first()
    if row is None:
        raise HTTPException(404, "Research request not found.")
    result = dict(row)
    evidence = result.pop("evidence")
    if result["status"] in {"cancelled", "identity_revoked"}:
        result["reply"] = None
        evidence = None
    result["sources"] = research_sources(evidence)
    return result


@router.post("/research/{research_id}/cancel")
async def cancel_research(research_id: ResearchID, request: Request, user: User) -> dict:
    owner = await person_for(request, user, None)
    async with request.app.state.db.begin() as connection:
        cancelled = await connection.scalar(text("""
            UPDATE matrix_research SET finished_at=now(), lease_token=NULL, outcome='cancelled', delivery='cancelled'
            WHERE person_key=:owner AND md5(event_id)=:id
              AND finished_at IS NULL AND reply IS NULL
            RETURNING true
        """), {"owner": owner, "id": research_id})
    if not cancelled:
        raise HTTPException(409, "This research request can no longer be cancelled.")
    return {"id": research_id, "status": "cancelled"}


@router.get("/schedules")
async def list_schedules(request: Request, user: User, person: Person | None = None) -> list[dict]:
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    now = datetime.now(timezone.utc)
    return [represent(schedule, zone, now)
            for schedule in await ScheduleStore(request.app.state.db).list(
                key, kinds=(*CALENDAR_KINDS, "routine", "digest"),
            )]


async def require_reminder_schedule(store: ScheduleStore, key: str, schedule_id: int, *,
                                    allow_calendar: bool = False) -> Schedule:
    schedule = await store.get(schedule_id, person_key=key)
    if schedule is None or schedule.kind in {"watch", "automation"}:
        raise HTTPException(404, "Schedule not found")
    if not allow_calendar and schedule.kind == "calendar_alarm" and schedule.external_uid is not None:
        raise HTTPException(409, "Manage this reminder in its connected calendar.")
    return schedule


@router.post("/schedules", status_code=201)
async def create_schedule(
    data: NewPersonSchedule, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, prefs = await person_context(request, key)
    now = datetime.now(timezone.utc)
    when = parsed_when(data.when, zone, now, prefs)
    rule = parsed_rule(data.repeat, prefs) if data.repeat else None
    store = ScheduleStore(request.app.state.db)
    try:
        schedule = await store.create(NewSchedule(
            person_key=key, kind="reminder", title=data.title or data.message[:TITLE_CHARS],
            message=data.message, rrule=rule, dtstart=when.at, timezone=zone,
            channel=data.channel, area_id=data.area_id, created_by="console",
        ))
    except (TypeError, ValueError) as error:
        raise HTTPException(422, str(error)) from None
    return represent(schedule, zone, now)


@router.get("/schedules/{schedule_id}")
async def get_schedule(
    schedule_id: ScheduleID, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    schedule = await ScheduleStore(request.app.state.db).get(schedule_id, person_key=key)
    if schedule is None:
        raise HTTPException(404, "Schedule not found")
    return represent(schedule, zone, datetime.now(timezone.utc))


@router.patch("/schedules/{schedule_id}")
async def change_schedule(
    schedule_id: ScheduleID, data: ChangePersonSchedule, request: Request, user: User,
    person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, prefs = await person_context(request, key)
    now = datetime.now(timezone.utc)
    given = data.model_dump(exclude_unset=True)
    change: dict = {}
    if data.message is not None:
        change["message"] = data.message
    if data.title is not None:
        change["title"] = data.title
    if data.when is not None:
        change["dtstart"] = parsed_when(data.when, zone, now, prefs).at
        change["timezone"] = zone
    if "repeat" in given:
        change["rrule"] = parsed_rule(data.repeat, prefs) if data.repeat else None
    if "channel" in given:
        change["channel"] = data.channel
    if "area_id" in given:
        change["area_id"] = data.area_id
    if data.enabled is not None:
        change["enabled"] = data.enabled
    store = ScheduleStore(request.app.state.db)
    current = await require_reminder_schedule(store, key, schedule_id, allow_calendar=True)
    try:
        if current.kind == "calendar_alarm" and current.external_uid is not None:
            change = {
                name: value for name, value in change.items()
                if name in {"title", "message", "dtstart", "rrule", "timezone"}
            }
            if "message" in change and "title" not in change:
                change["title"] = change["message"][:TITLE_CHARS]
            state = request.app.state
            client = await caldav.calendar_for(state.db, state.secret_box, key)()
            if client is None:
                raise LookupError(caldav.MISSING)
            await edit_calendar_alarm(client, current, change)
        schedule = await store.update(schedule_id, ScheduleChange(**change), person_key=key)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    except (TypeError, ValueError) as error:
        raise HTTPException(422, str(error)) from None
    if schedule is None:
        raise HTTPException(404, "Schedule not found")
    return represent(schedule, zone, now)


@router.delete("/schedules/{schedule_id}", status_code=204)
async def delete_schedule(
    schedule_id: ScheduleID, request: Request, user: User, person: Person | None = None,
) -> None:
    key = await person_for(request, user, person)
    store = ScheduleStore(request.app.state.db)
    await require_reminder_schedule(store, key, schedule_id)
    if not await store.delete(schedule_id, person_key=key):
        raise HTTPException(404, "Schedule not found")


@router.post("/schedules/{schedule_id}/pause")
async def pause_schedule(
    schedule_id: ScheduleID, request: Request, user: User, data: Pause | None = None,
    person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    until = data.until if data is not None else None
    store = ScheduleStore(request.app.state.db)
    await require_reminder_schedule(store, key, schedule_id)
    schedule = (await store.pause(schedule_id, until, person_key=key) if until is not None
                else await store.update(schedule_id, ScheduleChange(enabled=False), person_key=key))
    if schedule is None:
        raise HTTPException(404, "Schedule not found")
    return represent(schedule, zone, datetime.now(timezone.utc))


@router.post("/schedules/{schedule_id}/resume")
async def resume_schedule(
    schedule_id: ScheduleID, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    store = ScheduleStore(request.app.state.db)
    await require_reminder_schedule(store, key, schedule_id)
    schedule = await store.update(
        schedule_id, ScheduleChange(enabled=True, paused_until=None), person_key=key,
    )
    if schedule is None:
        raise HTTPException(404, "Schedule not found")
    return represent(schedule, zone, datetime.now(timezone.utc))


@router.post("/schedules/{schedule_id}/run-now")
async def run_schedule_now(
    schedule_id: ScheduleID, request: Request, user: User, person: Person | None = None,
) -> dict:
    """Send one schedule to the inbox now, without moving its next firing."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    now = datetime.now(timezone.utc)
    schedule = await require_reminder_schedule(ScheduleStore(request.app.state.db), key, schedule_id)
    job, created = await JobQueue(request.app.state.db).create(key, NewJob(
        kind="reminder", message=schedule.message, due_at=now.replace(second=0, microsecond=0),
        # At most one test send per schedule per minute.
        idempotency_key=uuid5(NAMESPACE_URL, f"run-now:{schedule.id}:{now:%Y%m%d%H%M}"),
        schedule_id=schedule.id,
    ))
    return {
        "job": job.model_dump(mode="json"),
        "created": created,
        "schedule": represent(schedule, zone, now),
        "echo": "That reminder is in your inbox now.",
    }


@router.get("/watches")
async def get_watches(request: Request, user: User, person: Person | None = None) -> list[dict]:
    """The standing tasks this person keeps, newest first, each with when it runs next."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    now = datetime.now(timezone.utc)
    return [
        represent_watch(watch, await schedule_of(request, watch), zone, now)
        for watch in await WatchStore(request.app.state.db).list(key)
    ]


@router.post("/watches", status_code=201)
async def add_watch(
    data: NewPersonWatch, request: Request, user: User, person: Person | None = None,
) -> dict:
    """Create a standing task and the schedule that fires it, as one pair.

    The instruction picks the template, and the template picks the cadence and the tools a
    person did not name themselves. A tools list they did name is still checked against the
    research tools this deployment offers, so the mailbox a mail watch reads is the one the
    server binds for them rather than anything the console could name.
    """
    key = await person_for(request, user, person)
    zone, prefs = await person_context(request, key)
    now = datetime.now(timezone.utc)
    template = pick(data.instruction)
    rule = parsed_rule(data.every, prefs) if data.every else default_rule(template)
    until = parsed_when(data.until, zone, now, prefs).at if data.until else None
    tools = (list(default_tools(template)) if data.tools is None
             else checked_watch_tools(request, data.tools))
    try:
        schedule, watch = await create_pair(
            ScheduleStore(request.app.state.db), WatchStore(request.app.state.db),
            person_key=key, instruction=data.instruction, rrule=rule,
            dtstart=first_start(rule, now, zone), timezone_name=zone, until=until, tools=tools,
            condition=data.condition or default_condition(template), match_hint=data.match_hint,
            created_by="console",
        )
    except (TypeError, ValueError) as error:
        raise HTTPException(422, str(error)) from None
    return represent_watch(watch, schedule, zone, now)


@router.patch("/watches/{watch_id}")
async def change_watch(
    watch_id: WatchID, data: ChangePersonWatch, request: Request, user: User,
    person: Person | None = None,
) -> dict:
    """Change a standing task of this person's, keeping its schedule in step with its status."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    now = datetime.now(timezone.utc)
    store = WatchStore(request.app.state.db)
    watch = await store.get(watch_id, person_key=key)
    if watch is None:
        raise HTTPException(404, "Watch not found")
    change: dict = {}
    if data.instruction is not None:
        change.update(instruction=data.instruction, title=data.instruction[:TITLE_CHARS])
    if data.tools is not None:
        change["tools"] = checked_watch_tools(request, data.tools)
    if data.condition is not None:
        change["condition"] = data.condition
    if "match_hint" in data.model_dump(exclude_unset=True):
        change["match_hint"] = data.match_hint
    if change:
        watch = await store.update(watch_id, WatchChange(**change), person_key=key)
        if watch is None:
            raise HTTPException(404, "Watch not found")
    if data.status is not None and data.status != watch.status:
        try:
            watch = await change_status(
                ScheduleStore(request.app.state.db), store, watch, data.status,
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        if watch is None:
            raise HTTPException(404, "Watch not found")
    return represent_watch(watch, await schedule_of(request, watch), zone, now)


@router.delete("/watches/{watch_id}", status_code=204)
async def delete_watch(
    watch_id: WatchID, request: Request, user: User, person: Person | None = None,
) -> None:
    """Forget a standing task and the schedule that fired it; its runs go with it."""
    key = await person_for(request, user, person)
    store = WatchStore(request.app.state.db)
    watch = await store.get(watch_id, person_key=key)
    if watch is None or not await remove_pair(
        ScheduleStore(request.app.state.db), store, watch,
    ):
        raise HTTPException(404, "Watch not found")


@router.post("/watches/{watch_id}/run-now")
async def run_watch_now(
    watch_id: WatchID, request: Request, user: User, person: Person | None = None,
) -> dict:
    """Make the schedule in charge of a watch due now, so the worker runs it within a tick."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    now = datetime.now(timezone.utc)
    watch = await WatchStore(request.app.state.db).get(watch_id, person_key=key)
    if watch is None:
        raise HTTPException(404, "Watch not found")
    if watch.status != "active":
        raise HTTPException(409, f"Only an active watch can run now; this one is {watch.status}.")
    schedule = await due_now(ScheduleStore(request.app.state.db), watch, now=now)
    if schedule is None:
        raise HTTPException(409, "This watch has no schedule to run.")
    return {
        "watch_id": watch.id,
        "schedule_id": schedule.id,
        "next_run_at": schedule.next_run_at.astimezone(ZoneInfo(zone)).isoformat(),
        "enabled": schedule.enabled,
        "echo": f"{watch.title} runs at the next worker tick.",
    }


@router.get("/watches/{watch_id}/runs")
async def get_watch_runs(
    watch_id: WatchID, request: Request, user: User, person: Person | None = None,
) -> list[dict]:
    """Every kept run of one of this person's watches, newest first."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    store = WatchStore(request.app.state.db)
    if await store.get(watch_id, person_key=key) is None:
        raise HTTPException(404, "Watch not found")
    return [
        {
            "id": run.id,
            "started_at": run.started_at.astimezone(ZoneInfo(zone)).isoformat(),
            "duration_ms": run.duration_ms,
            "outcome": run.outcome,
            "summary": run.summary,
            "changed": run.changed,
        }
        for run in await store.history(watch_id, person_key=key)
    ]


@router.get("/packages")
async def get_packages(request: Request, user: User, person: Person | None = None) -> list[dict]:
    """The parcels this person is waiting for, newest first."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    listed = await PackageStore(request.app.state.db).list(key)
    return [represent_package(parcel, zone) for parcel in listed]


@router.get("/packages/{package_id}")
async def get_package(
    package_id: PackageID, request: Request, user: User, person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    parcel = await PackageStore(request.app.state.db).get(package_id, person_key=key)
    if parcel is None:
        raise HTTPException(404, "Package not found")
    return represent_package(parcel, zone)


@router.get("/packages/{package_id}/history")
async def get_package_history(
    package_id: PackageID, request: Request, user: User, person: Person | None = None,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
) -> dict:
    key = await person_for(request, user, person)
    page_size = 30
    rows = await PackageStore(request.app.state.db).history(package_id, person_key=key,
                                                           before=before, limit=page_size + 1)
    if rows is None:
        raise HTTPException(404, "Package not found")
    visible = rows[:page_size]
    return {"events": visible, "next_before": visible[-1].id if len(rows) > page_size else None}


@router.post("/packages", status_code=201)
async def add_package(
    data: NewPersonPackage, request: Request, response: Response, user: User,
    person: Person | None = None,
) -> dict:
    """Start tracking one parcel, keeping the row that is already there for a repeat."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    match = packages.match_number(data.number, data.carrier)
    if match is None:
        raise HTTPException(422, NO_TRACKING_NUMBER)
    store = PackageStore(request.app.state.db)
    track = console_package_tools(request, key)["packages.track"]
    result = await track.handler(TrackArguments(
        number=match.number, carrier=match.carrier, label=data.label,
    ))
    if result.data["outcome"] not in {"tracking", "already_tracked"}:
        raise HTTPException(422, result.data.get("reason", NO_TRACKING_NUMBER))
    if result.data["outcome"] == "already_tracked":
        response.status_code = 200
    parcel = await store.get(result.data["package_id"], person_key=key)
    if parcel is None:
        raise HTTPException(404, "Package not found")
    return represent_package(parcel, zone)


@router.patch("/packages/{package_id}")
async def change_package(
    package_id: PackageID, data: ChangePersonPackage, request: Request, user: User,
    person: Person | None = None,
) -> dict:
    """Change a parcel's label or status; fields left out keep their stored value."""
    key = await person_for(request, user, person)
    zone, _ = await person_context(request, key)
    store = PackageStore(request.app.state.db)
    parcel = (await store.update(package_id, PackageChange(**data.model_dump(exclude_unset=True)),
                                 person_key=key)
              if data.model_fields_set
              else await store.get(package_id, person_key=key))
    if parcel is None:
        raise HTTPException(404, "Package not found")
    return represent_package(parcel, zone)


@router.delete("/packages/{package_id}", status_code=204)
async def delete_package(
    package_id: PackageID, request: Request, user: User, person: Person | None = None,
) -> None:
    """Forget one parcel and stop its watch."""
    key = await person_for(request, user, person)
    remove = console_package_tools(request, key)["packages.remove"]
    result = await remove.handler(RemoveArguments(id=package_id))
    if result.data["outcome"] != "removed":
        raise HTTPException(404, "Package not found")


def console_package_tools(request: Request, key: str):
    state = request.app.state
    return {tool.id: tool for tool in package_tools(
        PackageStore(state.db), ScheduleStore(state.db), WatchStore(state.db), owner=key,
        settings=lambda: identity.person_settings(state, key), from_console=True,
    )}


@router.get("/parse-when")
async def parse_when(
    request: Request, user: User, text: Annotated[str, Query(min_length=1, max_length=200)],
    person: Person | None = None,
) -> dict:
    key = await person_for(request, user, person)
    zone, prefs = await person_context(request, key)
    now = datetime.now(timezone.utc)
    rule = None
    if re.match(r"\s*(every|each|daily|hourly|weekly|monthly|weekdays|weekends)\b", text, re.IGNORECASE):
        try:
            rule = recurrence.from_phrase(text, prefs)
        except ValueError:
            rule = None
    if rule is not None:
        # "every Thursday morning" is a repetition: say when it first fires and hand back the phrase.
        start = now.astimezone(ZoneInfo(zone)).replace(hour=0, minute=0, second=0, microsecond=0)
        first = recurrence.next_after(rule, start, zone, after=now)
        if first is not None:
            return {"at": first.isoformat(), "echo": f"{recurrence.describe(rule)}, first on "
                    f"{first.astimezone(ZoneInfo(zone)):%A %d %B at %H:%M}", "timezone": zone, "repeat": text}
    when = parsed_when(text, zone, now, prefs)
    return {"at": when.at.isoformat(), "echo": when.echo, "timezone": zone}


@router.get("/feed")
async def feed(
    request: Request, user: User, after: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=phone_feed.MAX_LIMIT)] = phone_feed.DEFAULT_LIMIT,
) -> dict:
    """The phone's notification feed for this person, newest first, strictly after ``after``."""
    key = await person_for(request, user, None)
    return await phone_feed.feed(request.app.state.db, key, is_admin=user["role"] == "admin",
                                 after=after, limit=limit)


@router.get("/overview")
async def overview_page(request: Request, user: User, person: Person | None = None) -> dict:
    """The Home page for this person: their greeting, their day and their own setup.

    Every card is read on its own and guarded, so a service that is down leaves its card
    empty rather than failing the page.
    """
    key = await person_for(request, user, person)
    return await overview.personal(request, key)


PersonKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$", max_length=64)]


class LocationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sharing: bool
    share_assistant: bool
    share_ha: bool
    viewers: Annotated[list[PersonKey], Field(max_length=locations.MAX_VIEWERS)]


class LocationPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
    lon: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
    accuracy_m: Annotated[float, Field(ge=0, le=100000, allow_inf_nan=False)] | None = None
    # No range in the contract; these bounds only keep a value inside a Postgres real.
    altitude_m: Annotated[float, Field(ge=-1e6, le=1e6, allow_inf_nan=False)] | None = None
    speed_mps: Annotated[float, Field(ge=0, le=1e6, allow_inf_nan=False)] | None = None
    battery_pct: Annotated[int, Field(ge=0, le=100)] | None = None
    recorded_at: AwareDatetime


async def own_person(request: Request, user: dict) -> str:
    """Location routes always act for the signed-in account's own person: no ``?person=``."""
    return await person_for(request, user, None)


@router.get("/location")
async def get_location(request: Request, user: User) -> dict:
    key = await own_person(request, user)
    return await locations.overview(request.app.state.db, request.app.state, key)


@router.put("/location/settings")
async def put_location_settings(data: LocationSettings, request: Request, user: User) -> dict:
    key = await own_person(request, user)
    try:
        await locations.save_settings(
            request.app.state.db, key, sharing=data.sharing, share_assistant=data.share_assistant,
            share_ha=data.share_ha, viewers=data.viewers,
        )
    except locations.UnknownViewers as error:
        raise HTTPException(422, "Choose viewers from the people listed: " + ", ".join(error.args[0])) from None
    return await locations.overview(request.app.state.db, request.app.state, key)


@router.post("/location", status_code=202)
async def post_location(data: LocationPoint, request: Request, user: User) -> dict:
    key = await own_person(request, user)
    if data.recorded_at > datetime.now(timezone.utc) + locations.FUTURE_SLACK:
        raise HTTPException(422, "The point is recorded more than five minutes in the future.")
    try:
        stored = await locations.store_point(request.app.state.db, key, data.model_dump())
    except locations.SharingOff:
        raise HTTPException(409, locations.SHARING_OFF) from None
    return {"stored": stored}


@router.delete("/location", status_code=204)
async def delete_location(request: Request, user: User) -> Response:
    key = await own_person(request, user)
    await locations.delete_point(request.app.state.db, key)
    return Response(status_code=204)


@router.get("/find")
async def find_people(request: Request, user: User) -> dict:
    key = await own_person(request, user)
    return await locations.find(request.app.state.db, request.app.state, key)
