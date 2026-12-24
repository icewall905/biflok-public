"""Headless agent runs with a scripted model, fake read tools and one real trace row."""

import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import agent_runs, auth, pipeline, standing_task_settings
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.tools.policy import Approvals
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

PERSON = f"watch-fixture-agent-{uuid4().hex[:6]}"
INSTRUCTION = "Check Hugging Face for a Qwen4 27B release"
MISSING = object()


class ReadArguments(ToolArguments):
    query: str


class WriteArguments(ToolArguments):
    entity_id: str


def read_tool(tool_id: str = "fixture.read"):
    seen: list[str] = []

    async def handler(arguments: ReadArguments) -> ToolOutput:
        seen.append(arguments.query)
        return ToolOutput({"tool": tool_id, "found": ["Qwen4 27B-Instruct"]})

    return Tool(tool_id, "Read the fixture catalogue", ReadArguments, handler, "read"), seen


def write_tool(tool_id: str = "fixture.write"):
    seen: list[str] = []

    async def handler(arguments: WriteArguments) -> ToolOutput:
        seen.append(arguments.entity_id)
        return ToolOutput({"written": arguments.entity_id}, verified=True)

    return Tool(tool_id, "Write one fixture entity", WriteArguments, handler, "write",
                target_field="entity_id"), seen


class FakeDatabase:
    """Answer the person lookup from a row, and refuse anything a real engine would do."""

    def __init__(self, row: dict | None) -> None:
        self.row = row

    def connect(self):
        return _Connection(self.row)

    def begin(self):
        raise RuntimeError("The fixture has no database")


class _Connection:
    def __init__(self, row: dict | None) -> None:
        self.row = row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def scalar(self, *_args, **_kwargs):
        return None

    async def execute(self, *_args, **_kwargs):
        return _Rows(self.row)


class _Rows:
    def __init__(self, row: dict | None) -> None:
        self.row = row

    def mappings(self):
        return self

    def first(self):
        return self.row

    def one(self):
        raise RuntimeError("The fixture has no config revision")


def person_row(kind: str = "adult", rules: dict | None = None) -> dict:
    return {"kind": kind, "rules": rules}


def settings(rounds: int = 2, **overrides) -> Settings:
    return Settings(
        api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_rounds=rounds, **overrides,
    )


def tool_call(name: str, arguments: dict) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class ScriptedModel:
    """Call one tool when the request has no tool result yet, then answer in words."""

    def __init__(self, answer: str, *, tool: str | None = "fixture.read",
                 arguments: dict | None = None, always_call: bool = False) -> None:
        self.answer = answer
        self.tool = tool
        self.arguments = {"query": "Qwen4"} if arguments is None else arguments
        self.always_call = always_call
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        answered = any(message.get("role") == "tool" for message in body["messages"])
        if self.tool and (self.always_call or not answered):
            return httpx.Response(200, json=tool_call(self.tool, self.arguments))
        return httpx.Response(200, json=text_reply(self.answer))

    @property
    def offered(self) -> list[str]:
        return [tool["function"]["name"] for tool in self.requests[0].get("tools", [])]

    @property
    def tool_results(self) -> list[dict]:
        """The tool results as the model last saw them."""
        return [json.loads(message["content"]) for message in self.requests[-1]["messages"]
                if message.get("role") == "tool"]


