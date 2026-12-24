"""Regression coverage for simulated tool dispatch and policy."""

import asyncio
from dataclasses import replace
import unittest
from uuid import uuid4

import httpx
from pydantic import ValidationError

from biflok.tools.builtin import BrightnessArguments, calculate, read_tools
from biflok.tools.execution import Budget, Executor
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context, action_key
from biflok.tools.registry import Registry, Tool, ToolOutput
from biflok.tools.web_search import SearchArguments, web_search

TARGET = "light.biflok_fixture"
VALUES = {"entity_id": TARGET, "percent": 38}
NAME = "ha.light_brightness"


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx = Context(uuid4(), Actor("fixture-adult", "adult"), True, frozenset({TARGET}))
        self.approvals = Approvals(b"test-fixture-key")
        self.ledger = MemoryLedger()

    def executor(self, handler, *, confirmation=False, deadline=3):
        tool = Tool(NAME, "Test fixture", BrightnessArguments, handler, "write", frozenset({"adult"}),
                    "entity_id", confirmation)
        return Executor(Registry([tool]), self.ledger, self.approvals, deadline=deadline)

    async def test_confirmation_is_bound_and_expires(self):
        async def handler(_):
            return ToolOutput({}, verified=True)

        service = self.executor(handler, confirmation=True)
        signature = action_key(self.ctx, NAME, VALUES)
        expired = replace(self.ctx, confirmation=self.approvals.issue(signature, ttl=-5))
        denied = await service.invoke(NAME, VALUES, expired, Budget())
        self.assertEqual(denied.reason, "confirmation_required")
        confirmed = replace(self.ctx, confirmation=self.approvals.issue(signature))
        altered = await service.invoke(NAME, {**VALUES, "percent": 39}, confirmed, Budget())
        self.assertEqual(altered.reason, "confirmation_required")
        different_actor = replace(confirmed, actor=Actor("other", "adult"))
        altered = await service.invoke(NAME, VALUES, different_actor, Budget())
        self.assertEqual(altered.reason, "confirmation_required")
        result = await service.invoke(NAME, VALUES, confirmed, Budget())
        self.assertEqual(result.status, "applied")

    async def test_concurrent_retry_calls_provider_once(self):
        claimed = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def handler(_):
            nonlocal calls
            calls += 1
            claimed.set()
            await release.wait()
            return ToolOutput({}, verified=True)

        service = self.executor(handler)
        first = asyncio.create_task(service.invoke(NAME, VALUES, self.ctx, Budget()))
        await claimed.wait()
        try:
            duplicate = await service.invoke(NAME, VALUES, self.ctx, Budget())
            self.assertEqual((duplicate.status, duplicate.reason), ("duplicate", "running"))
        finally:
            release.set()
            self.assertEqual((await first).status, "applied")
        self.assertEqual(calls, 1)

    async def test_failed_write_is_not_replayed(self):
        calls = 0

        async def handler(_):
            nonlocal calls
            calls += 1
            raise TimeoutError

        service = self.executor(handler)
        result = await service.invoke(NAME, VALUES, self.ctx, Budget())
        retry = await service.invoke(NAME, VALUES, self.ctx, Budget())
        self.assertEqual((result.status, retry.status, retry.reason), ("uncertain", "duplicate", "uncertain"))
        self.assertEqual(calls, 1)

    async def test_unverified_is_not_reported_as_applied(self):
        async def handler(_):
            return ToolOutput({}, verified=False)

        service = self.executor(handler)
        result = await service.invoke(NAME, VALUES, self.ctx, Budget())
        self.assertEqual(result.status, "unverified")
        self.assertFalse(result.verified)

    async def test_malformed_arguments_and_over_budget_fail_before_handler(self):
        async def handler(_):
            self.fail("unexpected provider call")

        service = self.executor(handler)
        budget = Budget(2)
        for invalid in ({**VALUES, "actor_id": "forged"}, {**VALUES, "percent": "38"}):
            result = await service.invoke(NAME, invalid, self.ctx, budget)
            self.assertEqual(result.reason, "invalid_arguments")
        self.assertEqual((await service.invoke(NAME, VALUES, self.ctx, budget)).reason, "budget_exhausted")
        self.assertEqual(self.ledger.actions, {})

    async def test_a_failed_read_says_why_and_whether_to_retry(self):
        service = Executor(Registry(read_tools(lambda _: None)), self.ledger, self.approvals)
        bad = await service.invoke("calculator.evaluate", {"expression": "foo(2)"}, self.ctx, Budget())
        self.assertEqual((bad.status, bad.reason, bad.retry), ("error", "read_failed", False))
        self.assertIn("Unsupported", bad.message)
        missing = await service.invoke("ha.state", {"entity_id": TARGET}, self.ctx, Budget())
        self.assertEqual((missing.message, missing.retry), ("Entity unavailable", None))

    async def test_an_invalid_argument_is_named(self):
        async def handler(_):
            self.fail("unexpected provider call")

        result = await self.executor(handler).invoke(NAME, {**VALUES, "percent": "38"}, self.ctx, Budget())
        self.assertIn("percent", result.message)
        self.assertFalse(result.retry)

    def test_an_error_message_never_carries_a_url_or_token(self):
        from biflok.tools.execution import error_message
        message, _ = error_message(LookupError("GET https://ha.example/api?x=1 failed with Bearer eyJabc.def"))
        self.assertNotIn("https://", message)
        self.assertNotIn("eyJ", message)
        self.assertEqual(error_message(httpx.ConnectError("https://secret.example"))[0],
                         "The service could not be reached.")

    async def test_reads_still_honor_target_scope(self):
        registry = Registry(read_tools(lambda _: {"state": "on"}))
        service = Executor(registry, self.ledger, self.approvals)
        allowed = replace(self.ctx, allow_writes=False)
        result = await service.invoke("ha.state", {"entity_id": TARGET}, allowed, Budget())
        self.assertEqual((result.status, result.data), ("read", {"state": "on"}))
        denied = replace(allowed, allowed_targets=frozenset())
        result = await service.invoke("ha.state", {"entity_id": TARGET}, denied, Budget())
        self.assertEqual(result.reason, "target_forbidden")

    def test_arithmetic_has_no_general_code_execution(self):
        self.assertEqual(calculate("-(3 + 5) / 2"), -4)
        for expression in ("True", "open('test')", "2**50", "2 * 1e15"):
            with self.assertRaises((ValueError, SyntaxError)):
                calculate(expression)

    def test_roots_powers_and_functions_are_worked_out(self):
        # Turn 478: "What square root of 54?" was asked as both of these and refused.
        self.assertAlmostEqual(calculate("sqrt(54)"), 7.348469228349534)
        self.assertAlmostEqual(calculate("54 ** 0.5"), 7.348469228349534)
        self.assertEqual(calculate("2 ** 10"), 1024)
        self.assertEqual(calculate("cbrt(-27)"), -3)
        self.assertAlmostEqual(calculate("root(81, 4)"), 3)
        self.assertEqual(calculate("round(pi, 2)"), 3.14)
        self.assertEqual(calculate("log(1000)"), 3)
        self.assertAlmostEqual(calculate("ln(e)"), 1)
        self.assertEqual(calculate("17 // 5"), 3)
        self.assertEqual(calculate("max(3, 9, 4)"), 9)
        self.assertAlmostEqual(calculate("sin(radians(90))"), 1)

    def test_powers_and_functions_stay_bounded(self):
        for expression in ("9 ** 9 ** 9", "sqrt(-1)", "log(0)", "1 / 0", "(-8) ** 0.5",
                           "__import__('os')", "sqrt(x=4)", "e ** 100", "sqrt"):
            with self.assertRaises((ValueError, SyntaxError)):
                calculate(expression)


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def search(self, handler):
        return web_search(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "https://search.test/")

    async def test_search_arguments_validate_without_new_required_fields(self):
        arguments = SearchArguments.model_validate({"query": "oats"})
        self.assertEqual((arguments.limit, arguments.time_range, arguments.site, arguments.news),
                         (5, None, None, False))
        with self.assertRaises(ValidationError):
            SearchArguments.model_validate({"query": "o"})
        for invalid in ({"query": "oats", "limit": 0}, {"query": "oats", "limit": 9},
                        {"query": "oats", "time_range": "hour"}, {"query": "oats", "news": "yes"},
                        {"query": "oats", "site": "https://food.test/oats"},
                        {"query": "oats", "engine": "google"}):
            with self.assertRaises(ValidationError):
                SearchArguments.model_validate(invalid)

    async def test_search_passes_the_new_parameters_and_returns_dates(self):
        sent = []

        def handler(request):
            sent.append(request)
            return httpx.Response(200, json={"results": [
                {"url": f"https://food.test/{index}", "title": f"Oats {index}", "content": "Recipe.",
                 "publishedDate": "2026-01-02T00:00:00+00:00"}
                for index in range(12)
            ]})

        tool = self.search(handler)
        result = await tool.handler(SearchArguments.model_validate({
            "query": "steel-cut oats", "limit": 8, "time_range": "week", "site": "food.test", "news": True,
        }))
        self.assertEqual(sent[0].url.params["q"], "steel-cut oats site:food.test")
        self.assertEqual(sent[0].url.params["time_range"], "week")
        self.assertEqual(sent[0].url.params["categories"], "news")
        self.assertEqual((sent[0].url.params["format"], sent[0].url.params["safesearch"]), ("json", "1"))
        self.assertEqual((sent[0].url.host, sent[0].url.path), ("search.test", "/search"))
        self.assertEqual(len(result.data["results"]), 8)
        self.assertEqual(result.data["results"][0]["published"], "2026-01-02T00:00:00+00:00")

    async def test_search_defaults_send_only_the_original_parameters(self):
        sent = []

        def handler(request):
            sent.append(request)
            return httpx.Response(200, json={"results": [
                {"url": "https://food.test/oats", "title": "Oats", "content": "Cook oats."},
            ]})

        result = await self.search(handler).handler(SearchArguments.model_validate({"query": "oats"}))
        self.assertEqual(sorted(sent[0].url.params), ["format", "q", "safesearch"])
        self.assertEqual(result.data["results"], [
            {"url": "https://food.test/oats", "title": "Oats", "snippet": "Cook oats."},
        ])

    async def test_search_caps_lengths_and_drops_unusable_rows(self):
        def handler(request):
            return httpx.Response(200, json={"results": [
                {"url": "ftp://food.test/oats", "title": "Ftp", "content": "Skip me."},
                {"url": "https://food.test/" + "a" * 500, "title": "Long", "content": "Skip me."},
                {"url": "https://food.test/blank", "title": "   ", "content": "Skip me."},
                {"url": "https://food.test/oats", "title": "T" * 400, "content": "S" * 900,
                 "publishedDate": "2026-01-02"},
                "not a row",
            ]})

        result = await self.search(handler).handler(SearchArguments.model_validate({"query": "oats"}))
        self.assertEqual(len(result.data["results"]), 1)
        found = result.data["results"][0]
        self.assertEqual((len(found["title"]), len(found["snippet"])), (125, 280))
        self.assertEqual(found["published"], "2026-01-02")

    async def test_search_refuses_service_errors_and_empty_results(self):
        def failing(request):
            return httpx.Response(503)

        with self.assertRaisesRegex(LookupError, "HTTP 503"):
            await self.search(failing).handler(SearchArguments.model_validate({"query": "oats"}))

        def empty(request):
            return httpx.Response(200, json={"results": []})

        with self.assertRaisesRegex(LookupError, "no usable results"):
            await self.search(empty).handler(SearchArguments.model_validate({"query": "oats"}))


