"""Read the speaker's film library (Jellyfin) and ask for something new to watch (Jellyseerr).

Both services are the speaker's own accounts (kinds ``jellyfin`` and ``jellyseerr``: a URL
and one sealed API key), read fresh on every call, so the model can say what to look for
but never whose server to look in. Jellyfin is only read. Jellyseerr is read, and its one
write is a request for a film or a series, which is what the service exists to take.

A Jellyfin API key made on the dashboard belongs to no user, so what a person is watching
is read for the Jellyfin user the account names (its user name), and failing that for the
user the key itself signs in as.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from pydantic import Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..settings_store import SecretBox, SecretStorageUnavailable
from .registry import Tool, ToolArguments, ToolOutput

# Adults only: the account is an adult's own, as mail and the homelab hub are.
ADULTS = frozenset({"adult"})
TIMEOUT = httpx.Timeout(12, connect=5)
SHOWN = 8
OVERVIEW = 240
TICKS_PER_MINUTE = 600_000_000
WATCH_WORDS = (
    "movie", "movies", "film", "films", "show", "shows", "series", "episode", "episodes",
    "season", "documentary", "watch", "watching", "watched", "tv show", "tv shows",
)
JELLYFIN_KEYWORDS = WATCH_WORDS + (
    "jellyfin", "library", "continue watching", "where was i", "where did i leave off",
    "recently added", "new on", "playing", "do we have", "have we got",
)
JELLYSEERR_KEYWORDS = WATCH_WORDS + (
    "jellyseerr", "jellyseer", "request", "requested", "requests", "download", "get the",
    "add the", "available", "coming", "pending",
)
# Jellyseerr's media status codes, in words.
AVAILABILITY = {1: "unknown", 2: "pending", 3: "processing", 4: "partly available", 5: "available",
                6: "deleted"}
REQUEST_STATUS = {1: "waiting for approval", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}
Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class Unavailable(LookupError):
    """The service cannot be read for this person; the message says why, in words."""


@dataclass(frozen=True)
class Account:
    url: str
    secret: str
    username: str | None


OpenAccount = Callable[[], Awaitable[Account | None]]


async def account_for(engine: AsyncEngine, box: SecretBox | None, person_key: str, kind: str) -> Account | None:
    """The person's own enabled account of this kind, decrypted; ``None`` when they have none."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT config, secret FROM person_accounts
            WHERE person_key = :person_key AND kind = :kind AND enabled
            ORDER BY verified_at DESC NULLS LAST, id LIMIT 1
        """), {"person_key": person_key, "kind": kind})).mappings().first()
    if row is None:
        return None
    config = row["config"] or {}
    url = str(config.get("url") or "").strip().rstrip("/")
    if not url or not row["secret"]:
        return None
    if box is None:
        raise Unavailable(f"Your {kind.capitalize()} account is saved but cannot be read right now.")
    try:
        secret = box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        raise Unavailable(f"Your {kind.capitalize()} account is saved but cannot be read right now.") from None
    if not secret:
        return None
    username = str(config.get("username") or "").strip() or None
    return Account(url=url, secret=secret, username=username)


def opener(engine: AsyncEngine, box: SecretBox | None, person_key: str, kind: str) -> OpenAccount:
    async def open_account() -> Account | None:
        return await account_for(engine, box, person_key, kind)
    return open_account


def trimmed(words: object, limit: int = OVERVIEW) -> str | None:
    if not isinstance(words, str) or not words.strip():
        return None
    words = " ".join(words.split())
    return words if len(words) <= limit else words[:limit - 1].rstrip() + "…"


def kept(item: dict) -> dict:
    return {key: value for key, value in item.items() if value not in (None, "", [], {})}


def unavailable(service: str, error: Exception) -> ToolOutput:
    return ToolOutput({"outcome": f"{service}_unavailable", "message": str(error)}, verified=False)


async def fetch(account: Account, service: str, method: str, path: str, *, headers: dict,
                transport: httpx.AsyncBaseTransport | None, **request) -> object:
    """One call to the service; a transport error or refusal becomes words, never the key."""
    try:
        async with httpx.AsyncClient(base_url=account.url, headers=headers, timeout=TIMEOUT,
                                     transport=transport, trust_env=False) as client:
            response = await client.request(method, path, **request)
    except httpx.TimeoutException:
        raise Unavailable(f"{service} did not answer in time.") from None
    except (httpx.HTTPError, UnicodeError):
        raise Unavailable(f"Could not reach {service}.") from None
    if response.status_code in (401, 403):
        raise Unavailable(f"{service} refused the saved API key.")
    if response.status_code == 404:
        raise Unavailable(f"{service} has no such item.")
    if response.status_code >= 400:
        message = ""
        try:
            body = response.json()
            message = str(body.get("message") or "") if isinstance(body, dict) else ""
        except ValueError:
            pass
        raise Unavailable(trimmed(message, 200) or f"{service} answered {response.status_code}.")
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        raise Unavailable(f"{service} answered with something that is not JSON.") from None


# ---------------------------------------------------------------------------- Jellyfin

JELLYFIN = "Jellyfin"
MISSING_JELLYFIN = "No Jellyfin server is connected for you yet; add one under Accounts."
FIELDS = "Overview,ProductionYear,Genres,CommunityRating,RunTimeTicks,UserData"


def minutes(ticks: object) -> int | None:
    return round(ticks / TICKS_PER_MINUTE) if isinstance(ticks, int | float) and ticks > 0 else None


def film(item: dict) -> dict:
    """What a speaker needs to know about one library item."""
    data = item.get("UserData") if isinstance(item.get("UserData"), dict) else {}
    episode = None
    if item.get("Type") == "Episode":
        season, number = item.get("ParentIndexNumber"), item.get("IndexNumber")
        if isinstance(season, int) and isinstance(number, int):
            episode = f"S{season:02d}E{number:02d}"
    progress = data.get("PlayedPercentage")
    return kept({
        "title": item.get("Name"),
        "series": item.get("SeriesName"),
        "episode": episode,
        "type": item.get("Type"),
        "year": item.get("ProductionYear"),
        "genres": (item.get("Genres") or [])[:3],
        "rating": round(item["CommunityRating"], 1) if isinstance(item.get("CommunityRating"), int | float) else None,
        "minutes": minutes(item.get("RunTimeTicks")),
        "watched": True if data.get("Played") else None,
        "progress_percent": round(progress) if isinstance(progress, int | float) and progress > 0 else None,
        "about": trimmed(item.get("Overview")),
    })


class SearchArguments(ToolArguments):
    q: Words = Field(description="Words from the title, such as Bluey or Dune")
    kind: Literal["any", "movie", "series"] = Field(default="any", description="Only films or only series")


class LatestArguments(ToolArguments):
    kind: Literal["any", "movie", "series"] = Field(default="any", description="Only films or only series")


class NoArguments(ToolArguments):
    """Nothing to choose."""


TYPES = {"any": "Movie,Series", "movie": "Movie", "series": "Series"}


async def jellyfin_call(found: Account, method: str, path: str,
                        transport: httpx.AsyncBaseTransport | None = None, **request) -> object:
    return await fetch(found, JELLYFIN, method, path, transport=transport, **request,
                       headers={"Authorization": f'MediaBrowser Token="{found.secret}"'})


async def jellyfin_user(found: Account, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """The Jellyfin user whose progress is meant: the named one, else the key's own."""
    if found.username is None:
        try:
            me = await jellyfin_call(found, "GET", "/Users/Me", transport)
        except Unavailable:
            me = None
        if isinstance(me, dict) and me.get("Id"):
            return str(me["Id"])
        raise Unavailable("Set your Jellyfin user name on the Jellyfin account, so Biflok "
                          "knows whose progress to read.")
    users = await jellyfin_call(found, "GET", "/Users", transport)
    for user in users if isinstance(users, list) else []:
        if isinstance(user, dict) and str(user.get("Name", "")).casefold() == found.username.casefold():
            return str(user["Id"])
    raise Unavailable(f"Jellyfin has no user called {found.username}.")


