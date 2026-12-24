"""The chat-completion hook behind Pebble's nightly briefing and sleep reviews."""

from __future__ import annotations

import json

import httpx

from biflok import llm
from biflok.health import webhooks
from test_health_pebble_webhook import MODEL_SECRET, PebbleHookCase, requires_database

HOOK = "/hooks/health/pebble-briefing/chat/completions"
SCHEMA = {"type": "object", "properties": {"today": {"type": "string"}}}
# What briefing.py's _chat sends.
REQUEST = {
    "model": "nemochonk-compact", "temperature": 0.4, "max_tokens": 32000,
    "messages": [{"role": "system", "content": "Write the briefing."}, {"role": "user", "content": "Facts"}],
    "response_format": {"type": "json_object", "schema": SCHEMA},
}


@requires_database
class PebbleBriefingWebhookTests(PebbleHookCase):
    async def rotate(self) -> str:
        self.sign_in()
        response = await self.api.post("/admin/api/health/webhooks/pebble-briefing/rotate")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["url"], "https://biflok.test" + HOOK)
        return response.json()["token"]

    def model_handler(self, request: httpx.Request) -> httpx.Response:
        self.background = llm.is_background()
        return super().model_handler(request)

    async def ask(self, token: str, body: dict) -> httpx.Response:
        webhooks.reset_rate_limits()
        return await self.api.post(HOOK, json=body, headers=self.headers(token))

    async def test_answers_as_a_chat_completion_on_biflok_s_model(self):
        token = await self.rotate()
        self.model_content = '{"today": "Slept well"}'
        response = await self.ask(token, REQUEST)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["choices"][0]["message"]["content"], self.model_content)
        self.assertEqual(response.json()["model"], "fixture")
        sent = self.requests[0]["json"]
        self.assertEqual(sent["model"], "fixture")
        self.assertEqual(sent["messages"], REQUEST["messages"])
        self.assertEqual(sent["response_format"], REQUEST["response_format"])
        self.assertGreaterEqual(sent["max_tokens"], 32000)
        self.assertNotIn("chat_template_kwargs", sent)
        self.assertTrue(self.background)

    async def test_an_empty_answer_is_passed_on(self):
        token = await self.rotate()
        self.model_content = ""
        response = await self.ask(token, REQUEST)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["choices"][0]["message"]["content"], "")

    async def test_unsupported_bodies_are_422_without_a_model_call(self):
        token = await self.rotate()
        for change in ({"messages": []}, {"messages": [{"role": "tool", "content": "x"}]},
                       {"messages": [{"role": "user", "content": [{"type": "text"}]}]}, {"stream": True},
                       {"max_tokens": 0}, {"response_format": {"type": "text"}}):
            with self.subTest(change=change):
                response = await self.ask(token, {**REQUEST, **change})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.requests, [])

    async def test_auth_and_model_failure(self):
        token = await self.rotate()
        refused = await self.ask(token + "x", REQUEST)
        self.assertEqual(refused.status_code, 401, refused.text)
        self.assertEqual(self.requests, [])
        self.mode = "fail"
        failed = await self.ask(token, REQUEST)
        self.assertEqual(failed.status_code, 503, failed.text)
        self.assertNotIn(MODEL_SECRET, failed.text)

