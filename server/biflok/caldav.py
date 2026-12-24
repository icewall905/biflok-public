"""Read and write one person's calendar over CalDAV, with plain HTTP.

C3 of the personal-assistant plan. A person who connected a calendar keeps its address and
username in a ``person_accounts`` row of kind ``caldav`` and its password in the encrypted
secret beside them, so this module reads that row, decrypts the secret with the
deployment's :class:`SecretBox` and speaks CalDAV over httpx: a ``calendar-query`` REPORT
for the agenda (asking the server to expand recurring events in the range), a ``PUT`` of
one ``.ics`` resource for a new event, a read-patch-write of it for a change (only the
touched properties change, conditional on the ETag) and a ``DELETE``. The multistatus
response is read with ``xml.etree.ElementTree``. Recurring event writes embed the user's
timezone definition so the recurrence retains its local time through DST.

Everything the caller sees is a dict ready to be spoken or written as JSON: an event is
``{uid, href, summary, start, end, all_day, rrule, recurring, location, description}``
with the two moments as ISO strings in the person's timezone (an all-day event's as plain
dates), and a write answers with the ``uid`` and ``href`` it wrote.

The household calendar the plan suggests as a fallback from settings is deferred: the
section that would hold it can only be written from the console, which this task does not
touch, so a person with no calendar of their own is told to connect one instead.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from functools import lru_cache
from itertools import islice, takewhile
from typing import Any, NamedTuple
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

import httpx
from dateutil.rrule import rrulestr
from icalendar import Alarm, Calendar, Event, vDuration, vRecur
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .settings_store import SecretBox, SecretStorageUnavailable

DAV = "{DAV:}"
CALDAV = "{urn:ietf:params:xml:ns:caldav}"
DAV_NAMESPACE = "DAV:"
CALDAV_NAMESPACE = "urn:ietf:params:xml:ns:caldav"
MISSING = "Connect a calendar in your accounts first."
UNREADABLE = "Biflok cannot read the stored calendar password; connect the calendar again."
TIMEOUT = httpx.Timeout(15, connect=5)
REJECTED = frozenset({401, 403})
WROTE = frozenset({200, 201, 204})
PREFIX = "biflok-"
SUFFIX = "@biflok"
DEFAULT_ALARM = 10
DEFAULT_DURATION = 30
DESCRIPTION_CHARS = 300
MAX_OCCURRENCES = 500
# Passed for a rule or an alarm that a change leaves as the calendar has it.
KEEP: Any = type("Keep", (), {"__repr__": lambda self: "KEEP"})()
PRODID = "-//Biflok//Calendar//EN"
STAMP = "%Y%m%dT%H%M%SZ"
LAYOUTS = ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M", "%Y%m%d")
STATUS_CODE = re.compile(r"\b([0-9]{3})\b")
ETAG_PROPFIND = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
)


class CalendarAccount(NamedTuple):
    """What a CalDAV connection needs: where the calendar is, and who is asking.

    ``url`` is the calendar new events go into. ``collections`` are the calendars the person
    chose to see (``url`` among them or not); empty means just ``url``. Every one of them is
    on the same server as the account's saved address, so the credentials never travel to
    another host.
    """

    url: str
    username: str | None
    secret: str
    collections: tuple[str, ...] = ()


# The person's chosen calendars on their CalDAV account (``person_preferences``).
SELECTION_KEY = "calendar_selection"


def same_server(url: str, other: str) -> bool:
    """Whether two addresses share scheme, host and port."""
    first, second = urlsplit(url), urlsplit(other)
    return (first.scheme.lower(), first.netloc.lower()) == (second.scheme.lower(), second.netloc.lower())


def collection_key(url: str) -> str:
    """One spelling per calendar address, so a saved choice matches a listed calendar."""
    return url.rstrip("/") + "/"


def chosen(account_url: str, selection: Any) -> tuple[str, tuple[str, ...]]:
    """The calendar for new events and the calendars to read, from a saved selection.

    Anything not on the account's own server is dropped; with nothing usable the account's
    own calendar is both.
    """
    selection = selection if isinstance(selection, dict) else {}
    shown = []
    for value in selection.get("shown") or []:
        if isinstance(value, str) and value.startswith(("http://", "https://")) \
                and same_server(account_url, value):
            key = collection_key(value)
            if key not in shown:
                shown.append(key)
    default = selection.get("default")
    if not (isinstance(default, str) and default.startswith(("http://", "https://"))
            and same_server(account_url, default)):
        default = account_url
    return collection_key(default), tuple(shown)


async def account_for(
    engine: AsyncEngine, box: SecretBox | None, person_key: str,
) -> CalendarAccount:
    """Read the person's enabled calendar account and decrypt its secret.

    A person who connected no calendar, or whose row lost its password, is told to connect
    one rather than being handed an empty calendar that looks like a free day.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT config, secret,
                (SELECT value FROM person_preferences
                  WHERE person_key = :person_key AND key = :selection) AS selection
            FROM person_accounts
            WHERE person_key = :person_key AND kind = 'caldav' AND enabled
            ORDER BY verified_at DESC NULLS LAST, id LIMIT 1
        """), {"person_key": person_key, "selection": SELECTION_KEY})).mappings().first()
    settings = dict(row["config"] or {}) if row is not None else {}
    url = str(settings.get("url") or "").strip()
    if row is None or not url or not row["secret"]:
        raise LookupError(MISSING)
    if box is None:
        raise LookupError(UNREADABLE)
    try:
        secret = box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        raise LookupError(UNREADABLE) from None
    if not secret:
        raise LookupError(MISSING)
    username = settings.get("username")
    default, shown = chosen(url, row.get("selection"))
    return CalendarAccount(default, str(username) if username else None, secret, shown)


def calendar_for(
    engine: AsyncEngine, box: SecretBox | None, person_key: str, *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Callable[[], Awaitable["CalendarClient | None"]]:
    """Bind one person's calendar, read fresh on every call, for the tools that use it.

    The opener answers ``None`` when the person has no calendar to speak to, so a caller
    that has another way of doing the job can take it; one that has not calls
    :func:`account_for` for the refusal in words.
    """

    async def open_calendar() -> CalendarClient | None:
        try:
            account = await account_for(engine, box, person_key)
        except LookupError:
            return None
        return CalendarClient(account, transport=transport)

    return open_calendar


@dataclass(frozen=True)
class CalendarClient:
    """One calendar, addressed with Basic auth over the transport it was given."""

    account: CalendarAccount
    transport: httpx.AsyncBaseTransport | None = None

    @property
    def url(self) -> str:
        return self.account.url.rstrip("/")

    def client(self) -> httpx.AsyncClient:
        username, secret = self.account.username, self.account.secret
        return httpx.AsyncClient(
            auth=httpx.BasicAuth(username, secret) if username else None,
            transport=self.transport, timeout=TIMEOUT, trust_env=False,
        )

    def absolute(self, href: str) -> str:
        """Turn the href a server reported into the address a write goes to."""
        return urljoin(f"{self.url}/", href)

    def event_href(self, uid: str) -> str:
        """Name the resource one event is kept in, as Nextcloud does."""
        return f"{self.url}/{quote(uid, safe='@')}.ics"

    async def request(self, method: str, url: str, **options: Any) -> httpx.Response:
        """One CalDAV request, with the network's failures said in words."""
        try:
            async with self.client() as client:
                return await client.request(method, url, **options)
        except httpx.TimeoutException:
            raise LookupError("The calendar server did not answer in time.") from None
        except (httpx.HTTPError, UnicodeError):
            raise LookupError("Could not reach the calendar server.") from None

    async def agenda(
        self, start: datetime | None = None, end: datetime | None = None,
        zone: str | tzinfo | None = None, *, details: bool = False,
    ) -> list[dict]:
        """Return the events overlapping one range, or every event when none is given.

        ``details`` also reports each event's ``etag`` and its ``alarm_minutes`` (the first
        alarm relative to the start), which the calendar page reads to edit an event.

        With a range, a recurring event comes back as its occurrences in that range: the
        server is asked to expand it, and a server that ignores the request has the master
        expanded here instead. Times are said in ``zone`` (UTC when none is given).
        """
        sources = self.sources()
        found: list[dict] = []
        for index, source in enumerate(sources):
            try:
                events = await self.agenda_of(source, start, end, zone, details=details)
            except LookupError:
                # One chosen calendar that went away or fails must not hide the others.
                if index == 0 or len(sources) == 1:
                    raise
                continue
            if len(sources) > 1 or self.account.collections:
                for event in events:
                    event["calendar"] = source
            found.extend(events)
        return found

    def sources(self) -> list[str]:
        """The calendar collections this client reads, in the person's order."""
        return [collection_key(url) for url in self.account.collections] or [collection_key(self.url)]

    async def agenda_of(
        self, source: str, start: datetime | None, end: datetime | None,
        zone: str | tzinfo | None, *, details: bool = False, sharing: bool = False,
    ) -> list[dict]:
        """One calendar's events; ``sharing`` adds ``private`` and ``transparent`` to each."""
        response = await self.request(
            "REPORT", source.rstrip("/"), content=calendar_query(start, end).encode(),
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
        )
        if response.status_code == 404:
            raise LookupError("The calendar is not at that address any more.")
        if response.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        if response.status_code not in (200, 207):
            raise LookupError(f"The calendar server answered {response.status_code} for the agenda.")
        return parse_multistatus(response.content, zone, start, end,
                                 include_etag=details, include_alarm=details,
                                 include_sharing=sharing)

    def for_calendar(self, url: str) -> "CalendarClient":
        """This account pointed at another of its calendars (new events go there)."""
        if not same_server(self.account.url, url):
            raise LookupError("That calendar is not on your calendar server.")
        return CalendarClient(self.account._replace(url=collection_key(url).rstrip("/")),
                              transport=self.transport)

    def owns(self, url: str) -> bool:
        """Whether a calendar address is one this client reads or writes."""
        key = collection_key(url)
        return key == collection_key(self.url) or key in self.sources()

    async def deletion_target(self, uid: str, zone: str) -> dict | None:
        """Resolve the actual resource and version for a UID without expanding recurrence.

        Every chosen calendar is asked, the one for new events first.
        """
        events: list[dict] = []
        sources = list(dict.fromkeys([collection_key(self.url), *self.sources()]))
        for index, source in enumerate(sources):
            response = await self.request(
                "REPORT", source.rstrip("/"), content=calendar_query(None, None, uid=uid).encode(),
                headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            )
            if response.status_code not in (200, 207):
                if index == 0:
                    raise LookupError("Could not verify the calendar event for deletion.")
                continue
            events = parse_multistatus(response.content, zone, include_etag=True)
            if events:
                break
        if not events or any(event["uid"] != uid for event in events):
            return None
        first = events[0]
        if not first["href"] or not first["etag"] or any(
            (event["href"], event["etag"]) != (first["href"], first["etag"]) for event in events
        ):
            return None
        if len(events) > 1:
            first["recurring"] = True
        return first

    async def create_event(
        self, *, title: str, start: datetime | date, end: datetime | date,
        rrule: str | None = None, alarm_minutes: int | None = None,
        location: str | None = None, description: str | None = None, uid: str | None = None,
    ) -> dict:
        """Write one new event and report the name and address it was given.

        A ``date`` start and end write an all-day event. A caller that may have to ask again
        names the event with ``uid``, so the same event is never written twice.
        """
        uid = uid or f"{PREFIX}{uuid4()}{SUFFIX}"
        href = self.event_href(uid)
        response = await self.request(
            "PUT", href, content=icalendar(uid=uid, title=title, start=start, end=end,
                                           rrule=rrule, alarm_minutes=alarm_minutes,
                                           location=location, description=description).encode(),
            headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
        )
        if response.status_code in WROTE:
            return {"uid": uid, "href": href}
        if response.status_code == 412:
            raise LookupError("The calendar already holds an event with that name.")
        if response.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        raise LookupError(f"The calendar server answered {response.status_code} for the new event.")

    async def update_event(
        self, href: str, *, uid: str | None = None, title: str | None = None,
        start: datetime | date | None = None, end: datetime | date | None = None,
        rrule: Any = KEEP, alarm_minutes: Any = KEEP, location: str | None = None,
        description: str | None = None, etag: str | None = None, reshape: bool = False,
    ) -> dict:
        """Change one event in place, touching only the properties given.

        The stored resource is read, the named properties are changed with the
        ``icalendar`` library and the result is written back conditional on the ETag, so
        attendees, other alarms, categories and anything else Biflok does not know about
        survive. ``None`` keeps a title, time, location or description; :data:`KEEP` keeps
        the rule and the alarms, and ``None`` removes them. An empty location or
        description clears it. When the resource cannot be read but a title and both times
        were given, the event is written whole, as before. ``reshape`` writes the new times
        in the form given (a date or a time) instead of the form the event had, which turns
        a timed event into an all-day one or back.
        """
        target = self.absolute(href)
        response = await self.request("GET", target, headers={"Accept": "text/calendar"})
        stored = readable(response.content) if response.status_code == 200 else None
        if stored is not None:
            patch(stored, uid=uid, title=title, start=start, end=end, rrule=rrule,
                  alarm_minutes=alarm_minutes, location=location, description=description,
                  reshape=reshape)
            content = stored.to_ical(sorted=False)
            uid = uid or str(master_of(stored, None).get("UID") or "") or None
            match = etag or response.headers.get("ETag") or await self.etag(target)
        elif title is not None and start is not None and end is not None and uid:
            if response.status_code in REJECTED:
                raise LookupError("The calendar server rejected those credentials.")
            content = icalendar(
                uid=uid, title=title, start=start, end=end,
                rrule=None if rrule is KEEP else rrule,
                alarm_minutes=None if alarm_minutes is KEEP else alarm_minutes,
                location=location, description=description,
            ).encode()
            match = etag if etag is not None else await self.etag(target)
        elif response.status_code == 404:
            raise LookupError("The calendar has no event at that address.")
        elif response.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        else:
            raise LookupError("Biflok could not read that event from the calendar to change it.")
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if match:
            headers["If-Match"] = match
        response = await self.request("PUT", target, content=content, headers=headers)
        if response.status_code in WROTE:
            return {"uid": uid, "href": target}
        if response.status_code == 404:
            raise LookupError("The calendar has no event at that address.")
        if response.status_code == 412:
            raise LookupError("The event changed on the calendar. Read the agenda and try again.")
        if response.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        raise LookupError(f"The calendar server answered {response.status_code} for the change.")

    async def delete_event(self, href: str, *, etag: str | None = None) -> dict:
        """Remove one event; an event the server no longer holds is already gone."""
        target = self.absolute(href)
        match = etag if etag is not None else await self.etag(target)
        headers = {"If-Match": match} if match else {}
        response = await self.request("DELETE", target, headers=headers)
        if response.status_code in WROTE:
            return {"href": target, "deleted": True}
        if response.status_code == 404:
            return {"href": target, "deleted": False}
        if response.status_code == 412:
            raise LookupError("The event changed on the calendar. Read the agenda and try again.")
        if response.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        raise LookupError(f"The calendar server answered {response.status_code} for the removal.")

    async def exclude_occurrence(self, href: str, occurrence: Moment, *, uid: str | None = None) -> dict:
        """Skip one occurrence of a repeating event by adding an EXDATE to its series.

        ``occurrence`` is the occurrence's start as the agenda reported it; it is written in
        the form the series' DTSTART has (a date, UTC, zoned or floating), conditional on the
        ETag, so the rest of the series and anything Biflok does not know about stays.
        """
        target = self.absolute(href)
        response = await self.request("GET", target, headers={"Accept": "text/calendar"})
        if response.status_code == 404:
            raise LookupError("The calendar has no event at that address.")
        if response.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        stored = readable(response.content) if response.status_code == 200 else None
        if stored is None:
            raise LookupError("Biflok could not read that event from the calendar to change it.")
        event = master_of(stored, uid)
        if "RRULE" not in event and "RDATE" not in event:
            raise LookupError("That event does not repeat.")
        like = getattr(event.get("DTSTART"), "dt", None)
        event.add("EXDATE", shaped(occurrence, like))
        moment = datetime.now(timezone.utc).replace(microsecond=0)
        replace(event, "DTSTAMP", moment)
        replace(event, "LAST-MODIFIED", moment)
        sequence = event.get("SEQUENCE")
        replace(event, "SEQUENCE", int(sequence) + 1 if str(sequence or "").isdigit() else 1)
        match = response.headers.get("ETag") or await self.etag(target)
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if match:
            headers["If-Match"] = match
        written = await self.request("PUT", target, content=stored.to_ical(sorted=False), headers=headers)
        if written.status_code in WROTE:
            return {"href": target, "excluded": iso_of(occurrence)}
        if written.status_code == 412:
            raise LookupError("The event changed on the calendar. Read the agenda and try again.")
        if written.status_code in REJECTED:
            raise LookupError("The calendar server rejected those credentials.")
        raise LookupError(f"The calendar server answered {written.status_code} for the change.")

    async def etag(self, href: str) -> str | None:
        """Ask one resource for its ETag, so a write can be conditional on it."""
        response = await self.request(
            "PROPFIND", self.absolute(href), content=ETAG_PROPFIND.encode(),
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        )
        if response.status_code not in (200, 207):
            return None
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError:
            return None
        for found in root.iter(f"{DAV}getetag"):
            if found.text and found.text.strip():
                return found.text.strip()
        return None


