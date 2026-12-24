"""HG-10: Pebble trainer webhook (/hooks/health/pebble-trainer, irRe3isa63XaSDhp).

The route mirrors the n8n workflow: header-authenticated POST receives the planner's
JSON body, sends it with the ported ``health.routine.pebble_trainer`` prompt to the
primary model (max_tokens 1800, thinking off) and returns the validated JSON contract
(reply, options, workouts, remove_ids, memory_notes, search_query, history_query).
The model is a fake ``httpx.MockTransport`` on ``app.state.client``; only the encrypted
webhook token and prompt overrides touch the disposable test database.
"""

from __future__ import annotations

import json
import os
import unittest
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.health import webhooks
from biflok.health.prompt import HEALTH_ROUTINE_PEBBLE_TRAINER
from biflok.hive import prompts as hive_prompts
from biflok.settings_store import SecretBox

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
HOOK = "/hooks/health/pebble-trainer"
PROMPT_KEY = "health.routine.pebble_trainer"
MODEL_SECRET = "LEAK-MODEL-TOKEN-0123456789"
RAW_LEAK = "LEAK-RAW-MODEL-CONTENT"

# The planner body Pebble Health sends to pebble-trainer-agent (fields named in the
# export's system prompt and context contract).
GOLDEN_REQUEST = {
    "model_settings": {"model": "currentmodel", "base_url": "https://ai.example.org/v1"},
    "local_date": "2026-12-21",
    "timezone": "Europe/Copenhagen",
    "operation": "plan_week",
    "history_search_allowed": True,
    "goals": ["Strength for skiing", "Three sessions a week"],
    "priorities": ["knee-friendly", "morning sessions"],
    "activities": [{"kind": "run", "minutes": 25, "effort": "easy"}],
    "availability": [{"date": "2026-12-22", "minutes": 45}],
    "recent_health": {"sleep_hours": 7.2, "hrv_ms": 44},
    "scheduled_workouts": [
        {"id": "w1", "title": "Leg day", "start": "2026-12-22T17:00", "minutes": 45}],
    "workout_context": {"planned_minutes": 120, "completed_minutes": 80},
    "conversation": [{"role": "user", "text": "Plan my week"}],
}

GOLDEN_REPLY = {
    "reply": "Two options for the week, both knee-friendly and easy to recover from.",
    "options": [
        {
            "title": "Build back gently",
            "summary": "Two short sessions with recovery between.",
            "remove_ids": ["w1"],
            "workouts": [
                {"title": "Easy run", "start": "2026-12-22T17:00", "minutes": 30,
                 "details": "10 min brisk walk, 20 min easy run at conversational pace, 5 min cool-down."},
                {"title": "Strength A", "start": "2026-12-24T17:30", "minutes": 35,
                 "details": "Warm up 5 min; goblet squat 3x8, push-up 3x6, row 3x8; rest 90 s."},
            ],
        },
        {
            "title": "Run focused",
            "summary": "Three runs and one lifting session.",
            "remove_ids": [],
            "workouts": [
                {"title": "Intervals", "start": "2026-12-23T07:00", "minutes": 40,
                 "details": "Warm up 10 min, 4x2 min at 8/10 effort with 2 min easy, cool down 8 min."},
            ],
        },
    ],
    "memory_notes": ["Prefers morning runs.", "Knee-friendly strength work."],
    "search_query": "return to running after a break guidelines",
    "history_query": "last completed leg session",
}
MINIMAL_REPLY = {"reply": "Ask me which days suit you.", "options": []}


def reply_with(**changes) -> dict:
    return {**GOLDEN_REPLY, **changes}


def option_with(**changes) -> dict:
    return {**GOLDEN_REPLY["options"][0], **changes}


def workout_with(**changes) -> dict:
    return {**GOLDEN_REPLY["options"][0]["workouts"][0], **changes}


