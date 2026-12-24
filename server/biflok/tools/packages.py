"""Track a parcel, list what is on its way, and stop tracking it.

C8 of the personal-assistant plan. The three tools here are the parcel group a person speaks
to: ``packages.track`` takes the number they read out or the mailbox they keep, keeps the
parcel in the ``packages`` table and creates the standing watch that reads the carrier's page
every two hours and says when the status changes; ``packages.list`` reads back what is on its
way; and ``packages.remove`` forgets a parcel and stops its watch.

Tracking from mail is the plan's end-to-end sentence, "keep an eye on the tracking for this
package in my mail": the person's own mailbox is asked for the last thirty days, newest
first, five messages at most, and each message's subject is read before its body, so a
shipping email that carries its number in the subject costs no read at all. The mailbox is
opened through :mod:`biflok.mail` for an adult only — the group is bound with the mailbox it
was given, so a child's group is handed none at all and the tool points the child at an adult
instead of at a mailbox — and the whole scan is given nine seconds, under the twelve the
executor allows this group, so a slow mail server is answered in words instead of an uncertain
write.

A parcel is tracked once: a second request for one the person already has returns the row
that is there and the watch in charge of it, and creates a watch only when none is left. The
watch itself is made through :func:`biflok.tools.watches.create_pair`, so it always has the
schedule that fires it: "Track <carrier> <number> at <url> and tell me when its status
changes", every two hours, with the public search and page tools, telling the person when the
status changes. Every write goes through the usual policy and ledger with the actor in the
context as its target, so a model may say which parcel, never whose.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from .. import mail, packages, recurrence
from ..package_store import NewPackage, Package, PackageConflict, PackageSource, PackageStore
from ..schedules import Schedule
from ..watches import Watch, WatchCondition
from .registry import Tool, ToolArguments, ToolOutput
from .scheduling import LoadProfile
from .watches import (
    ScheduleLibrary, WatchLibrary, create_pair, first_start, local_iso, remove_pair,
)

KEYWORDS = ("package", "packages", "parcel", "parcels", "tracking", "track", "delivery",
            "deliveries", "shipment", "shipments", "shipped", "courier", "track and trace",
            "postnord", "dhl", "gls", "fedex", "order", "orders", "shipping", "dispatch",
            "arriving", "expected delivery")
PACKAGE_TOOLS: tuple[str, ...] = ("web_search", "web.fetch")
CONDITION: WatchCondition = "change"
EVERY = "every 2 hours"
VOICE = "voice"
MAIL = "mail"
MAIL_DAYS = 30
MAIL_MESSAGES = 5
# The executor gives this group twelve seconds; the mail scan takes nine of them, so a slow
# server is answered in words before the write is given up on.
MAIL_BUDGET = 9
# A group bound without a mailbox at all is a child's: mail is an adult's to read.
ASK_AN_ADULT = "Ask an adult to look for the tracking number in the mail."
LIST_LIMIT = 50
WATCH_LIMIT = 50
MAX_NUMBER = 64
MAX_LABEL = 120
MAX_STATUS = 40
Number = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NUMBER)]
Carrier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LABEL)]
Status = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_STATUS)]
OpenMail = Callable[[], Awaitable[mail.MailClient | None]]


class TrackArguments(ToolArguments):
    """What to track: the number itself, or the person's own recent mail."""

    number: Number | None = Field(
        default=None, description="The tracking number, as it is written on the parcel or email",
    )
    from_mail: bool = Field(
        default=False,
        description="Look for a tracking number in the speaker's mailbox instead of naming one",
    )
    carrier: Carrier | None = Field(
        default=None, description="The carrier, when the person names it, to settle the number",
    )
    label: Label | None = Field(
        default=None, description="A name for the parcel, such as what is inside it",
    )

    @model_validator(mode="after")
    def names_one_source(self):
        if self.number is None and not self.from_mail:
            raise ValueError("Say the tracking number, or ask me to look for it in the mail")
        if self.number is not None and self.from_mail:
            raise ValueError("Name the tracking number or the mail, not both")
        return self


class ListArguments(ToolArguments):
    """Which parcels to read back: all of them, or those in one status."""

    status: Status | None = Field(
        default=None, description="Only parcels in this status, such as delivered",
    )


class RemoveArguments(ToolArguments):
    """The parcel to forget, named by its ID or by its tracking number."""

    id: Annotated[int, Field(ge=1, le=2**63 - 1)] | None = None
    number: Number | None = Field(default=None, description="The parcel's tracking number")

    @model_validator(mode="after")
    def names_one(self):
        if self.id is None and self.number is None:
            raise ValueError("Say which parcel, by id or by its tracking number")
        return self


