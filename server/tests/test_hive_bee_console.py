"""Bee pages: the console reads a bee's tools, calls them for the person and talks to it."""

from __future__ import annotations

import secrets
from typing import Annotated

import httpx
from pydantic import Field

from biflok import auth, bridge
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.tools.execution import Approvals
from biflok.hive import bee_console
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

from test_hive_console_routes import _console_admin
from test_hive_guardrails import database, hive_db, make_bee, run  # noqa: F401  (fixtures are used by name)


class Ask(ToolArguments):
    q: Annotated[str, Field(min_length=1, max_length=40)]


def _tools(seen: list) -> list[Tool]:
    async def read(arguments: Ask) -> ToolOutput:
        seen.append(("demo.find", arguments.q))
        return ToolOutput({"results": [{"title": arguments.q}]})

    async def other(arguments: Ask) -> ToolOutput:
        seen.append(("other.find", arguments.q))
        return ToolOutput({"results": []})

    return [
        Tool("demo.find", "Find a demo thing.", Ask, read, "read", frozenset({"adult"})),
        Tool("other.find", "Not this bee's.", Ask, other, "read", frozenset({"adult"})),
    ]


def _client(engine, username: str, configured_tools: list) -> httpx.AsyncClient:
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = configured_tools
    app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
    app.state.bridge = bridge.BridgeCache()
    app.state.approvals = Approvals(secrets.token_bytes(32))
    app.state.secret_box = None

    async def admin():
        return {"username": username, "role": "admin"}

    app.dependency_overrides[auth.require_admin] = admin
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")


def test_bee_page_routes_are_mounted():
    paths = set(create_app().openapi()["paths"])
    assert {
        "/admin/api/hive/bees/{bee_id}/console",
        "/admin/api/hive/bees/{bee_id}/call",
        "/admin/api/hive/bees/{bee_id}/chat",
    } <= paths


def test_allowed_ids_keep_grants_and_page_actions_apart():
    available = {name: object() for name in ("jellyfin.latest", "jellyseerr.request", "pantry.inventory")}
    granted, actions = bee_console.allowed_ids(["jellyfin.*"], "media", available)  # type: ignore[arg-type]
    assert granted == {"jellyfin.latest"}
    assert actions == {"jellyseerr.request"}
    granted, actions = bee_console.allowed_ids(["jellyfin.*"], "worker", available)  # type: ignore[arg-type]
    assert actions == set()


def test_console_lists_and_calls_only_granted_tools(hive_db):
    engine = hive_db
    seen: list = []

    async def scenario():
        username, _person = await _console_admin(engine)
        bee = await make_bee(engine, tool_grants=["demo.*"])
        async with _client(engine, username, _tools(seen)) as client:
            console = await client.get(f"/admin/api/hive/bees/{bee}/console")
            assert console.status_code == 200, console.text
            body = console.json()
            assert [tool["id"] for tool in body["tools"]] == ["demo.find"]
            assert body["tools"][0]["parameters"]["properties"]["q"]["type"] == "string"
            assert body["chat"] == f"/hive/bees/{bee}/chat"

            called = await client.post(f"/admin/api/hive/bees/{bee}/call",
                                       json={"tool": "demo.find", "arguments": {"q": "dune"}})
            assert called.status_code == 200, called.text
            assert called.json()["status"] == "read"
            assert called.json()["data"] == {"results": [{"title": "dune"}]}

            refused = await client.post(f"/admin/api/hive/bees/{bee}/call",
                                        json={"tool": "other.find", "arguments": {"q": "x"}})
            assert refused.status_code == 403

            invalid = await client.post(f"/admin/api/hive/bees/{bee}/call",
                                        json={"tool": "demo.find", "arguments": {"q": ""}})
            assert invalid.json()["status"] == "denied"
            assert invalid.json()["reason"] == "invalid_arguments"

            missing = await client.get("/admin/api/hive/bees/no-such-bee/console")
            assert missing.status_code == 404
        assert seen == [("demo.find", "dune")]

    run(scenario())


def test_a_bee_page_never_offers_or_calls_mail_reply_even_with_mail_wildcard(hive_db):
    engine = hive_db

    async def scenario():
        username, _person = await _console_admin(engine)
        bee = await make_bee(engine, tool_grants=["mail.*"])
        async with _client(engine, username, []) as client:
            console = await client.get(f"/admin/api/hive/bees/{bee}/console")
            assert console.status_code == 200, console.text
            ids = {tool["id"] for tool in console.json()["tools"]}
            assert "mail.search" in ids and "mail.read" in ids
            assert "mail.reply" not in ids
            called = await client.post(
                f"/admin/api/hive/bees/{bee}/call",
                json={"tool": "mail.reply", "arguments": {
                    "uid": 1, "folder": "INBOX", "instruction": "Say hello"}})
            assert called.status_code == 403, called.text

    run(scenario())


def test_home_assistant_bee_chats_through_me_chat(hive_db):
    engine = hive_db

    async def scenario():
        username, _person = await _console_admin(engine)
        async with _client(engine, username, []) as client:
            console = await client.get("/admin/api/hive/bees/home-assistant/console")
            if console.status_code == 404:
                return  # the fixture database has no seeded bees
            assert console.json()["chat"] == "/me/chat"
            chat = await client.post("/admin/api/hive/bees/home-assistant/chat", json={"text": "hi"})
            assert chat.status_code == 409

    run(scenario())


def test_bee_chat_streams_tool_progress_and_reply(hive_db):
    engine = hive_db
    seen: list = []
    replies = iter([
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call-1", "type": "function",
            "function": {"name": "demo.find", "arguments": "{\"q\": \"dune\"}"}}]}}]},
        {"choices": [{"message": {"role": "assistant", "content": "Found Dune."}}]},
    ])

    def model(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=next(replies))

    async def scenario():
        username, _person = await _console_admin(engine)
        bee = await make_bee(engine, tool_grants=["demo.*"])
        async with _client(engine, username, _tools(seen)) as client, \
                httpx.AsyncClient(transport=httpx.MockTransport(model)) as model_client:
            client._transport.app.state.client = model_client  # type: ignore[attr-defined]
            response = await client.post(f"/admin/api/hive/bees/{bee}/chat",
                                         json={"text": "find dune", "history": []})
            assert response.status_code == 200, response.text
            body = response.text
        assert "event: delta" in body and "Looking at demo.find" in body
        assert "Found Dune." in body
        assert "event: done" in body
        assert seen == [("demo.find", "dune")]

    run(scenario())
