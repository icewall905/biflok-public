"""The week, put together fresh from the calendars, duties, dinners and parcels.

:func:`gather` reads the sources and keeps everything, private titles included; it never leaves this
package. :meth:`Week.seen_by` is the only way out: it hides what one viewer may not see, so the
console, a message and the model are all given the same already hidden week.

Hale only suggests dinners. A dinner is ``chosen`` when a person set or accepted it in HealthHub,
or planned it in PantryNanny; a suggestion is shown as one and counts for nothing else.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .. import caldav, locale_settings
from ..health import accounts as health_accounts
from ..health.client import HealthHubClient
from ..tools import media
from ..tools.pantrynanny import MealPlan, pantry_tools
from . import duties, settings as week_settings
from .duties import DutyDay
from .settings import Sharing, WeekSettings

LOGGER = logging.getLogger("biflok.week")
SOURCE_SECONDS = 20.0
DINNER_MINUTES = 60
MAX_DAYS = 14
TITLE = 120


@dataclass(frozen=True)
class Copy:
    """One event as it stands in one adult's calendar."""

    person: str
    uid: str
    start: datetime
    end: datetime
    all_day: bool
    title: str
    hidden: bool
    transparent: bool

    @property
    def blocks(self) -> bool:
        # Calendar apps mark birthdays and holidays as busy too, so a whole day never blocks.
        return not self.all_day and not self.transparent


@dataclass(frozen=True)
class Dinner:
    chosen: str | None = None
    source: str | None = None
    suggested: tuple[str, ...] = ()
    nobody_home: bool = False

    @property
    def state(self) -> str:
        return "chosen" if self.chosen else "suggested" if self.suggested else "open"


@dataclass
class Week:
    first: date
    days: int
    zone: ZoneInfo
    people: dict[str, str]
    known: dict[str, bool]
    copies: list[Copy] = field(default_factory=list)
    duties: list[DutyDay] = field(default_factory=list)
    dinners: dict[date, Dinner] | None = None
    parcels: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def name(self, person: str | None) -> str | None:
        return self.people.get(person, person) if person else None

    def seen_by(self, viewer: str | None) -> dict:
        """What one adult may see; None is a speaker in a room, where anybody may listen."""
        groups: dict[tuple[str, datetime], list[Copy]] = {}
        for copy in self.copies:
            groups.setdefault((copy.uid, copy.start), []).append(copy)
        days = {self.first + timedelta(days=n): {"events": [], "parcels": []} for n in range(self.days)}
        for (_, _start), group in sorted(groups.items(), key=lambda item: (item[0][1], item[0][0])):
            own = next((copy for copy in group if copy.person == viewer), None)
            if own is None and all(copy.transparent for copy in group):
                continue  # Somebody else's note that takes no time is nobody's business.
            shown = own or group[0]
            open_title = own is not None or not any(copy.hidden for copy in group)
            entry = {
                "people": sorted({copy.person for copy in group}), "title": shown.title if open_title else None,
                "all_day": shown.all_day, "start": shown.start.isoformat(), "end": shown.end.isoformat(),
            }
            last = max(shown.start, shown.end - timedelta(seconds=1)).date()
            for day, content in days.items():
                if shown.start.date() <= day <= last:
                    content["events"].append(entry)
        for parcel in self.parcels:
            if parcel["day"] in days and (parcel["person"] == viewer or parcel["shared"]):
                days[parcel["day"]]["parcels"].append({"person": parcel["person"], "label": parcel["label"]})
        found = []
        for day, content in days.items():
            dinner = (self.dinners or {}).get(day, Dinner())
            found.append({
                "date": day.isoformat(), **content,
                "duties": [duty_view(item) for item in self.duties if item.day == day],
                "dinner": None if self.dinners is None else {
                    "state": dinner.state, "name": dinner.chosen, "source": dinner.source,
                    "suggested": list(dinner.suggested), "nobody_home": dinner.nobody_home},
            })
        return {"first": self.first.isoformat(), "timezone": self.zone.key, "days": found,
                "people": [{"key": key, "name": name, "known": self.known.get(key, False)}
                           for key, name in self.people.items()],
                "problems": list(self.problems)}


def duty_view(item: DutyDay) -> dict:
    return {"duty_id": item.duty.id, "title": item.duty.title, "day": item.day.isoformat(),
            "start": item.start.isoformat(), "end": item.end.isoformat(), "state": item.state,
            "person": item.person, "free": list(item.free), "busy": list(item.busy),
            "unknown": list(item.unknown), "decided": item.decided}