def calendar_query(start: datetime | None, end: datetime | None, *, uid: str | None = None) -> str:
    """The calendar-query REPORT body that asks for the events in one range.

    With a range the server is also asked to expand recurring events into the occurrences
    that fall inside it (RFC 4791, section 9.6.5).
    """
    window = ""
    data = "<c:calendar-data/>"
    if start is not None and end is not None:
        span = f'start="{stamp_of(start)}" end="{stamp_of(end)}"'
        window = f"<c:time-range {span}/>"
        data = f"<c:calendar-data><c:expand {span}/></c:calendar-data>"
    if uid is not None:
        window += ('<c:prop-filter name="UID"><c:text-match collation="i;octet">'
                   f'{xml_escape(uid)}</c:text-match></c:prop-filter>')
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<c:calendar-query xmlns:d="{DAV_NAMESPACE}" xmlns:c="{CALDAV_NAMESPACE}">'
        f"<d:prop><d:getetag/>{data}</d:prop>"
        '<c:filter><c:comp-filter name="VCALENDAR">'
        f'<c:comp-filter name="VEVENT">{window}</c:comp-filter>'
        "</c:comp-filter></c:filter>"
        "</c:calendar-query>"
    )


def parse_multistatus(
    payload: bytes | str, zone: str | tzinfo | None = None,
    start: datetime | None = None, end: datetime | None = None, *, include_etag: bool = False,
    include_alarm: bool = False, include_sharing: bool = False,
) -> list[dict]:
    """Read the multistatus a calendar-query answers with, resource by resource."""
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError:
        raise LookupError("The calendar server answered with XML Biflok could not read.") from None
    if root.tag != f"{DAV}multistatus":
        raise LookupError("The calendar server did not answer with a CalDAV report.")
    place = zone_of(zone)
    events: list[dict] = []
    for response in root.findall(f"{DAV}response"):
        href = (response.findtext(f"{DAV}href") or "").strip()
        for propstat in response.findall(f"{DAV}propstat"):
            # A resource the server could not read carries its own status; skip it rather
            # than reporting an event that is not there.
            if not succeeded(propstat.findtext(f"{DAV}status")):
                continue
            prop = propstat.find(f"{DAV}prop")
            data = None if prop is None else prop.findtext(f"{CALDAV}calendar-data")
            if data:
                found = events_in(data, href, place, start, end)
                if include_alarm:
                    alarms = {text_of(fields, "UID"): alarm_of(fields) for fields in vevents(data)}
                    for event in found:
                        event["alarm_minutes"] = alarms.get(event["uid"])
                if include_sharing:
                    private, transparent = sharing_of(vevents(data))
                    for event in found:
                        event["private"], event["transparent"] = private, transparent
                if include_etag:
                    etag = (prop.findtext(f"{DAV}getetag") or "").strip()
                    for event in found:
                        event["etag"] = etag if etag.startswith('"') and etag.endswith('"') and len(etag) > 2 else None
                events.extend(found)
    return events


