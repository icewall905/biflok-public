"""The Jellyfin and Jellyseerr tools: one person's accounts, through a fake HTTP server."""

import asyncio
import json

import httpx

from biflok.tools import media
from biflok.tools.registry import Registry

ACCOUNT = media.Account(url="https://media.example", secret="k3y", username="ice")
SEERR = media.Account(url="https://media.example", secret="k3y", username=None)
USERS = [{"Name": "kids", "Id": "u-kids"}, {"Name": "ICE", "Id": "u-ice"}]
BLUEY = {"Name": "Bluey", "Type": "Series", "ProductionYear": 2018, "Genres": ["Kids", "Comedy", "Family", "x"],
         "CommunityRating": 6.94, "RunTimeTicks": 4_200_000_000, "Overview": "A dog " * 100,
         "UserData": {"Played": False, "PlayedPercentage": 0}, "ImageTags": {"Primary": "x"}}
EPISODE = {"Name": "Camping", "Type": "Episode", "SeriesName": "Bluey", "ParentIndexNumber": 1,
           "IndexNumber": 3, "RunTimeTicks": 4_200_000_000, "UserData": {"PlayedPercentage": 41.6}}


class Server:
    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        for (method, path), answer in self.routes.items():
            if request.method == method and request.url.path == path:
                status, body = answer if isinstance(answer, tuple) else (200, answer)
                return httpx.Response(status, json=body)
        return httpx.Response(404, json={})

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)


def bound(make, server, account=ACCOUNT):
    async def open_account():
        return account
    return {tool.id: tool for tool in make(open_account, transport=server.transport)}


def run(tool, **arguments):
    return asyncio.run(tool.handler(tool.arguments(**arguments)))


def test_jellyfin_search_reads_the_named_users_library_and_keeps_what_matters():
    server = Server({("GET", "/Users"): USERS, ("GET", "/Items"): {"Items": [BLUEY]}})
    output = run(bound(media.jellyfin_tools, server)["jellyfin.search"], q="bluey", kind="series")
    request = server.seen[-1]
    assert request.headers["Authorization"] == 'MediaBrowser Token="k3y"'
    assert request.url.params["searchTerm"] == "bluey" and request.url.params["IncludeItemTypes"] == "Series"
    assert request.url.params["userId"] == "u-ice"
    result = output.data["results"][0]
    assert result["title"] == "Bluey" and result["year"] == 2018 and result["minutes"] == 7
    assert result["genres"] == ["Kids", "Comedy", "Family"] and result["rating"] == 6.9
    assert len(result["about"]) <= media.OVERVIEW and "ImageTags" not in result and "watched" not in result


def test_continue_watching_names_the_episode_and_how_far_in():
    server = Server({("GET", "/Users"): USERS, ("GET", "/Users/u-ice/Items/Resume"): {"Items": [EPISODE]},
                     ("GET", "/Shows/NextUp"): {"Items": []}})
    output = run(bound(media.jellyfin_tools, server)["jellyfin.continue"])
    assert output.data["in_progress"] == [{"title": "Camping", "series": "Bluey", "episode": "S01E03",
                                           "type": "Episode", "minutes": 7, "progress_percent": 42}]
    assert server.seen[-1].url.params["userId"] == "u-ice"


def test_an_unknown_jellyfin_user_is_said_in_words():
    server = Server({("GET", "/Users"): USERS})
    output = run(bound(media.jellyfin_tools, server,
                       media.Account(url="https://media.example", secret="k", username="nobody"))["jellyfin.continue"])
    assert output.verified is False and output.data["outcome"] == "jellyfin_unavailable"
    assert "nobody" in output.data["message"]


def test_without_a_user_name_the_keys_own_user_is_read():
    server = Server({("GET", "/Users/Me"): {"Id": "u-me"}, ("GET", "/Users/u-me/Items/Resume"): {"Items": []},
                     ("GET", "/Shows/NextUp"): {"Items": []}})
    output = run(bound(media.jellyfin_tools, server,
                       media.Account(url="https://media.example", secret="k", username=None))["jellyfin.continue"])
    assert output.data == {"in_progress": [], "next_up": []}