def jellyfin_tools(open_account: OpenAccount | None = None,
                   transport: httpx.AsyncBaseTransport | None = None) -> list[Tool]:
    """Bind one person's Jellyfin server to the read tools."""

    async def account() -> Account:
        found = await open_account() if open_account is not None else None
        if found is None:
            raise Unavailable(MISSING_JELLYFIN)
        return found

    async def get(found: Account, path: str, **params) -> object:
        return await jellyfin_call(found, "GET", path, transport, params=params)

    async def user_id(found: Account) -> str:
        return await jellyfin_user(found, transport)

    async def as_user(found: Account) -> dict:
        """Read as the person's Jellyfin user when there is one: without a user Jellyfin
        folds films into their box sets, so "what is new" would list collections."""
        try:
            return {"userId": await user_id(found)}
        except Unavailable:
            return {}

    def items(answer: object) -> list[dict]:
        listed = answer.get("Items") if isinstance(answer, dict) else answer
        return [item for item in listed or [] if isinstance(item, dict)]

    async def search(arguments: ToolArguments) -> ToolOutput:
        assert isinstance(arguments, SearchArguments)
        try:
            found = await account()
            answer = await get(found, "/Items", searchTerm=arguments.q, Recursive="true",
                               IncludeItemTypes=TYPES[arguments.kind], Limit=SHOWN, Fields=FIELDS,
                               **await as_user(found))
        except Unavailable as error:
            return unavailable("jellyfin", error)
        results = [film(item) for item in items(answer)]
        return ToolOutput({"query": arguments.q, "count": len(results), "results": results,
                           "note": "These are in the household's own library and can be played now."
                           if results else "Nothing by that name is in the library."})

    async def latest(arguments: ToolArguments) -> ToolOutput:
        assert isinstance(arguments, LatestArguments)
        try:
            found = await account()
            answer = await get(found, "/Items", Recursive="true", SortBy="DateCreated",
                               SortOrder="Descending", IncludeItemTypes="Movie,Episode"
                               if arguments.kind == "any" else
                               ("Movie" if arguments.kind == "movie" else "Episode"),
                               ExcludeItemTypes="BoxSet", Limit=SHOWN, Fields=FIELDS, **await as_user(found))
        except Unavailable as error:
            return unavailable("jellyfin", error)
        return ToolOutput({"recently_added": [film(item) for item in items(answer)]})

    async def resume(arguments: ToolArguments) -> ToolOutput:
        try:
            found = await account()
            user = await user_id(found)
            answer = await get(found, f"/Users/{user}/Items/Resume", Limit=SHOWN, Fields=FIELDS,
                               MediaTypes="Video")
            upcoming = await get(found, "/Shows/NextUp", userId=user, Limit=SHOWN, Fields=FIELDS)
        except Unavailable as error:
            return unavailable("jellyfin", error)
        return ToolOutput({"in_progress": [film(item) for item in items(answer)],
                           "next_up": [film(item) for item in items(upcoming)]})

    async def playing(arguments: ToolArguments) -> ToolOutput:
        try:
            found = await account()
            answer = await get(found, "/Sessions", ActiveWithinSeconds=600)
        except Unavailable as error:
            return unavailable("jellyfin", error)
        now = []
        for watching in answer if isinstance(answer, list) else []:
            item = watching.get("NowPlayingItem") if isinstance(watching, dict) else None
            if not isinstance(item, dict):
                continue
            state = watching.get("PlayState") if isinstance(watching.get("PlayState"), dict) else {}
            length, at = item.get("RunTimeTicks"), state.get("PositionTicks")
            now.append(kept({**film(item), "about": None, "user": watching.get("UserName"),
                             "device": watching.get("DeviceName"), "paused": True if state.get("IsPaused") else None,
                             "minutes_left": minutes(length - at) if isinstance(length, int) and isinstance(at, int)
                             else None}))
        return ToolOutput({"playing": now} if now else {"playing": [], "note": "Nothing is playing on Jellyfin."})

    return [
        Tool("jellyfin.search",
             "Look in the household's own Jellyfin library for a film or series by title: "
             "whether it is there to watch, its year, length, rating and what it is about.",
             SearchArguments, search, "read", ADULTS, target_source="context", keywords=JELLYFIN_KEYWORDS),
        Tool("jellyfin.latest",
             "What was added to the Jellyfin library most recently: new films and episodes.",
             LatestArguments, latest, "read", ADULTS, target_source="context", keywords=JELLYFIN_KEYWORDS),
        Tool("jellyfin.continue",
             "What the speaker was part-way through on Jellyfin, and the next episode of each "
             "series they follow, for \"where was I\" and \"what should I watch next\".",
             NoArguments, resume, "read", ADULTS, target_source="context", keywords=JELLYFIN_KEYWORDS),
        Tool("jellyfin.playing",
             "What is playing on Jellyfin right now, on which device, for whom and how long is left.",
             NoArguments, playing, "read", ADULTS, target_source="context", keywords=JELLYFIN_KEYWORDS),
    ]