class PebbleSchemaUnits(unittest.TestCase):
    def test_golden_and_minimal_replies_validate(self):
        assert webhooks.parse_pebble_reply(json.dumps(GOLDEN_REPLY)) == GOLDEN_REPLY
        assert webhooks.parse_pebble_reply(json.dumps(MINIMAL_REPLY)) == MINIMAL_REPLY

    def test_fenced_think_and_whitespace_are_tolerated(self):
        raw = "<think>planning</think>\n```json\n" + json.dumps(GOLDEN_REPLY) + "\n```\n"
        assert webhooks.parse_pebble_reply(raw) == GOLDEN_REPLY

    def test_optional_fields_are_omitted_when_absent_and_nulls_dropped(self):
        assert webhooks.parse_pebble_reply(json.dumps(MINIMAL_REPLY)) == MINIMAL_REPLY
        raw = json.dumps({"reply": "ok", "options": [], "memory_notes": None,
                          "search_query": None, "history_query": None})
        assert webhooks.parse_pebble_reply(raw) == {"reply": "ok", "options": []}

    def test_invalid_replies_are_rejected(self):
        bad = [
            "not json " + RAW_LEAK,
            "",
            "[]",
            '"text"',
            "null",
            "{}",
            json.dumps(reply_with(reply="")),
            json.dumps(reply_with(reply="   ")),
            json.dumps(reply_with(reply=5)),
            json.dumps(reply_with(options="none")),
            json.dumps(reply_with(options=[{"title": "t", "summary": "s", "remove_ids": []}])),
            json.dumps(reply_with(options=[option_with(summary="")])),
            json.dumps(reply_with(options=[option_with(remove_ids="w1")])),
            json.dumps(reply_with(options=[option_with(remove_ids=[1])])),
            json.dumps(reply_with(options=[option_with(remove_ids=[""])])),
            json.dumps(reply_with(options=[option_with(workouts="none")])),
            json.dumps(reply_with(options=[option_with(workouts=[{}])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(title="")])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(start="2026-12-22 17:00")])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(start="2026-13-40T25:00")])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(minutes="30")])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(minutes=30.0)])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(minutes=True)])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(minutes=0)])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(minutes=1441)])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(details=5)])])),
            json.dumps(reply_with(options=[option_with(extra_key=1)])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(extra_key=1)])])),
            json.dumps(reply_with(extra_key=True)),
            json.dumps(reply_with(memory_notes="one")),
            json.dumps(reply_with(memory_notes=["1", "2", "3", "4"])),
            json.dumps(reply_with(memory_notes=[""])),
            json.dumps(reply_with(search_query=5)),
            json.dumps(reply_with(search_query="")),
            json.dumps(reply_with(history_query=["x"])),
            json.dumps(reply_with(memory_notes=["sk-" + "a" * 24])),
            json.dumps(reply_with(search_query="Bearer " + "b" * 24)),
            '{"reply": "ok", "options": [], "memory_notes": [NaN]}',
            '{"reply": "ok", "options": [], "n": Infinity}',
            "[" * 2000 + "]" * 2000,
        ]
        for raw in bad:
            with self.subTest(raw=raw[:80]):
                with self.assertRaises(ValueError):
                    webhooks.parse_pebble_reply(raw)

    def test_reschedule_requires_exactly_one_workout_per_option(self):
        body = {"operation": "reschedule_selected_workout"}
        single = reply_with(options=[
            option_with(remove_ids=["w1"], workouts=[workout_with()]),
            option_with(title="Later", workouts=[workout_with(start="2026-12-23T17:00")]),
        ])
        assert webhooks.parse_pebble_reply(json.dumps(single), body) == single
        two = json.dumps(reply_with(options=[option_with(workouts=[
            workout_with(), workout_with(title="Second", start="2026-12-23T17:00")])]))
        with self.assertRaises(ValueError):
            webhooks.parse_pebble_reply(two, body)
        none = json.dumps(reply_with(options=[option_with(workouts=[])]))
        with self.assertRaises(ValueError):
            webhooks.parse_pebble_reply(none, body)
        assert webhooks.parse_pebble_reply(two, {"operation": "plan_week"}) is not None

    def test_messages_are_system_prompt_and_compact_json_body(self):
        messages = webhooks.pebble_messages("SYSTEM PROMPT", GOLDEN_REQUEST)
        assert messages == [
            {"role": "system", "content": "SYSTEM PROMPT"},
            {"role": "user", "content": json.dumps(
                GOLDEN_REQUEST, ensure_ascii=False, separators=(",", ":"))},
        ]
        assert json.loads(messages[1]["content"]) == GOLDEN_REQUEST


