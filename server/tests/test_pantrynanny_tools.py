"""Check the account and read-only PantryNanny tool contract without a live token."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from mcp.types import TextContent
import pytest

from biflok.accounts import check_connection
from biflok.tools.media import Account
from biflok.tools import pantrynanny


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_pantrynanny_connection_checks_the_endpoint_and_server_identity():
    async def respond(request):
        assert str(request.url) == "https://pantry.example/api/mcp"
        assert request.headers["authorization"] == "Bearer fixture"
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "pantrynanny"}},
        })

    result = await check_connection("pantrynanny", {"url": "https://pantry.example/api/mcp"},
                                    "fixture", transport=httpx.MockTransport(respond))
    assert result == {"ok": True, "message": "Connected to PantryNanny."}


@pytest.mark.anyio
async def test_pantrynanny_reads_only_allowlisted_tools_and_preserves_pagination(monkeypatch):
    account = Account("https://pantry.example/api/mcp", "fixture", None)
    response = TextContent(type="text", text=(
        '<<<PANTRY_DATA tool="get_shopping_list" trust="untrusted">>>\n'
        '{"items":[{"name":"Flour"}],"next_offset":13}\n<<<END_PANTRY_DATA>>>'
    ))
    call = AsyncMock(return_value=SimpleNamespace(content=[response], isError=False))

    @asynccontextmanager
    async def connect(server):
        assert server.headers["Authorization"].get_secret_value() == "Bearer fixture"
        assert "set_recipe_tags" not in server.read_tools
        assert "set_price_estimate" not in server.read_tools
        yield SimpleNamespace(call_tool=call)

    monkeypatch.setattr(pantrynanny, "session", connect)
    tools = {tool.id: tool for tool in pantrynanny.pantry_tools(AsyncMock(return_value=account))}
    assert all(tool.access == "read" and tool.roles == {"adult"} for tool in tools.values())
    shopping = tools["pantry.shopping"]
    result = await shopping.handler(shopping.arguments.model_validate({"offset": 1}))
    call.assert_awaited_once_with("get_shopping_list", {"offset": 1, "limit": 12, "needs_price": False})
    assert result.data == {"items": [{"name": "Flour"}], "next_offset": 13}


@pytest.mark.anyio
async def test_pantrynanny_posts_only_the_requested_item_or_meal():
    requests = []

    async def respond(request):
        import json
        requests.append((request.url.path, json.loads(request.content)))
        assert request.headers["authorization"] == "Bearer fixture"
        return httpx.Response(201, json={"id": "fixture-item", **requests[-1][1]})

    account = Account("https://pantry.example/api/mcp", "fixture", None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        tools = {tool.id: tool for tool in pantrynanny.pantry_writes(
            AsyncMock(return_value=account), client,
        )}
        shopping = tools["pantry.shopping_add"]
        result = await shopping.handler(shopping.arguments.model_validate({
            "name": "Flour", "quantity": "1.5", "unit": "kg",
        }))
        assert result.verified is True
        meal = tools["pantry.meal_add"]
        result = await meal.handler(meal.arguments.model_validate({
            "day": "2026-12-14", "title": "Tomato soup", "servings": 3,
        }))
        assert result.verified is True

    assert requests == [
        ("/api/shopping", {"name": "Flour", "quantity": "1.5", "unit": "kg"}),
        ("/api/meal-plan", {"day": "2026-12-14", "slot": "dinner", "title": "Tomato soup", "servings": 3}),
    ]
    assert tools["pantry.recipe_to_shopping"].confirmation is True


@pytest.mark.anyio
async def test_recipe_shopping_previews_and_confirmed_writes_only_the_selected_ingredients(monkeypatch):
    import json
    from uuid import uuid4

    from biflok import pipeline, tool_confirmation
    from biflok.conversation import Turn
    from biflok.identity import Principal
    from biflok.tools.execution import Budget, Executor
    from biflok.tools.ledger import MemoryLedger
    from biflok.tools.policy import Actor, Approvals, Context
    from biflok.tools.registry import Registry

    recipe_id, flour_id, sugar_id, salt_id = (str(uuid4()) for _ in range(4))
    posted = []
    stock_status = "low"

    async def respond(request):
        if request.method == "GET":
            assert request.url.path == f"/api/recipes/{recipe_id}/availability"
            assert request.url.params["servings"] == "5"
            return httpx.Response(200, json={"recipe_id": recipe_id, "servings": 5, "items": [
                {"ingredient": {"id": flour_id, "name": "Flour"}, "status": stock_status},
                {"ingredient": {"id": sugar_id, "name": "Sugar"}, "status": "missing"},
                {"ingredient": {"id": salt_id, "name": "Salt"}, "status": "staple"},
            ]})
        assert request.url.path == f"/api/recipes/{recipe_id}/shopping"
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"added": ["Flour"], "skipped": []})

    account = Account("https://pantry.example/api/mcp", "fixture", None)
    loader = AsyncMock(return_value=account)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        preview = pantrynanny.pantry_shopping_preview(loader, client)
        result = await preview.handler(preview.arguments.model_validate({"recipe_id": recipe_id, "servings": 5}))
        assert [item["id"] for item in result.data["items_to_review"]] == [flour_id, sugar_id]
        tool = next(tool for tool in pantrynanny.pantry_writes(loader, client) if tool.confirmation)
        asked = Turn(text="Add the flour for that recipe", satellite_id="kitchen")
        asked._principal = Principal("mila", "recognized", "voice", kind="adult")
        state = SimpleNamespace(approvals=Approvals(b"fixture"), tool_confirmations={})
        context = Context(uuid4(), Actor("mila", "adult"), allow_writes=True)
        executor = Executor(Registry([tool]), MemoryLedger(), state.approvals,
                            request_confirmation=tool_confirmation.proposal(state, asked))
        monkeypatch.setattr(pipeline, "runtime_for", lambda *_: SimpleNamespace(executor=executor))
        monkeypatch.setattr(pipeline, "turn_context", lambda *_: context)
        values = {"recipe_id": recipe_id, "servings": 5, "ingredient_ids": [flour_id]}
        decision = await executor.invoke(tool.id, values, context, Budget())
        prompt = decision.data["confirmation_prompt"]
        assert prompt.startswith("Add 1 selected ingredient")
        assert not posted
        anonymous = Turn(text="Yes, go ahead", satellite_id="kitchen", previous_assistant_reply=prompt)
        anonymous._principal = Principal(None, "unknown", "voice")
        assert "person who requested" in await tool_confirmation.respond(state, anonymous)
        assert not posted
        confirmed = anonymous.model_copy()
        confirmed._principal = asked._principal
        assert await tool_confirmation.respond(state, confirmed) == "Updated the shopping list for Flour."
        assert posted == [{"servings": 5, "ingredient_ids": [flour_id]}]

        stock_status = "have"
        refused = await tool.handler(tool.arguments.model_validate(values))
        assert refused.verified is False
        assert "availability changed" in refused.data["echo"]
        assert len(posted) == 1


@pytest.mark.anyio
async def test_simulated_callers_use_the_named_list_and_their_own_pantry_account(monkeypatch):
    from biflok import pipeline
    from biflok.config import Backend, Settings
    from biflok.conversation import Turn
    from biflok.identity import Principal
    from biflok.tools.ledger import MemoryLedger
    from biflok.tools.policy import Approvals

    calls = []

    async def respond(request):
        calls.append((request.url.host, request.url.path, request.headers["authorization"]))
        return httpx.Response(201, json={"id": "fixture-item", "name": "Flour"})

    def pantry_account(_db, _box, owner, kind):
        assert kind == "pantrynanny"
        return AsyncMock(return_value=Account(f"https://{owner}.pantry.test/api/mcp",
                                              f"{owner}-token", None))

    monkeypatch.setattr(pipeline, "open_media_account", pantry_account)
    settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                        tools_enabled=True, tool_selection="keywords")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        state = SimpleNamespace(client=client, db=object(), approvals=Approvals(b"fixture"),
                                configured_tools=[], settings=settings)

        def prepare(text, owner, *, kind="adult", widen=False, selection_text=None):
            turn = Turn(text=text, satellite_id="assist_satellite.kitchen")
            turn._principal = Principal(owner, "recognized" if owner else "household", "voice", kind=kind)
            runtime = pipeline.runtime_for(state, turn, MemoryLedger(), request_text=text,
                                           selection_text=selection_text, widen_tools=widen)
            return turn, runtime

        recipe = "Find our tomato soup recipe"
        _, runtime = prepare(recipe, "mila")
        assert {"pantry.recipes", "pantry.recipe"} <= runtime.registry.tools.keys()

        default_list = "Add milk to the shopping list"
        for widen in (False, True):
            _, runtime = prepare(default_list, "mila", widen=widen)
            assert "lists.add" in runtime.registry.tools and "pantry.shopping_add" not in runtime.registry.tools
        named_house_list = "Add milk to the Home Assistant shopping list"
        _, runtime = prepare(named_house_list, "mila", widen=True,
                             selection_text=f"Show our PantryNanny shopping list\n{named_house_list}")
        assert "lists.add" in runtime.registry.tools and "pantry.shopping_add" not in runtime.registry.tools

        shopping = "Add flour to the shopping list in PantryNanny"
        for owner in ("mila", "hugo"):
            turn, runtime = prepare(shopping, owner, widen=True)
            assert all(not tool.startswith("lists.") for tool in runtime.registry.tools)
            context = pipeline.turn_context(state, turn)
            rejected = await runtime.executor.invoke("lists.add", {"item": "Flour"}, context, runtime.budget)
            assert rejected.reason == "unknown_tool"
            result = await runtime.executor.invoke("pantry.shopping_add", {"name": "Flour"}, context, runtime.budget)
            assert result.status == "applied"

        followup = "Add flour too"
        _, runtime = prepare(followup, "mila", selection_text=f"Show our PantryNanny shopping list\n{followup}")
        assert "pantry.shopping_add" in runtime.registry.tools
        assert all(not tool.startswith("lists.") for tool in runtime.registry.tools)

        for owner, kind in ((None, "adult"), ("child-fixture", "child")):
            turn, runtime = prepare(shopping, owner, kind=kind, widen=True)
            assert not any(tool.startswith(("pantry.", "lists.")) for tool in runtime.registry.tools)
            assert "linked adult profile" in pipeline.withheld_personal_reply(state, turn)

    assert calls == [("mila.pantry.test", "/api/shopping", "Bearer mila-token"),
                     ("hugo.pantry.test", "/api/shopping", "Bearer hugo-token")]