class StuckLoopTests(unittest.IsolatedAsyncioTestCase):
    """A call refused twice for the same reason ends the loop instead of spending more rounds."""

    async def run_batches(self, decisions):
        from types import SimpleNamespace
        from biflok import llm, pipeline
        from biflok.tools.execution import Decision

        class Fixed:
            def __init__(self):
                self.queue = list(decisions)

            async def invoke(self, name, values, context, budget):
                status, reason = self.queue.pop(0)
                if status == "unverified":
                    return Decision(status=status, tool=name, data={"reason": reason})
                return Decision(status=status, reason=reason, tool=name)

        trace = SimpleNamespace(record=lambda *a: None, diagnostic=lambda *a, **k: None)
        executor, budget, outcomes = Fixed(), Budget(), []
        for index in range(len(decisions)):
            call = llm.ToolCall(id=str(index), function=llm.Function(
                name="light_control", arguments=f'{{"entity_id": "light.x{index}", "action": "on"}}'))
            outcomes.append((await pipeline.execute([call], executor=executor, context=None,
                                                    budget=budget, trace=trace))[1])
        return outcomes

    async def test_the_second_refusal_for_one_reason_is_stuck(self):
        outcomes = await self.run_batches([("unverified", "explicit_command_required")] * 2)
        self.assertEqual(outcomes, ["failed", "stuck"])

    async def test_different_reasons_keep_exploring(self):
        outcomes = await self.run_batches([("unverified", "requested_target_mismatch"),
                                           ("unverified", "excluded_light"), ("applied", None)])
        self.assertEqual(outcomes, ["failed", "failed", "ok"])

    async def test_a_duplicate_of_a_refused_write_is_stuck(self):
        outcomes = await self.run_batches([("duplicate", "unverified"), ("duplicate", "unverified")])
        self.assertEqual(outcomes, ["failed", "stuck"])