class PebbleHookCase(unittest.IsolatedAsyncioTestCase):
    """The app, its fake model and a signed-in admin; the briefing hook's tests use it too."""

    async def asyncSetUp(self):
        webhooks.reset_rate_limits()
        hive_prompts.invalidate()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="pebble-service", console_url="https://biflok.test",
            primary=Backend(url="http://model.test/v1", model="fixture"))
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.requests: list[dict] = []
        self.mode = "ok"
        self.model_content = json.dumps(GOLDEN_REPLY)
        self.model_client = httpx.AsyncClient(transport=httpx.MockTransport(self.model_handler))
        self.app.state.client = self.model_client
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test"))
        self.addAsyncCleanup(self.cleanup)
        self.addAsyncCleanup(self.model_client.aclose)

    def model_handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append({
            "url": str(request.url),
            "headers": dict(request.headers),
            "json": json.loads(request.content),
        })
        if self.mode == "fail":
            return httpx.Response(500, json={"error": {"message": "leak " + MODEL_SECRET}})
        if self.mode == "raise":
            raise httpx.ConnectError("leak " + MODEL_SECRET, request=request)
        return httpx.Response(200, json={"choices": [{
            "message": {"role": "assistant", "content": self.model_content},
            "finish_reason": "stop"}]})

    async def cleanup(self):
        self.app.dependency_overrides.clear()
        webhooks.reset_rate_limits()
        hive_prompts.invalidate()
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM settings WHERE key = :key"), {"key": webhooks.SETTINGS_KEY})
            await connection.execute(text(
                "DELETE FROM settings_revisions WHERE section = :section"),
                {"section": webhooks.SETTINGS_SECTION})
            await connection.execute(text(
                "DELETE FROM prompt_overrides WHERE key = :key"), {"key": PROMPT_KEY})

    def sign_in(self) -> None:
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": "hg10-admin", "role": "admin"}

    @staticmethod
    def headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}


