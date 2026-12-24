"""Research search settings: which SearXNG engines, categories, language and safe search to use."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from biflok import auth
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.research import search_settings
from biflok.settings_store import SecretBox
from biflok.tools import web_search
from biflok.tools.execution import Approvals

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)

CONFIG = {
    "categories": ["general", "science", "news"],
    "engines": [
        {"name": "duckduckgo", "enabled": True, "categories": ["general", "web"]},
        {"name": "arxiv", "enabled": True, "categories": ["science"]},
        {"name": "yahoo", "enabled": False, "categories": ["general"]},
    ],
}


def test_saved_defaults_shape_the_searxng_query():
    value = search_settings.ResearchSearch(
        engines=["DuckDuckGo", "arxiv", "duckduckgo"], categories=["science"], language="da",
        safesearch=0,
    )
    params = web_search.parameters(web_search.SearchArguments(query="heat pumps"), value.params())
    assert params == {"q": "heat pumps", "format": "json", "safesearch": 0,
                      "engines": "duckduckgo,arxiv", "categories": "science", "language": "da"}
    news = web_search.parameters(web_search.SearchArguments(query="storm", news=True), value.params())
    assert news["categories"] == "news" and "engines" not in news
    plain = web_search.parameters(web_search.SearchArguments(query="x y"))
    assert plain == {"q": "x y", "format": "json", "safesearch": 1}
    assert search_settings.ResearchSearch().params() == {"safesearch": 1}


def test_settings_reject_odd_values():
    with pytest.raises(ValidationError):
        search_settings.ResearchSearch(engines=["bad;name"])
    with pytest.raises(ValidationError):
        search_settings.ResearchSearch(language="english please")
    with pytest.raises(ValidationError):
        search_settings.ResearchSearch(safesearch=3)
    with pytest.raises(ValidationError):
        search_settings.ResearchSearch(engines=[f"e{index}" for index in range(31)])


def _searx(seen: list[dict]):
    def handler(request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        if url.path == "/config":
            return httpx.Response(200, json=CONFIG)
        seen.append({key: values[0] for key, values in parse_qs(url.query).items()})
        return httpx.Response(200, json={"results": [
            {"url": "https://example.org/a", "title": "A result", "content": "Snippet."},
        ]})
    return handler


def _app(engine, client):
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        web_search_url="http://searx.test",
    )
    app.state.client = client
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.tool_confirmations = {}
    app.dependency_overrides[auth.require_admin] = lambda: {"username": "search-admin", "role": "admin"}
    return app


@requires_database
def test_console_reads_saves_lists_and_tries_search_settings(hive_db):
    async def scenario():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'research_search'"))
        seen: list[dict] = []
        searx = httpx.AsyncClient(transport=httpx.MockTransport(_searx(seen)))
        app = _app(hive_db, searx)
        console = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")
        base = "/admin/api/hive/research"
        try:
            first = (await console.get(f"{base}/search-settings")).json()
            assert first["engines"] == [] and first["safesearch"] == 1 and first["service"] is True

            engines = (await console.get(f"{base}/search-engines")).json()
            assert [item["name"] for item in engines["engines"]] == ["arxiv", "duckduckgo"]
            assert engines["categories"] == ["general", "science", "news"]

            bad = await console.put(f"{base}/search-settings", json={"engines": ["x;y"]})
            assert bad.status_code == 422
            saved = await console.put(f"{base}/search-settings", json={
                "engines": ["arxiv"], "categories": [], "language": "en", "safesearch": 2,
            })
            assert saved.status_code == 200, saved.text
            assert saved.json()["engines"] == ["arxiv"] and saved.json()["updated_by"] == "search-admin"
            assert (await search_settings.get(hive_db)).language == "en"

            tried = (await console.post(f"{base}/search-settings/test", json={
                "query": "heat pumps", "settings": {"engines": ["duckduckgo"]},
            })).json()
            assert tried["error"] is None and tried["results"][0]["title"] == "A result"
            assert seen[-1]["engines"] == "duckduckgo"
            await console.post(f"{base}/search-settings/test", json={"query": "heat pumps"})
            assert seen[-1]["engines"] == "arxiv" and seen[-1]["safesearch"] == "2"
            assert seen[-1]["language"] == "en"
            # Report ids still route to the report endpoint, not the settings ones.
            assert (await console.get(f"{base}/search-settings")).status_code == 200
        finally:
            await console.aclose()
            await searx.aclose()
            async with hive_db.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = 'research_search'"))

    run(scenario())


def test_parameters_are_json_safe():
    value = search_settings.ResearchSearch(engines=["bing"], safesearch=2)
    json.dumps(web_search.parameters(web_search.SearchArguments(query="ok go"), value.params()))
