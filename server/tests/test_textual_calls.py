"""A tool call written as text is run, never spoken."""

import asyncio
import json

import httpx

from biflok import llm, textual_calls
from biflok.config import Backend

QWEN = "<tool_call>\n<function=ha.find>\n<parameter=query>\ngmail\n</parameter>\n</function>\n</tool_call>"
HERMES = '<tool_call>{"name": "calendar.search", "arguments": {"title": "Test", "days": 7}}</tool_call>'


def test_qwen_and_hermes_calls_are_read():
    text, calls = textual_calls.parse(QWEN)
    assert text == ""
    assert calls == [("ha.find", json.dumps({"query": "gmail"}))]
    text, calls = textual_calls.parse("Checking. " + HERMES)
    assert text == "Checking."
    assert calls == [("calendar.search", json.dumps({"title": "Test", "days": 7}))]


def test_unclosed_markup_is_stripped():
    assert textual_calls.strip("Sure. <tool_call>\n<function=collect_subagents>") == "Sure."
    assert textual_calls.strip("<function=x></function> done") == "done"


def test_the_stream_filter_holds_markup_split_across_parts():
    held = textual_calls.StreamFilter()
    out = "".join(held.feed(part) for part in ["Hello <to", "ol_call>\n<function=a>", "</function></tool_call>"])
    rest, markup = held.finish()
    assert out + rest == "Hello "
    assert markup.startswith("<tool_call>")


def test_a_lone_angle_bracket_is_released():
    held = textual_calls.StreamFilter()
    out = held.feed("2 < 3")
    rest, markup = held.finish()
    assert out + rest == "2 < 3" and markup == ""


def sse(*deltas):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': d}, 'finish_reason': None}]})}" for d in deltas]
    lines.append(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})}")
    return "\n\n".join(lines) + "\n\ndata: [DONE]\n\n"


def run(gen):
    async def collect():
        return [item async for item in gen]
    return asyncio.run(collect())


def client(body, stream=True):
    def respond(request):
        if stream:
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=body)
    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


BACKEND = Backend(url="https://model.test/v1", model="fixture")


def test_a_streamed_text_call_becomes_a_tool_call():
    events = run(llm.stream_backend_tools(client(sse("<tool_call>\n<function=ha.find>", "\n<parameter=query>mail",
                                                     "</parameter></function></tool_call>")),
                                          BACKEND, [{"role": "user", "content": "x"}], [{"type": "function"}], 5))
    assert [kind for kind, _ in events] == ["tools"]
    call = events[0][1][0]
    assert call.function.name == "ha.find" and json.loads(call.function.arguments) == {"query": "mail"}


def test_a_plain_stream_never_speaks_markup():
    parts = run(llm.stream_backend(client(sse("All done. ", "<tool_call><function=x>", "</function></tool_call>")),
                                   BACKEND, [{"role": "user", "content": "x"}], 5))
    assert "".join(parts) == "All done. "


def test_a_completion_call_written_as_text_is_run():
    body = {"choices": [{"message": {"content": QWEN}, "finish_reason": "stop"}]}
    result = asyncio.run(llm.complete_tool(client(body, stream=False), BACKEND,
                                           [{"role": "user", "content": "x"}], [{"type": "function"}], 5))
    assert result.text == "" and result.tool_calls[0].function.name == "ha.find"


def test_an_identical_read_is_answered_from_the_first():
    from types import SimpleNamespace
    from biflok import pipeline
    from biflok.tools.execution import Budget, Decision

    calls = []

    class Executor:
        async def invoke(self, name, values, context, budget):
            calls.append(values)
            return Decision(status="read", tool=name, data={"entities": []})

    trace = SimpleNamespace(record=lambda *a: None, diagnostic=lambda *a, **k: None)
    call = llm.ToolCall(id="1", function=llm.Function(name="ha.find", arguments='{"query": "mailbox"}'))
    budget = Budget()

    async def go():
        first = await pipeline.execute([call], executor=Executor(), context=None, budget=budget, trace=trace)
        second = await pipeline.execute([call], executor=Executor(), context=None, budget=budget, trace=trace)
        return first, second

    first, second = asyncio.run(go())
    assert len(calls) == 1
    assert "repeated_call" in second[0][0]["content"]


def test_a_refused_light_is_not_reported_as_uncertain():
    from types import SimpleNamespace
    from biflok import pipeline
    from biflok.tools.execution import Budget, Decision

    class Executor:
        def __init__(self, reason):
            self.reason = reason

        async def invoke(self, name, values, context, budget):
            return Decision(status="unverified", tool=name, data={"reason": self.reason})

    trace = SimpleNamespace(record=lambda *a: None, diagnostic=lambda *a, **k: None)
    call = llm.ToolCall(id="1", function=llm.Function(
        name="light_control", arguments='{"entity_id": "light.kitchen", "action": "off"}'))

    async def go(reason):
        return await pipeline.execute([call], executor=Executor(reason), context=None, budget=Budget(), trace=trace)

    # Turn 456: the guard sent nothing, so the model explains rather than "check before retrying".
    assert asyncio.run(go("explicit_command_required"))[1] == "failed"
    # A write that went out and never showed is still uncertain.
    assert asyncio.run(go("state_unconfirmed"))[1] == "uncertain"


def test_a_cancelled_write_is_still_finished():
    from biflok.tools.execution import Budget, Executor
    from biflok.tools.ledger import MemoryLedger
    from biflok.tools.policy import Actor, Approvals, Context
    from biflok.tools.registry import Registry, Tool, ToolArguments
    from uuid import uuid4

    started = asyncio.Event()

    async def slow(arguments):
        started.set()
        await asyncio.sleep(10)

    ledger = MemoryLedger()
    tool = Tool("fixture.write", "Write", ToolArguments, slow, "write", frozenset({"adult"}), target_source="context")
    executor = Executor(Registry([tool]), ledger, Approvals(b"fixture"), deadline=20)
    context = Context(uuid4(), Actor("a", "adult"), True)

    async def go():
        task = asyncio.create_task(executor.invoke("fixture.write", {}, context, Budget()))
        await started.wait()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0)

    asyncio.run(go())
    assert list(ledger.actions.values()) == ["uncertain"]


def test_the_fallback_gets_its_own_attempt_timeout():
    from types import SimpleNamespace
    from biflok import llm as model

    settings = SimpleNamespace(attempt_timeout=8, fallback_attempt_timeout=20)
    assert model.backend_timeout(settings, "model.primary") == 8
    assert model.backend_timeout(settings, "model.fallback") == 20
    settings.fallback_attempt_timeout = None
    assert model.backend_timeout(settings, "model.fallback") == 8