def overlaps(copies: list[Copy], person: str, start: datetime, end: datetime, *, but: str = "") -> bool:
    """Whether something takes the person's time. An event named like the duty is the duty itself."""
    return any(copy.person == person and copy.blocks and copy.start < end and copy.end > start
               and copy.title.strip().casefold() != but.strip().casefold() for copy in copies)


async def read_calendar(state: Any, person: str, share: Sharing, first: datetime, last: datetime,
                        zone: ZoneInfo) -> tuple[list[Copy], bool]:
    """One adult's shared calendars, and whether all of them could be read."""
    from ..calendar_api import _parse  # reaches the conversation, and through it this module

    try:
        account = await caldav.account_for(state.db, getattr(state, "secret_box", None), person)
    except LookupError:
        return [], False
    client = caldav.CalendarClient(account, transport=getattr(state, "caldav_transport", None))
    modes = {caldav.collection_key(url): mode for url, mode in share.calendars.items()}
    copies: list[Copy] = []
    complete = True
    for source in client.sources():
        mode = modes.get(source, "busy")
        if mode == "off":
            continue
        try:
            events = await client.agenda_of(source, first.astimezone(timezone.utc), last.astimezone(timezone.utc),
                                            zone, sharing=True)
        except LookupError:
            complete = False
            continue
        for event in events:
            start, end = _parse(event.get("start"), zone), _parse(event.get("end"), zone)
            if start is None:
                continue
            title = " ".join(str(event.get("summary") or "Untitled").split())[:TITLE]
            copies.append(Copy(
                person=person, uid=str(event.get("uid") or event.get("href") or title), start=start,
                end=end if end is not None and end > start else start, all_day=bool(event.get("all_day")),
                title=title, hidden=mode != "titles" or bool(event.get("private")),
                transparent=bool(event.get("transparent"))))
    return copies, complete


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _name(value: Any) -> str:
    return " ".join(str(value or "").split())[:TITLE]


async def health_dinners(state: Any, person: str, first: date, days: int, today: date
                         ) -> tuple[dict[date, str], dict[date, list[str]]] | None:
    """Chosen and suggested dinners; None without a HealthHub account. Only names and dates are kept."""
    account = await health_accounts.account_for(state.db, getattr(state, "secret_box", None), person, "healthhub")
    if account is None:
        return None
    client = HealthHubClient(account.url, account.secret, transport=(
        getattr(state, "health_transport", None) or getattr(state, "account_transport", None)))
    ahead = min(max((first - today).days + days, 1), 30)
    chosen_rows, suggested_rows = await asyncio.gather(
        client.get_family_dinners(date_from=first.isoformat(), days=days),
        client.proposals_list(open_only=True, days=ahead))
    chosen: dict[date, str] = {}
    for row in chosen_rows.get("dinners") or []:
        day, name = _day(row.get("date")), _name(row.get("recipe_name"))
        if day and name:
            chosen[day] = name
    suggested: dict[date, list[str]] = {}
    for row in suggested_rows.get("proposals") or []:
        day, name = _day(row.get("date")), _name(row.get("name"))
        if day and name and str(row.get("meal") or "dinner").casefold() == "dinner":
            suggested.setdefault(day, []).append(name)
    return chosen, suggested


async def pantry_dinners(state: Any, person: str, first: date, days: int, today: date) -> dict[date, str] | None:
    """Dinners a person planned in PantryNanny; None without an account."""
    box = getattr(state, "secret_box", None)
    if await media.account_for(state.db, box, person, "pantrynanny") is None:
        return None
    ahead = (first - today).days + days
    if not 1 <= ahead <= MAX_DAYS:
        return {}
    tool = next(item for item in pantry_tools(media.opener(state.db, box, person, "pantrynanny"))
                if item.id == "pantry.meal_plan")
    result = await tool.handler(MealPlan(days=ahead))
    if result.verified is False:
        raise LookupError("PantryNanny did not answer")
    found: dict[date, str] = {}
    for row in result.data.get("items") or []:
        day, name = _day(row.get("day")), _name(row.get("meal"))
        if day and name and row.get("slot") == "dinner":
            found.setdefault(day, name)
    return found


