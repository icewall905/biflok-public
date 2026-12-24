"""The Media bee's page: discover titles, browse the library and look after requests.

Everything runs on the signed-in adult's own Jellyfin and Jellyseerr accounts, the same ones the
``jellyfin.*`` and ``jellyseerr.*`` tools use. Changes here are clicks by that person (mark as
watched, favourite, cancel or answer a request); none of them is a tool, so the bee itself can't
make them. Asking for a new title stays the ``jellyseerr.request`` tool, behind its policy.

Pictures come through this server: Jellyfin's need the person's key, and TMDB's would otherwise
tell a third party what the household is browsing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
import re
from typing import Annotated, Any, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from .. import auth, identity
from ..tools import media
from ..tools.media import Account, Unavailable

router = APIRouter(prefix="/media")
Admin = Annotated[dict, Depends(auth.require_admin)]
ItemId = Annotated[str, Path(pattern=r"^[0-9a-fA-F-]{32,36}$")]

TMDB_IMAGES = "https://image.tmdb.org/t/p"
MAX_IMAGE_BYTES = 6 * 1024 * 1024
IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
PAGE = 40
REQUESTS = 20
LIBRARY_FIELDS = "Overview,ProductionYear,Genres,CommunityRating,RunTimeTicks,UserData,ProviderIds,ChildCount"
SHELVES = {
    "trending": "/api/v1/discover/trending",
    "movies": "/api/v1/discover/movies",
    "series": "/api/v1/discover/tv",
    "upcoming_movies": "/api/v1/discover/movies/upcoming",
    "upcoming_series": "/api/v1/discover/tv/upcoming",
}
SORTS = {
    "added": ("DateCreated", "Descending"), "title": ("SortName", "Ascending"),
    "rating": ("CommunityRating", "Descending"), "year": ("ProductionYear", "Descending"),
}


def _transport(request: Request) -> httpx.AsyncBaseTransport | None:
    """Tests hand the desk a fake server; a real app has none."""
    return getattr(request.app.state, "media_transport", None)


async def _person(request: Request, user: dict) -> str:
    state = request.app.state
    if state.db is None:
        raise HTTPException(503, "A database is required")
    principal = await identity.console_account(state, user["username"])
    if principal is None:
        raise HTTPException(404, "Link this sign-in to a person under People first.")
    if principal.kind != "adult":
        raise HTTPException(403, "Media accounts belong to adults.")
    return principal.person_key


async def _account(request: Request, person: str, kind: str) -> Account:
    state = request.app.state
    found = await media.account_for(state.db, getattr(state, "secret_box", None), person, kind)
    if found is None:
        raise Unavailable(media.MISSING_JELLYFIN if kind == "jellyfin" else media.MISSING_JELLYSEERR)
    return found


def _refused(error: Unavailable, *, change: bool = False) -> HTTPException:
    if change and "refused the saved API key" in str(error):
        # A 401/403 on a change to one request is about that request, not the key.
        return HTTPException(403, "Jellyseerr doesn't let your account change that request.")
    return HTTPException(502, str(error))


def rows_of(answer: object, key: str = "results") -> list[dict]:
    listed = answer.get(key) if isinstance(answer, dict) else answer
    return [row for row in listed or [] if isinstance(row, dict)] if isinstance(listed, list) else []


# --- shapes the page reads ------------------------------------------------------------------


def tmdb_picture(path: object, size: str) -> str | None:
    """The page's own address for a TMDB picture, or None."""
    if isinstance(path, str) and re.fullmatch(r"/[A-Za-z0-9_-]+\.(jpg|png)", path):
        return f"/hive/media/image/tmdb/{size}{path}"
    return None


def title_card(result: Mapping[str, Any]) -> dict[str, Any]:
    """A Jellyseerr result as a poster card."""
    card = media.title_of(dict(result))
    rating = result.get("voteAverage")
    info = result.get("mediaInfo") if isinstance(result.get("mediaInfo"), dict) else {}
    return {
        **card, "about": media.trimmed(result.get("overview"), 320),
        "poster": tmdb_picture(result.get("posterPath"), "w342"),
        "backdrop": tmdb_picture(result.get("backdropPath"), "w1280"),
        "rating": round(rating, 1) if isinstance(rating, int | float) and rating > 0 else None,
        "library_id": info.get("jellyfinMediaId"),
    }


def cards(answer: object) -> list[dict[str, Any]]:
    return [title_card(row) for row in rows_of(answer) if row.get("mediaType") in ("movie", "tv")]