def instruction_for(carrier: str, number: str, url: str) -> str:
    """The words a parcel's watch carries, so every run knows what page to read and why."""
    return f"Track {carrier} {number} at {url} and tell me when its status changes"


def shown(parcel: Package) -> dict:
    """One parcel as a tool answers with it."""
    return {
        "id": parcel.id,
        "carrier": parcel.carrier,
        "number": parcel.number,
        "label": parcel.label,
        "status": parcel.status,
        "last_event": parcel.last_event,
        "eta": parcel.eta.isoformat() if parcel.eta is not None else None,
        "delivered_at": parcel.delivered_at.isoformat() if parcel.delivered_at is not None else None,
        "source": parcel.source,
        "url": packages.tracking_url(parcel.carrier, parcel.number),
    }


def package_tools(
    store: PackageStore, schedules: ScheduleLibrary, watches: WatchLibrary, *, owner: str,
    mailbox: OpenMail | None = None, settings: LoadProfile | None = None,
    from_console: bool = False,
) -> list[Tool]:
    """Bind one person's parcels, mailbox and timezone to the three parcel tools.

    ``mailbox`` is asked for a client only when a number has to be found in the mail, and
    answers ``None`` for a person who connected no mailbox. ``settings`` is read at most once
    per watch, so a missing person row means UTC rather than an error.
    """

    async def profile() -> tuple[str, dict]:
        person = await settings() if settings is not None else None
        if person is None:
            return "UTC", {}
        return person.timezone or "UTC", dict(person.preferences or {})

    async def keep_watch(parcel: Package) -> tuple[Schedule, Watch, str]:
        """Create the watch that reads one parcel's carrier page every two hours."""
        zone, prefs = await profile()
        now = datetime.now(timezone.utc)
        rule = recurrence.from_phrase(EVERY, prefs)
        schedule, watch = await create_pair(
            schedules, watches, person_key=owner,
            instruction=instruction_for(parcel.carrier, parcel.number,
                                        packages.tracking_url(parcel.carrier, parcel.number)),
            rrule=rule, dtstart=first_start(rule, now, zone), timezone_name=zone,
            tools=PACKAGE_TOOLS, condition=CONDITION,
            created_by="console" if from_console else "voice", state={"package_id": parcel.id},
        )
        return schedule, watch, zone

    async def tracking_watch(parcel: Package, *, include_done: bool = False) -> Watch | None:
        legacy_instruction = instruction_for(
            parcel.carrier, parcel.number, packages.tracking_url(parcel.carrier, parcel.number),
        )
        for watch in await watches.list(owner, limit=WATCH_LIMIT):
            if watch.status == "done" and not include_done:
                continue
            if watch.state.get("package_id") == parcel.id or (
                "package_id" not in watch.state and watch.instruction == legacy_instruction
            ):
                return watch
        return None

    async def from_mail() -> packages.Match | None:
        """The first tracking number in the last thirty days of the person's mail."""
        if mailbox is None:
            raise LookupError(ASK_AN_ADULT)
        client = await mailbox()
        if client is None:
            raise LookupError(mail.MISSING)
        since = (datetime.now(timezone.utc) - timedelta(days=MAIL_DAYS)).date()
        try:
            async with asyncio.timeout(MAIL_BUDGET):
                for message in await client.search(since=since, limit=MAIL_MESSAGES):
                    subject = f"{message.get('subject', '')}\n{message.get('from', '')}"
                    found = packages.find_tracking(subject)
                    if not found:
                        body = await client.read(message["uid"])
                        found = packages.find_tracking(f"{subject}\n{body.get('text', '')}")
                    if found:
                        return found[0]
        except TimeoutError:
            raise LookupError(mail.SLOW) from None
        return None

    def unavailable(message: str) -> ToolOutput:
        return ToolOutput({"outcome": "mail_unavailable", "message": message}, verified=False)

    def not_found(arguments: RemoveArguments) -> ToolOutput:
        return ToolOutput({"outcome": "not_found", "id": arguments.id,
                           "number": arguments.number}, verified=False)

    async def already(parcel: Package) -> ToolOutput:
        """Answer a parcel this person already tracks, keeping one watch in charge of it."""
        watch = await tracking_watch(parcel)
        if watch is None:
            try:
                _, watch, _ = await keep_watch(parcel)
            except (TypeError, ValueError) as error:
                return ToolOutput({"outcome": "unusable_schedule", "reason": str(error),
                                   "package_id": parcel.id}, verified=False)
        return ToolOutput({
            "outcome": "already_tracked",
            "package": shown(parcel),
            "package_id": parcel.id,
            "watch_id": watch.id,
            "schedule_id": watch.schedule_id,
            "echo": f"I'm already tracking {parcel.carrier} {parcel.number}.",
        }, verified=True)

    async def track(arguments: TrackArguments) -> ToolOutput:
        if arguments.number is not None:
            match = packages.match_number(arguments.number, arguments.carrier)
            if match is None:
                return ToolOutput({
                    "outcome": "unrecognised_number",
                    "number": arguments.number,
                    "message": "That does not look like a tracking number. "
                               "Say which carrier has it and I'll keep an eye on it.",
                    "carriers": list(packages.CARRIERS),
                }, verified=False)
            source: PackageSource = "console" if from_console else VOICE
        else:
            try:
                match = await from_mail()
            except LookupError as error:
                return unavailable(str(error))
            if match is None:
                return ToolOutput({
                    "outcome": "no_tracking_found",
                    "days": MAIL_DAYS,
                    "message": f"No tracking number turned up in the last {MAIL_DAYS} days "
                               "of mail.",
                }, verified=False)
            source = MAIL
        existing = await store.find(owner, match.carrier, match.number)
        if existing is not None:
            return await already(existing)
        try:
            parcel = await store.create(NewPackage(
                person_key=owner, carrier=match.carrier, number=match.number,
                label=arguments.label, source=source,
            ))
        except PackageConflict:
            parcel = await store.find(owner, match.carrier, match.number)
            if parcel is None:
                raise
            return await already(parcel)
        try:
            schedule, watch, zone = await keep_watch(parcel)
        except (TypeError, ValueError) as error:
            return ToolOutput({"outcome": "unusable_schedule", "reason": str(error),
                               "package_id": parcel.id}, verified=False)
        repeats = recurrence.describe(schedule.rrule) if schedule.rrule is not None else None
        echo = f"I'll track {parcel.carrier} {parcel.number}"
        echo += f" {repeats}" if repeats is not None else ""
        echo += " and tell you when its status changes."
        return ToolOutput({
            "outcome": "tracking",
            "package": shown(parcel),
            "package_id": parcel.id,
            "watch_id": watch.id,
            "schedule_id": schedule.id,
            "rrule": schedule.rrule,
            "repeats": repeats,
            "tools": watch.tools,
            "instruction": watch.instruction,
            "next_run_at": local_iso(schedule.next_run_at, zone),
            "echo": echo,
        }, verified=True)

    async def list_packages(arguments: ListArguments) -> ToolOutput:
        listed = await store.list(
            owner, statuses=[arguments.status] if arguments.status is not None else None,
            limit=LIST_LIMIT,
        )
        return ToolOutput({
            "status": arguments.status,
            "count": len(listed),
            "packages": [shown(parcel) for parcel in listed],
        })

    async def remove(arguments: RemoveArguments) -> ToolOutput:
        parcel = (await store.get(arguments.id, person_key=owner) if arguments.id is not None
                  else await store.by_number(packages.compact(arguments.number or ""),
                                             person_key=owner))
        if parcel is None:
            return not_found(arguments)
        watch = await tracking_watch(parcel, include_done=True)
        if not await store.delete(parcel.id, person_key=owner):
            return not_found(arguments)
        stopped = watch is not None and await remove_pair(schedules, watches, watch)
        return ToolOutput({
            "outcome": "removed",
            "package_id": parcel.id,
            "carrier": parcel.carrier,
            "number": parcel.number,
            "watch_id": watch.id if stopped else None,
            "echo": f"Stopped tracking {parcel.carrier} {parcel.number}"
                    + (" and stopped its watch." if stopped else "."),
        }, verified=True)

    roles = frozenset({"adult", "child"})
    return [
        Tool("packages.track",
             "Keep track of a parcel: name its tracking number, or ask for the tracking "
             "number in the newest mail. Biflok keeps the parcel and checks the carrier's "
             "page every two hours to tell the speaker when its status changes.",
             TrackArguments, track, "write", roles, target_source="context", keywords=KEYWORDS),
        Tool("packages.list",
             "List the parcels the speaker is waiting for, with each one's carrier, tracking "
             "number, label, status, last event and expected day.",
             ListArguments, list_packages, "read", roles, target_source="context",
             keywords=KEYWORDS),
        Tool("packages.remove",
             "Stop tracking a parcel, named by its ID or by its tracking number, and stop the "
             "watch that was checking it.",
             RemoveArguments, remove, "write", roles, target_source="context", keywords=KEYWORDS),
    ]
