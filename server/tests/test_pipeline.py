"""Tool loop checks with a scripted model and the in-memory fixture providers."""

import json
from types import SimpleNamespace
import unittest
from uuid import uuid4

import httpx

from biflok import llm, pipeline
from biflok.bridge import BridgeCache, EntityState
from biflok.config import Backend, Settings
from biflok.identity import Principal
from biflok.tools.execution import Budget, Executor
from biflok.tools.fixtures import PRINCIPAL, SHOPPING, FixtureProviders
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput


class Trace:
    def diagnostic(self, stage, **detail):
        pass

    def __init__(self) -> None:
        self.spans: list[tuple[str, str]] = []

    def record(self, stage: str, started: float, outcome: str = "ok") -> None:
        self.spans.append((stage, outcome))

    def outcomes(self, stage: str) -> list[str]:
        return [outcome for name, outcome in self.spans if name == stage]


def tool_call(name: str, arguments: dict) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


def sse(*chunks: dict) -> str:
    body = "\n\n".join(f"data: {json.dumps(chunk)}" for chunk in chunks)
    return body + "\n\ndata: [DONE]\n\n"


def streamed_tool_call(name: str, arguments: dict) -> str:
    return sse(
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-1", "function": {"name": name}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": json.dumps(arguments)}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )


def streamed_text(*parts: str) -> str:
    return sse(
        *[{"choices": [{"delta": {"content": part}}]} for part in parts],
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    )


class ScriptedModel:
    def __init__(self, *, streaming: bool = False) -> None:
        self.streaming = streaming
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        answered = any(message.get("role") == "tool" for message in body["messages"])
        if self.streaming:
            payload = streamed_text("Added ", "milk.") if answered else streamed_tool_call(
                "lists.append", {"entity_id": SHOPPING, "items": ["milk"]}
            )
            return httpx.Response(200, text=payload, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=text_reply("Added milk.") if answered else tool_call(
            "lists.append", {"entity_id": SHOPPING, "items": ["milk"]}
        ))


def settings(rounds: int = 2) -> Settings:
    return Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                    tool_rounds=rounds)


def runtime(fixture: FixtureProviders, ledger: MemoryLedger, rounds: int = 2) -> pipeline.Runtime:
    registry = fixture.registry()
    return pipeline.Runtime(
        registry=registry,
        executor=Executor(registry, ledger, Approvals(b"fixture-key")),
        budget=Budget(), rounds=rounds,
    )


def context(role: str = "adult", *, writes: bool = True, targets: set[str] | None = None) -> Context:
    return Context(
        uuid4(), Actor(PRINCIPAL if role != "anonymous" else None, role),
        allow_writes=writes, allowed_targets=frozenset(targets if targets is not None else {SHOPPING}),
    )


class ToolLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_schemas_describe_the_registry(self):
        schemas = pipeline.schemas(FixtureProviders().registry())
        names = {schema["function"]["name"] for schema in schemas}
        self.assertIn("lists.append", names)
        listed = next(schema for schema in schemas if schema["function"]["name"] == "lists.append")
        self.assertEqual(listed["type"], "function")
        self.assertIn("properties", listed["function"]["parameters"])

    async def test_tool_call_is_executed_and_its_result_returned(self):
        fixture, ledger, trace, model = FixtureProviders(), MemoryLedger(), Trace(), ScriptedModel()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger), context=context(), trace=trace,
            )
        self.assertEqual(reply, "Added milk.")
        self.assertEqual(fixture.writes, 1)
        self.assertEqual(trace.outcomes("tool.lists.append"), ["applied"])
        self.assertEqual(trace.outcomes("model.primary.1"), ["ok"])
        self.assertEqual(trace.outcomes("model.primary.2"), ["ok"])
        tool_messages = [message for message in model.requests[1]["messages"] if message["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0]["tool_call_id"], "call-1")
        self.assertEqual(json.loads(tool_messages[0]["content"])["status"], "applied")
        self.assertEqual(set(ledger.actions.values()), {"applied"})

    async def test_repeating_the_same_action_is_a_duplicate(self):
        fixture, ledger, model = FixtureProviders(), MemoryLedger(), ScriptedModel()
        shared = context()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            for _ in range(2):
                trace = Trace()
                await pipeline.answer_tool_turn(
                    client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                    runtime=runtime(fixture, ledger), context=shared, trace=trace,
                )
        self.assertEqual(fixture.writes, 1)
        self.assertEqual(trace.outcomes("tool.lists.append"), ["duplicate"])

    async def test_anonymous_callers_cannot_write(self):
        fixture, ledger, trace, model = FixtureProviders(), MemoryLedger(), Trace(), ScriptedModel()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger), context=context("anonymous", writes=False), trace=trace,
            )
        self.assertEqual(reply, "Added milk.")
        self.assertEqual(fixture.writes, 0)
        self.assertEqual(trace.outcomes("tool.lists.append"), ["denied"])

    async def test_a_target_outside_the_snapshot_is_refused(self):
        fixture, ledger, trace, model = FixtureProviders(), MemoryLedger(), Trace(), ScriptedModel()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger), context=context(targets=set()), trace=trace,
            )
        self.assertEqual(fixture.writes, 0)
        self.assertEqual(trace.outcomes("tool.lists.append"), ["denied"])

    async def test_round_budget_stops_the_loop(self):
        fixture, ledger, trace, model = FixtureProviders(), MemoryLedger(), Trace(), ScriptedModel()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(rounds=2), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger, rounds=1), context=context(), trace=trace,
            )
        # Turn 606: the rounds ran out after a change was made, so the model still says what it
        # did, with no tools left to call, instead of the canned "couldn't finish".
        self.assertEqual(reply, "Added milk.")
        self.assertEqual(fixture.writes, 1)
        self.assertEqual(trace.outcomes("tool_budget"), ["exhausted"])
        closing = model.requests[-1]
        self.assertFalse(closing.get("tools"))
        self.assertIn("No more tools can be called", json.dumps(closing["messages"]))

    async def test_invalid_arguments_are_reported_not_raised(self):
        fixture, ledger, trace = FixtureProviders(), MemoryLedger(), Trace()

        def broken(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if any(message.get("role") == "tool" for message in body["messages"]):
                return httpx.Response(200, json=text_reply("Sorry."))
            return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [{
                "id": "call-1", "function": {"name": "lists.append", "arguments": "{not json"},
            }]}, "finish_reason": "tool_calls"}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger), context=context(), trace=trace,
            )
        self.assertEqual(reply, "Sorry.")
        self.assertEqual(fixture.writes, 0)
        self.assertEqual(trace.outcomes("tool.lists.append"), ["denied"])

    async def test_streaming_yields_text_after_the_tool_round(self):
        fixture, ledger, trace = FixtureProviders(), MemoryLedger(), Trace()
        model = ScriptedModel(streaming=True)
        parts = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            async for part in pipeline.stream_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger), context=context(), trace=trace,
            ):
                parts.append(part)
        self.assertEqual("".join(parts), "Added milk.")
        self.assertEqual(fixture.writes, 1)
        self.assertEqual(trace.outcomes("tool.lists.append"), ["applied"])

    async def test_streaming_says_what_it_did_when_the_rounds_run_out(self):
        # Turn 606: both lamps went off in the last round, and the room heard "I couldn't finish that".
        fixture, ledger, trace = FixtureProviders(), MemoryLedger(), Trace()
        model = ScriptedModel(streaming=True)
        parts = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            async for part in pipeline.stream_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(fixture, ledger, rounds=1), context=context(), trace=trace,
            ):
                parts.append(part)
        self.assertEqual("".join(parts), "Added milk.")
        self.assertEqual(fixture.writes, 1)
        self.assertEqual(trace.outcomes("tool_budget"), ["exhausted"])
        self.assertFalse(model.requests[-1].get("tools"))

    async def test_rounds_spent_on_reads_alone_still_give_up_without_an_answer(self):
        # A model that only ever calls tools has nothing to say from its reads.
        def reading(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=tool_call("calculator.evaluate", {"expression": "1+1"}))

        fixture, ledger, trace = FixtureProviders(), MemoryLedger(), Trace()
        async with httpx.AsyncClient(transport=httpx.MockTransport(reading)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "what is one plus one"}],
                runtime=runtime(fixture, ledger, rounds=1), context=context(), trace=trace,
            )
        self.assertEqual(reply, pipeline.EXHAUSTED)

    async def test_streaming_without_tools_keeps_the_plain_reply(self):
        def plain(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=streamed_text("Hi", " there."),
                                  headers={"content-type": "text/event-stream"})

        fixture, ledger, trace = FixtureProviders(), MemoryLedger(), Trace()
        parts = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(plain)) as client:
            async for part in pipeline.stream_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "hello"}],
                runtime=runtime(fixture, ledger), context=context(), trace=trace,
            ):
                parts.append(part)
        self.assertEqual("".join(parts), "Hi there.")
        self.assertEqual(fixture.writes, 0)


