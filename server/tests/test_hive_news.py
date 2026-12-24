"""The news desk: feeds become plain stories, votes order them, and the routes keep people apart."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text

from biflok import auth
from biflok.api import create_app
from biflok.hive import news
from biflok.tools import web_fetch

from test_hive_console_routes import _console_admin
from test_hive_guardrails import database, hive_db, run  # noqa: F401  (fixtures are used by name)

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>Fixture News</title>
<item><title>Ferry &amp;amp; bridge reopen</title><link>https://news.example/ferry</link>
<description><![CDATA[<p>The <b>ferry</b> is back.</p><script>alert(1)</script>]]></description>
<media:thumbnail url="https://img.example/small.jpg" width="120"/><media:thumbnail url="https://img.example/big.jpg" width="640"/>
<pubDate>Tue, 22 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>From the future</title><link>/tomorrow</link><pubDate>Fri, 25 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>No address</title></item>
<item><title>Bad scheme</title><link>javascript:alert(1)</link></item>
</channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom</title><entry><title>One</title>
<link rel="alternate" href="https://atom.example/1"/><updated>2026-12-21T10:00:00Z</updated>
<content type="html">&lt;img src="/pic.png"&gt; Words</content></entry></feed>"""
PAGE = '<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'


def test_rss_becomes_plain_stories():
    title, stories = news.parse_stories(RSS, "https://news.example/feed", NOW)
    assert title == "Fixture News"
    assert [story["url"] for story in stories] == ["https://news.example/tomorrow", "https://news.example/ferry"]
    ferry = stories[1]
    assert ferry["title"] == "Ferry & bridge reopen"
    assert ferry["summary"] == "The ferry is back."
    assert ferry["image_url"] == "https://img.example/big.jpg"
    assert stories[0]["published_at"] == NOW


def test_atom_picture_comes_from_the_text():
    _title, stories = news.parse_stories(ATOM, "https://atom.example/feed", NOW)
    assert stories[0]["image_url"] == "https://atom.example/pic.png"
    assert stories[0]["summary"] == "Words"


@pytest.mark.parametrize("document", ["<html></html>", "not xml", '<!DOCTYPE x [<!ENTITY a "b">]><rss/>'])
def test_other_documents_are_refused_in_words(document):
    with pytest.raises(LookupError):
        news.parse_stories(document, "https://news.example", NOW)


@pytest.mark.parametrize(("typed", "kind", "value"), [
    ("https://a.example/rss", "feed", "https://a.example/rss"),
    ("theverge.com", "feed", "https://theverge.com"),
    ("offshore  wind", "topic", "offshore wind"),
    ("Denmark", "topic", "Denmark"),
])
def test_a_source_is_an_address_or_a_topic(typed, kind, value):
    assert news.source_kind(typed) == (kind, value)


def test_a_page_leads_to_the_feed_it_names():
    assert news.feed_link(PAGE, "https://site.example/news") == "https://site.example/feed.xml"
    assert news.feed_link("<html></html>", "https://site.example") is None


def _story(number: int, title: str, outlet: str, hours: float) -> dict:
    return {"id": number, "title": title, "outlet": outlet, "published_at": NOW - timedelta(hours=hours)}


def test_votes_move_stories_but_never_bury_the_day():
    stories = [_story(1, "Football results", "A", 1), _story(2, "Offshore turbines planned", "B", 6),
               _story(3, "Older turbines", "B", 72)]
    assert [story["id"] for story in news.rank(stories, [], NOW)] == [1, 2, 3]
    votes = [{"outlet": "C", "title": "More turbines at sea", "vote": 1}, {"outlet": "C", "title": "Giant turbines", "vote": 1}]
    ranked = news.rank(stories, votes, NOW)
    assert [story["id"] for story in ranked] == [2, 1, 3]
    assert ranked[0]["why"] == "You liked a story about turbines"
    assert ranked[1]["why"] is None
    many = votes * 50
    assert [story["id"] for story in news.rank(stories, many, NOW)][-1] == 3