# ---------------------------------------------------------------------------- Jellyseerr

JELLYSEERR = "Jellyseerr"
MISSING_JELLYSEERR = "No Jellyseerr is connected for you yet; add one under Accounts."
REQUESTS_SHOWN = 6
# Where a Jellyseerr user's name may be, most specific first: a Jellyfin sign-in wins over
# a local account that happens to share the name.
SEERR_USER_FIELDS = ("jellyfinUsername", "username", "displayName", "email")


def title_of(result: dict) -> dict:
    """One search result: what it is, when, and whether the house already has it."""
    media = result.get("mediaInfo") if isinstance(result.get("mediaInfo"), dict) else {}
    date = result.get("releaseDate") or result.get("firstAirDate") or ""
    return kept({
        "tmdb_id": result.get("id"),
        "type": result.get("mediaType"),
        "title": result.get("title") or result.get("name"),
        "year": int(date[:4]) if isinstance(date, str) and date[:4].isdigit() else None,
        "status": AVAILABILITY.get(media.get("status"), "not requested") if media else "not requested",
        "about": trimmed(result.get("overview"), 200),
    })


class SeerrSearchArguments(ToolArguments):
    q: Words = Field(description="The title to look up, such as Dune or The Bear")


class RequestsArguments(ToolArguments):
    filter: Literal["all", "pending", "approved", "processing", "available", "failed"] = Field(
        default="all", description="Which requests to list")