class BoundLightTests(unittest.TestCase):
    """A voice turn keeps the lamps Assist exposes even when the bridge shares none."""

    @staticmethod
    def state():
        bridge = BridgeCache()
        bridge.snapshots["fixture"] = (object(), {"light.office": EntityState(state="on")})
        return SimpleNamespace(
            bridge=bridge,
            settings=Settings(api_key="fixture", primary=Backend(url="https://fixture.test", model="fixture")),
        )

    @staticmethod
    def turn(**updates):
        turn = SimpleNamespace(turn_id=uuid4(), bridge_id="fixture", area_id="bathroom", text="", _home_lights=())
        turn._principal = Principal("fixture", "recognized", "speaker_id", kind="adult")
        for key, value in updates.items():
            setattr(turn, key, value)
        return turn

    def test_the_snapshot_and_the_exposed_lights_are_one_list(self):
        turn = self.turn(_home_lights=("light.bathroom",))
        self.assertEqual(pipeline.bound_lights(self.state(), turn), ["light.bathroom", "light.office"])
        self.assertIn("light.bathroom", pipeline.turn_context(self.state(), turn).allowed_targets)

    def test_a_caller_without_device_writes_gets_no_light_targets(self):
        turn = self.turn(_home_lights=("light.bathroom",))
        turn._principal = Principal("fixture", "verified", "console_lab", kind="adult")
        self.assertEqual(pipeline.bound_lights(self.state(), turn), [])


class ClaimedChangeTests(unittest.IsolatedAsyncioTestCase):
    """A reply that says the house changed is only kept when a write tool ran."""

    @staticmethod
    def model(text: str, write: bool):
        def respond(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if write and not any(message.get("role") == "tool" for message in body["messages"]):
                return httpx.Response(200, json=tool_call("lists.append", {"entity_id": SHOPPING, "items": ["milk"]}))
            if body.get("stream"):
                return httpx.Response(200, text=streamed_text(*text.split(" ")),
                                      headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=text_reply(text))
        return respond

    async def test_a_claim_with_no_tool_call_is_replaced(self):
        # Turn 400: "Done — office light's red." with no tool call at all.
        model = self.model("Done — office light's red.", write=False)
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "make it red"}],
                runtime=runtime(FixtureProviders(), MemoryLedger()), context=context(), trace=Trace(),
            )
        self.assertEqual(reply, pipeline.NO_CHANGE)

    async def test_a_claim_after_a_write_is_kept(self):
        model = self.model("Done — milk's on the list.", write=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime(FixtureProviders(), MemoryLedger()), context=context(), trace=Trace(),
            )
        self.assertEqual(reply, "Done — milk's on the list.")

    async def test_a_streamed_claim_with_no_tool_call_is_replaced(self):
        model = self.model("Done — office light's red.", write=False)
        parts = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            async for part in pipeline.stream_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "make it red"}],
                runtime=runtime(FixtureProviders(), MemoryLedger()), context=context(), trace=Trace(),
            ):
                parts.append(part)
        self.assertEqual("".join(parts), pipeline.NO_CHANGE)

    def test_the_answer_to_a_question_is_not_a_claim(self):
        # Turn 494: "How do you know that it's me?" answered with "I didn't actually change that."
        budget = Budget()
        said = "Your voice matched the profile you enrolled, so I set the turn to you."
        asked = [{"role": "user", "content": "How do you know that it's me?\n\n<turn_context>x</turn_context>"}]
        self.assertEqual(pipeline.checked(said, budget, asked), said)
        changed = [{"role": "user", "content": "Can you turn the office light red?\n\n<turn_context>x</turn_context>"}]
        self.assertEqual(pipeline.checked("Done — office light's red.", budget, changed), pipeline.NO_CHANGE)

    async def test_a_reply_about_something_else_is_left_alone(self):
        model = self.model("The office light is on at 30 percent.", write=False)
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "is it on?"}],
                runtime=runtime(FixtureProviders(), MemoryLedger()), context=context(), trace=Trace(),
            )
        self.assertEqual(reply, "The office light is on at 30 percent.")


class OversizedResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_oversized_result_is_cut_to_fit_and_marked(self):
        class Empty(ToolArguments):
            pass

        async def big(_: Empty) -> ToolOutput:
            return ToolOutput({"blob": "x" * 8000})

        registry = Registry([Tool("big.read", "Read a large payload", Empty, big, "read")])
        seen: list[str] = []

        def model(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            tool_messages = [message for message in body["messages"] if message["role"] == "tool"]
            if tool_messages:
                seen.append(tool_messages[0]["content"])
                return httpx.Response(200, json=text_reply("That's all of it."))
            return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [{
                "id": "call-1", "function": {"name": "big.read", "arguments": "{}"},
            }]}, "finish_reason": "tool_calls"}]})

        runtime = pipeline.Runtime(
            registry=registry,
            executor=Executor(registry, MemoryLedger(), Approvals(b"fixture-key")),
            budget=Budget(), rounds=2,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "read it"}],
                runtime=runtime, context=context("anonymous", writes=False), trace=Trace(),
            )
        self.assertEqual(reply, "That's all of it.")
        self.assertEqual(len(seen), 1)
        self.assertLessEqual(len(seen[0]), pipeline.MAX_RESULT)
        result = json.loads(seen[0])
        self.assertEqual(result["status"], "read")
        self.assertTrue(result["data"]["truncated"])
        self.assertTrue(result["data"]["blob"].startswith("x" * 1000))


class SpentBudgetTests(unittest.IsolatedAsyncioTestCase):
    """A final round that is only tool markup ends the turn plainly, not as a model error."""

    @staticmethod
    def searching_runtime() -> pipeline.Runtime:
        async def search(arguments):
            return ToolOutput({"results": [
                {"url": "https://example.test/music", "title": "Unrelated music"},
                {"url": "https://example.test/card", "title": "Model card"},
            ]})

        registry = Registry([Tool("web_search", "Search the web", ToolArguments, search, "read",
                                  frozenset({"adult", "child", "anonymous"}))])
        return pipeline.Runtime(registry=registry, executor=Executor(registry, MemoryLedger(), Approvals(b"k")),
                                budget=Budget(), rounds=1)

    @staticmethod
    def model(streaming: bool):
        def respond(request):
            body = json.loads(request.content)
            if body.get("tools"):
                if streaming:
                    return httpx.Response(200, text=streamed_tool_call("web_search", {}),
                                          headers={"content-type": "text/event-stream"})
                return httpx.Response(200, json=tool_call("web_search", {}))
            markup = "<tool_call>\n<function=web_search>\n</function>\n</tool_call>"
            if streaming:
                return httpx.Response(200, text=streamed_text(markup), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=text_reply(markup))
        return respond

    async def test_non_streaming(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.model(False))) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "find the model card"}],
                runtime=self.searching_runtime(), context=context(), trace=Trace(),
            )
        self.assertIn("https://example.test/card", reply)
        self.assertNotIn("https://example.test/music", reply)

    async def test_streaming(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.model(True))) as client:
            parts = [part async for part in pipeline.stream_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "find the model card"}],
                runtime=self.searching_runtime(), context=context(), trace=Trace(),
            ) if isinstance(part, str)]
        self.assertIn("https://example.test/card", "".join(parts))
        self.assertNotIn("https://example.test/music", "".join(parts))

    async def test_synthesis_retries_empty_on_the_fallback_endpoint(self):
        requests = []

        def respond(request):
            body = json.loads(request.content)
            requests.append((request.url.host, bool(body.get("tools"))))
            if body.get("tools"):
                return httpx.Response(200, json=tool_call("web_search", {}))
            assert body["chat_template_kwargs"] == {"enable_thinking": False}
            if request.url.host == "alternate.test":
                assert "https://example.test/card" in body["messages"][-1]["content"]
                return httpx.Response(200, json=text_reply("The model card is available."))
            return httpx.Response(200, json=text_reply(""))

        configured = settings()
        configured.fallback = Backend(url="https://alternate.test/v1", model="fixture")
        runtime = self.searching_runtime()
        runtime.budget.research_remaining = pipeline.RESEARCH_CALLS
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=configured, messages=[{"role": "user", "content": "find it"}],
                runtime=runtime, context=context(), trace=Trace(), deadline=llm.deadline_in(60),
            )
        self.assertEqual(reply, "The model card is available.")
        self.assertEqual([uses_tools for _, uses_tools in requests], [True, False, False])
        self.assertEqual(requests[-1], ("alternate.test", False))

    async def test_truncated_research_draft_gets_a_complete_answer(self):
        def respond(request):
            body = json.loads(request.content)
            if not body.get("tools"):
                assert "https://example.test/card" in body["messages"][-1]["content"]
                return httpx.Response(200, json=text_reply("The exact model card was found."))
            if any(message["role"] == "tool" for message in body["messages"]):
                reply = text_reply("The model is [")
                reply["choices"][0]["finish_reason"] = "length"
                return httpx.Response(200, json=reply)
            return httpx.Response(200, json=tool_call("web_search", {}))

        from dataclasses import replace

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=[{"role": "user", "content": "find it"}],
                runtime=replace(self.searching_runtime(), rounds=2), context=context(), trace=Trace(),
            )
        self.assertEqual(reply, "The exact model card was found.")