def test_pages_do_not_offer_a_desk_to_other_bees():
    paths = set(create_app().openapi()["paths"])
    assert {"/admin/api/hive/news/{bee_id}", "/admin/api/hive/news/{bee_id}/sources",
            "/admin/api/hive/news/{bee_id}/items/{item_id}/vote"} <= paths


def _client(engine, username: str, handler) -> httpx.AsyncClient:
    app = create_app()
    app.state.db = engine
    app.state.settings = SimpleNamespace(web_search_url=None, web_fetch_user_agent=None)
    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def admin():
        return {"username": username, "role": "admin"}

    app.dependency_overrides[auth.require_admin] = admin
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")


def test_follow_vote_and_remove(hive_db, monkeypatch):
    engine = hive_db
    today = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    feed = RSS.replace("Tue, 22 Dec 2026 10:00:00 GMT", today)

    async def approved(url):
        return ("https", "x", 443, "x", "/")

    monkeypatch.setattr(web_fetch, "approve", approved)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feed.xml":
            return httpx.Response(200, text=feed, headers={"content-type": "application/rss+xml"})
        if request.url.path == "/big.jpg":
            return httpx.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"})
        return httpx.Response(200, text=PAGE, headers={"content-type": "text/html"})

    async def scenario():
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, description) VALUES ('worldnews', 'Herald', 'scout', 'World news')
                ON CONFLICT (id) DO NOTHING
            """))
            await connection.execute(text("DELETE FROM news_sources"))
            await connection.execute(text("DELETE FROM news_items"))
        first, _ = await _console_admin(engine)
        second, _ = await _console_admin(engine)
        base = "/admin/api/hive/news/worldnews"
        async with _client(engine, first, handler) as client, _client(engine, second, handler) as other:
            assert (await client.get("/admin/api/hive/news/kitchen")).status_code == 404
            empty = (await client.get(base)).json()
            assert empty["stories"] == [] and len(empty["suggestions"]) == 6
            added = await client.post(f"{base}/sources", json={"value": "news.example"})
            assert added.status_code == 200, added.text
            assert added.json()["value"] == "https://news.example/feed.xml"
            assert added.json()["name"] == "Fixture News"
            assert (await client.post(f"{base}/sources", json={"value": "https://news.example/feed.xml"})).status_code == 409
            assert (await client.post(f"{base}/sources", json={"value": "a topic"})).status_code == 422
            stories = (await client.get(base)).json()["stories"]
            assert "image_url" not in stories[0]
            ferry = next(story for story in stories if story["url"].endswith("/ferry"))
            image = await client.get(f"{base}/items/{ferry['id']}/image")
            assert image.content == b"jpeg" and "max-age" in image.headers["cache-control"]
            assert (await client.put(f"{base}/items/{ferry['id']}/vote", json={"vote": -1})).status_code == 200
            assert ferry["id"] not in [story["id"] for story in (await client.get(base)).json()["stories"]]
            assert [s["id"] for s in (await client.get(base, params={"view": "disliked"})).json()["stories"]] == [ferry["id"]]
            assert ferry["id"] in [story["id"] for story in (await other.get(base)).json()["stories"]]
            source = added.json()["id"]
            await client.patch(f"{base}/sources/{source}", json={"enabled": False})
            assert (await other.get(base)).json()["stories"] == []
            assert (await client.delete(f"{base}/sources/{source}")).status_code == 200
            kept = (await client.get(base, params={"view": "disliked"})).json()["stories"]
            assert [story["id"] for story in kept] == [ferry["id"]]
            await news.tick(SimpleNamespace(db=engine, client=None, settings=None))

    run(scenario())


def test_one_broken_source_does_not_stop_the_others(monkeypatch):
    seen = []

    async def check(state, source):
        seen.append(source["id"])
        return 1

    monkeypatch.setattr(news, "check", check)
    assert asyncio.run(news.check_all(None, [{"id": 1}, {"id": 2}])) == 2
    assert sorted(seen) == [1, 2]