def library_card(item: Mapping[str, Any]) -> dict[str, Any]:
    """A Jellyfin item as a poster card. An episode shows its series' poster."""
    data = item.get("UserData") if isinstance(item.get("UserData"), dict) else {}
    providers = item.get("ProviderIds") if isinstance(item.get("ProviderIds"), dict) else {}
    tmdb = str(providers.get("Tmdb") or "")
    series = item.get("SeriesId")
    tags = item.get("ImageTags") if isinstance(item.get("ImageTags"), dict) else {}
    has_poster = bool(series and item.get("SeriesPrimaryImageTag")) or bool(tags.get("Primary"))
    poster_of = series if series and item.get("SeriesPrimaryImageTag") else item.get("Id")
    return {
        **media.film(dict(item)), "id": item.get("Id"),
        "poster": f"/hive/media/image/library/{poster_of}" if has_poster else None,
        "watched": bool(data.get("Played")), "favourite": bool(data.get("IsFavorite")),
        "unwatched_episodes": data.get("UnplayedItemCount"),
        "tmdb_id": int(tmdb) if tmdb.isdigit() and item.get("Type") in ("Movie", "Series") else None,
    }


def trailers_of(details: Mapping[str, Any]) -> list[dict[str, str]]:
    """YouTube trailers and teasers, trailers first."""
    found = []
    for video in rows_of(details, "relatedVideos"):
        key = str(video.get("key") or "")
        if video.get("site") == "YouTube" and video.get("type") in ("Trailer", "Teaser") \
                and re.fullmatch(r"[A-Za-z0-9_-]{6,20}", key):
            found.append({"key": key, "name": str(video.get("name") or video["type"])[:120], "type": video["type"]})
    return sorted(found, key=lambda video: video["type"] != "Trailer")[:6]


def request_row(row: Mapping[str, Any], details: Mapping[str, Any] | None) -> dict[str, Any]:
    info = row.get("media") if isinstance(row.get("media"), dict) else {}
    who = row.get("requestedBy") if isinstance(row.get("requestedBy"), dict) else {}
    details = details or {}
    downloads = [entry for entry in [*rows_of(info, "downloadStatus"), *rows_of(info, "downloadStatus4k")]
                 if isinstance(entry.get("size"), int | float) and entry["size"] > 0]
    size = sum(entry["size"] for entry in downloads)
    left = sum(entry.get("sizeLeft") or 0 for entry in downloads)
    date = details.get("releaseDate") or details.get("firstAirDate") or ""
    return {
        "id": row.get("id"), "type": row.get("type"), "tmdb_id": info.get("tmdbId"),
        "title": details.get("title") or details.get("name") or "Untitled",
        "year": int(date[:4]) if isinstance(date, str) and date[:4].isdigit() else None,
        "poster": tmdb_picture(details.get("posterPath"), "w342"),
        "requested_by": who.get("displayName") or who.get("jellyfinUsername") or who.get("username"),
        "requested_at": row.get("createdAt"),
        "request": media.REQUEST_STATUS.get(row.get("status")), "library": media.AVAILABILITY.get(info.get("status")),
        "seasons": [season["seasonNumber"] for season in rows_of(row, "seasons") if "seasonNumber" in season],
        "progress": round(100 * (size - left) / size) if size else None,
    }


# --- reading --------------------------------------------------------------------------------


async def _shelf(work: Awaitable[Any]) -> dict[str, Any]:
    """One shelf of the page; when its service fails, the words why instead of the whole page."""
    try:
        return {"items": await work, "problem": None}
    except Unavailable as error:
        return {"items": [], "problem": str(error)}