class RefusedWriteTests(unittest.IsolatedAsyncioTestCase):
    """Turns 1187 and 1290: a house write refused before it was sent backs no claim and is no uncertainty."""

    async def run_one(self, name, data):
        from types import SimpleNamespace
        from biflok import llm, pipeline
        from biflok.tools.execution import Decision

        class Claiming:
            async def invoke(self, tool, values, context, budget):
                budget.writes.append(tool)  # the executor claims the write before the handler runs
                return Decision(status="unverified", tool=tool, data=data)

        trace = SimpleNamespace(record=lambda *a: None, diagnostic=lambda *a, **k: None)
        budget = Budget()
        call = llm.ToolCall(id="1", function=llm.Function(name=name, arguments='{"entity_id": "x"}'))
        _, outcome = await pipeline.execute([call], executor=Claiming(), context=None, budget=budget, trace=trace)
        return outcome, budget

    async def test_turn_1187_a_refused_light_backs_no_claim(self):
        from biflok import pipeline
        outcome, budget = await self.run_one("light_control", {"reason": "explicit_command_required"})
        self.assertEqual((outcome, budget.writes), ("failed", []))
        self.assertEqual(pipeline.checked("Wisley lamp is off.", budget), pipeline.NO_CHANGE)

    async def test_turn_1290_a_refused_script_is_failed_not_uncertain(self):
        outcome, budget = await self.run_one("ha.script", {"reason": "explicit_command_required"})
        self.assertEqual((outcome, budget.writes), ("failed", []))

    async def test_a_script_home_assistant_failed_on_stays_uncertain(self):
        outcome, budget = await self.run_one("ha.script", {"reason": "ha_error"})
        self.assertEqual((outcome, budget.writes), ("uncertain", ["ha.script"]))