class RequestArguments(ToolArguments):
    tmdb_id: Annotated[int, Field(ge=1, description="The tmdb_id jellyseerr.search returned")]
    media_type: Literal["movie", "tv"] = Field(description="movie or tv, as jellyseerr.search said")
    seasons: list[Annotated[int, Field(ge=0, le=200)]] | Literal["all"] = Field(
        default="all", description="For tv: the season numbers wanted, or all")


async def acting_as(found: Account, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Jellyseerr's API key is the whole server's and signs in as its owner, so an
    account that names a user acts as that user (``X-Api-User``): a request is then
    filed under the person who asked, not under whoever made the key."""
    if found.username is None:
        return {}
    answer = await fetch(found, JELLYSEERR, "GET", "/api/v1/user", transport=transport,
                         headers={"X-Api-Key": found.secret}, params={"take": 100})
    users = [user for user in (answer.get("results") if isinstance(answer, dict) else None) or []
             if isinstance(user, dict)]
    wanted = found.username.casefold()
    for field in SEERR_USER_FIELDS:
        for user in users:
            if str(user.get(field) or "").casefold() == wanted and user.get("id") is not None:
                return {"X-Api-User": str(user["id"])}
    raise Unavailable(f"Jellyseerr has no user called {found.username}.")


async def seerr_call(found: Account, method: str, path: str,
                     transport: httpx.AsyncBaseTransport | None = None, *, user: dict | None = None,
                     **request) -> object:
    """One Jellyseerr call as the account's user; ``user`` saves looking that user up again."""
    who = await acting_as(found, transport) if user is None else user
    return await fetch(found, JELLYSEERR, method, path, transport=transport,
                       headers={"X-Api-Key": found.secret, **who}, **request)


def jellyseerr_tools(open_account: OpenAccount | None = None,
                     transport: httpx.AsyncBaseTransport | None = None) -> list[Tool]:
    """Bind one person's Jellyseerr to its search, request list and request tools."""

    async def account() -> Account:
        found = await open_account() if open_account is not None else None
        if found is None:
            raise Unavailable(MISSING_JELLYSEERR)
        return found

    async def call(found: Account, method: str, path: str, **request) -> object:
        return await seerr_call(found, method, path, transport, **request)

    async def search(arguments: ToolArguments) -> ToolOutput:
        assert isinstance(arguments, SeerrSearchArguments)
        try:
            found = await account()
            # Jellyseerr refuses a query whose spaces come as "+", so it is encoded by hand.
            answer = await call(found, "GET", f"/api/v1/search?query={quote(arguments.q, safe='')}&page=1")
        except Unavailable as error:
            return unavailable("jellyseerr", error)
        results = [title_of(result) for result in (answer.get("results") if isinstance(answer, dict) else None) or []
                   if isinstance(result, dict) and result.get("mediaType") in ("movie", "tv")]
        return ToolOutput({"query": arguments.q, "results": results[:SHOWN],
                           "note": "available means it is already in the library; to get one that is "
                                   "not, use jellyseerr.request with its tmdb_id and type."})

    async def title_for(found: Account, media: dict) -> str | None:
        kind, tmdb = media.get("mediaType"), media.get("tmdbId")
        if kind not in ("movie", "tv") or not isinstance(tmdb, int):
            return None
        try:
            details = await call(found, "GET", f"/api/v1/{kind}/{tmdb}")
        except Unavailable:
            return None
        return (details.get("title") or details.get("name")) if isinstance(details, dict) else None

    async def requests(arguments: ToolArguments) -> ToolOutput:
        assert isinstance(arguments, RequestsArguments)
        try:
            found = await account()
            answer = await call(found, "GET", "/api/v1/request",
                                params={"take": REQUESTS_SHOWN, "skip": 0, "sort": "added",
                                        "filter": arguments.filter})
        except Unavailable as error:
            return unavailable("jellyseerr", error)
        listed = []
        for request in (answer.get("results") if isinstance(answer, dict) else None) or []:
            if not isinstance(request, dict):
                continue
            media = request.get("media") if isinstance(request.get("media"), dict) else {}
            who = request.get("requestedBy") if isinstance(request.get("requestedBy"), dict) else {}
            listed.append(kept({
                "title": await title_for(found, media),
                "type": request.get("type"),
                "requested_by": who.get("displayName") or who.get("jellyfinUsername") or who.get("username"),
                "requested": str(request.get("createdAt") or "")[:10] or None,
                "request": REQUEST_STATUS.get(request.get("status")),
                "library": AVAILABILITY.get(media.get("status")),
            }))
        total = (answer.get("pageInfo") or {}).get("results") if isinstance(answer, dict) else None
        return ToolOutput({"filter": arguments.filter, "total": total, "latest": listed})

    async def make_request(arguments: ToolArguments) -> ToolOutput:
        assert isinstance(arguments, RequestArguments)
        body: dict = {"mediaType": arguments.media_type, "mediaId": arguments.tmdb_id}
        if arguments.media_type == "tv":
            body["seasons"] = arguments.seasons
        try:
            found = await account()
            answer = await call(found, "POST", "/api/v1/request", json=body)
        except Unavailable as error:
            return unavailable("jellyseerr", error)
        media = answer.get("media") if isinstance(answer, dict) and isinstance(answer.get("media"), dict) else {}
        title = await title_for(found, {"mediaType": arguments.media_type, "tmdbId": arguments.tmdb_id})
        return ToolOutput(kept({
            "outcome": "requested", "title": title, "type": arguments.media_type,
            "request": REQUEST_STATUS.get(answer.get("status")) if isinstance(answer, dict) else None,
            "library": AVAILABILITY.get(media.get("status")),
            "note": "It downloads on its own and turns up in Jellyfin once it is ready.",
        }), verified=True)

    return [
        Tool("jellyseerr.search",
             "Search Jellyseerr for a film or series by title, to see whether the household "
             "already has it (available), has asked for it (pending, processing) or not, and "
             "to find the tmdb_id a request needs.",
             SeerrSearchArguments, search, "read", ADULTS, target_source="context", keywords=JELLYSEERR_KEYWORDS),
        Tool("jellyseerr.requests",
             "List the latest requests on Jellyseerr: what was asked for, by whom, and whether "
             "it is approved, downloading or available yet.",
             RequestsArguments, requests, "read", ADULTS, target_source="context", keywords=JELLYSEERR_KEYWORDS),
        Tool("jellyseerr.request",
             "Ask Jellyseerr to get a film or series the household does not have yet. Only when "
             "the speaker asks for it to be requested, downloaded or added; look it up with "
             "jellyseerr.search first and pass that tmdb_id and type.",
             RequestArguments, make_request, "write", ADULTS, target_source="context",
             keywords=JELLYSEERR_KEYWORDS),
    ]


def media_tools(engine: AsyncEngine, box: SecretBox | None, person_key: str) -> list[Tool]:
    """The Jellyfin and Jellyseerr tools on one person's own accounts."""
    return [*jellyfin_tools(opener(engine, box, person_key, "jellyfin")),
            *jellyseerr_tools(opener(engine, box, person_key, "jellyseerr"))]
