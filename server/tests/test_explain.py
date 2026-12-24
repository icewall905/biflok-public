"""Checks for the plain-language turn explanation."""

import unittest
from unittest.mock import patch

import httpx

from biflok import auth, explain
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.llm import ModelError

TRACE = {
    "id": 7,
    "turn_id": "123e4567-e89b-12d3-a456-426614174000",
    "created_at": "2026-12-08T12:00:00+00:00",
    "source": "api",
    "outcome": "model_error",
    "duration_ms": 402.5,
    "revision": 3,
    "spans": [
        {"stage": "route.conversation", "offset_ms": 2.0, "duration_ms": 3.5, "outcome": "ok"},
        {"stage": "model.primary", "offset_ms": 8.0, "duration_ms": 390.0, "outcome": "transport_error"},
    ],
    "messages": {
        "input": "Turn off the office lights",
        "output": "",
        "progress": ["One moment."],
        "silent": False,
        "context": {"area_id": "office", "assistant_id": "biflok"},
        "models": {"primary": "fixture"},
        "diagnostics": [{"stage": "model.primary", "reason": "timeout"}],
    },
    "followup": {"comment": "The lights stayed on."},
}


class BuildLogTests(unittest.TestCase):
    def test_includes_metadata_stages_and_messages(self):
        log = explain.build_log(TRACE)
        for expected in ("Turn: #7", "model_error", "route.conversation", "Turn off the office lights",
                         "One moment.", "office", "fixture", "timeout", "The lights stayed on."):
            self.assertIn(expected, log)
        self.assertNotIn("not retained", log)

    def test_missing_messages_are_named(self):
        log = explain.build_log({**TRACE, "messages": None})
        self.assertIn("not retained", log)
        self.assertNotIn("Input:", log)
        self.assertIn("model.primary", log)

    def test_long_text_is_clipped_and_bounded(self):
        log = explain.build_log({**TRACE, "messages": {**TRACE["messages"], "input": "x" * 10000}})
        self.assertIn("[truncated]", log)
        self.assertLessEqual(len(log), explain.MAX_LOG)


class ExplainCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_asks_the_model_with_the_log(self):
        settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        with patch("biflok.llm.answer", return_value="The model timed out, so there was no reply.") as answer:
            text, model = await explain.explain(None, settings, TRACE)
        self.assertIn("timed out", text)
        self.assertEqual(model, "fixture")
        messages = answer.call_args.args[2]
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Turn: #7", messages[1]["content"])
        self.assertEqual(answer.call_args.kwargs["max_tokens"], explain.MAX_TOKENS)

    async def test_reports_the_fallback_model_when_it_answers(self):
        settings = Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            fallback=Backend(url="http://backup.test/v1", model="backup"),
        )

        def fake_answer(*args, **kwargs):
            record = args[3]
            record("model.primary", 0.0, "transport_error")
            record("model.fallback", 0.0, "ok")
            return "The backup model explained this."

        with patch("biflok.llm.answer", side_effect=fake_answer):
            text, model = await explain.explain(None, settings, TRACE)
        self.assertEqual(text, "The backup model explained this.")
        self.assertEqual(model, "backup")


class ExplainEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.app.state.db = None
        self.app.state.client = None
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.role = "admin"
        self.app.dependency_overrides[auth.session_user] = lambda: {"username": "fixture", "role": self.role}
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))

    async def test_explains_a_turn_without_caching(self):
        with (patch("biflok.db.trace_detail", return_value=dict(TRACE)) as detail,
              patch("biflok.followups.for_trace", return_value=None),
              patch("biflok.explain.explain", return_value=("The lights did not change.", "fixture")) as run):
            response = await self.api.post("/admin/api/traces/7/explain")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"explanation": "The lights did not change.", "model": "fixture"})
            self.assertEqual(response.headers["cache-control"], "no-store")
            detail.assert_awaited_with(None, 7, include_messages=True)
            self.assertEqual(run.call_args.args[2]["id"], 7)
            self.assertIsNone(run.call_args.args[2]["followup"])

    async def test_missing_turn_model_failure_and_viewer_access(self):
        with (patch("biflok.db.trace_detail", return_value=None),
              patch("biflok.explain.explain") as run):
            self.assertEqual((await self.api.post("/admin/api/traces/8/explain")).status_code, 404)
            run.assert_not_awaited()
        with (patch("biflok.db.trace_detail", return_value=dict(TRACE)),
              patch("biflok.followups.for_trace", return_value=None),
              patch("biflok.explain.explain", side_effect=ModelError("transport_error"))):
            response = await self.api.post("/admin/api/traces/7/explain")
            self.assertEqual(response.status_code, 502)
            self.assertIn("model", response.json()["detail"])
        self.role = "viewer"
        with (patch("biflok.db.trace_detail", return_value=dict(TRACE)),
              patch("biflok.followups.for_trace", return_value=None),
              patch("biflok.explain.explain") as run):
            self.assertEqual((await self.api.post("/admin/api/traces/7/explain")).status_code, 403)
            run.assert_not_awaited()
