"""The Syndex read tools: one person's hub, read-only, through a fake MCP session."""

import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

from mcp.types import TextContent
from pydantic import ValidationError
import pytest

from biflok.tools import syndex
from biflok.tools.providers.mcp_client import McpServer

SERVER = McpServer(transport="streamable-http", url="https://hub.example/mcp",
                   headers={"Authorization": "Bearer k"}, read_tools=syndex.READ_TOOLS)
BRIEF = {
    "generated_at": "2026-12-11T11:13:05+00:00",
    "legend": "long words", "agents": {"wazuh": {"runs_24h": 21}},
    "act_now": {"count": 1, "items": [{"what": "jellyfin down", "host": "192.0.2.5", "why": "kuma red",
                                       "evidence": "x" * 500, "tickets": ["INC-K-1"]}]},
    "needs_hugo": {"count": 0, "items": []},
    "scheduled": {"count": 7, "items": [{"what": f"cve {n}", "host": "h"} for n in range(7)]},
}


class FakeHub:
    def __init__(self, answer=None, error=False, raises=None):
        self.calls = []
        self.answer, self.error, self.raises = answer, error, raises

    @asynccontextmanager
    async def session(self, server):
        assert server is SERVER
        yield self

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.raises:
            raise self.raises
        return SimpleNamespace(isError=self.error, structuredContent=None,
                               content=[TextContent(type="text", text=json.dumps(self.answer)
                                                    if not isinstance(self.answer, str) else self.answer)])


def tools(monkeypatch, hub: FakeHub, server=SERVER):
    monkeypatch.setattr(syndex, "session", hub.session)

    async def open_hub():
        return server

    return {tool.id: tool for tool in syndex.syndex_tools(open_hub)}


def run(tool, **arguments):
    return asyncio.run(tool.handler(tool.arguments(**arguments)))


def test_the_brief_keeps_counts_and_the_first_items_without_evidence(monkeypatch):
    hub = FakeHub(BRIEF)
    output = run(tools(monkeypatch, hub)["syndex.brief"])
    assert hub.calls == [("lab_brief", {})]
    sections = output.data["sections"]
    assert sections["act_now"] == {"count": 1, "items": [
        {"what": "jellyfin down", "host": "192.0.2.5", "why": "kuma red", "tickets": ["INC-K-1"]}]}
    assert sections["needs_hugo"] == {"count": 0}
    assert sections["scheduled"]["count"] == 7 and len(sections["scheduled"]["items"]) == syndex.ITEMS_SHOWN
    assert "legend" not in output.data and "agents" not in output.data


def test_each_tool_calls_only_its_own_read_tool_with_the_arguments_given(monkeypatch):
    hub = FakeHub({"ok": True})
    bound = tools(monkeypatch, hub)
    run(bound["syndex.health"], kind="units", host="192.0.2.7")
    run(bound["syndex.health"])
    run(bound["syndex.find"], q="jellyfin")
    run(bound["syndex.incident"], ticket="INC-W-133")
    run(bound["syndex.changes"], hours=6)
    run(bound["syndex.section"], section="act_now")
    assert hub.calls == [
        ("infra_health", {"kind": "units", "host": "192.0.2.7"}), ("infra_health", {"kind": "summary"}),
        ("cmdb_search", {"q": "jellyfin"}), ("incident_get", {"ticket": "INC-W-133"}),
        ("changes", {"hours": 6}), ("brief_section", {"section": "act_now"}),
    ]
    assert {name for name, _ in hub.calls} <= syndex.READ_TOOLS
    assert all(tool.access == "read" and tool.roles == frozenset({"adult"}) for tool in bound.values())


def test_a_ticket_has_to_look_like_one():
    with pytest.raises(ValidationError):
        syndex.IncidentArguments(ticket="DROP TABLE")


def test_no_hub_says_so_in_words(monkeypatch):
    output = run(tools(monkeypatch, FakeHub({}), server=None)["syndex.brief"])
    assert output.data == {"outcome": "syndex_unavailable", "message": syndex.MISSING}
    assert output.verified is False


def test_a_failed_call_never_repeats_the_transport_error(monkeypatch):
    hub = FakeHub(raises=RuntimeError("401 Bearer secret-key"))
    output = run(tools(monkeypatch, hub)["syndex.find"], q="x")
    assert output.data == {"outcome": "syndex_unavailable", "message": syndex.FAILED}


def test_an_error_the_hub_reports_is_passed_on(monkeypatch):
    output = run(tools(monkeypatch, FakeHub("unknown ticket", error=True))["syndex.incident"], ticket="INC-K-9")
    assert output.data["message"] == "unknown ticket"


def test_a_plain_text_answer_is_kept_as_words():
    assert syndex.parsed(["all fine"]) == {"text": "all fine"}
    assert syndex.parsed(['[1, 2]']) == {"result": [1, 2]}