async def read_dinners(state: Any, people: list[str], first: date, days: int, today: date
                       ) -> tuple[dict[date, Dinner] | None, list[str]]:
    """Each day's dinner, and what could not be read. None when no dinner list answered."""
    async def first_answer(reader) -> tuple[Any, bool]:
        failed = False
        for person in people:
            try:
                async with asyncio.timeout(SOURCE_SECONDS):
                    found = await reader(state, person, first, days, today)
            except Exception as error:  # noqa: BLE001 - one source must not hide the week
                LOGGER.info("Week Desk could not read the dinners with %s (%s)", reader.__name__,
                            type(error).__name__)
                failed = True
                continue
            if found is not None:
                return found, False
        return None, failed

    (health, health_failed), (pantry, pantry_failed) = await asyncio.gather(
        first_answer(health_dinners), first_answer(pantry_dinners))
    problems = []
    if health_failed:
        problems.append("I couldn't read the dinners in HealthHub.")
    if pantry_failed:
        problems.append("I couldn't read the dinners in PantryNanny.")
    if health is None and pantry is None:
        return None, problems
    chosen, suggested = health or ({}, {})
    found: dict[date, Dinner] = {}
    for offset in range(days):
        day = first + timedelta(days=offset)
        planned = (pantry or {}).get(day)
        name, source = (chosen[day], "healthhub") if day in chosen else (planned, "pantrynanny" if planned else None)
        found[day] = Dinner(name, source, tuple(suggested.get(day, ())[:3]))
    return found, problems


async def read_parcels(engine, members: Mapping[str, tuple[str, Sharing]], first: datetime, last: datetime,
                       zone: ZoneInfo) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT person_key, label, carrier, eta FROM packages
            WHERE person_key = ANY(:people) AND delivered_at IS NULL AND eta >= :first AND eta < :last ORDER BY eta
        """), {"people": list(members), "first": first, "last": last})).all()
    return [{"person": person, "label": _name(label or carrier or "Parcel"), "day": eta.astimezone(zone).date(),
             "shared": members[person][1].parcels} for person, label, carrier, eta in rows]


async def gather(state: Any, first: date | None = None, days: int = 7, *, now: datetime | None = None,
                 dinners: bool = True) -> Week:
    """Read every source once. A source that fails is named, never shown as empty."""
    engine = state.db
    moment = now or datetime.now(timezone.utc)
    saved: WeekSettings = await week_settings.get(engine)
    zone = ZoneInfo((await locale_settings.get(engine)).timezone)
    today = moment.astimezone(zone).date()
    first = first or today
    members = await week_settings.members(engine)
    opening = datetime.combine(first, time(0), tzinfo=zone)
    closing = datetime.combine(first + timedelta(days=days), time(0), tzinfo=zone)

    async def calendar(person: str) -> tuple[list[Copy], bool]:
        try:
            async with asyncio.timeout(SOURCE_SECONDS):
                return await read_calendar(state, person, members[person][1], opening, closing, zone)
        except Exception as error:  # noqa: BLE001 - an unread calendar is "unknown", not "free"
            LOGGER.info("Week Desk could not read a calendar (%s)", type(error).__name__)
            return [], False

    async def meals() -> tuple[dict[date, Dinner] | None, list[str]]:
        return await read_dinners(state, list(members), first, days, today) if dinners else (None, [])

    calendars, (found_dinners, problems), parcels, decided, listed = await asyncio.gather(
        asyncio.gather(*(calendar(person) for person in members)), meals(),
        read_parcels(engine, members, opening, closing, zone), duties.decisions(engine, first, days),
        duties.every(engine))
    week = Week(first, days, zone, {key: name for key, (name, _) in members.items()}, {}, parcels=parcels,
                dinners=found_dinners)
    for person, (copies, complete) in zip(members, calendars):
        week.copies.extend(copies)
        week.known[person] = complete
        if not complete:
            week.problems.append(f"I couldn't read all of {week.name(person)}'s calendar.")
    week.problems.extend(problems)

    def available(person: str, start: datetime, end: datetime, but: str = "") -> bool | None:
        if overlaps(week.copies, person, start, end, but=but):
            return False
        return True if week.known.get(person) else None

    for duty in listed:
        if not duty.enabled:
            continue
        for day, start, end in duty.on(first, days, zone):
            week.duties.append(duties.settle(duty, day, start, end, decided.get((duty.id, day)), {
                person: available(person, start, end, duty.title) for person in duty.eligible}))
    week.duties.sort(key=lambda item: (item.start, item.duty.id))
    if week.dinners is not None and members:
        hour, minute = week_settings.minutes_of(saved.dinner_time)
        for day, dinner in week.dinners.items():
            start = datetime.combine(day, time(hour, minute), tzinfo=zone)
            away = all(available(person, start, start + timedelta(minutes=DINNER_MINUTES)) is False
                       for person in members)
            if dinner.chosen and away:
                week.dinners[day] = Dinner(dinner.chosen, dinner.source, dinner.suggested, True)
    return week


def monday_after(day: date) -> date:
    return day + timedelta(days=7 - day.weekday())
