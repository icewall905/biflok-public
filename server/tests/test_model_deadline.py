"""A turn's own clock reaches the model, and a turn that cannot answer says so."""

import asyncio
import json
from time import perf_counter
import unittest
from unittest.mock import patch

import httpx

from biflok import conversation, llm
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.routing.catalog import Catalog
from biflok.routing.engine import Router


def settings(**extra) -> Settings:
    return Settings(api_key="fixture",
                    primary=Backend(url="http://primary.test/v1", model="p"),
                    fallback=Backend(url="http://fallback.test/v1", model="f"), **extra)


COMPLETION = {"choices": [{"message": {"content": "model.test"}}]}


class AttemptWindowTests(unittest.TestCase):
    def test_a_budget_that_fits_the_turn_is_kept(self):
        self.assertEqual(llm.attempt_window(8, llm.deadline_in(60)), 8)

    def test_a_turn_with_less_left_than_the_budget_cuts_the_attempt(self):
        self.assertAlmostEqual(llm.attempt_window(20, llm.deadline_in(3)), 3, delta=.1)

    def test_an_attempt_with_no_room_left_is_not_started(self):
        self.assertIsNone(llm.attempt_window(20, llm.deadline_in(.2)))

    def test_a_turn_without_a_deadline_keeps_the_budget(self):
        self.assertEqual(llm.attempt_window(8, None), 8)


class DeadlineTests(unittest.IsolatedAsyncioTestCase):
    """The budgets are per backend; the turn is the one that has to be waited for."""

    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        self.calls: list[str] = []
        self.spans: list[tuple[str, str]] = []

    def record(self, role: str, started: float, outcome: str) -> None:
        self.spans.append((role, outcome))

    async def ask(self, handler, *, deadline: float | None, **extra) -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await llm.answer(client, settings(**extra), [{"role": "user", "content": "hi"}],
                                    self.record, deadline=deadline)

    async def test_a_turn_out_of_time_asks_nobody(self):
        def handler(request):
            self.calls.append(request.url.host)
            return httpx.Response(200, json=COMPLETION)

        with self.assertRaises(llm.ModelError) as caught:
            await self.ask(handler, deadline=llm.deadline_in(.2))
        self.assertEqual(caught.exception.reason, llm.NO_TIME)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.spans, [("model.primary", llm.NO_TIME), ("model.fallback", llm.NO_TIME)])

    async def test_a_hanging_primary_is_cut_to_what_the_turn_has_left(self):
        async def handler(request):
            self.calls.append(request.url.host)
            await asyncio.sleep(30)
            return httpx.Response(200, json=COMPLETION)

        began = perf_counter()
        with self.assertRaises(llm.ModelError) as caught:
            # Its own budget is 8 s; the turn has 2 s, so 2 s is what it gets.
            await self.ask(handler, deadline=llm.deadline_in(2))
        self.assertLess(perf_counter() - began, 5)
        # The turn's clock cut it, so the turn ran out of time and the backend is not blamed.
        self.assertEqual(caught.exception.reason, llm.NO_TIME)
        self.assertEqual(self.spans, [("model.primary", llm.NO_TIME)])
        self.assertEqual(llm.resting, {})

    async def test_a_backend_that_fails_inside_the_turn_is_still_rested(self):
        def handler(request):
            raise httpx.ConnectError("refused", request=request)

        with self.assertRaises(llm.ModelError):
            await self.ask(handler, deadline=llm.deadline_in(3))
        self.assertEqual(self.spans, [("model.primary", "connect_error"), ("model.fallback", "connect_error"),
                                      ("model.retry", "connect_error")])
        self.assertEqual(set(llm.resting), {"http://primary.test/v1", "http://fallback.test/v1"})

    async def test_the_fallback_answers_inside_the_turns_clock(self):
        async def handler(request):
            self.calls.append(request.url.host)
            if request.url.host == "primary.test":
                raise httpx.ConnectError("refused", request=request)
            await asyncio.sleep(.2)
            return httpx.Response(200, json=COMPLETION)

        # The fallback's own budget is longer than the turn: it is cut to fit, not spent.
        answered = await self.ask(handler, deadline=llm.deadline_in(3), fallback_attempt_timeout=20)
        self.assertEqual(answered, "model.test")
        self.assertEqual(self.calls, ["primary.test", "fallback.test"])
        self.assertEqual(self.spans, [("model.primary", "connect_error"), ("model.fallback", "ok")])