def test_a_refused_key_or_missing_account_never_leaks_the_key():
    server = Server({("GET", "/Sessions"): (401, {"message": "k3y bad"})})
    output = run(bound(media.jellyfin_tools, server)["jellyfin.playing"])
    assert output.data == {"outcome": "jellyfin_unavailable", "message": "Jellyfin refused the saved API key."}

    async def nobody():
        return None
    tool = {t.id: t for t in media.jellyseerr_tools(nobody)}["jellyseerr.search"]
    assert run(tool, q="dune").data["message"] == media.MISSING_JELLYSEERR


def test_playing_says_who_where_and_how_long_is_left():
    session = {"UserName": "mila", "DeviceName": "Living room TV", "NowPlayingItem": EPISODE,
               "PlayState": {"PositionTicks": 1_200_000_000, "IsPaused": True}}
    server = Server({("GET", "/Sessions"): [session, {"UserName": "idle"}]})
    output = run(bound(media.jellyfin_tools, server)["jellyfin.playing"])
    assert output.data["playing"] == [{"title": "Camping", "series": "Bluey", "episode": "S01E03", "type": "Episode",
                                       "minutes": 7, "progress_percent": 42, "user": "mila",
                                       "device": "Living room TV", "paused": True, "minutes_left": 5}]


def test_jellyseerr_search_encodes_spaces_and_says_what_the_house_has():
    results = [{"id": 1, "mediaType": "movie", "title": "Dune", "releaseDate": "2021-09-15",
                "mediaInfo": {"status": 5}, "overview": "Sand."},
               {"id": 2, "mediaType": "tv", "name": "The Bear", "firstAirDate": "2022-06-23"},
               {"id": 3, "mediaType": "person", "name": "Someone"}]
    server = Server({("GET", "/api/v1/search"): {"results": results}})
    output = run(bound(media.jellyseerr_tools, server, SEERR)["jellyseerr.search"], q="the bear")
    request = server.seen[-1]
    assert request.headers["X-Api-Key"] == "k3y" and b"query=the%20bear" in request.url.raw_path
    assert output.data["results"] == [
        {"tmdb_id": 1, "type": "movie", "title": "Dune", "year": 2021, "status": "available", "about": "Sand."},
        {"tmdb_id": 2, "type": "tv", "title": "The Bear", "year": 2022, "status": "not requested"}]


def test_requests_list_titles_who_and_state():
    request = {"status": 2, "type": "movie", "createdAt": "2026-11-06T10:24:45.000Z",
               "media": {"mediaType": "movie", "tmdbId": 9, "status": 3},
               "requestedBy": {"displayName": "mila"}}
    server = Server({("GET", "/api/v1/request"): {"pageInfo": {"results": 220}, "results": [request]},
                     ("GET", "/api/v1/movie/9"): {"title": "Paddington"}})
    output = run(bound(media.jellyseerr_tools, server, SEERR)["jellyseerr.requests"], filter="processing")
    assert server.seen[0].url.params["filter"] == "processing"
    assert output.data == {"filter": "processing", "total": 220, "latest": [
        {"title": "Paddington", "type": "movie", "requested_by": "mila", "requested": "2026-11-06",
         "request": "approved", "library": "processing"}]}


def test_a_request_posts_the_title_and_seasons_asked_for():
    server = Server({("POST", "/api/v1/request"): (201, {"status": 2, "media": {"status": 3}}),
                     ("GET", "/api/v1/tv/7"): {"name": "The Bear"}})
    output = run(bound(media.jellyseerr_tools, server, SEERR)["jellyseerr.request"],
                 tmdb_id=7, media_type="tv", seasons=[1, 2])
    assert json.loads(server.seen[0].content) == {"mediaType": "tv", "mediaId": 7, "seasons": [1, 2]}
    assert output.verified is True and output.data["title"] == "The Bear"
    assert output.data["request"] == "approved" and output.data["library"] == "processing"


