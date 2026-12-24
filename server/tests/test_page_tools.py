"""Page tools: a link offers them, long page text keeps more room, browser.open stays public."""

import asyncio
import json

import httpx
import pytest

from biflok.pipeline import LONG_RESULT, MAX_RESULT, fitted, matching_tools, result_limit
from biflok.tools import web_fetch as web_fetch_module
from biflok.tools.browser import browser_tools, render_page
from biflok.tools.web_fetch import REFUSED_HOST, web_fetch

PUBLIC = "http://93.184.215.14/page"


def offered(text: str) -> set[str]:
    client = httpx.AsyncClient()
    tools = [web_fetch(client), *browser_tools(client, "http://browser:3000", "t")]
    return {tool.id for tool in matching_tools(tools, text)}


def test_a_bare_link_offers_the_page_tools():
    assert offered("what is https://example.com/news/item?id=3 about") == {"web.fetch", "browser.open"}
    assert offered("check www.example.org for me") == {"web.fetch", "browser.open"}


def test_link_words_offer_the_page_tools_and_plain_chat_does_not():
    assert "web.fetch" in offered("can you check that link")
    assert "browser.open" in offered("open this in the browser")
    assert offered("tell me a joke") == set()


def test_page_and_mail_bodies_get_more_room_than_lists():
    assert result_limit("web.fetch") == LONG_RESULT
    assert result_limit("mail.read") == LONG_RESULT
    assert result_limit("browser.open") == LONG_RESULT
    assert result_limit("mail.search") == MAX_RESULT
    page = {"status": "read", "data": {"title": "T", "text": "x" * 8000}}
    assert fitted(page, "web.fetch", LONG_RESULT) is not None
    assert len(json.dumps(page)) <= LONG_RESULT


def run(coro):
    return asyncio.run(coro)


def browserless(answer: dict, seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(request)
        return httpx.Response(200, json=answer)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def fresh_robots():
    web_fetch_module.reset_cache()


def test_a_private_address_never_reaches_the_browser():
    seen: list = []
    client = browserless({}, seen)
    for url in ("http://192.0.2.52:8123/", "http://localhost/", "http://[::1]/", "file:///etc/passwd"):
        with pytest.raises(LookupError):
            run(render_page(client, "http://browser:3000", "t", url))
    assert seen == []


def test_a_rendered_page_comes_back_as_text_and_links():
    seen: list = []
    client = browserless({"final_url": PUBLIC, "status": 200, "title": "Hi", "text": "Rendered",
                          "truncated": False, "links": [{"text": "Next", "href": "https://example.com/2"}]}, seen)
    page = run(render_page(client, "http://browser:3000/", "secret", PUBLIC))
    assert page["text"] == "Rendered" and page["links"][0]["href"] == "https://example.com/2"
    request = seen[0]
    assert request.url.path == "/function" and request.url.params["token"] == "secret"
    body = json.loads(request.content)
    assert body["context"]["url"] == PUBLIC and "export default" in body["code"]


def test_a_page_that_touched_the_local_network_is_withheld():
    client = browserless({"refused": True, "text": "router admin"}, [])
    with pytest.raises(LookupError, match=REFUSED_HOST):
        run(render_page(client, "http://browser:3000", "t", PUBLIC))


def test_a_page_that_navigated_to_a_private_address_is_withheld():
    client = browserless({"final_url": "http://192.168.1.1/", "status": 200, "text": "x", "links": []}, [])
    with pytest.raises(LookupError):
        run(render_page(client, "http://browser:3000", "t", PUBLIC))


def test_an_error_status_is_reported():
    client = browserless({"final_url": PUBLIC, "status": 404, "text": "", "links": []}, [])
    with pytest.raises(LookupError, match="404"):
        run(render_page(client, "http://browser:3000", "t", PUBLIC))
