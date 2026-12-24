"""Several calendars on one CalDAV account: listing, choosing, reading and writing (no database)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from test_calendar import CALENDAR, SECRET, Fake, icalendar, multistatus

from biflok import caldav, calendar_sources
from biflok.caldav import CalendarAccount, CalendarClient

HOME = "https://cloud.example/remote.php/dav/calendars/me/"
WORK = HOME + "work/"
FAMILY = HOME + "family/"
TASKS = HOME + "tasks/"


def prop_response(href: str, props: str) -> str:
    return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")


def dav(*responses: str) -> str:
    return ('<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:" '
            'xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/">'
            + "".join(responses) + "</d:multistatus>")


def calendar_props(name: str, color: str, comps: str = "VEVENT", write: bool = True) -> str:
    privileges = "<d:privilege><d:read/></d:privilege>" + (
        "<d:privilege><d:write/></d:privilege>" if write else "")
    return ("<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
            f"<d:displayname>{name}</d:displayname><a:calendar-color>{color}FF</a:calendar-color>"
            f"<c:supported-calendar-component-set><c:comp name=\"{comps}\"/></c:supported-calendar-component-set>"
            f"<d:current-user-privilege-set>{privileges}</d:current-user-privilege-set>")


def nextcloud(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if request.method == "PROPFIND" and request.headers.get("Depth") == "0":
        return httpx.Response(207, text=dav(prop_response(
            "/remote.php/dav/calendars/me/personal/",
            "<d:current-user-principal><d:href>/remote.php/dav/principals/users/me/</d:href>"
            "</d:current-user-principal>")) if "principals" not in url else dav(prop_response(
            "/remote.php/dav/principals/users/me/",
            "<c:calendar-home-set><d:href>/remote.php/dav/calendars/me/</d:href></c:calendar-home-set>")))
    if request.method == "PROPFIND":
        return httpx.Response(207, text=dav(
            prop_response("/remote.php/dav/calendars/me/", "<d:resourcetype><d:collection/></d:resourcetype>"),
            prop_response("/remote.php/dav/calendars/me/personal/", calendar_props("Personal", "#0082c9")),
            prop_response("/remote.php/dav/calendars/me/work/", calendar_props("Work", "#e9322d")),
            prop_response("/remote.php/dav/calendars/me/family/",
                          calendar_props("Family (shared)", "#3d9970", write=False)),
            prop_response("/remote.php/dav/calendars/me/tasks/", calendar_props("Tasks", "#999999", "VTODO")),
            prop_response("https://evil.example/cal/", calendar_props("Elsewhere", "#000000")),
        ))
    if request.method == "REPORT":
        name = url.rstrip("/").rsplit("/", 1)[-1]
        return httpx.Response(207, text=multistatus((
            f"/remote.php/dav/calendars/me/{name}/{name}-event.ics",
            icalendar(uid=f"{name}-event", summary=name.title(), start="20270105T090000Z",
                      end="20270105T100000Z"))))
    return httpx.Response(201)


def test_discovery_lists_event_calendars_on_the_same_server_with_colours():
    fake = Fake(nextcloud)
    client = CalendarClient(CalendarAccount(CALENDAR, "me", SECRET), transport=fake.transport())
    found = asyncio.run(calendar_sources.discover(client))
    assert [(item["name"], item["color"], item["writable"]) for item in found] == [
        ("Family (shared)", "#3d9970", False), ("Personal", "#0082c9", True), ("Work", "#e9322d", True)]
    assert all(item["url"].startswith(HOME) for item in found)
    assert TASKS not in {item["url"] for item in found}


def test_a_selection_keeps_only_addresses_on_the_accounts_server():
    default, shown = caldav.chosen(CALENDAR, {
        "shown": [WORK, "https://evil.example/cal/", FAMILY, WORK], "default": WORK})
    assert default == WORK
    assert shown == (WORK, FAMILY)
    assert caldav.chosen(CALENDAR, {"default": "https://evil.example/cal/"}) == (CALENDAR + "/", ())
    assert caldav.chosen(CALENDAR, None) == (CALENDAR + "/", ())


def test_the_agenda_reads_every_shown_calendar_and_tags_each_event():
    fake = Fake(nextcloud)
    client = CalendarClient(CalendarAccount(CALENDAR, "me", SECRET, (CALENDAR + "/", WORK, FAMILY)),
                            transport=fake.transport())
    events = asyncio.run(client.agenda(datetime(2027, 1, 5, tzinfo=timezone.utc),
                                       datetime(2027, 1, 6, tzinfo=timezone.utc), "Europe/Copenhagen"))
    assert sorted((event["summary"], event["calendar"]) for event in events) == [
        ("Family", FAMILY), ("Personal", CALENDAR + "/"), ("Work", WORK)]
    assert [str(request.url) for request in fake.requests] == [CALENDAR, WORK.rstrip("/"), FAMILY.rstrip("/")]


def test_a_failing_extra_calendar_does_not_hide_the_others():
    def answer(request):
        if "family" in str(request.url):
            return httpx.Response(404)
        return nextcloud(request)

    client = CalendarClient(CalendarAccount(CALENDAR, "me", SECRET, (CALENDAR + "/", FAMILY)),
                            transport=Fake(answer).transport())
    events = asyncio.run(client.agenda(datetime(2027, 1, 5, tzinfo=timezone.utc),
                                       datetime(2027, 1, 6, tzinfo=timezone.utc)))
    assert [event["summary"] for event in events] == ["Personal"]


def test_one_calendar_is_read_as_before_without_a_calendar_tag():
    client = CalendarClient(CalendarAccount(CALENDAR, "me", SECRET), transport=Fake(nextcloud).transport())
    events = asyncio.run(client.agenda(datetime(2027, 1, 5, tzinfo=timezone.utc),
                                       datetime(2027, 1, 6, tzinfo=timezone.utc)))
    assert "calendar" not in events[0]


def test_new_events_go_into_another_calendar_only_on_the_same_server():
    fake = Fake(nextcloud)
    client = CalendarClient(CalendarAccount(CALENDAR, "me", SECRET, (CALENDAR + "/", WORK)),
                            transport=fake.transport())
    assert client.owns(WORK) and not client.owns(FAMILY)
    written = asyncio.run(client.for_calendar(WORK).create_event(
        title="Review", start=datetime(2027, 1, 5, 9, tzinfo=timezone.utc),
        end=datetime(2027, 1, 5, 10, tzinfo=timezone.utc)))
    assert written["href"].startswith(WORK)
    with pytest.raises(LookupError):
        client.for_calendar("https://evil.example/cal/")


def test_a_uid_is_found_in_any_shown_calendar():
    client = CalendarClient(CalendarAccount(CALENDAR, "me", SECRET, (CALENDAR + "/", WORK)),
                            transport=Fake(lambda request: httpx.Response(207, text=multistatus(
                                (WORK + "work-event.ics", icalendar(
                                    uid="work-event", summary="Work", start="20270105T090000Z",
                                    end="20270105T100000Z"))) if "work" in str(request.url)
                                else multistatus())).transport())
    target = asyncio.run(client.deletion_target("work-event", "UTC"))
    assert target is not None and target["href"].startswith(WORK)


def test_listing_marks_shown_and_default():
    calendars = [{"url": CALENDAR + "/", "name": "Personal", "color": None, "writable": True},
                 {"url": WORK, "name": "Work", "color": None, "writable": True}]
    view = calendar_sources.listing(calendars, {}, CALENDAR)
    assert [(item["shown"], item["default"]) for item in view["calendars"]] == [(True, True), (False, False)]
    view = calendar_sources.listing(calendars, {"shown": [WORK, CALENDAR]}, WORK)
    assert view["default"] == WORK
    assert [(item["shown"], item["default"]) for item in view["calendars"]] == [(True, False), (True, True)]