class MissingToolRetryTests(unittest.IsolatedAsyncioTestCase):
    """A reply that says there is no tool is asked once more with every tool."""

    def fixtures(self, *, claim: str = "I don't have a tool for your shopping list."):
        fixture, ledger = FixtureProviders(), MemoryLedger()
        full = fixture.registry()
        narrow = Registry([tool for tool in full.tools.values() if tool.id != "lists.append"])
        self.widened = 0
        self.offered: list[set[str]] = []

        def wide() -> pipeline.Runtime:
            self.widened += 1
            return pipeline.Runtime(registry=full, executor=Executor(full, ledger, Approvals(b"fixture-key")),
                                    budget=Budget(), rounds=3)

        runtime = pipeline.Runtime(
            registry=narrow, executor=Executor(narrow, ledger, Approvals(b"fixture-key")),
            budget=Budget(), rounds=3, widen_tools=wide,
        )

        def respond(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            names = {schema["function"]["name"] for schema in body.get("tools") or []}
            self.offered.append(names)
            if any(message.get("role") == "tool" for message in body["messages"]):
                if body["stream"]:
                    return httpx.Response(200, text=streamed_text("Added milk."),
                                          headers={"content-type": "text/event-stream"})
                return httpx.Response(200, json=text_reply("Added milk."))
            if "lists.append" not in names:
                if body["stream"]:
                    return httpx.Response(200, text=streamed_text(claim),
                                          headers={"content-type": "text/event-stream"})
                return httpx.Response(200, json=text_reply(claim))
            if body["stream"]:
                return httpx.Response(200, text=streamed_tool_call(
                    "lists.append", {"entity_id": SHOPPING, "items": ["milk"]}),
                    headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=tool_call("lists.append", {"entity_id": SHOPPING, "items": ["milk"]}))

        return fixture, runtime, respond

    async def test_a_missing_tool_reply_is_asked_again_with_every_tool(self):
        fixture, runtime, respond = self.fixtures()
        trace = Trace()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(rounds=3), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime, context=context(), trace=trace,
            )
        self.assertEqual(reply, "Added milk.")
        self.assertEqual(self.widened, 1)
        self.assertNotIn("lists.append", self.offered[0])
        self.assertIn("lists.append", self.offered[1])
        self.assertEqual(fixture.writes, 1)
        self.assertEqual(trace.outcomes("tool_widened"), ["ok"])

    async def test_a_streamed_missing_tool_reply_is_asked_again_before_it_is_spoken(self):
        fixture, runtime, respond = self.fixtures()
        trace = Trace()
        parts = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            async for part in pipeline.stream_tool_turn(
                client=client, settings=settings(rounds=3), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime, context=context(), trace=trace,
            ):
                parts.append(part)
        self.assertEqual("".join(parts), "Added milk.")
        self.assertEqual(self.widened, 1)
        self.assertEqual(fixture.writes, 1)

    async def test_a_reply_that_is_not_about_a_missing_tool_is_not_retried(self):
        fixture, runtime, respond = self.fixtures(claim="Two things on the list: milk and tea.")
        trace = Trace()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(rounds=3), messages=[{"role": "user", "content": "add milk"}],
                runtime=runtime, context=context(), trace=trace,
            )
        self.assertEqual(reply, "Two things on the list: milk and tea.")
        self.assertEqual(self.widened, 0)
        self.assertEqual(len(self.offered), 1)