@router.get("/home")
async def home(request: Request, user: Admin) -> dict[str, Any]:
    """What the household is watching: playing now, in progress, next up and newly added."""
    person = await _person(request, user)
    transport = _transport(request)
    try:
        found = await _account(request, person, "jellyfin")
    except Unavailable as error:
        return {"connected": False, "problem": str(error), "jellyfin_url": None}

    async def read(path: str, **params) -> object:
        return await media.jellyfin_call(found, "GET", path, transport, params=params)

    try:
        owner, problem = await media.jellyfin_user(found, transport), None
    except Unavailable as error:
        owner, problem = None, str(error)

    async def playing() -> list[dict]:
        tools = {tool.id: tool for tool in media.jellyfin_tools(media.opener(
            request.app.state.db, getattr(request.app.state, "secret_box", None), person, "jellyfin"), transport)}
        answer = await tools["jellyfin.playing"].handler(media.NoArguments())
        if answer.data.get("outcome"):
            raise Unavailable(str(answer.data["message"]))
        return answer.data["playing"]

    async def resume() -> list[dict]:
        if owner is None:
            return []
        answer = await read(f"/Users/{owner}/Items/Resume", Limit=12, Fields=LIBRARY_FIELDS, MediaTypes="Video")
        return [library_card(row) for row in rows_of(answer, "Items")]

    async def next_up() -> list[dict]:
        if owner is None:
            return []
        answer = await read("/Shows/NextUp", userId=owner, Limit=12, Fields=LIBRARY_FIELDS)
        return [library_card(row) for row in rows_of(answer, "Items")]

    async def latest() -> list[dict]:
        who = {"userId": owner} if owner else {}
        answer = await read("/Items", Recursive="true", SortBy="DateCreated", SortOrder="Descending",
                            IncludeItemTypes="Movie,Series", Limit=18, Fields=LIBRARY_FIELDS, **who)
        return [library_card(row) for row in rows_of(answer, "Items")]

    shelves = await asyncio.gather(*(_shelf(work) for work in (playing(), resume(), next_up(), latest())))
    return {"connected": True, "problem": problem, "jellyfin_url": found.url,
            **dict(zip(("playing", "resume", "next_up", "latest"), shelves, strict=True))}


@router.get("/discover/{shelf}")
async def discover(request: Request, shelf: Literal["trending", "movies", "series", "upcoming_movies", "upcoming_series"],
                   user: Admin, page: Annotated[int, Query(ge=1, le=20)] = 1) -> dict[str, Any]:
    person = await _person(request, user)
    try:
        answer = await media.seerr_call(await _account(request, person, "jellyseerr"), "GET", SHELVES[shelf],
                                        _transport(request), params={"page": page})
    except Unavailable as error:
        raise _refused(error) from None
    # A shelf of only films or only series may leave the type out of each row.
    kind = "movie" if shelf.endswith("movies") else "tv" if shelf.endswith("series") else None
    found = cards({"results": [{**({"mediaType": kind} if kind else {}), **row} for row in rows_of(answer)]})
    total = answer.get("totalPages") if isinstance(answer, dict) else None
    return {"shelf": shelf, "page": page, "more": isinstance(total, int) and page < min(total, 20), "results": found}


@router.get("/search")
async def search(request: Request, user: Admin, q: Annotated[str, Query(min_length=1, max_length=200)]) -> dict[str, Any]:
    person = await _person(request, user)
    try:
        # Jellyseerr refuses a query whose spaces come as "+", so it is encoded by hand.
        answer = await media.seerr_call(await _account(request, person, "jellyseerr"), "GET",
                                        f"/api/v1/search?query={quote(q.strip(), safe='')}&page=1", _transport(request))
    except Unavailable as error:
        raise _refused(error) from None
    return {"query": q, "results": cards(answer)}


