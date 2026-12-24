import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx

from biflok import conversation, llm, pipeline
from biflok.config import Backend, Settings
from biflok.delegation import Delegation
from biflok.home_control import Command, mixed_request
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput


def test_an_explicit_device_action_can_be_split_from_two_research_requests():
    assert mixed_request("Find out how many dates we had this year, and also please turn on living room lights "
                         "and give me a weather report.") == (
        [Command("on", "living room lights")],
        "Find out how many dates we had this year. give me a weather report.",
    )
    assert mixed_request("Find out about the weather and also turn on living room lights if it rains") is None


def test_background_agents_share_the_policy_budget_and_join_before_streaming(monkeypatch):
    async def scenario():
        state = SimpleNamespace(settings=Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture", max_streams=3),
            tools_enabled=True,
        ), client=None)
        principal = SimpleNamespace(person_key="parent")
        turn = conversation.Turn(text="Find my calendar dates and the weather. Switch the light on.")
        turn._principal = principal
        trace = conversation.TurnTrace()
        context = Context(turn.turn_id, Actor("parent", "adult"))
        messages = [{"role": "system", "content": "Fixture."}, {"role": "user", "content": turn.text}]
        ledger, approvals = MemoryLedger(), Approvals(b"fixture")
        worker_ready = [asyncio.Event(), asyncio.Event()]
        parent_worked = asyncio.Event()
        reports_written = []

        async def light(arguments):
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in worker_ready)), 1)
            parent_worked.set()
            return ToolOutput({"state": "on"})

        def runtime_for(state, request_turn, *, delegation=None, **options):
            assert request_turn._principal is principal
            tools = [Tool("light_fixture", "Test the light", ToolArguments, light, "read")]
            if delegation:
                tools.extend(delegation.tools())
            registry = Registry(tools)
            return pipeline.Runtime(registry, Executor(registry, ledger, approvals), Budget())

        def call(name, arguments=None):
            return llm.ToolCall(id=name, function=llm.Function(name=name, arguments=json.dumps(arguments or {})))

        async def main_model(client, settings, messages, tools, record, *, deadline=None):
            assert "For complicated requests" in messages[0]["content"]
            used = [message["tool_call_id"] for message in messages if message["role"] == "tool"]
            if not used:
                yield "tools", [call("spawn_subagents", {"assignments": ["calendar", "weather"]})]
            elif "light_fixture" not in used:
                yield "tools", [call("light_fixture")]
            else:
                yield "text", "The light is on."

        async def worker_model(client, settings, messages, tools, record, **kwargs):
            assert [item["function"]["name"] for item in tools] == ["light_fixture"]
            name = messages[-1]["content"].rsplit(" ", 1)[-1]
            worker_ready[["calendar", "weather"].index(name)].set()
            await asyncio.wait_for(parent_worked.wait(), 1)
            reports_written.append(name)
            return llm.ToolCompletion(text=f"{name} result")

        async def final_model(client, settings, messages, record, *, deadline=None):
            assert sorted(reports_written) == ["calendar", "weather"]
            data = json.loads(messages[-1]["content"].split("\n", 1)[1])
            assert [report["report"] for report in data["background_reports"]] == ["calendar result", "weather result"]
            assert data["draft"] == "The light is on."
            return "The light is on, and here are the calendar and weather results."

        monkeypatch.setattr(pipeline, "turn_context", lambda state, turn: context)
        monkeypatch.setattr(pipeline, "runtime_for", runtime_for)
        monkeypatch.setattr(pipeline, "stream_answer_tools", main_model)
        monkeypatch.setattr(pipeline, "answer_with_tools", worker_model)
        monkeypatch.setattr(pipeline, "answer", final_model)
        runtime = conversation.tools_for_turn(state, turn, turn, trace, None, messages, 30, None)
        async with runtime.delegation:
            parts = [part async for part in pipeline.stream_tool_turn(
                client=None, settings=state.settings, messages=messages, runtime=runtime, context=context, trace=trace,
            )]
        assert parts == ["The light is on, and here are the calendar and weather results."]
        assert any(span["stage"] == "agent.1.complete" for span in trace.spans)

    asyncio.run(scenario())


def test_model_requests_respect_the_endpoint_capacity():
    async def scenario():
        backend = Backend(url="http://limit.test/v1", model="fixture", max_streams=2)
        entered = 0
        release = asyncio.Event()
        two_started = asyncio.Event()

        async def respond(request):
            nonlocal entered
            entered += 1
            if entered == 2:
                two_started.set()
            await release.wait()
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            tasks = [asyncio.create_task(llm.complete(client, backend, [], 2)) for _ in range(3)]
            await asyncio.wait_for(two_started.wait(), 1)
            await asyncio.sleep(0)
            assert entered == 2
            release.set()
            assert await asyncio.gather(*tasks) == ["OK"] * 3

    asyncio.run(scenario())


def test_collect_accepts_agent_ids_and_unknown_labels_without_losing_reports():
    async def scenario():
        async def work(number, assignment):
            return f"Report {number} for {assignment}"

        context = Context(conversation.Turn(text="Test").turn_id, Actor("caller", "adult"))
        async with Delegation(2, 1, work) as agents:
            executor = Executor(Registry(agents.tools()), MemoryLedger(), Approvals(b"fixture"))
            budget = Budget()
            spawned = await executor.invoke("spawn_subagents", {"assignments": ["bridges", "weather"]}, context, budget)
            assert spawned.data["queued"][0]["id"] == "agent-1"
            first = await executor.invoke("collect_subagents", {"id": "1"}, context, budget)
            assert first.status == "read"
            assert [item["assignment"] for item in first.data["reports"]] == ["bridges"]
            assert agents.pending
            rest = await executor.invoke("collect_subagents", {"id": "bridge_research"}, context, budget)
            assert rest.status == "read"
            assert [item["assignment"] for item in rest.data["reports"]] == ["weather"]
            assert not agents.pending

    asyncio.run(scenario())


def test_single_stream_does_not_offer_background_agents(monkeypatch):
    state = SimpleNamespace(settings=Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
    ))
    runtime_for = Mock()
    monkeypatch.setattr(pipeline, "runtime_for", runtime_for)
    turn = conversation.Turn(text="Hello")
    assert conversation.tools_for_turn(state, turn, turn, conversation.TurnTrace(), None, [], 30, None) is None
    runtime_for.assert_not_called()