class FakeStateTests(unittest.IsolatedAsyncioTestCase):
    def state(self, model, *, tools=(), person=MISSING, rounds=2) -> SimpleNamespace:
        state = SimpleNamespace(
            client=httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://fixture.test"),
            settings=settings(rounds=rounds), approvals=Approvals(b"fixture-key"),
            configured_tools=list(tools), db=FakeDatabase(person_row() if person is MISSING else person),
            bridge=None,
        )
        self.addAsyncCleanup(state.client.aclose)
        return state

    async def run_instruction(self, model, *, tools=(), tool_ids=(), person=MISSING, budget=None,
                              rounds=2, person_key: str = PERSON):
        return await agent_runs.run_instruction(
            self.state(model, tools=tools, person=person, rounds=rounds), person_key, INSTRUCTION,
            tool_ids, budget,
        )

    async def test_the_loop_calls_the_tool_and_returns_the_json_answer(self):
        tool, seen = read_tool()
        model = ScriptedModel(json.dumps({
            "summary": "Qwen4 27B is out.", "key_facts": {"model": "Qwen4-27B", "released": "today"},
            "notify": True, "message": "Qwen4 27B was released today.",
        }))
        answer = await self.run_instruction(model, tools=[tool], tool_ids=["fixture.read"])

        self.assertEqual(answer, {
            "summary": "Qwen4 27B is out.", "status": "Qwen4 27B is out.",
            "facts": {"model": "Qwen4-27B", "released": "today"}, "changed": False,
            "notify": True, "message": "Qwen4 27B was released today.", "structured": True,
            "outcome": "success", "trace_id": None,
        })
        self.assertEqual(seen, ["Qwen4"])
        self.assertEqual(len(model.requests), 2)
        first, second = model.requests
        self.assertEqual(first["messages"][0], {"role": "system", "content": agent_runs.SYSTEM})
        self.assertEqual(first["messages"][1]["content"], INSTRUCTION + agent_runs.ANSWER_RULE)
        self.assertEqual(model.offered, ["fixture.read"])
        self.assertEqual(model.tool_results[0]["status"], "read")
        self.assertEqual(model.tool_results[0]["data"]["found"], ["Qwen4 27B-Instruct"])
        self.assertEqual([message["role"] for message in second["messages"]],
                         ["system", "user", "assistant", "tool"])

    async def test_the_run_asks_for_the_answer_shape_and_thinks_it_through(self):
        model = ScriptedModel('{"status": "Nothing new.", "key_facts": {}}', tool=None)
        state = self.state(model)
        await agent_runs.run_instruction(state, PERSON, INSTRUCTION, [], None)

        request = model.requests[0]
        self.assertEqual(request["response_format"], agent_runs.ANSWER_FORMAT)
        self.assertEqual(request["response_format"]["json_schema"]["name"], "biflok_watch_answer")
        self.assertTrue(request["response_format"]["json_schema"]["strict"])
        self.assertEqual(request["response_format"]["json_schema"]["schema"]["required"],
                         ["status", "key_facts", "notify", "message"])
        self.assertEqual(request["chat_template_kwargs"], {"enable_thinking": False})

    async def test_a_backend_that_refuses_the_shape_is_asked_again_in_words(self):
        seen: list[bool] = []

        def model(request: httpx.Request) -> httpx.Response:
            shaped = "response_format" in json.loads(request.content)
            seen.append(shaped)
            if shaped:
                return httpx.Response(400, json={"error": "response_format is not supported"})
            return httpx.Response(200, json=text_reply('{"status": "Qwen4 27B is out.", "key_facts": {}}'))

        answer = await self.run_instruction(model, tool_ids=[])
        self.assertEqual(seen, [True, False])
        self.assertEqual((answer["status"], answer["outcome"]), ("Qwen4 27B is out.", "success"))

    async def test_a_budget_that_runs_out_is_recorded_as_budget_exceeded(self):
        tool, _ = read_tool()
        model = ScriptedModel("Anything.", always_call=True)
        answer = await self.run_instruction(model, tools=[tool], tool_ids=["fixture.read"],
                                           budget=1, rounds=1)
        self.assertEqual((answer["summary"], answer["outcome"]),
                         (pipeline.EXHAUSTED, "budget_exceeded"))

    async def test_output_budget_counts_schema_retries_and_resets_after_each_run(self):
        requests = []

        def model(request):
            body = json.loads(request.content)
            requests.append(body["max_tokens"])
            if "response_format" in body:
                return httpx.Response(400)
            return httpx.Response(200, json=text_reply('{"status":"Nothing new.","key_facts":{}}'))

        state = self.state(model)
        limits = agent_runs.standing_task_settings.StandingTaskLimits(max_output_tokens=384)
        with patch.object(agent_runs.standing_task_settings, "get", return_value=limits):
            for _ in range(2):
                result = await agent_runs.run_instruction(state, PERSON, INSTRUCTION, [])
                self.assertEqual(result["outcome"], "budget_exceeded")
                self.assertEqual(result["summary"], agent_runs.TOKEN_LIMIT)
                self.assertFalse(result["notify"])
        self.assertEqual(requests, [384, 384])

    async def test_remaining_tokens_limit_the_next_model_call(self):
        tool, _ = read_tool()
        model = ScriptedModel('{"status":"Nothing new.","key_facts":{}}')
        state = self.state(model, tools=[tool])
        limits = agent_runs.standing_task_settings.StandingTaskLimits(max_output_tokens=500)
        with patch.object(agent_runs.standing_task_settings, "get", return_value=limits):
            result = await agent_runs.run_instruction(state, PERSON, INSTRUCTION, ["fixture.read"])
        self.assertEqual(result["outcome"], "success")
        self.assertEqual([body["max_tokens"] for body in model.requests], [384, 116])

    async def test_configured_call_limit_overrides_a_larger_watch_budget(self):
        tool, seen = read_tool()
        model = ScriptedModel('{"status":"Nothing new.","key_facts":{}}')
        state = self.state(model, tools=[tool])
        limits = agent_runs.standing_task_settings.StandingTaskLimits(max_tool_calls=0)
        with patch.object(agent_runs.standing_task_settings, "get", return_value=limits):
            result = await agent_runs.run_instruction(state, PERSON, INSTRUCTION, ["fixture.read"], 12)
        self.assertEqual(result["outcome"], "budget_exceeded")
        self.assertEqual(seen, [])

    async def test_time_limit_includes_mail_setup(self):
        async def stalled_mail(*args, **kwargs):
            await asyncio.Event().wait()

        state = self.state(ScriptedModel("Unused.", tool=None))
        limits = agent_runs.standing_task_settings.StandingTaskLimits().model_copy(
            update={"max_seconds": .01},
        )
        with (patch.object(agent_runs.standing_task_settings, "get", return_value=limits),
              patch.object(agent_runs.mail, "account_for", side_effect=stalled_mail)):
            result = await agent_runs.run_instruction(state, PERSON, INSTRUCTION, ["mail.search"], mail_watch_scope="")
        self.assertEqual(result["outcome"], "budget_exceeded")
        self.assertEqual(result["summary"], agent_runs.TIMED_OUT)

    async def test_an_answer_that_ignores_the_shape_is_a_failed_run(self):
        model = ScriptedModel("Nothing has been released yet.", tool=None)
        answer = await self.run_instruction(model, tool_ids=[])
        self.assertEqual(answer["summary"], "Nothing has been released yet.")
        self.assertEqual((answer["structured"], answer["notify"], answer["outcome"]),
                         (False, False, "failed"))

    async def test_the_registry_offers_only_the_tools_the_watch_named(self):
        named, named_seen = read_tool("fixture.read")
        other, other_seen = read_tool("fixture.other")
        model = ScriptedModel("Nothing new.", tool="fixture.other")
        answer = await self.run_instruction(model, tools=[named, other], tool_ids=["fixture.read"])

        self.assertEqual(model.offered, ["fixture.read"])
        self.assertEqual(other_seen, [])
        self.assertEqual(named_seen, [])
        self.assertEqual(model.tool_results[0]["reason"], "unknown_tool")
        self.assertEqual(answer["summary"], "Nothing new.")

    async def test_a_scheduling_tool_never_reaches_a_watch(self):
        model = ScriptedModel("Nothing new.", tool=None)
        state = self.state(model)
        turn = agent_runs.Turn(text=INSTRUCTION, assistant_id="biflok")
        turn._principal = await agent_runs.agent_principal(state, PERSON)
        inset = pipeline.turn_registry(state, turn).tools
        self.assertIn("reminders.create", inset)
        self.assertEqual(agent_runs.registry_for(state, turn, []).tools, {})
        # Even when named, a watch never gets a write tool such as reminders.create.
        self.assertEqual(agent_runs.registry_for(state, turn, ["reminders.create"]).tools, {})

        answer = await agent_runs.run_instruction(state, PERSON, INSTRUCTION, [], None)
        self.assertEqual(answer["summary"], "Nothing new.")
        self.assertEqual(model.offered, [])
        self.assertIsNone(model.requests[0].get("tools"))

    async def test_the_budget_bounds_the_tool_calls(self):
        tool, seen = read_tool()
        model = ScriptedModel("Anything.", always_call=True)
        answer = await self.run_instruction(model, tools=[tool], tool_ids=["fixture.read"], budget=1,
                                           rounds=3)

        self.assertEqual(seen, ["Qwen4"])
        # The same call again is answered from the first read, without spending budget.
        self.assertEqual([result["status"] for result in model.tool_results][:2], ["read", "read"])
        self.assertTrue(model.tool_results[1]["reason"].startswith("repeated_call"))
        self.assertEqual(answer["summary"], pipeline.EXHAUSTED)
        self.assertEqual(answer["facts"], {})
        self.assertFalse(answer["notify"])

    async def test_a_non_json_answer_still_returns_a_summary(self):
        tool, _ = read_tool()
        model = ScriptedModel("Nothing has been released yet.")
        answer = await self.run_instruction(model, tools=[tool], tool_ids=["fixture.read"])
        self.assertEqual(answer, {
            "summary": "Nothing has been released yet.", "status": "Nothing has been released yet.",
            "facts": {}, "changed": False, "notify": False,
            "message": "Nothing has been released yet.", "structured": False,
            "outcome": "failed", "trace_id": None,
        })

    async def test_a_fenced_answer_is_read_as_json(self):
        model = ScriptedModel('```json\n{"summary": "Yes.", "key_facts": ["released"]}\n```', tool=None)
        answer = await self.run_instruction(model, tool_ids=[])
        self.assertEqual((answer["summary"], answer["facts"]), ("Yes.", ["released"]))
        self.assertEqual(answer["message"], "Yes.")

    async def test_a_person_who_may_not_write_is_not_offered_the_write_tool(self):
        read, _ = read_tool()
        write, written = write_tool()
        model = ScriptedModel('{"summary": "Nothing new.", "key_facts": {}}', tool="fixture.write")
        answer = await self.run_instruction(
            model, tools=[read, write], tool_ids=["fixture.read", "fixture.write"],
            person=person_row("adult", {"verified": {"device_writes": False}}),
        )

        self.assertEqual(model.offered, ["fixture.read"])
        self.assertEqual(written, [])
        self.assertEqual(model.tool_results[0]["reason"], "unknown_tool")
        self.assertEqual(answer["summary"], "Nothing new.")

    async def test_a_watch_is_never_offered_a_write_tool(self):
        write, written = write_tool()
        model = ScriptedModel('{"summary": "Nothing written."}', tool="fixture.write")
        answer = await self.run_instruction(model, tools=[write], tool_ids=["fixture.write"])
        self.assertEqual(model.offered, [])
        self.assertEqual(written, [])
        self.assertEqual(answer["summary"], "Nothing written.")

    async def test_a_failed_trace_save_still_returns_the_answer(self):
        model = ScriptedModel('{"summary": "Checked.", "key_facts": {"ok": true}}', tool=None)
        answer = await self.run_instruction(model, tool_ids=[])
        self.assertEqual(answer["summary"], "Checked.")

    async def test_a_person_who_is_unknown_is_refused(self):
        model = ScriptedModel("Nothing new.", tool=None)
        with self.assertRaises(ValueError):
            await self.run_instruction(model, tool_ids=[], person=None, person_key="nobody-at-all")


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class AgentTraceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixture)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'watch-fixture-%'"))
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Agent fixture', 'child', 'Europe/Copenhagen')
            """), {"key": PERSON})

    async def remove_fixture(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'watch-fixture-%'"))

    async def test_admin_can_save_limits_and_the_next_run_loads_them(self):
        async def cleanup():
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = :key"),
                                         {"key": standing_task_settings.KEY})
                await connection.execute(text("DELETE FROM settings_revisions WHERE author = 'limits-fixture'"))

        self.addAsyncCleanup(cleanup)
        app = create_app()
        app.state.db = self.engine
        user = {"username": "limits-fixture", "role": "viewer"}
        app.dependency_overrides[auth.session_user] = lambda: user
        api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ))
        path = "/admin/api/settings/standing-task-limits"
        values = {"max_seconds": 25, "max_output_tokens": 200, "max_tool_calls": 3}
        self.assertEqual((await api.put(path, json=values)).status_code, 403)
        user["role"] = "admin"
        self.assertEqual((await api.put(path, json={**values, "max_seconds": 0})).status_code, 422)
        saved = await api.put(path, json=values)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["updated_by"], "limits-fixture")

        model = ScriptedModel('{"status":"Nothing new.","key_facts":{}}', tool=None)
        async with httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://fixture.test") as client:
            state = SimpleNamespace(client=client, settings=settings(), approvals=Approvals(b"fixture-key"),
                                    configured_tools=[], db=self.engine, bridge=None)
            result = await agent_runs.run_instruction(state, PERSON, INSTRUCTION, [])
        self.assertEqual(result["outcome"], "success")
        self.assertEqual(model.requests[0]["max_tokens"], 200)

    async def test_the_run_is_saved_as_an_agent_trace_for_the_conversation_lab(self):
        instruction = f"Check for a Qwen4 27B release {uuid4()}"
        model = ScriptedModel(json.dumps({"summary": "Qwen4 27B is out.", "key_facts": {"new": "yes"}}),
                              tool=None)
        state = SimpleNamespace(
            client=httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://fixture.test"),
            settings=settings(trace_retain_messages=True), approvals=Approvals(b"fixture-key"),
            configured_tools=[], db=self.engine, bridge=None,
        )
        self.addAsyncCleanup(state.client.aclose)
        answer = await agent_runs.run_instruction(state, PERSON, instruction, [], None)
        self.assertEqual(answer["summary"], "Qwen4 27B is out.")

        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT source, outcome, duration_ms, revision, messages, spans
                FROM turns WHERE messages->>'input' = :instruction
            """), {"instruction": instruction})).mappings().one()
        self.assertEqual((row["source"], row["outcome"]), ("agent", "ok"))
        self.assertGreaterEqual(row["duration_ms"], 0)
        self.assertEqual(row["messages"]["output"], "Qwen4 27B is out.")
        self.assertEqual(row["messages"]["context"]["assistant_id"], "biflok")
        principal = row["messages"]["context"]["principal"]
        self.assertEqual((principal["person_key"], principal["trust"], principal["source"], principal["kind"]),
                         (PERSON, "verified", "agent", "child"))
        self.assertEqual({span["stage"] for span in row["spans"]} & {"run", "turn"}, {"run", "turn"})
        self.assertEqual(row["messages"]["models"], {"primary": "fixture"})
        async with self.engine.connect() as connection:
            revision = await connection.scalar(
                text("SELECT max(id) FROM config_revisions"))
        self.assertEqual(row["revision"], revision)