@requires_database
class PebbleTrainerWebhookTests(PebbleHookCase):
    async def rotate(self) -> str:
        self.sign_in()
        response = await self.api.post("/admin/api/health/webhooks/pebble-trainer/rotate")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["path"], HOOK)
        return response.json()["token"]

    async def test_golden_request_returns_schema_valid_reply_and_model_call(self):
        token = await self.rotate()
        self.assertEqual(webhooks.PEBBLE_MAX_TOKENS, 1800)
        self.assertEqual(webhooks.PEBBLE_PROMPT_KEY, PROMPT_KEY)
        response = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(token))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), GOLDEN_REPLY)
        self.assertNotIn(token, response.text)
        self.assertEqual(len(self.requests), 1)
        call = self.requests[0]
        self.assertEqual(call["url"], "http://model.test/v1/chat/completions")
        payload = call["json"]
        self.assertEqual(payload["model"], "fixture")
        self.assertEqual(payload["max_tokens"], 1800)
        self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": False})
        self.assertIs(payload["stream"], False)
        self.assertNotIn("response_format", payload)
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["messages"][0],
                         {"role": "system", "content": HEALTH_ROUTINE_PEBBLE_TRAINER})
        self.assertEqual(payload["messages"][1], {
            "role": "user",
            "content": json.dumps(GOLDEN_REQUEST, ensure_ascii=False, separators=(",", ":")),
        })
        self.assertEqual(json.loads(payload["messages"][1]["content"]), GOLDEN_REQUEST)

        self.sign_in()
        listed = await self.api.get("/admin/api/health/webhooks")
        self.assertEqual(listed.status_code, 200, listed.text)
        hooks = {row["name"]: row for row in listed.json()["webhooks"]}
        self.assertEqual(hooks["pebble-trainer"]["path"], HOOK)
        self.assertEqual(hooks["pebble-trainer"]["methods"], ["POST"])
        self.assertTrue(hooks["pebble-trainer"]["configured"])
        self.assertNotIn(token, listed.text)

    async def test_prompt_registry_override_is_used(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO prompt_overrides (key, body, rev, updated_at) "
                "VALUES (:k, 'CUSTOM PEBBLE PROMPT', 1, now())"), {"k": PROMPT_KEY})
        hive_prompts.invalidate()
        token = await self.rotate()
        response = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(token))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.requests[0]["json"]["messages"][0],
                         {"role": "system", "content": "CUSTOM PEBBLE PROMPT"})

    async def test_auth_is_checked_before_body_and_errors_are_401(self):
        token = await self.rotate()
        wrong_auth = [
            {},
            {"Authorization": "Bearer wrong-token"},
            {"Authorization": f"Bearer {token}x"},
            {"Authorization": f"Bearer {token[:-1]}"},
            {"Authorization": f"Basic {token}"},
            {"Authorization": "Bearer "},
        ]
        for headers in wrong_auth:
            with self.subTest(headers=headers):
                refused = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=headers)
                self.assertEqual(refused.status_code, 401, refused.text)
                self.assertNotIn(token, refused.text)
        malformed = await self.api.post(
            HOOK, content=b"{not json", headers={"Content-Type": "application/json"})
        self.assertEqual(malformed.status_code, 401, malformed.text)
        self.assertEqual(self.requests, [])
        allowed = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(token))
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual(len(self.requests), 1)

    async def test_malformed_bodies_are_safe_4xx_without_model_call(self):
        token = await self.rotate()
        headers = {**self.headers(token), "Content-Type": "application/json"}
        too_large = b'{"x":"' + b"a" * webhooks.PEBBLE_MAX_BODY_BYTES + b'"}'
        cases = [
            (b"", 422),
            (b"{not json " + RAW_LEAK.encode(), 422),
            (b"[]", 422),
            (b'"text"', 422),
            (b"123", 422),
            (b'{"x": NaN}', 422),
            (b'{"x": "\\ud800"}', 422),
            (too_large, 413),
        ]
        for content, expected in cases:
            with self.subTest(content=content[:40]):
                webhooks.reset_rate_limits()
                response = await self.api.post(HOOK, content=content, headers=headers)
                self.assertEqual(response.status_code, expected, response.text)
                self.assertNotIn(RAW_LEAK, response.text)
        self.assertEqual(self.requests, [])

    async def test_model_failure_is_safe_5xx_without_leak(self):
        token = await self.rotate()
        for mode in ("fail", "raise"):
            with self.subTest(mode=mode):
                webhooks.reset_rate_limits()
                self.mode = mode
                with self.assertLogs("biflok.health.webhooks", level="WARNING") as logs:
                    failed = await self.api.post(
                        HOOK, json=GOLDEN_REQUEST, headers=self.headers(token))
                self.assertEqual(failed.status_code, 503, failed.text)
                self.assertNotIn(MODEL_SECRET, failed.text)
                self.assertNotIn(MODEL_SECRET, "\n".join(logs.output))
                self.assertNotIn(RAW_LEAK, failed.text)
        self.mode = "ok"
        webhooks.reset_rate_limits()
        self.app.state.client = None
        try:
            unconfigured = await self.api.post(
                HOOK, json=GOLDEN_REQUEST, headers=self.headers(token))
        finally:
            self.app.state.client = self.model_client
        self.assertEqual(unconfigured.status_code, 503, unconfigured.text)
        self.assertIn("not available", unconfigured.json()["detail"])

    async def test_invalid_model_output_is_422_without_leak(self):
        token = await self.rotate()
        bad_outputs = [
            "not json " + RAW_LEAK,
            "[]",
            json.dumps({"reply": "ok"}),
            json.dumps({"reply": "ok", "options": [{"title": "Only title"}]}),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(minutes="30")])])),
            json.dumps(reply_with(options=[option_with(workouts=[workout_with(start="2026-12-22T99:00")])])),
            json.dumps(reply_with(extra_key=RAW_LEAK)),
            json.dumps(reply_with(memory_notes=["1", "2", "3", "4"])),
            json.dumps(reply_with(memory_notes=["sk-" + "a" * 24])),
            json.dumps(reply_with(reply=RAW_LEAK + " Bearer " + "b" * 24)),
        ]
        for content in bad_outputs:
            with self.subTest(content=content[:60]):
                webhooks.reset_rate_limits()
                self.model_content = content
                with self.assertLogs("biflok.health.webhooks", level="WARNING") as logs:
                    response = await self.api.post(HOOK, json=GOLDEN_REQUEST,
                                                   headers=self.headers(token))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json(), {"detail": webhooks.PEBBLE_INVALID_REPLY})
                self.assertNotIn(RAW_LEAK, response.text)
                self.assertNotIn(RAW_LEAK, "\n".join(logs.output))
                self.assertNotIn("sk-", response.text)
                self.assertNotIn("sk-", "\n".join(logs.output))

    async def test_rotation_and_rate_limit(self):
        first = await self.rotate()
        webhooks.reset_rate_limits()
        ok = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(first))
        self.assertEqual(ok.status_code, 200, ok.text)
        second = await self.rotate()
        self.assertNotEqual(first, second)
        webhooks.reset_rate_limits()
        old = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(first))
        self.assertEqual(old.status_code, 401, old.text)
        fresh = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(second))
        self.assertEqual(fresh.status_code, 200, fresh.text)

        webhooks.reset_rate_limits()
        for _ in range(webhooks.RATE_LIMIT):
            allowed = await self.api.post(HOOK, json=GOLDEN_REQUEST,
                                          headers=self.headers(second))
            self.assertEqual(allowed.status_code, 200, allowed.text)
        limited = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(second))
        self.assertEqual(limited.status_code, 429, limited.text)
        self.assertNotIn(second, limited.text)
        wrong = await self.api.post(HOOK, json=GOLDEN_REQUEST,
                                    headers={"Authorization": "Bearer wrong-token"})
        self.assertEqual(wrong.status_code, 401, wrong.text)
        webhooks.reset_rate_limits()
        again = await self.api.post(HOOK, json=GOLDEN_REQUEST, headers=self.headers(second))
        self.assertEqual(again.status_code, 200, again.text)