@router.get("/title/{kind}/{tmdb_id}")
async def title(request: Request, kind: Literal["movie", "tv"], tmdb_id: Annotated[int, Path(ge=1)],
                user: Admin) -> dict[str, Any]:
    """One title in full: what it is, who is in it, its trailers and what to watch after it."""
    person = await _person(request, user)
    transport = _transport(request)
    try:
        found = await _account(request, person, "jellyseerr")
        acting = await media.acting_as(found, transport)
        base = f"/api/v1/{kind}/{tmdb_id}"
        details, similar = await asyncio.gather(
            media.seerr_call(found, "GET", base, transport, user=acting),
            _shelf(media.seerr_call(found, "GET", f"{base}/recommendations", transport, user=acting)))
    except Unavailable as error:
        raise _refused(error) from None
    if not isinstance(details, dict):
        raise HTTPException(502, "Jellyseerr answered with something unexpected.")
    info = details.get("mediaInfo") if isinstance(details.get("mediaInfo"), dict) else {}
    have = {row.get("seasonNumber"): media.AVAILABILITY.get(row.get("status")) for row in rows_of(info, "seasons")}
    asked = {season.get("seasonNumber") for row in rows_of(info, "requests") if row.get("status") in (1, 2)
             for season in rows_of(row, "seasons")}
    runtime = details.get("runtime") or next(iter(details.get("episodeRunTime") or []), None)
    credits = details.get("credits") if isinstance(details.get("credits"), dict) else {}
    makers = [row["name"] for row in rows_of(credits, "crew") if row.get("job") == "Director" and row.get("name")] \
        or [row["name"] for row in rows_of(details, "createdBy") if row.get("name")]
    recommended = similar["items"] if isinstance(similar["items"], dict) else {}
    try:
        jellyfin_url = (await _account(request, person, "jellyfin")).url
    except Unavailable:
        jellyfin_url = None
    return {
        **title_card({**details, "mediaType": kind}), "about": media.trimmed(details.get("overview"), 2000),
        "tagline": media.trimmed(details.get("tagline"), 200), "minutes": runtime or None,
        "genres": [row["name"] for row in rows_of(details, "genres") if row.get("name")][:4],
        "makers": makers[:3],
        "cast": [{"name": row["name"], "as": row.get("character"), "photo": tmdb_picture(row.get("profilePath"), "w185")}
                 for row in rows_of(credits, "cast") if row.get("name")][:10],
        "seasons": [{"number": row["seasonNumber"], "episodes": row.get("episodeCount"),
                     "status": "pending" if have.get(row["seasonNumber"]) in (None, "unknown") and row["seasonNumber"] in asked
                     else have.get(row["seasonNumber"]) or "not requested"}
                    for row in rows_of(details, "seasons") if row.get("seasonNumber")],
        "trailers": trailers_of(details), "jellyfin_url": jellyfin_url,
        "similar": cards({"results": [{"mediaType": kind, **row} for row in rows_of(recommended)]})[:12],
    }


@router.get("/library")
async def library(request: Request, user: Admin, kind: Literal["any", "movie", "series"] = "any",
                  show: Literal["all", "unwatched", "favourites"] = "all",
                  sort: Literal["added", "title", "rating", "year"] = "added",
                  q: Annotated[str, Query(max_length=200)] = "",
                  start: Annotated[int, Query(ge=0, le=100_000)] = 0) -> dict[str, Any]:
    person = await _person(request, user)
    transport = _transport(request)
    order, direction = SORTS[sort]
    params: dict[str, Any] = {
        "Recursive": "true", "IncludeItemTypes": media.TYPES[kind], "SortBy": f"{order},SortName",
        "SortOrder": direction, "StartIndex": start, "Limit": PAGE, "Fields": LIBRARY_FIELDS,
    }
    if q.strip():
        params["searchTerm"] = q.strip()
    if show != "all":
        params["Filters"] = "IsUnplayed" if show == "unwatched" else "IsFavorite"
    try:
        found = await _account(request, person, "jellyfin")
        params["userId"] = await media.jellyfin_user(found, transport)
        answer = await media.jellyfin_call(found, "GET", "/Items", transport, params=params)
    except Unavailable as error:
        raise _refused(error) from None
    items = [library_card(row) for row in rows_of(answer, "Items")]
    total = answer.get("TotalRecordCount") if isinstance(answer, dict) else None
    return {"items": items, "total": total if isinstance(total, int) else len(items), "start": start,
            "jellyfin_url": found.url}


@router.get("/requests")
async def requests(request: Request, user: Admin,
                   show: Literal["all", "pending", "processing", "available", "failed"] = "all",
                   skip: Annotated[int, Query(ge=0, le=10_000)] = 0) -> dict[str, Any]:
    person = await _person(request, user)
    transport = _transport(request)
    try:
        found = await _account(request, person, "jellyseerr")
        acting = await media.acting_as(found, transport)
        answer, me = await asyncio.gather(
            media.seerr_call(found, "GET", "/api/v1/request", transport, user=acting,
                             params={"take": REQUESTS, "skip": skip, "sort": "added", "filter": show}),
            _shelf(media.seerr_call(found, "GET", "/api/v1/auth/me", transport, user=acting)))
    except Unavailable as error:
        raise _refused(error) from None

    async def details(row: Mapping[str, Any]) -> dict | None:
        info = row.get("media") if isinstance(row.get("media"), dict) else {}
        if row.get("type") not in ("movie", "tv") or not isinstance(info.get("tmdbId"), int):
            return None
        shelf = await _shelf(media.seerr_call(
            found, "GET", f"/api/v1/{row['type']}/{info['tmdbId']}", transport, user=acting))
        return shelf["items"] if isinstance(shelf["items"], dict) else None

    listed = rows_of(answer)
    named = await asyncio.gather(*(details(row) for row in listed))
    page = answer.get("pageInfo") if isinstance(answer, dict) and isinstance(answer.get("pageInfo"), dict) else {}
    total = page.get("results") if isinstance(page.get("results"), int) else len(listed)
    account = me["items"] if isinstance(me["items"], dict) else {}
    # Jellyseerr's permission bits: 2 is admin, 16 manages requests.
    permissions = account.get("permissions") if isinstance(account.get("permissions"), int) else 0
    return {
        "show": show, "total": total, "skip": skip, "more": skip + len(listed) < total,
        "may_manage": bool(permissions & (2 | 16)),
        "requests": [{**request_row(row, detail),
                      "mine": (row.get("requestedBy") or {}).get("id") == account.get("id") is not None}
                     for row, detail in zip(listed, named, strict=True)],
    }