def succeeded(status: str | None) -> bool:
    """Read the code out of a status line such as ``HTTP/1.1 200 OK``."""
    match = STATUS_CODE.search(status or "")
    return match is not None and match[1] == "200"


def zone_of(zone: str | tzinfo | None) -> tzinfo:
    if zone is None:
        return timezone.utc
    if isinstance(zone, str):
        try:
            return ZoneInfo(zone)
        except (KeyError, ValueError):
            return timezone.utc
    return zone


Fields = dict[str, list[tuple[dict[str, str], str]]]


def events_in(
    data: str, href: str, zone: str | tzinfo | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> list[dict]:
    """Read every VEVENT out of one calendar resource's iCalendar.

    With a range, a master that still carries its RRULE (a server that ignored the
    ``expand`` request) is expanded here into the occurrences inside the range.
    """
    place = zone_of(zone)
    found = vevents(data)
    if start is None or end is None:
        return [event_of(fields, href, place) for fields in found]
    return expanded(found, href, place, start, end)


def vevents(data: str) -> list[Fields]:
    """The properties of each VEVENT, leaving out those of its VALARMs."""
    found: list[Fields] = []
    stack: list[str] = []
    fields: Fields | None = None
    for name, parameters, value in properties(data):
        if name == "BEGIN":
            stack.append(value.strip().upper())
            if stack[-1] == "VEVENT":
                fields = {}
        elif name == "END":
            component = stack.pop() if stack else None
            if component == "VEVENT" and fields is not None:
                found.append(fields)
                fields = None
        elif fields is not None and stack and stack[-1] == "VEVENT":
            fields.setdefault(name, []).append((parameters, value))
        elif fields is not None and stack and stack[-1] == "VALARM" and name == "TRIGGER":
            fields.setdefault(ALARM_FIELD, []).append((parameters, value))
    return found


# Where vevents keeps a VALARM's TRIGGER, apart from the event's own properties.
ALARM_FIELD = "X-BIFLOK-ALARM-TRIGGER"


def sharing_of(found: list["Fields"]) -> tuple[bool, bool]:
    """Whether a resource is private, and whether it takes no time.

    A resource is one event with its changed occurrences. One private occurrence makes all of
    it private, and only a resource where nothing takes time is transparent.
    """
    def word(fields: "Fields", name: str) -> str:
        return (text_of(fields, name) or "").strip().upper()

    private = any(word(fields, "CLASS") not in ("", "PUBLIC") for fields in found)
    transparent = bool(found) and all(
        word(fields, "TRANSP") == "TRANSPARENT" or word(fields, "STATUS") == "CANCELLED" for fields in found)
    return private, transparent


def alarm_of(fields: "Fields") -> int | None:
    """Minutes before the start of the event's first relative alarm, when it has one."""
    for parameters, value in fields.get(ALARM_FIELD, []):
        if (parameters.get("VALUE", "").upper() == "DATE-TIME"
                or parameters.get("RELATED", "START").upper() != "START"):
            continue
        try:
            length = vDuration.from_ical(value.strip())
        except (ValueError, TypeError):
            continue
        minutes = int(-length.total_seconds() // 60)
        if 0 <= minutes <= 40320:
            return minutes
    return None


def properties(data: str) -> Iterator[tuple[str, dict[str, str], str]]:
    """Yield each unfolded content line as its name, its parameters and its value."""
    line = ""
    for raw in data.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t"):
            line += raw[1:]
            continue
        if line:
            yield content_line(line)
        line = raw
    if line:
        yield content_line(line)


def content_line(line: str) -> tuple[str, dict[str, str], str]:
    """Split ``DTSTART;TZID=Europe/Copenhagen:20260101T080000`` into its three parts."""
    name, _, value = line.partition(":")
    base, *parameters = name.split(";")
    found: dict[str, str] = {}
    for parameter in parameters:
        key, _, item = parameter.partition("=")
        found[key.strip().upper()] = item.strip().strip('"')
    return base.strip().upper(), found, value


Moment = datetime | date


def event_of(fields: Fields, href: str, zone: str | tzinfo | None = None,
             start: Moment | None = None, end: Moment | None = None) -> dict:
    """One VEVENT as the agenda reports it, its times said in ``zone``.

    An all-day event says its days as plain dates, the last one exclusive as iCalendar
    has it, and carries ``all_day``.
    """
    place = zone_of(zone)
    if start is None:
        start, end = span_of(fields, place)
    rule = rule_of(text_of(fields, "RRULE"))
    return {
        "uid": text_of(fields, "UID"),
        "href": href,
        "summary": text_of(fields, "SUMMARY"),
        "start": iso_of(start, place),
        "end": iso_of(end, place),
        "all_day": is_day(start),
        "rrule": rule,
        "recurring": rule is not None or "RECURRENCE-ID" in fields or "RDATE" in fields,
        "location": text_of(fields, "LOCATION"),
        "description": trimmed(text_of(fields, "DESCRIPTION")),
    }


def trimmed(value: str | None, limit: int = DESCRIPTION_CHARS) -> str | None:
    if not value:
        return None
    flat = " ".join(value.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def text_of(fields: Fields, name: str) -> str | None:
    found = fields.get(name)
    if not found:
        return None
    return unescape(found[0][1].strip()) or None


def moment_of(fields: Fields, name: str, zone: tzinfo = timezone.utc) -> Moment | None:
    found = fields.get(name)
    return None if not found else when_of(found[0][1], found[0][0], zone)


def span_of(fields: Fields, zone: tzinfo = timezone.utc) -> tuple[Moment | None, Moment | None]:
    """The start and the end of a VEVENT, the end read from DURATION when it has no DTEND."""
    start = moment_of(fields, "DTSTART", zone)
    end = moment_of(fields, "DTEND", zone)
    if end is None and start is not None:
        length = length_of(fields)
        if length is not None:
            end = start + length
        elif is_day(start):
            end = start + timedelta(days=1)
    return start, end


def length_of(fields: Fields) -> timedelta | None:
    found = text_of(fields, "DURATION")
    if not found:
        return None
    try:
        return vDuration.from_ical(found)
    except (ValueError, TypeError):
        return None


def is_day(moment: Moment | None) -> bool:
    return isinstance(moment, date) and not isinstance(moment, datetime)


def when_of(value: str, parameters: dict[str, str], zone: tzinfo = timezone.utc) -> Moment | None:
    """Read a DATE or DATE-TIME property as a date, or as an aware moment.

    A time with ``Z`` is UTC, one with a TZID keeps that zone (so a rule expands through
    DST at its own wall time) and a floating time is read in ``zone``.
    """
    text = str(value).strip()
    if parameters.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"[0-9]{8}", text):
        try:
            return datetime.strptime(text[:8], "%Y%m%d").date()
        except ValueError:
            return None
    place: tzinfo = zone
    if text.upper().endswith("Z"):
        text, place = text[:-1], timezone.utc
    elif name := parameters.get("TZID"):
        try:
            place = ZoneInfo(name)
        except (KeyError, ValueError):
            place = zone
    for layout in LAYOUTS[:2]:
        try:
            return datetime.strptime(text, layout).replace(tzinfo=place)
        except ValueError:
            continue
    return None


def instant(value: str, parameters: dict[str, str]) -> datetime | None:
    """Read a DATE or DATE-TIME property as the UTC moment it names."""
    found = when_of(value, parameters)
    if found is None:
        return None
    if is_day(found):
        found = datetime.combine(found, time(0, 0), tzinfo=timezone.utc)
    return found.astimezone(timezone.utc)


def iso_of(moment: Moment | None, zone: str | tzinfo | None = None) -> str | None:
    """Say a moment in the person's zone, or a day of an all-day event as its date."""
    if moment is None:
        return None
    if is_day(moment):
        return moment.isoformat()
    return moment.astimezone(zone_of(zone)).isoformat()


def rule_of(value: str | None) -> str | None:
    """Keep the recurrence rule as the calendar states it, without its prefix."""
    if not value:
        return None
    return value.strip().upper().removeprefix("RRULE:") or None


def expanded(found: list[Fields], href: str, zone: tzinfo, start: datetime,
             end: datetime) -> list[dict]:
    """Turn the masters a server left unexpanded into their occurrences in one range.

    EXDATEs are skipped and an occurrence that has its own overriding VEVENT (one with a
    RECURRENCE-ID) is reported once, as the override says.
    """
    masters = [fields for fields in found if ("RRULE" in fields or "RDATE" in fields)
               and "RECURRENCE-ID" not in fields]
    others = [fields for fields in found if fields not in masters]
    cancelled = {text_of(fields, "UID") for fields in masters if is_cancelled(fields)}
    overridden = {(text_of(fields, "UID"), key_of(moment_of(fields, "RECURRENCE-ID", zone)))
                  for fields in others if "RECURRENCE-ID" in fields}
    events: list[dict] = []
    for fields in others:
        if is_cancelled(fields) or text_of(fields, "UID") in cancelled:
            continue
        # The server already chose these by the time-range; only an override of a series it
        # did not expand may lie outside it.
        first, last = span_of(fields, zone)
        if ("RECURRENCE-ID" not in fields or first is None
                or overlaps(first, last, start, end, zone)):
            events.append(event_of(fields, href, zone, first, last))
    for fields in masters:
        if is_cancelled(fields):
            continue
        uid = text_of(fields, "UID")
        first, last = span_of(fields, zone)
        if first is None:
            continue
        length = (last - first) if last is not None else timedelta(0)
        skipped = {key for owner, key in overridden if uid == owner}
        skipped.update(key_of(day) for day in exdates_of(fields, zone))
        occurrences = occurrences_of(fields, first, length, start, end, zone)
        spans = {key_of(moment): (moment, moment + length) for moment in occurrences}
        for moment, finish in additional_occurrences(fields, zone, length):
            if is_day(moment) == is_day(first):
                spans[key_of(moment)] = (moment, finish)
        for key in sorted(spans):
            if key in skipped:
                continue
            moment, finish = spans[key]
            if overlaps(moment, finish, start, end, zone):
                events.append(event_of(fields, href, zone, moment, finish))
    return events


def is_cancelled(fields: Fields) -> bool:
    return (text_of(fields, "STATUS") or "").upper() == "CANCELLED"


def additional_occurrences(fields: Fields, zone: tzinfo, length: timedelta) -> Iterator[tuple[Moment, Moment]]:
    for parameters, value in fields.get("RDATE", []):
        for item in value.split(","):
            start, _, end = item.partition("/")
            first = when_of(start, parameters, zone)
            if first is None:
                continue
            if not end:
                yield first, first + length
            elif not is_day(first):
                if end.startswith("P"):
                    try:
                        finish = first + vDuration.from_ical(end)
                    except (ValueError, OverflowError):
                        continue
                else:
                    finish = when_of(end, parameters, zone)
                if isinstance(finish, datetime) and finish > first:
                    yield first, finish


def occurrences_of(fields: Fields, first: Moment, length: timedelta, start: datetime,
                   end: datetime, zone: tzinfo) -> list[Moment]:
    """Generate bounded recurrence candidates for the query range."""
    rule = rule_of(text_of(fields, "RRULE"))
    if not rule:
        return [first]
    day = is_day(first)
    anchor = datetime.combine(first, time(0, 0)) if day else first
    low, high = start - length, end
    if day:
        low = low.astimezone(zone).replace(tzinfo=None)
        high = high.astimezone(zone).replace(tzinfo=None)
    try:
        rule_dates = rrulestr(f"RRULE:{rule}", dtstart=anchor).xafter(low, inc=True)
        moments = islice(takewhile(lambda moment: moment <= high, rule_dates), MAX_OCCURRENCES)
        return [moment.date() if day else moment for moment in moments]
    except (ValueError, TypeError):
        return [first]


def exdates_of(fields: Fields, zone: tzinfo) -> list[Moment]:
    days: list[Moment] = []
    for parameters, value in fields.get("EXDATE", []):
        for item in value.split(","):
            if (moment := when_of(item, parameters, zone)) is not None:
                days.append(moment)
    return days


def key_of(moment: Moment | None) -> Any:
    """Compare occurrences by instant, or by day for an all-day event."""
    if moment is None or is_day(moment):
        return moment
    return moment.astimezone(timezone.utc)


def overlaps(first: Moment, last: Moment | None, start: datetime, end: datetime,
             zone: tzinfo) -> bool:
    def instant_of(moment: Moment) -> datetime:
        if is_day(moment):
            return datetime.combine(moment, time(0, 0), tzinfo=zone)
        return moment

    begin = instant_of(first)
    finish = instant_of(last) if last is not None else begin
    if finish == begin:
        return start <= begin < end
    return begin < end and finish > start


def readable(payload: bytes) -> Calendar | None:
    """Parse one stored resource for patching, or None when it holds no event."""
    try:
        stored = Calendar.from_ical(payload)
    except (ValueError, IndexError, KeyError, TypeError):
        return None
    if not isinstance(stored, Calendar) or not stored.walk("VEVENT"):
        return None
    return stored


def master_of(stored: Calendar, uid: str | None) -> Event:
    """The VEVENT a change is meant for: the series itself rather than an override."""
    events = stored.walk("VEVENT")
    for event in events:
        if "RECURRENCE-ID" not in event and (uid is None or str(event.get("UID")) == uid):
            return event
    return events[0]


def patch(
    stored: Calendar, *, uid: str | None, title: str | None, start: Moment | None,
    end: Moment | None, rrule: Any, alarm_minutes: Any, location: str | None,
    description: str | None, now: datetime | None = None, reshape: bool = False,
) -> None:
    """Change the named properties of one stored event and nothing else."""
    event = master_of(stored, uid)
    old_title = str(event.get("SUMMARY") or "")
    if title is not None:
        replace(event, "SUMMARY", title)
        for alarm in event.walk("VALARM"):
            if str(alarm.get("DESCRIPTION") or "") == old_title:
                replace(alarm, "DESCRIPTION", title)
    for name, value in (("LOCATION", location), ("DESCRIPTION", description)):
        if value is not None:
            event.pop(name, None)
            if value:
                event.add(name, value)
    if start is not None or end is not None:
        retime(event, start, end, reshape=reshape)
    if rrule is not KEEP:
        event.pop("RRULE", None)
        if rule := rule_of(rrule):
            event.add("RRULE", vRecur.from_ical(rule))
    if alarm_minutes is not KEEP:
        event.subcomponents = [item for item in event.subcomponents if item.name != "VALARM"]
        if alarm_minutes is not None:
            alarm = Alarm()
            alarm.add("ACTION", "DISPLAY")
            alarm.add("DESCRIPTION", title or old_title or "Reminder")
            alarm.add("TRIGGER", timedelta(minutes=-int(alarm_minutes)))
            event.add_component(alarm)
    moment = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    replace(event, "DTSTAMP", moment)
    replace(event, "LAST-MODIFIED", moment)
    sequence = event.get("SEQUENCE")
    replace(event, "SEQUENCE", int(sequence) + 1 if str(sequence or "").isdigit() else 1)
    try:
        stored.add_missing_timezones()
    except (ValueError, KeyError):
        pass


def replace(component: Any, name: str, value: Any) -> None:
    component.pop(name, None)
    component.add(name, value)


def retime(event: Event, start: Moment | None, end: Moment | None, *, reshape: bool = False) -> None:
    """Move an event, writing each moment in the form its DTSTART already had.

    With ``reshape`` the moments are written as given, so a date makes the event all-day
    and a time makes an all-day event timed.
    """
    old = event.get("DTSTART")
    old_start = getattr(old, "dt", None)
    old_end_prop = event.get("DTEND")
    old_end = getattr(old_end_prop, "dt", None)
    if reshape and start is not None and end is not None:
        replace(event, "DTSTART", start)
        event.pop("DURATION", None)
        replace(event, "DTEND", end)
        return
    if end is None and start is not None and old_start is not None and old_end is not None:
        try:
            end = start + (old_end - old_start)
        except TypeError:
            end = None
    if start is not None:
        replace(event, "DTSTART", shaped(start, old_start))
    if end is not None:
        written = shaped(end, old_start)
        begin = getattr(event.get("DTSTART"), "dt", None)
        if is_day(written) and is_day(begin) and written <= begin:
            written = begin + timedelta(days=1)
        if "DURATION" in event and "DTEND" not in event and begin is not None:
            replace(event, "DURATION", as_comparable(written, begin) - as_comparable(begin, begin))
        else:
            replace(event, "DTEND", written)


def as_comparable(moment: Moment, like: Moment) -> Any:
    if is_day(like) and not is_day(moment):
        return moment.date()
    return moment


def shaped(moment: Moment, like: Moment | None) -> Moment:
    """Write ``moment`` as a date, a UTC time, a zoned time or a floating time like ``like``."""
    if is_day(like):
        return moment.date() if isinstance(moment, datetime) else moment
    if is_day(moment) or like is None:
        return moment
    if like.tzinfo is None:
        return moment.replace(tzinfo=None)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=like.tzinfo)
    return moment.astimezone(like.tzinfo)


def icalendar(
    *, uid: str, title: str, start: Moment, end: Moment, rrule: str | None = None,
    alarm_minutes: int | None = None, stamp: datetime | None = None, location: str | None = None,
    description: str | None = None,
) -> str:
    """Build the one-event iCalendar resource that Biflok writes.

    A ``date`` start writes an all-day event; its end is the day after its last day.
    """
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
    ]
    if is_day(start):
        last = end.date() if isinstance(end, datetime) else end
        if last <= start:
            last = start + timedelta(days=1)
        period = [f"DTSTART;VALUE=DATE:{start:%Y%m%d}", f"DTEND;VALUE=DATE:{last:%Y%m%d}"]
    else:
        zone = start.tzinfo
        anchored = rrule and isinstance(zone, ZoneInfo) and zone.key != "UTC"
        if anchored:
            lines.extend(timezone_component(zone.key, start.year).splitlines())
            period = [
                f"DTSTART;TZID={zone.key}:{start:%Y%m%dT%H%M%S}",
                f"DTEND;TZID={zone.key}:{end.astimezone(zone):%Y%m%dT%H%M%S}",
            ]
        else:
            period = [f"DTSTART:{stamp_of(start)}", f"DTEND:{stamp_of(end)}"]
    lines.extend([
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp_of(stamp or datetime.now(timezone.utc))}",
        *period,
        f"SUMMARY:{escape(title)}",
    ])
    if location:
        lines.append(f"LOCATION:{escape(location)}")
    if description:
        lines.append(f"DESCRIPTION:{escape(description)}")
    if rule := rule_of(rrule):
        lines.append(f"RRULE:{rule}")
    if alarm_minutes is not None:
        lines.extend([
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{escape(title)}",
            f"TRIGGER:-PT{int(alarm_minutes)}M",
            "END:VALARM",
        ])
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    return "\r\n".join(fold(line) for line in lines) + "\r\n"