class FollowUpTurnTests(unittest.IsolatedAsyncioTestCase):
    """Replays of the turns marked for follow-up on 22 December 2026."""

    WINDOW = "binary_sensor.kids_room_window"
    NIGHT = "light.kids_night_light"
    CEILING = "light.kids_room_ceiling"

    def house(self, *, applied: list | None = None, rounds: int = 2,
              answer_from_reads: bool = True) -> pipeline.Runtime:
        class StateArgs(ToolArguments):
            entity_id: str

        class LightArgs(ToolArguments):
            entity_id: str
            action: str | None = None
            percent: int | None = None

        class ProfileArgs(ToolArguments):
            kind: str
            text: str

        async def state(arguments):
            return ToolOutput({"entity_id": arguments.entity_id, "state": "on"})

        async def light(arguments):
            if applied is not None:
                applied.append((arguments.entity_id, arguments.action, arguments.percent))
            name = arguments.entity_id.removeprefix("light.").replace("_", " ").capitalize()
            on = arguments.action != "off"
            return ToolOutput({"name": name, "state": "on" if on else "off",
                               "percent": arguments.percent if on else None}, verified=True)

        async def profile(arguments):
            return ToolOutput({"message": f"Okay, I'll remember that about you: {arguments.text}"},
                              verified=True)

        registry = Registry([
            Tool("ha.state", "Read a device.", StateArgs, state, "read", target_field="entity_id"),
            Tool("light_control", "Change a light.", LightArgs, light, "write", target_field="entity_id",
                 house_control=True),
            Tool("profile.update", "Remember a fact.", ProfileArgs, profile, "write", target_source="context"),
        ])
        return pipeline.Runtime(registry=registry, executor=Executor(registry, MemoryLedger(), Approvals(b"k")),
                                budget=Budget(), rounds=rounds, answer_from_reads=answer_from_reads)

    def context(self) -> Context:
        return Context(uuid4(), Actor(PRINCIPAL, "adult"), allow_writes=True,
                       allowed_targets=frozenset({self.WINDOW, self.NIGHT, self.CEILING}))

    @staticmethod
    def said(text: str) -> list[dict]:
        return [{"role": "system", "content": "Fixture."},
                {"role": "user", "content": f"{text}\n\n<turn_context>\nNow.\n</turn_context>"}]

    async def turn(self, model, runtime, text, *, streaming=False):
        trace = Trace()
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            if streaming:
                parts = []
                async for part in pipeline.stream_tool_turn(
                    client=client, settings=settings(), messages=self.said(text), runtime=runtime,
                    context=self.context(), trace=trace,
                ):
                    if isinstance(part, str):
                        parts.append(part)
                return "".join(parts), trace
            reply = await pipeline.answer_tool_turn(
                client=client, settings=settings(), messages=self.said(text), runtime=runtime,
                context=self.context(), trace=trace,
            )
            return reply, trace

    @staticmethod
    def respond(payload, streaming: bool) -> httpx.Response:
        kind, value = payload
        if kind == "status":
            return httpx.Response(value, json={"error": "down"})
        if streaming:
            text = streamed_text(value) if kind == "text" else streamed_tool_call(*value)
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=text_reply(value) if kind == "text" else tool_call(*value))

    def scripted(self, script: list, streaming: bool, seen: list[dict]):
        steps = iter(script)

        def model(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return self.respond(next(steps), streaming)
        return model

    # Turn 2060: "Are any windows open?" read the kids' room window open, then the rounds ran out.
    async def test_rounds_spent_on_reads_answer_from_what_was_read(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                seen: list[dict] = []
                model = self.scripted([
                    ("call", ("ha.state", {"entity_id": self.WINDOW})),
                    ("call", ("ha.state", {"entity_id": self.NIGHT})),
                    ("text", "Yes, the kids' room window is open."),
                ], streaming, seen)
                reply, trace = await self.turn(model, self.house(), "Are any, uh, are any windows open?",
                                              streaming=streaming)
                self.assertEqual(reply, "Yes, the kids' room window is open.")
                self.assertFalse(seen[-1].get("tools"))
                self.assertIn("say plainly what you could not check", json.dumps(seen[-1]["messages"]))
                self.assertEqual(trace.outcomes("tool_budget.reads"), ["answered"])

    async def test_reads_with_no_final_answer_still_give_up(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                read = ("call", ("ha.state", {"entity_id": self.WINDOW}))
                model = self.scripted([read, ("call", ("ha.state", {"entity_id": self.NIGHT})),
                                       ("status", 400)], streaming, [])
                reply, _ = await self.turn(model, self.house(), "Are any windows open?", streaming=streaming)
                self.assertEqual(reply, pipeline.EXHAUSTED)

    async def test_a_headless_run_keeps_running_out_of_budget(self):
        seen: list[dict] = []
        model = self.scripted([("call", ("ha.state", {"entity_id": self.WINDOW})),
                               ("call", ("ha.state", {"entity_id": self.NIGHT}))], False, seen)
        reply, _ = await self.turn(model, self.house(answer_from_reads=False), "Are any windows open?")
        self.assertEqual(reply, pipeline.EXHAUSTED)
        self.assertEqual(len(seen), 2)

    # Turn 2168: only the night light was set, and the reply said the ceiling light was off too.
    REQUEST_2168 = ("Turn off the light in the kids room and then set the night light in the kids room "
                    "to 20% brightness.")
    CLAIM_2168 = "Kids' room ceiling light is off, night light is at twenty percent."

    def test_unmet_requests_name_the_light_without_a_change(self):
        budget = Budget(writes=["light_control"], applied=[("light_control", self.NIGHT)])
        self.assertEqual(pipeline.unmet_requests(self.REQUEST_2168, budget), ["turn off the kids room light"])
        budget.applied.append(("light_control", self.CEILING))
        self.assertEqual(pipeline.unmet_requests(self.REQUEST_2168, budget), [])
        # A lamp the words do not name still answers for one clause.
        other = Budget(writes=["light_control"], applied=[("light_control", self.NIGHT),
                                                          ("light_control", "light.loft")])
        self.assertEqual(pipeline.unmet_requests(self.REQUEST_2168, other), [])
        # A single clause is left to the reply checker, and so is a turn that changed nothing.
        single = Budget(writes=["light_control"], applied=[("light_control", self.NIGHT)])
        self.assertEqual(pipeline.unmet_requests("Set the night light in the kids room to 20%.", single), [])
        self.assertEqual(pipeline.unmet_requests(self.REQUEST_2168, Budget()), [])

    async def test_a_light_left_out_is_asked_for_once_while_rounds_remain(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                seen: list[dict] = []
                applied: list = []
                model = self.scripted([
                    ("call", ("light_control", {"entity_id": self.NIGHT, "percent": 20})),
                    ("text", self.CLAIM_2168),
                    ("call", ("light_control", {"entity_id": self.CEILING, "action": "off"})),
                    ("text", "Ceiling light off, night light at 20%."),
                ], streaming, seen)
                reply, trace = await self.turn(model, self.house(applied=applied, rounds=4), self.REQUEST_2168,
                                              streaming=streaming)
                self.assertEqual(reply, "Ceiling light off, night light at 20%.")
                self.assertEqual([entity for entity, _, _ in applied], [self.NIGHT, self.CEILING])
                self.assertIn("You have not done this yet: turn off the kids room light",
                              json.dumps(seen[2]["messages"]))
                self.assertEqual(trace.outcomes("tool_claim.targets"), ["retried"])

    async def test_a_light_left_out_on_the_last_round_is_owned_up_to(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                model = self.scripted([
                    ("call", ("light_control", {"entity_id": self.NIGHT, "percent": 20})),
                    ("text", self.CLAIM_2168),
                ], streaming, [])
                reply, _ = await self.turn(model, self.house(rounds=2), self.REQUEST_2168, streaming=streaming)
                self.assertEqual(reply, f"{self.CLAIM_2168} I didn't turn off the kids room light.")

    async def test_a_reply_that_already_owns_up_is_kept(self):
        honest = "The night light is at 20%, but I couldn't turn off the kids' room light."
        model = self.scripted([
            ("call", ("light_control", {"entity_id": self.NIGHT, "percent": 20})),
            ("text", honest),
        ], False, [])
        reply, trace = await self.turn(model, self.house(rounds=4), self.REQUEST_2168)
        self.assertEqual(reply, honest)
        self.assertEqual(trace.outcomes("tool_claim.targets"), [])

    # Turn 1551: a light change retried with an invented "reason" field was told to say Home
    # Assistant could not be reached.
    async def test_arguments_the_tool_would_not_take_may_be_tried_again(self):
        seen: list[dict] = []
        applied: list = []
        model = self.scripted([
            ("call", ("light_control", {"entity_id": self.CEILING, "action": "off", "reason": "asked"})),
            ("call", ("light_control", {"entity_id": self.CEILING, "action": "off"})),
            ("text", "The kids' room light is off."),
        ], False, seen)
        reply, trace = await self.turn(model, self.house(applied=applied, rounds=3), "Turn off the kids room light.")
        self.assertEqual(reply, "The kids' room light is off.")
        self.assertEqual(applied, [(self.CEILING, "off", None)])
        refused = next(json.loads(message["content"]) for message in seen[1]["messages"]
                       if message.get("role") == "tool")
        self.assertEqual((refused["reason"], refused["retry"]), ("invalid_arguments", True))
        self.assertIn("reason: Extra inputs are not permitted", refused["message"])
        self.assertIn("only the arguments its schema lists", refused["message"])
        self.assertNotIn("couldn't reach", json.dumps(seen[1]["messages"]))
        self.assertEqual(trace.outcomes("tool_loop"), [])

    async def test_invalid_arguments_count_once_per_tool_per_round(self):
        from biflok.llm import ToolCall

        def bad(call_id: str) -> ToolCall:
            return ToolCall.model_validate({"id": call_id, "function": {
                "name": "light_control",
                "arguments": json.dumps({"entity_id": self.CEILING, "action": "off", "reason": "asked"})}})

        runtime = self.house(rounds=4)
        budget = runtime.budget
        # Two refused calls to the same tool in one round: both may be retried.
        results, _ = await pipeline.run_calls([bad("a"), bad("b")], executor=runtime.executor,
                                              context=self.context(), budget=budget, trace=Trace())
        payloads = [json.loads(message["content"]) for message in results]
        self.assertEqual([payload.get("retry") for payload in payloads], [True, True])
        self.assertEqual(budget.refusals[("light_control", "invalid_arguments")], 1)
        self.assertIsNone(pipeline.hard_failure_service(results, budget.refusals))
        # The next round refused for the same tool is final.
        results, _ = await pipeline.run_calls([bad("c")], executor=runtime.executor,
                                              context=self.context(), budget=budget, trace=Trace())
        self.assertFalse(json.loads(results[0]["content"]).get("retry"))
        self.assertIsNotNone(pipeline.hard_failure_service(results, budget.refusals))

    async def test_arguments_refused_twice_end_honestly_not_as_an_outage(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                seen: list[dict] = []
                bad = ("call", ("light_control", {"entity_id": self.CEILING, "action": "off", "reason": "asked"}))
                model = self.scripted([bad, bad, ("text", "Home Assistant didn't answer me just now.")],
                                      streaming, seen)
                reply, trace = await self.turn(model, self.house(rounds=4), "Turn off the kids room light.",
                                              streaming=streaming)
                self.assertEqual(reply, "I couldn't make that change.")
                note = json.dumps(seen[-1]["messages"])
                self.assertIn("say plainly that you couldn't make that change", note)
                self.assertNotIn("say plainly that you couldn't reach", note)
                self.assertEqual(trace.outcomes("tool_loop"), ["failed"])

    def test_failure_words_name_an_outage_only_for_an_outage(self):
        self.assertEqual(pipeline.failure_reply("Home Assistant"),
                         "I couldn't reach Home Assistant just now, so I couldn't check that.")
        self.assertEqual(pipeline.failure_reply("Home Assistant", "invalid"), "I couldn't make that change.")
        self.assertIn("couldn't reach Home Assistant just now", pipeline.failure_note("Home Assistant"))
        self.assertNotIn("couldn't reach Home Assistant just now",
                         pipeline.failure_note("Home Assistant", "invalid"))

    # Turn 1545: the fact was saved, then every backend failed on the next round.
    async def test_a_change_made_before_the_model_failed_is_still_confirmed(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                fact = "Christmas Eve, the 24th of December, is the Danish Christmas."
                model = self.scripted([
                    ("call", ("profile.update", {"kind": "fact_about_me", "text": fact})),
                    ("status", 400),
                ], streaming, [])
                reply, trace = await self.turn(model, self.house(), f"Remember that {fact}", streaming=streaming)
                self.assertEqual(reply, f"Okay, I'll remember that about you: {fact}")
                self.assertEqual(trace.outcomes("tool_loop.model_failed"), ["applied_confirmed"])

    async def test_a_headless_run_reraises_a_model_failure_after_a_change(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                fact = "Christmas Eve, the 24th of December, is the Danish Christmas."
                model = self.scripted([
                    ("call", ("profile.update", {"kind": "fact_about_me", "text": fact})),
                    ("status", 400),
                ], streaming, [])
                with self.assertRaises(llm.ModelError):
                    await self.turn(model, self.house(answer_from_reads=False), f"Remember that {fact}",
                                    streaming=streaming)

    async def test_a_shaped_answer_reraises_a_model_failure_after_a_change(self):
        fact = "Christmas Eve, the 24th of December, is the Danish Christmas."
        model = self.scripted([
            ("call", ("profile.update", {"kind": "fact_about_me", "text": fact})),
            # Every retry the shaped request makes fails too.
            ("status", 400), ("status", 400), ("status", 400),
        ], False, [])
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            with self.assertRaises(llm.ModelError):
                await pipeline.answer_tool_turn(
                    client=client, settings=settings(), messages=self.said(f"Remember that {fact}"),
                    runtime=self.house(), context=self.context(), trace=Trace(),
                    response_format={"type": "json_object"},
                )

    async def test_a_model_failure_before_any_change_still_fails(self):
        model = self.scripted([("call", ("ha.state", {"entity_id": self.WINDOW})), ("status", 400)], False, [])
        with self.assertRaises(llm.ModelError):
            await self.turn(model, self.house(), "Is the window open?")

    def test_a_light_change_is_confirmed_in_its_own_words(self):
        budget = Budget(applied=[("light_control", self.NIGHT)],
                        applied_data=[{"name": "Kids night light", "state": "on", "percent": 20.0}])
        self.assertEqual(pipeline.applied_confirmation(budget), "Kids night light is on at 20%.")
        self.assertIsNone(pipeline.applied_confirmation(Budget()))