def test_a_refused_request_passes_on_jellyseerrs_reason():
    server = Server({("POST", "/api/v1/request"): (409, {"message": "Request for this media already exists."})})
    output = run(bound(media.jellyseerr_tools, server, SEERR)["jellyseerr.request"], tmdb_id=1, media_type="movie")
    assert output.data == {"outcome": "jellyseerr_unavailable", "message": "Request for this media already exists."}


def test_media_tools_register_for_adults_only_and_are_offered_by_their_words():
    from biflok.pipeline import matching_tools

    tools = media.jellyfin_tools() + media.jellyseerr_tools()
    Registry(tools)
    assert all(tool.roles == frozenset({"adult"}) for tool in tools)
    assert {tool.id for tool in tools if tool.access == "write"} == {"jellyseerr.request"}
    offered = {tool.id for tool in matching_tools(tools, "can you request the new Dune movie")}
    assert "jellyseerr.request" in offered and "jellyfin.search" in offered
    assert not list(matching_tools(tools, "turn on the kitchen lights"))


def test_latest_reads_as_the_user_so_films_are_not_folded_into_box_sets():
    server = Server({("GET", "/Users"): USERS, ("GET", "/Items"): {"Items": [EPISODE]}})
    output = run(bound(media.jellyfin_tools, server)["jellyfin.latest"], kind="movie")
    params = server.seen[-1].url.params
    assert params["userId"] == "u-ice" and params["IncludeItemTypes"] == "Movie"
    assert params["ExcludeItemTypes"] == "BoxSet" and params["SortBy"] == "DateCreated"
    assert output.data["recently_added"][0]["title"] == "Camping"


def test_latest_without_a_known_user_still_answers():
    server = Server({("GET", "/Users/Me"): (400, {}), ("GET", "/Items"): {"Items": []}})
    output = run(bound(media.jellyfin_tools, server,
                       media.Account(url="https://media.example", secret="k", username=None))["jellyfin.latest"])
    assert output.data == {"recently_added": []} and "userId" not in server.seen[-1].url.params


SEERR_USERS = {"results": [{"id": 1, "displayName": "ice", "jellyfinUsername": "ice"},
                           {"id": 2, "displayName": "mila", "username": "mila"},
                           {"id": 3, "displayName": "mila", "jellyfinUsername": "mila"}]}


def test_a_named_jellyseerr_user_files_the_request_as_themselves():
    server = Server({("GET", "/api/v1/user"): SEERR_USERS, ("POST", "/api/v1/request"): (201, {"status": 1}),
                     ("GET", "/api/v1/movie/5"): {"title": "Paddington"}})
    mila = media.Account(url="https://media.example", secret="k3y", username="Mila")
    output = run(bound(media.jellyseerr_tools, server, mila)["jellyseerr.request"], tmdb_id=5, media_type="movie")
    posted = next(request for request in server.seen if request.method == "POST")
    assert posted.headers["X-Api-User"] == "3" and posted.headers["X-Api-Key"] == "k3y"
    assert output.data["request"] == "waiting for approval"


def test_an_unknown_jellyseerr_user_is_refused_before_anything_is_filed():
    server = Server({("GET", "/api/v1/user"): SEERR_USERS})
    nobody = media.Account(url="https://media.example", secret="k", username="lena")
    output = run(bound(media.jellyseerr_tools, server, nobody)["jellyseerr.request"], tmdb_id=5, media_type="movie")
    assert output.data["outcome"] == "jellyseerr_unavailable" and "lena" in output.data["message"]
    assert all(request.method == "GET" for request in server.seen)


def test_a_jellyseerr_account_without_a_user_name_uses_the_key_as_it_is():
    server = Server({("GET", "/api/v1/search"): {"results": []}})
    owner = media.Account(url="https://media.example", secret="k", username=None)
    run(bound(media.jellyseerr_tools, server, owner)["jellyseerr.search"], q="dune")
    assert "X-Api-User" not in server.seen[-1].headers and len(server.seen) == 1
