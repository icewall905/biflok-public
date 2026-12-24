"""Verify routing, progressive replies, safe search and existing SSE clients."""

import asyncio
from contextlib import aclosing
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from biflok import auth, conversation
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.llm import Function, ToolCall
from biflok.routing.catalog import Catalog
from biflok.routing.live import StaticRouting
from biflok.routing.engine import ModelRoute, Router
from biflok.tools.policy import Approvals


def events(response):
    return [(kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
            for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))]


async def admin_fixture():
    return {"username": "fixture", "role": "admin"}


class ProgressiveConversationTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_stream_reports_timeout_and_cancels_pending_work(self):
        stopped = asyncio.Event()

        async def stalled():
            try:
                await asyncio.Event().wait()
                yield "unreachable"
            finally:
                stopped.set()

        written = []

        async def make_hold():
            written.append(1)
            return f"Still working on it, update number {len(written)}."

        activity = conversation.hold.Activity(request="x")
        async with aclosing(stalled()) as parts:
            updates = conversation.held_parts(parts, hold_after=.005, make_hold=make_hold,
                                              activity=activity, deadline_seconds=.06)
            self.assertEqual((await anext(updates)).text, "Still working on it, update number 1.")
            with self.assertRaises(TimeoutError):
                async for _ in updates:
                    pass
        self.assertTrue(stopped.is_set())
        self.assertGreaterEqual(len(written), 2)

    async def test_acknowledgement_search_failure_retry_and_final_reply(self):
        app = create_app()
        state = app.state
        state.db = None
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                  conversation_routing=True, web_search_url="https://search.test", tool_rounds=2)
        state.router = Router(Catalog())
        state.approvals = Approvals(b"fixture")
        classify = AsyncMock(return_value=ModelRoute(
            expert="research", capabilities=[], confidence=.9, ignore=False,
        ))
        state.live_routing = StaticRouting(Router(state.router.catalog, classifier=classify))
        searches = []

        async def service(request):
            self.assertEqual((request.method, request.url.host, request.url.path), ("GET", "search.test", "/search"))
            searches.append(request.url.params["q"])
            if len(searches) == 1:
                return httpx.Response(503)
            return httpx.Response(200, json={"results": [
                {"url": "https://food.test/oats", "title": "Simple oatmeal", "content": "Cook oats in water."},
            ]})

        choices: list[str] = []

        async def model(client, settings, messages, tools, record, *, deadline=None, tool_choice="auto"):
            self.assertEqual([tool["function"]["name"] for tool in tools], ["web_search", "web.fetch"])
            index = len(searches)
            choices.append(tool_choice)
            if index == 0:
                await asyncio.sleep(.08)
                yield "text", "An unverified preamble."
            if index == 2:
                request = next(m["content"] for m in reversed(messages) if m["role"] == "user")
                self.assertIn("Looking up oatmeal recipes", request)
                self.assertNotIn("Looking up oatmeal recipes", messages[0]["content"])
                yield "text", "Cook oats in water."
                return
            query = ["steel-cut oats recipe", "basic oatmeal recipe"][index]
            yield "tools", [ToolCall(id=str(index), function=Function(
                name="web_search", arguments=json.dumps({"query": query}),
            ))]

        async def make_hold(state, settings, activity, language, record, handoff=False):
            return "Looking up oatmeal recipes for you, hang on."

        preferences = conversation.conversation_settings.ConversationSettings(hold_after_seconds=.04)

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(service)) as provider,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api,
        ):
            state.client = provider
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.pipeline.stream_answer_tools", model),
                patch("biflok.conversation_settings.get", return_value=(preferences, None)),
                patch("biflok.hold.generate", make_hold),
            ):
                response = await api.post("/v1/converse", json={"text": "Find out how to make a recipe for oatmeal."},
                                          headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"})
        self.assertEqual(response.status_code, 200)
        received = events(response)
        # One generated hold while the first round is slow; no fixed lines, no retry notice.
        self.assertEqual(received[0], ("delta", {
            "text": "Looking up oatmeal recipes for you, hang on. ", "phase": "progress",
        }))
        self.assertEqual(received[1], ("delta", {"text": "Cook oats in water."}))
        self.assertEqual(received[2][0], "done")
        self.assertEqual(searches, ["steel-cut oats recipe", "basic oatmeal recipe"])
        # A research turn must look something up on its first round, and only then may choose.
        self.assertEqual(choices[0], "required")
        self.assertEqual(set(choices[1:]), {"auto"})
        classify.assert_awaited_once()

    async def test_a_spoken_hold_update_is_sent_as_its_own_utterance(self):
        app = create_app()
        state = app.state
        state.db = None
        state.client = None
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        preferences = conversation.conversation_settings.ConversationSettings(hold_after_seconds=.04)

        async def stream(client, settings, messages, record, *, deadline=None):
            # Long enough after the 40 ms hold that a busy test run still writes it first.
            await asyncio.sleep(.6)
            yield "Two invoices last year."

        async def make_hold(state, settings, activity, language, record, handoff=False):
            return "Still checking your mail for those invoices, hang on."

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(preferences, None)),
                patch("biflok.hold.generate", make_hold),
                patch("biflok.conversation.stream_answer", stream),
            ):
                response = await api.post(
                    "/v1/converse", json={"text": "How many invoices?", "satellite_id": "assist_satellite.office"},
                    headers={"Authorization": "Bearer fixture", "Accept": "text/event-stream"})
        self.assertEqual(response.status_code, 200)
        received = events(response)
        # The blank line ends the sentence, so the voice pipeline speaks the update now
        # rather than keeping it until the answer's first words arrive.
        self.assertEqual(received[0], ("delta", {
            "text": conversation.hold.utterance("Still checking your mail for those invoices, hang on."), "phase": "progress",
        }))
        self.assertEqual(received[1], ("delta", {"text": "Two invoices last year."}))

    async def test_console_stream_dispatches_a_clear_command_without_the_router(self):
        app = create_app()
        app.state.db = None
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                      conversation_routing=True)
        app.dependency_overrides[auth.require_admin] = admin_fixture
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.home_control.reply", return_value="The reading light is off.") as control,
                patch("biflok.conversation.route_turn") as route,
            ):
                response = await api.post("/admin/api/test", json={"text": "Turn off the reading light."},
                                          headers={"Accept": "text/event-stream"})
        self.assertEqual(events(response)[0], ("delta", {"text": "The reading light is off."}))
        control.assert_awaited_once()
        route.assert_not_awaited()

    async def test_mixed_console_request_reaches_model_with_history_without_device_dispatch(self):
        app = create_app()
        state = app.state
        state.db = None
        state.client = None
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
                                  conversation_routing=True)
        state.live_routing = StaticRouting(Router(Catalog(), classifier=AsyncMock(side_effect=RuntimeError)))
        app.dependency_overrides[auth.require_admin] = admin_fixture

        async def model(client, settings, messages, record, *, deadline=None):
            self.assertEqual([message["content"].split("\n\n<turn_context>")[0] for message in messages[1:]], [
                "I want oatmeal.", "How many servings?", "Two. Turn off the reading light.",
            ])
            yield "For two servings, use one cup of oats."

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.home_control.reply") as control,
                patch("biflok.conversation.stream_answer", model),
            ):
                response = await api.post("/admin/api/test", json={
                    "text": "Two. Turn off the reading light.",
                    "history": [{"role": "user", "content": "I want oatmeal."},
                                {"role": "assistant", "content": "How many servings?"}],
                }, headers={"Accept": "text/event-stream"})
        self.assertEqual(events(response)[0], ("delta", {"text": "For two servings, use one cup of oats."}))
        # A clear keyword route needs no model classification.
        state.live_routing.current.classifier.assert_not_awaited()
        control.assert_not_awaited()

    async def test_mixed_device_outcome_is_preserved_in_json_and_stream(self):
        app = create_app()
        state = app.state
        state.db = None
        state.client = None
        state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        app.dependency_overrides[auth.require_admin] = admin_fixture
        preferences = conversation.conversation_settings.ConversationSettings(mixed_home_control=True)

        def assert_model_request(messages):
            self.assertEqual(messages[-1]["content"].split("\n\n<turn_context>")[0], "tell me about the weather.")
            self.assertIn("reports the earlier device request separately", messages[-1]["content"])

        async def answer(client, settings, messages, record, *, deadline=None):
            assert_model_request(messages)
            return "Clear in Copenhagen."

        async def stream(client, settings, messages, record, *, deadline=None):
            assert_model_request(messages)
            yield "Clear in Copenhagen."

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            with (
                patch("biflok.db.active_config", return_value={"id": 1, "system_prompt": "Speak briefly."}),
                patch("biflok.db.save_trace", return_value=7),
                patch("biflok.conversation_settings.get", return_value=(preferences, None)),
                patch("biflok.home_control.reply", return_value="The reading light is off.") as control,
                patch("biflok.conversation.answer", answer),
                patch("biflok.conversation.stream_answer", stream),
            ):
                body = {"text": "Hey, turn off the reading light please. And tell me about the weather."}
                response = await api.post("/admin/api/test", json=body)
                self.assertEqual(response.json()["reply"]["text"], "The reading light is off. Clear in Copenhagen.")
                response = await api.post("/admin/api/test", json=body, headers={"Accept": "text/event-stream"})
                self.assertEqual([data["text"] for kind, data in events(response) if kind == "delta"],
                                 ["The reading light is off. ", "Clear in Copenhagen."])
        self.assertEqual(control.await_count, 2)
        self.assertEqual(control.call_args.args[1], [conversation.home_control.Command("off", "the reading light")])