def events(response) -> list[tuple[str, dict]]:
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


class SilentFailureTests(unittest.IsolatedAsyncioTestCase):
    """What a voice turn says when the model never answered it."""

    async def converse(self, model, body) -> tuple[list[tuple[str, dict]], dict]:
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        saved = {}

        async def save_trace(engine, turn, spans):
            saved["turn"] = turn
            return 7

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", side_effect=save_trace),
                patch("biflok.conversation.stream_answer", model),
            ):
                response = await api.post("/v1/converse", json={"text": "Do I have any new emails?", **body},
                                          headers={"Authorization": "Bearer fixture",
                                                   "Accept": "text/event-stream"})
        return events(response), saved["turn"]

    async def test_a_model_that_never_answers_is_failed_out_loud(self):
        async def model(client, settings, messages, record, *, deadline=None):
            raise llm.ModelError("transport_error", retryable=True)
            yield  # pragma: no cover - the generator raises before it yields

        deltas, turn = await self.converse(model, {"satellite_id": "assist_satellite.office"})
        spoken = "".join(data["text"] for kind, data in deltas if kind == "delta")
        self.assertEqual(spoken, conversation.VOICE_MODEL_DOWN)
        self.assertEqual(turn["outcome"], "model_error")

    async def test_voice_recovers_from_a_primary_outage_and_keeps_quick_commands_available(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        app = create_app()
        app.state.db = None
        app.state.settings = settings(fast_path_mode="active")
        app.state.router = Router(Catalog())
        calls = []
        fallback_up = True

        async def handler(request):
            calls.append(request.url.host)
            if request.url.host == "primary.test":
                return httpx.Response(503)
            if not fallback_up:
                raise httpx.ConnectError("refused", request=request)
            payload = {"choices": [{"delta": {"content": "The fallback can answer this."}, "finish_reason": "stop"}]}
            return httpx.Response(200, text="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n",
                                  headers={"Content-Type": "text/event-stream"})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(handler)) as provider,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
                              headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"}) as api,
        ):
            app.state.client = provider
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch.object(llm, "RETRY_PAUSE_SECONDS", 0),
            ):
                target = {"satellite_id": "assist_satellite.office"}
                question = {**target, "text": "Why are clouds white?"}
                recovered = await api.post("/v1/converse", json=question)
                self.assertIn("The fallback can answer this.", recovered.text)
                self.assertEqual(calls, ["primary.test", "fallback.test"])

                fallback_up = False
                failed = await api.post("/v1/converse", json=question)
                self.assertIn(conversation.VOICE_MODEL_DOWN, failed.text)
                self.assertFalse(events(failed)[-1][1]["continue_conversation"])

                calls.clear()
                quick = await api.post("/v1/converse", json={**target, "text": "What time is it?"})
                self.assertIn("It's ", quick.text)
                self.assertEqual(calls, [])

    async def test_a_typed_turn_with_no_model_is_saved_as_a_failure(self):
        # 539, 483, 457: a Matrix turn whose model never answered sent nothing back.
        app = create_app()
        app.state.db = None
        app.state.client = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        saved = {}

        async def save_trace(engine, turn, spans):
            saved["turn"] = turn
            return 7

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", side_effect=save_trace),
                patch("biflok.conversation.answer", side_effect=llm.ModelError("transport_error", retryable=True)),
            ):
                response = await api.post("/v1/converse", json={"text": "Are there windows open anywhere?"},
                                          headers={"Authorization": "Bearer fixture"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(saved["turn"]["outcome"], "model_error")

    async def test_a_turn_that_ran_out_of_its_clock_says_the_request_may_have_landed(self):
        async def model(client, settings, messages, record, *, deadline=None):
            raise llm.ModelError(llm.NO_TIME)
            yield  # pragma: no cover - the generator raises before it yields

        deltas, turn = await self.converse(model, {"satellite_id": "assist_satellite.office"})
        spoken = "".join(data["text"] for kind, data in deltas if kind == "delta")
        self.assertIn("check whether it went through", spoken)
        self.assertEqual(turn["outcome"], "timeout")

    async def test_a_turn_that_says_nothing_at_all_is_never_ok(self):
        async def model(client, settings, messages, record, *, deadline=None):
            return
            yield  # pragma: no cover - a model that answers with nothing

        deltas, turn = await self.converse(model, {"satellite_id": "assist_satellite.office"})
        self.assertEqual([data["text"] for kind, data in deltas if kind == "delta"],
                         [conversation.VOICE_MODEL_DOWN])
        self.assertEqual(deltas[-1][1]["silent"], False)
        self.assertEqual(deltas[-1][1]["continue_conversation"], False)
        self.assertEqual(turn["outcome"], "empty_reply")


if __name__ == "__main__":
    unittest.main()


class RetryTests(unittest.IsolatedAsyncioTestCase):
    """After every backend fails in a way that passes, the first one is asked once more."""

    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        self.calls: list[str] = []
        self.spans: list[tuple[str, str]] = []
        pause = patch.object(llm, "RETRY_PAUSE_SECONDS", 0)
        pause.start()
        self.addCleanup(pause.stop)

    def record(self, role: str, started: float, outcome: str) -> None:
        self.spans.append((role, outcome))

    async def ask(self, handler, *, deadline: float | None = None, **extra) -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await llm.answer(client, settings(**extra), [{"role": "user", "content": "hi"}],
                                    self.record, deadline=deadline)

    async def test_a_primary_back_after_a_model_swap_answers_the_retry(self):
        # 539 and 457: the primary refused at once, the fallback timed out.
        def handler(request):
            self.calls.append(request.url.host)
            if request.url.host == "fallback.test":
                raise httpx.ReadTimeout("slow", request=request)
            if self.calls.count("primary.test") == 1:
                return httpx.Response(404, json={"error": "model not found"})
            return httpx.Response(200, json=COMPLETION)

        self.assertEqual(await self.ask(handler), "model.test")
        self.assertEqual(self.calls, ["primary.test", "fallback.test", "primary.test"])
        self.assertEqual(self.spans, [("model.primary", "upstream_404"), ("model.fallback", "transport_error"),
                                      ("model.retry", "ok")])

    async def test_a_turn_with_no_room_left_does_not_retry(self):
        async def handler(request):
            self.calls.append(request.url.host)
            await asyncio.sleep(1)
            raise httpx.ReadTimeout("slow", request=request)

        with self.assertRaises(llm.ModelError):
            await self.ask(handler, deadline=llm.deadline_in(2.9))
        self.assertNotIn(("model.retry", "no_time"), self.spans)
        self.assertEqual(self.calls, ["primary.test", "fallback.test"])

    async def test_a_refusal_that_will_not_pass_is_not_retried(self):
        def handler(request):
            self.calls.append(request.url.host)
            return httpx.Response(401)

        with self.assertRaises(llm.ModelError) as raised:
            await self.ask(handler)
        self.assertEqual((raised.exception.reason, raised.exception.status), ("upstream_401", 401))
        self.assertEqual(self.calls, ["primary.test"])

    async def test_a_caller_with_its_own_timeout_is_not_retried(self):
        def handler(request):
            self.calls.append(request.url.host)
            raise httpx.ConnectError("refused", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(llm.ModelError):
                await llm.answer(client, settings(), [{"role": "user", "content": "hi"}], self.record, timeout=1)
        self.assertEqual(self.calls, ["primary.test", "fallback.test"])

    async def test_a_turn_stuck_behind_its_own_queue_says_so(self):
        backend = Backend(url="http://queue.test/v1", model="p")
        slots = llm.endpoint_slots(backend)
        await slots.acquire()
        self.addCleanup(slots.release)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=COMPLETION))) as c:
            with self.assertRaises(llm.ModelError) as raised:
                await llm.complete(c, backend, [{"role": "user", "content": "hi"}], .05)
        self.assertEqual(raised.exception.reason, "slot_wait")

    async def test_a_turn_no_room_waits_on_gives_the_backend_longer(self):
        token = llm.patient.set(True)
        self.addCleanup(llm.patient.reset, token)
        ready = settings(attempt_timeout=8, text_attempt_timeout=30, text_fallback_attempt_timeout=25)
        self.assertEqual((llm.backend_timeout(ready, "model.primary"), llm.backend_timeout(ready, "model.fallback")),
                         (30, 25))


class StreamRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        llm.resting.clear()
        self.addCleanup(llm.resting.clear)
        pause = patch.object(llm, "RETRY_PAUSE_SECONDS", 0)
        pause.start()
        self.addCleanup(pause.stop)

    async def test_a_stream_that_already_spoke_is_not_retried(self):
        calls: list[str] = []

        async def body():
            yield b'data: {"choices":[{"delta":{"content":"Half"}}]}\n\n'
            raise httpx.ReadError("cut")

        def handler(request):
            calls.append(request.url.host)
            return httpx.Response(200, content=body())

        spans: list[tuple[str, str]] = []
        parts: list[str] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(llm.ModelError):
                async for part in llm.stream_answer(client, settings(), [{"role": "user", "content": "hi"}],
                                                    lambda role, started, outcome: spans.append((role, outcome))):
                    parts.append(part)
        self.assertEqual(calls, ["primary.test"])
        self.assertEqual(parts, ["Half"])


    async def test_an_empty_answer_with_nothing_spoken_is_asked_again(self):
        # Turns 726 and 737: one empty reply ended the turn with "I couldn't answer that".
        calls: list[str] = []

        def handler(request):
            calls.append(request.url.host)
            if len(calls) == 1:
                return httpx.Response(200, content=b'data: {"choices":[{"delta":{}}]}\n\ndata: [DONE]\n\n')
            return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"Answer"}}]}\n\n'
                                               b'data: [DONE]\n\n')

        spans: list[tuple[str, str]] = []
        record = lambda role, started, outcome: spans.append((role, outcome))  # noqa: E731
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            parts = [part async for part in llm.stream_answer_tools(
                client, settings(), [{"role": "user", "content": "hi"}], [], record)]
        self.assertEqual(calls, ["primary.test", "fallback.test"])
        self.assertIn(("text", "Answer"), parts)
        self.assertEqual([span for span in spans if not span[0].startswith("model.first_")],
                         [("model.primary", "empty_response"), ("model.fallback", "ok")])
        # The round's first chunk came from the primary, its first words from the fallback.
        self.assertIn(("model.first_chunk", "primary"), spans)
        self.assertIn(("model.first_text", "fallback"), spans)
        # An empty answer says nothing about the backend's health.
        self.assertFalse(llm.rests(settings().primary))

class ToolChoiceTests(unittest.TestCase):
    def test_a_required_tool_choice_reaches_the_request(self):
        client = httpx.AsyncClient()
        backend = Backend(url="http://primary.test/v1", model="p")
        tools = [{"type": "function", "function": {"name": "web_search", "parameters": {}}}]
        forced = llm.completion_request(client, backend, [], stream=False, tools=tools, tool_choice="required")
        plain = llm.completion_request(client, backend, [], stream=False, tools=tools)
        self.assertEqual((json.loads(forced.content)["tool_choice"], json.loads(plain.content)["tool_choice"]),
                         ("required", "auto"))
