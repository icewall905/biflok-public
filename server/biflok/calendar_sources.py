"""The calendars on a person's CalDAV account, and which of them Biflok shows.

A CalDAV account is saved with the address of one calendar. A Nextcloud user usually has
several (personal, work, a shared family calendar, subscriptions), so this lists every
calendar in the principal's calendar home (``current-user-principal`` →
``calendar-home-set`` → ``PROPFIND Depth: 1``) with its name and colour, and keeps the
person's choice as the ``calendar_selection`` preference: the calendars to show and the one
new events go into. :func:`caldav.account_for` reads that choice, so the Calendar page, the
chat's calendar tools and the calendar bee all see the same calendars.

Task lists (collections that hold only VTODO) are left out. Every address must be on the
account's own server; a calendar elsewhere is never offered, so the account's password is
never sent to another host.
"""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ElementTree
from typing import Annotated, Any
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import caldav
from .admin import User
from .caldav import CalendarClient, collection_key, same_server
from .mailsend.api import own_person

router = APIRouter(prefix="/admin/api/calendar", tags=["calendar"])

DAV = "{DAV:}"
CALDAV = "{urn:ietf:params:xml:ns:caldav}"
APPLE = "{http://apple.com/ns/ical/}"
PROBE = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
    'xmlns:a="http://apple.com/ns/ical/"><d:prop><d:resourcetype/><d:displayname/>'
    '<d:current-user-principal/><c:calendar-home-set/><a:calendar-color/><a:calendar-order/>'
    '<c:supported-calendar-component-set/><d:current-user-privilege-set/></d:prop></d:propfind>'
)
COLOR = re.compile(r"^#[0-9a-fA-F]{6}")
CACHE_SECONDS = 600
MAX_CALENDARS = 50
_cache: dict[str, tuple[float, list[dict]]] = {}


def resources(payload: bytes) -> list[dict]:
    """One dict per resource of a PROPFIND multistatus, with the calendar properties."""
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError:
        return []
    found = []
    for response in root.iter(f"{DAV}response"):
        def href_in(tag: str, node=response) -> str | None:
            item = node.find(f".//{tag}/{DAV}href")
            return item.text.strip() if item is not None and item.text else None
        components = [node.get("name", "").upper()
                      for node in response.iter(f"{CALDAV}comp")]
        privileges = {child.tag for node in response.iter(f"{DAV}privilege") for child in node}
        color = (response.findtext(f".//{APPLE}calendar-color") or "").strip()
        order = (response.findtext(f".//{APPLE}calendar-order") or "").strip()
        found.append({
            "href": (response.findtext(f"{DAV}href") or "").strip(),
            "name": (response.findtext(f".//{DAV}displayname") or "").strip(),
            "calendar": response.find(f".//{DAV}resourcetype/{CALDAV}calendar") is not None,
            "principal": href_in(f"{DAV}current-user-principal"),
            "home": href_in(f"{CALDAV}calendar-home-set"),
            "color": color[:7].lower() if COLOR.match(color) else None,
            "order": int(order) if order.lstrip("-").isdigit() else None,
            "components": components,
            "writable": not privileges or bool(privileges & {f"{DAV}write", f"{DAV}write-content",
                                                              f"{DAV}all", f"{DAV}bind"}),
        })
    return found


async def _propfind(client: CalendarClient, url: str, depth: str) -> list[dict]:
    response = await client.request("PROPFIND", url, content=PROBE.encode(), headers={
        "Depth": depth, "Content-Type": "application/xml; charset=utf-8"})
    if response.status_code in caldav.REJECTED:
        raise LookupError("The calendar server rejected those credentials.")
    if response.status_code not in (200, 207):
        raise LookupError(f"The calendar server answered {response.status_code} when asked for its calendars.")
    return resources(response.content)


