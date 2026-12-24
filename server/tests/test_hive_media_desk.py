"""The Media page's routes against fake Jellyfin and Jellyseerr servers."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from biflok import auth, identity
from biflok.api import create_app
from biflok.hive import media_desk
from biflok.tools import media

ITEM = "0123456789abcdef0123456789abcdef"
DUNE = {"id": 438631, "mediaType": "movie", "title": "Dune", "releaseDate": "2021-09-15", "overview": "Sand.",
        "posterPath": "/abc.jpg", "backdropPath": "/../evil.jpg", "voteAverage": 7.79, "mediaInfo": {"status": 5}}
SEERR = {
    ("GET", "/api/v1/user"): {"results": [{"id": 7, "username": "ice"}]},
    ("GET", "/api/v1/discover/trending"): {"totalPages": 3, "results": [DUNE, {"mediaType": "person", "id": 1}]},
    ("GET", "/api/v1/discover/tv"): {"totalPages": 1, "results": [{"id": 2, "name": "The Bear"}]},
    ("GET", "/api/v1/movie/438631"): {
        **DUNE, "runtime": 155, "genres": [{"name": "Science Fiction"}],
        "credits": {"cast": [{"name": "Zendaya", "character": "Chani"}], "crew": [{"name": "Denis Villeneuve", "job": "Director"}]},
        "relatedVideos": [
            {"site": "YouTube", "type": "Teaser", "key": "teaser123", "name": "Teaser"},
            {"site": "YouTube", "type": "Trailer", "key": "trailer123", "name": "Trailer"},
            {"site": "YouTube", "type": "Trailer", "key": "\"><script>", "name": "Bad"},
            {"site": "Vimeo", "type": "Trailer", "key": "vimeo123"}]},
    ("GET", "/api/v1/movie/438631/recommendations"): (500, {}),
    ("GET", "/api/v1/auth/me"): {"id": 7, "permissions": 2},
    ("GET", "/api/v1/request"): {"pageInfo": {"results": 1}, "results": [{
        "id": 9, "type": "movie", "status": 2, "requestedBy": {"id": 7, "displayName": "Ice"},
        "media": {"tmdbId": 438631, "status": 3, "downloadStatus": [{"size": 200, "sizeLeft": 50}]}}]},
    ("DELETE", "/api/v1/request/9"): (204, None),
    ("POST", "/api/v1/request/9/approve"): (403, {}),
}
JELLYFIN = {
    ("GET", "/Users"): [{"Name": "ice", "Id": "u-ice"}],
    ("GET", "/Items"): {"TotalRecordCount": 1, "Items": [{
        "Id": ITEM, "Name": "Dune", "Type": "Movie", "ProviderIds": {"Tmdb": "438631"}, "ImageTags": {"Primary": "x"},
        "UserData": {"Played": True, "IsFavorite": False}}]},
    ("GET", "/Sessions"): [],
    ("GET", "/Users/u-ice/Items/Resume"): (500, {}),
    ("GET", "/Shows/NextUp"): {"Items": []},
    ("POST", f"/Users/u-ice/FavoriteItems/{ITEM}"): {},
}


def call(method: str, path: str, *, kind: str = "adult", connected: bool = True, **request):
    seen: list[httpx.Request] = []

    def handler(asked: httpx.Request) -> httpx.Response:
        seen.append(asked)
        if asked.url.path.endswith(".jpg") or "/Images/" in asked.url.path:
            return httpx.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"})
        answer = {**SEERR, **JELLYFIN}.get((asked.method, asked.url.path), (404, {}))
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        return httpx.Response(status, content=b"" if body is None else json.dumps(body).encode())

    async def account_for(engine, box, person, service):
        return media.Account(f"https://{service}.example", "k3y", "ice") if connected else None

    async def console_account(state, username):
        return SimpleNamespace(person_key="ice", kind=kind)

    async def exercise():
        app = create_app()
        app.state.db, app.state.media_transport = object(), httpx.MockTransport(handler)
        app.dependency_overrides[auth.require_admin] = lambda: {"username": "ice", "role": "admin"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as client:
            return await client.request(method, f"/admin/api/hive/media{path}", **request)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(media, "account_for", account_for)
        patch.setattr(identity, "console_account", console_account)
        return asyncio.run(exercise()), seen


def test_discover_lists_titles_with_safe_pictures():
    answer, seen = call("GET", "/discover/trending")
    body = answer.json()
    assert body["more"] is True
    assert [card["title"] for card in body["results"]] == ["Dune"]
    assert body["results"][0]["poster"] == "/hive/media/image/tmdb/w342/abc.jpg"
    assert body["results"][0]["backdrop"] is None
    assert body["results"][0]["status"] == "available"
    assert seen[-1].headers["x-api-user"] == "7"
    series, _ = call("GET", "/discover/series")
    assert series.json()["results"][0]["type"] == "tv"


def test_a_title_has_trailers_and_survives_missing_recommendations():
    body = call("GET", "/title/movie/438631")[0].json()
    assert [video["key"] for video in body["trailers"]] == ["trailer123", "teaser123"]
    assert body["makers"] == ["Denis Villeneuve"] and body["cast"][0]["as"] == "Chani"
    assert body["similar"] == []


def test_home_keeps_its_other_shelves_when_one_fails():
    body = call("GET", "/home")[0].json()
    assert body["resume"]["problem"] and body["resume"]["items"] == []
    assert body["latest"]["items"][0]["tmdb_id"] == 438631
    assert "k3y" not in json.dumps(body)


def test_library_filters_and_marks():
    answer, seen = call("GET", "/library", params={"show": "favourites", "sort": "title", "kind": "movie"})
    assert answer.json()["items"][0]["watched"] is True
    assert seen[-1].url.params["Filters"] == "IsFavorite" and seen[-1].url.params["IncludeItemTypes"] == "Movie"
    answer, seen = call("PUT", f"/library/{ITEM}/favourite", json={"on": True})
    assert answer.status_code == 200 and seen[-1].method == "POST"
    assert call("PUT", "/library/..%2Fx/favourite", json={"on": True})[0].status_code in {404, 422}


def test_requests_show_progress_and_can_be_cancelled():
    body = call("GET", "/requests")[0].json()
    assert body["may_manage"] is True
    assert body["requests"][0] | {"title": "Dune", "progress": 75, "mine": True, "library": "processing"} == body["requests"][0]
    assert call("DELETE", "/requests/9")[0].json() == {"id": 9, "removed": True}
    refused = call("POST", "/requests/9/approve")[0]
    assert refused.status_code == 403 and "change that request" in refused.json()["detail"]


def test_pictures_are_proxied_with_the_key_kept_here():
    answer, seen = call("GET", f"/image/library/{ITEM}")
    assert answer.content == b"jpeg" and "max-age" in answer.headers["cache-control"]
    assert "k3y" in seen[-1].headers["authorization"]
    assert call("GET", "/image/tmdb/w342/abc.jpg")[1][-1].url.host == "image.tmdb.org"
    assert call("GET", "/image/tmdb/w9999/abc.jpg")[0].status_code == 422


def test_children_and_missing_accounts():
    assert call("GET", "/home", kind="child")[0].status_code == 403
    assert call("GET", "/home", connected=False)[0].json()["connected"] is False
    missing = call("GET", "/discover/trending", connected=False)[0]
    assert missing.status_code == 502 and "Jellyseerr" in missing.json()["detail"]


def test_changes_are_not_tools():
    assert not hasattr(media_desk, "Tool")