def test_the_words_people_use_offer_the_syndex_tools():
    from biflok.pipeline import matching_tools
    for text in ("Are all my services in Syndex running ok?", "is anything down in the homelab?",
                 "any incidents on my servers today?"):
        assert {tool.id for tool in matching_tools(syndex.syndex_tools(), text)} >= {"syndex.brief"}, text
    assert not list(matching_tools(syndex.syndex_tools(), "what is the weather tomorrow?"))


def test_an_adult_is_offered_the_syndex_tools_and_a_child_is_not():
    from biflok import pipeline
    from biflok.bridge import BridgeCache
    from biflok.config import Backend, Settings
    from biflok.conversation import Turn
    from biflok.identity import Principal
    from biflok.routing.catalog import Catalog
    from biflok.routing.engine import Router
    from biflok.tools.policy import Approvals

    state = SimpleNamespace(
        router=Router(Catalog()), db=None, bridge=BridgeCache(), configured_tools=[], client=None,
        approvals=Approvals(b"fixture-key"),
        settings=Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture")),
    )

    def offered(kind, key):
        turn = Turn(text="is the lab ok", user_id="ha-user-1")
        turn._principal = Principal(key, "verified", "ha_user", kind=kind)
        return pipeline.turn_registry(state, turn).tools.keys()

    assert "syndex.brief" in offered("adult", "resident")
    assert "syndex.brief" not in offered("child", "kid")


def test_the_agent_problems_section_is_asked_for_by_the_name_the_hub_reads(monkeypatch):
    hub = FakeHub({"ok": True})
    run(tools(monkeypatch, hub)["syndex.section"], section="agent_problems")
    assert hub.calls == [("brief_section", {"section": "agent_problem"})]


def test_the_brief_tells_the_model_it_takes_no_arguments():
    from biflok.pipeline import schemas
    from biflok.tools.registry import Registry

    brief = next(tool for tool in syndex.syndex_tools() if tool.id == "syndex.brief")
    schema = brief.arguments.model_json_schema()
    assert schema["properties"] == {}
    assert schema["additionalProperties"] is False
    assert "no arguments" in brief.description.casefold()
    described = next(item for item in schemas(Registry([brief]))
                     if item["function"]["name"] == "syndex.brief")
    assert "no arguments" in described["function"]["description"].casefold()


def test_the_turn_761_replay_does_not_loop_and_reports_what_it_could_not_reach():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("biflok_replay_tools", root / "tools/replay_tools.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    outcome = asyncio.run(module.turn_761_replay())
    assert outcome["ok"] is True
    assert outcome["tool_calls"] == 1
    assert outcome["loops"] != ["stuck"]
    assert "couldn't reach" in outcome["reply"].casefold()
    assert "denied" not in outcome["reply"].casefold()


def test_an_unreachable_hub_in_the_tool_loop_is_narrated_as_not_reaching_it(monkeypatch):
    from uuid import uuid4

    import httpx

    from biflok import pipeline
    from biflok.config import Backend, Settings
    from biflok.tools.execution import Budget, Executor
    from biflok.tools.ledger import MemoryLedger
    from biflok.tools.policy import Actor, Approvals, Context
    from biflok.tools.registry import Registry

    class Trace:
        def record(self, *args):
            pass

        def diagnostic(self, *args, **kwargs):
            pass

    hub = FakeHub(raises=RuntimeError("The Syndex hub did not answer"))
    registry = Registry(list(tools(monkeypatch, hub).values()))
    requests = []

    def model(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("tools"):
            return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [{
                "id": f"call-{len(requests)}", "type": "function",
                "function": {"name": "syndex.brief", "arguments": "{}"},
            }]}, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": "the tool call came back denied."}, "finish_reason": "stop"}]})

    runtime = pipeline.Runtime(
        registry=registry,
        executor=Executor(registry, MemoryLedger(), Approvals(b"fixture-key")),
        budget=Budget(), rounds=4,
    )
    context = Context(uuid4(), Actor("fixture-adult", "adult"), allow_writes=False)
    settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                        tool_rounds=4)

    async def run_turn():
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            return await pipeline.answer_tool_turn(
                client=client, settings=settings,
                messages=[{"role": "user", "content": "how is the lab"}],
                runtime=runtime, context=context, trace=Trace(),
            )

    reply = asyncio.run(run_turn())
    assert len(requests) == 2
    assert reply == pipeline.failure_reply("Syndex") == "I couldn't reach Syndex just now, so I couldn't check that."
    assert "denied" not in reply.casefold()


def test_the_brief_reads_the_hubs_new_name_for_what_waits_on_the_owner():
    from biflok.tools.syndex import compact_brief
    brief = compact_brief({"needs_henrik": {"count": 2, "items": [{"what": "Approve update"}]}})
    assert brief["sections"]["needs_hugo"] == {"count": 2, "items": [{"what": "Approve update"}]}