def fold(line: str, limit: int = 75) -> str:
    """Fold a content line at 75 octets, as RFC 5545 asks, without splitting a character."""
    encoded = line.encode()
    if len(encoded) <= limit:
        return line
    parts: list[str] = []
    current = ""
    size = 0
    for character in line:
        width = len(character.encode())
        if size + width > (limit if not parts else limit - 1):
            parts.append(current)
            current, size = "", 0
        current += character
        size += width
    parts.append(current)
    return "\r\n ".join(parts)


@lru_cache(maxsize=64)
def timezone_component(zone: str, year: int) -> str:
    from icalendar import Timezone

    return Timezone.from_tzid(
        zone, first_date=date(max(1, year - 1), 1, 1),
        last_date=date(min(9999, year + 25), 1, 1),
    ).to_ical().decode()


def stamp_of(moment: datetime) -> str:
    """Name an instant the way a CalDAV time-range and a DTSTART ask for it."""
    return moment.astimezone(timezone.utc).strftime(STAMP)


def escape(value: str) -> str:
    """Escape the characters an iCalendar text property cannot carry as they are."""
    return (value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def unescape(value: str) -> str:
    """Read back what :func:`escape` wrote, and nothing else."""
    out: list[str] = []
    index = 0
    while index < len(value):
        character = value[index]
        if character == "\\" and index + 1 < len(value):
            following = value[index + 1]
            out.append("\n" if following in "nN" else following)
            index += 2
            continue
        out.append(character)
        index += 1
    return "".join(out)