# --- changes a person makes by clicking -------------------------------------------------------


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool


@router.put("/library/{item_id}/{mark}")
async def mark_item(request: Request, item_id: ItemId, mark: Literal["watched", "favourite"], body: Mark,
                    user: Admin) -> dict[str, Any]:
    person = await _person(request, user)
    transport = _transport(request)
    folder = "PlayedItems" if mark == "watched" else "FavoriteItems"
    try:
        found = await _account(request, person, "jellyfin")
        owner = await media.jellyfin_user(found, transport)
        await media.jellyfin_call(found, "POST" if body.on else "DELETE", f"/Users/{owner}/{folder}/{item_id}", transport)
    except Unavailable as error:
        raise _refused(error) from None
    return {"id": item_id, mark: body.on}


@router.post("/requests/{request_id}/{answer}")
async def answer_request(request: Request, request_id: Annotated[int, Path(ge=1)],
                         answer: Literal["approve", "decline", "retry"], user: Admin) -> dict[str, Any]:
    """Jellyseerr decides whether this person may; its refusal is passed on in words."""
    person = await _person(request, user)
    try:
        result = await media.seerr_call(await _account(request, person, "jellyseerr"), "POST",
                                        f"/api/v1/request/{request_id}/{answer}", _transport(request))
    except Unavailable as error:
        raise _refused(error, change=True) from None
    return {"id": request_id, "request": media.REQUEST_STATUS.get(result.get("status")) if isinstance(result, dict) else None}


@router.delete("/requests/{request_id}")
async def cancel_request(request: Request, request_id: Annotated[int, Path(ge=1)], user: Admin) -> dict[str, Any]:
    person = await _person(request, user)
    try:
        await media.seerr_call(await _account(request, person, "jellyseerr"), "DELETE",
                               f"/api/v1/request/{request_id}", _transport(request))
    except Unavailable as error:
        raise _refused(error, change=True) from None
    return {"id": request_id, "removed": True}


# --- pictures ---------------------------------------------------------------------------------


async def _picture(url: str, transport: httpx.AsyncBaseTransport | None, headers: dict | None = None,
                   params: dict | None = None) -> Response:
    try:
        async with httpx.AsyncClient(timeout=media.TIMEOUT, transport=transport, trust_env=False) as client, \
                client.stream("GET", url, headers=headers, params=params) as answer:
            kind = answer.headers.get("content-type", "").split(";")[0].strip().casefold()
            if answer.status_code != 200 or kind not in IMAGE_TYPES:
                raise HTTPException(404, "No picture")
            body = bytearray()
            async for chunk in answer.aiter_bytes():
                body += chunk
                if len(body) > MAX_IMAGE_BYTES:
                    raise HTTPException(404, "No picture")
    except httpx.HTTPError:
        raise HTTPException(404, "No picture") from None
    return Response(bytes(body), media_type=kind, headers={"Cache-Control": "private, max-age=604800"})


@router.get("/image/tmdb/{size}/{name}")
async def tmdb_image(request: Request, size: Literal["w185", "w342", "w1280"],
                     name: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]+\.(jpg|png)$")], user: Admin) -> Response:
    return await _picture(f"{TMDB_IMAGES}/{size}/{name}", _transport(request))


@router.get("/image/library/{item_id}")
async def library_image(request: Request, item_id: ItemId, user: Admin) -> Response:
    person = await _person(request, user)
    try:
        found = await _account(request, person, "jellyfin")
    except Unavailable:
        raise HTTPException(404, "No picture") from None
    return await _picture(f"{found.url}/Items/{item_id}/Images/Primary", _transport(request),
                          headers={"Authorization": f'MediaBrowser Token="{found.secret}"'},
                          params={"maxWidth": 342, "quality": 88})