async def discover(client: CalendarClient) -> list[dict]:
    """Every event calendar in the account's calendar home: url, name, colour, writable."""
    start = client.url
    here = await _propfind(client, start, "0")
    principal = next((item["principal"] for item in here if item["principal"]), None)
    home = next((item["home"] for item in here if item["home"]), None)
    if principal and not home:
        principal_url = urljoin(f"{start}/", principal)
        home = next((item["home"] for item in await _propfind(client, principal_url, "0")
                     if item["home"]), None)
        base = principal_url
    else:
        base = f"{start}/"
    if not home:
        # No home to list: the saved calendar is the only one we know.
        own = next((item for item in here if item["calendar"]), None)
        return [{"url": collection_key(start), "name": (own or {}).get("name") or "Calendar",
                 "color": (own or {}).get("color"), "writable": True}]
    home_url = urljoin(base, home)
    if not same_server(start, home_url):
        raise LookupError("The calendar server pointed at another server for your calendars.")
    calendars = []
    for item in await _propfind(client, home_url, "1"):
        if not item["calendar"] or not item["href"]:
            continue
        if item["components"] and "VEVENT" not in item["components"]:
            continue  # a task list
        url = collection_key(urljoin(home_url, item["href"]))
        if not same_server(start, url):
            continue
        calendars.append({"url": url, "name": item["name"] or url.rstrip("/").rsplit("/", 1)[-1],
                          "color": item["color"], "writable": item["writable"],
                          "order": item["order"]})
    calendars.sort(key=lambda item: (item["order"] is None, item["order"] or 0, item["name"].casefold()))
    for item in calendars:
        item.pop("order", None)
    if not any(item["url"] == collection_key(start) for item in calendars):
        calendars.insert(0, {"url": collection_key(start), "name": "Calendar", "color": None, "writable": True})
    return calendars[:MAX_CALENDARS]


async def raw_client(state: Any, person: str) -> CalendarClient:
    """The person's account at its saved address, whatever they chose to show."""
    account = await caldav.account_for(state.db, getattr(state, "secret_box", None), person)
    return CalendarClient(account, transport=getattr(state, "caldav_transport", None))


async def calendars_of(state: Any, person: str, *, fresh: bool = False) -> list[dict]:
    client = await raw_client(state, person)
    key = f"{person}:{client.account.username}:{client.url}"
    cached = _cache.get(key)
    if cached and not fresh and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    try:
        found = await discover(client)
    except httpx.HTTPError:
        raise LookupError("Could not reach the calendar server.") from None
    _cache[key] = (time.monotonic(), found)
    return found


async def saved_selection(engine: AsyncEngine, person: str) -> dict:
    async with engine.connect() as connection:
        value = await connection.scalar(text("""
            SELECT value FROM person_preferences WHERE person_key = :person AND key = :key
        """), {"person": person, "key": caldav.SELECTION_KEY})
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    return value if isinstance(value, dict) else {}


def listing(calendars: list[dict], selection: dict, default_url: str) -> dict:
    """The calendars with whether each is shown and which takes new events."""
    shown = {collection_key(url) for url in selection.get("shown") or [] if isinstance(url, str)}
    default = collection_key(default_url)
    if not shown:
        shown = {default}
    return {"default": default, "calendars": [
        {**item, "shown": item["url"] in shown, "default": item["url"] == default}
        for item in calendars]}


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shown: Annotated[list[Annotated[str, StringConstraints(max_length=2000)]],
                     Field(min_length=1, max_length=MAX_CALENDARS)]
    default: Annotated[str, StringConstraints(max_length=2000)]


@router.get("/calendars")
async def get_calendars(request: Request, user: User, fresh: bool = False) -> dict:
    """Every calendar on the person's account, and which ones Biflok shows."""
    person = await own_person(request, user)
    state = request.app.state
    try:
        calendars = await calendars_of(state, person, fresh=fresh)
        client = await raw_client(state, person)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    return listing(calendars, await saved_selection(state.db, person), client.url)


@router.put("/calendars")
async def put_calendars(request: Request, user: User, data: Selection) -> dict:
    """Choose the calendars to show and the one new events go into."""
    person = await own_person(request, user)
    state = request.app.state
    try:
        calendars = await calendars_of(state, person)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    known = {item["url"]: item for item in calendars}
    shown = list(dict.fromkeys(collection_key(url) for url in data.shown))
    default = collection_key(data.default)
    if any(url not in known for url in [*shown, default]):
        raise HTTPException(422, "Choose calendars from your account's list.")
    if not known[default]["writable"]:
        raise HTTPException(422, "New events cannot go into a read-only calendar.")
    if default not in shown:
        shown.insert(0, default)
    selection = {"shown": shown, "default": default}
    async with state.db.begin() as connection:
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, :key, CAST(:value AS jsonb), 'explicit', 1)
            ON CONFLICT (person_key, key) DO UPDATE SET value = excluded.value,
                source = 'explicit', confidence = 1, source_turn_id = NULL,
                updated_at = clock_timestamp()
        """), {"person": person, "key": caldav.SELECTION_KEY, "value": json.dumps(selection)})
    return listing(calendars, selection, default)