class UnbackedClaimTests(unittest.TestCase):
    """Turns 542 and 543: "Bedroom light at full brightness." with no tool call is asked again once."""

    def runtime(self, access="write"):
        from types import SimpleNamespace
        return SimpleNamespace(budget=Budget(),
                               registry=SimpleNamespace(tools={"light_control": SimpleNamespace(access=access)}))

    def test_a_stated_state_with_no_tool_is_asked_again_once(self):
        from types import SimpleNamespace
        from biflok import pipeline
        runtime = self.runtime()
        for said in ("Bedroom light at full brightness.", "Bedroom light already at maximum brightness.",
                     "Done — office light's red."):
            self.assertTrue(pipeline.unbacked(said, runtime), said)
        messages = [{"role": "user", "content": "Set the bedroom brightness to maximum."}]
        pipeline.nudge(messages, "Bedroom light at full brightness.", runtime,
                       SimpleNamespace(record=lambda *a: None))
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user"])
        self.assertIn("nothing in the house changed", messages[-1]["content"])
        self.assertFalse(pipeline.unbacked("Bedroom light at full brightness.", runtime))

    def test_a_reading_or_a_turn_without_write_tools_is_left_alone(self):
        from biflok import pipeline
        read = self.runtime()
        read.budget.reads[("ha.state", "{}")] = {}
        self.assertFalse(pipeline.unbacked("The kitchen light is on.", read))
        self.assertFalse(pipeline.unbacked("Bedroom light at full brightness.", self.runtime("read")))
        self.assertFalse(pipeline.unbacked("It's 21 degrees in the office.", self.runtime()))


class QuestionReadingTests(unittest.TestCase):
    def test_a_question_answered_from_the_house_is_not_a_claim(self):
        from types import SimpleNamespace
        from biflok import pipeline
        runtime = SimpleNamespace(budget=Budget(),
                                  registry=SimpleNamespace(tools={"light_control": SimpleNamespace(access="write")}))
        asked = [{"role": "user", "content": "Is the bedroom light on?\n\n<turn_context>\n</turn_context>"}]
        told = [{"role": "user", "content": "Set the bedroom brightness to maximum.\n\n<turn_context>\n</turn_context>"}]
        self.assertFalse(pipeline.unbacked("Bedroom light is on at 100%.", runtime, asked))
        self.assertTrue(pipeline.unbacked("Bedroom light at full brightness.", runtime, told))


class ExtraArgumentTests(unittest.TestCase):
    def test_turn_978_an_argument_the_tool_never_had_is_set_aside(self):
        from biflok.tools.execution import validated
        from biflok.tools.scheduling import TimerCancelArguments, TimerListArguments
        self.assertEqual(validated(TimerListArguments, {"id": "x"}).after, 0)
        with self.assertRaises(Exception):
            validated(TimerCancelArguments, {"id": "x"})
        with self.assertRaises(Exception):
            validated(TimerListArguments, {"after": "x"})


class FixableArgumentTests(unittest.TestCase):
    def test_turn_1081_an_over_long_note_may_be_said_again_shorter(self):
        from pydantic import ValidationError
        from biflok.tools.execution import fixable
        from biflok.tools.scheduling import TimerCancelArguments, TimerStartArguments
        with self.assertRaises(ValidationError) as long:
            TimerStartArguments.model_validate({"label": "x" * 500, "duration_seconds": 60})
        self.assertTrue(fixable(long.exception))
        with self.assertRaises(ValidationError) as missing:
            TimerCancelArguments.model_validate({})
        self.assertFalse(fixable(missing.exception))


class CompactAutomationTests(unittest.TestCase):
    def test_a_sweep_line_keeps_what_it_is_and_drops_its_state(self):
        from biflok.hive.actions import _compact_automation
        line = _compact_automation({"id": 5, "slug": "morning-brief-hugo", "title": "Morning brief",
                                    "state": {"facts": {}}, "instruction": "long", "last_result": "y" * 400})
        self.assertEqual((line["id"], line["title"]), (5, "Morning brief"))
        self.assertNotIn("state", line)
        self.assertNotIn("instruction", line)
        self.assertEqual(len(line["last_result"]), 160)
