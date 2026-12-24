"""HB-24: health webhooks (/hooks/health/*, 06 §6.5) and admin token rotation."""
from __future__ import annotations

import asyncio
import os
import time
import unittest
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.health import principles, routines, store, webhooks
from biflok.settings_store import SecretBox

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
HOOKS = {"reshuffle", "cycle-refresh", "meal-autogen", "pebble-trainer", "pebble-briefing",
         "lifehub-chat", "lifehub-doctor", "lifehub-analysis", "lifehub-daily-insights",
         "lifehub-alert"}


@requires_database
class HealthWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        webhooks.reset_rate_limits()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", console_url="https://biflok.test",
            primary=Backend(url="http://model.test/v1", model="fixture"))
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.person = f"hb24-hook-{uuid4().hex[:8]}"
        self.subject = f"@hb24:{uuid4().hex[:8]}"
        self.handlers = {name: routines.handler_for(name) for name in ("dinner", "cycle")}
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(principles.BUILTIN_IDS)})]
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Webhook person', 'adult', 'UTC')"), {"k": self.person})
        await store.ensure_profile(self.engine, self.person)
        await store.set_connection(self.engine, self.person, healthhub_subject=self.subject)
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test"))
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        for task in list(getattr(self.app.state, "health_webhook_tasks", ())):
            task.cancel()
        tasks = list(getattr(self.app.state, "health_webhook_tasks", ()))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for name, function in self.handlers.items():
            if function is None:
                routines.unregister_handler(name)
            else:
                routines.register_handler(name, function)
        webhooks.reset_rate_limits()
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM settings WHERE key = :key"), {"key": webhooks.SETTINGS_KEY})
            await connection.execute(text(
                "DELETE FROM settings_revisions WHERE section = :section"),
                {"section": webhooks.SETTINGS_SECTION})
            await connection.execute(text(
                "DELETE FROM people WHERE key = :key"), {"key": self.person})
            if not self.had_stub:
                await connection.execute(text(
                    "DELETE FROM health_principles WHERE id = 'mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind = 'builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(principles.BUILTIN_IDS), "kept": self.had_builtins})

    def sign_in(self, role: str = "admin") -> None:
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": "hb24-admin", "role": role}

    async def rotate(self, name: str) -> str:
        self.sign_in()
        response = await self.api.post(f"/admin/api/health/webhooks/{name}/rotate")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    async def test_admin_lists_urls_and_rotates_token_once(self):
        self.sign_in()
        listed = await self.api.get("/admin/api/health/webhooks")
        self.assertEqual(listed.status_code, 200, listed.text)
        hooks = {row["name"]: row for row in listed.json()["webhooks"]}
        self.assertEqual(set(hooks), HOOKS)
        self.assertEqual(hooks["reshuffle"]["url"],
                         "https://biflok.test/hooks/health/reshuffle")
        self.assertEqual(hooks["reshuffle"]["methods"], ["PUT", "POST"])
        self.assertFalse(hooks["reshuffle"]["configured"])
        self.assertNotIn("token", listed.text.lower())

        rotated = await self.api.post("/admin/api/health/webhooks/reshuffle/rotate")
        self.assertEqual(rotated.status_code, 200, rotated.text)
        token = rotated.json()["token"]
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual(rotated.json()["url"], hooks["reshuffle"]["url"])
        again = await self.api.get("/admin/api/health/webhooks")
        self.assertTrue({r["name"]: r for r in again.json()["webhooks"]}["reshuffle"]["configured"])
        self.assertNotIn(token, again.text)
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text(
                "SELECT value::text FROM settings WHERE key = :key"),
                {"key": webhooks.SETTINGS_KEY})
        self.assertIn("rotated_at", stored)
        self.assertNotIn(token, stored)
        self.assertEqual((await self.api.post(
            "/admin/api/health/webhooks/nope/rotate")).status_code, 404)
        self.sign_in("viewer")
        self.assertEqual((await self.api.get("/admin/api/health/webhooks")).status_code, 403)
        self.assertEqual((await self.api.post(
            "/admin/api/health/webhooks/reshuffle/rotate")).status_code, 403)

    async def test_wrong_missing_token_is_401_and_lifehub_paths(self):
        token = await self.rotate("reshuffle")
        body = {"person": self.subject, "date": "2026-12-21", "meal": "dinner"}
        for headers in ({}, {"Authorization": "Bearer wrong-token"},
                        {"Authorization": f"Bearer {token}x"}):
            refused = await self.api.post("/hooks/health/reshuffle", json=body, headers=headers)
            self.assertEqual(refused.status_code, 401, refused.text)
            self.assertNotIn(token, refused.text)
        meal = await self.rotate("lifehub-chat")
        bad_input = await self.api.post(
            "/hooks/health/lifehub/chat", json={"chatInput": 5},
            headers={"Authorization": f"Bearer {meal}"})
        self.assertEqual(bad_input.status_code, 422)
        self.assertEqual((await self.api.post(
            "/hooks/health/lifehub/chat", json={},
            headers={"Authorization": "Bearer wrong"})).status_code, 401)
        self.assertEqual((await self.api.post(
            "/hooks/health/lifehub-chat", json={},
            headers={"Authorization": f"Bearer {meal}"})).status_code, 404)
        self.assertEqual((await self.api.post("/hooks/health/nope", json={})).status_code, 404)

    async def test_reshuffle_202_background_with_slot_and_validates_input(self):
        previous = routines.handler_for("dinner")
        routines.unregister_handler("dinner")
        self.addCleanup(lambda: previous and routines.register_handler("dinner", previous))
        token = await self.rotate("reshuffle")
        headers = {"Authorization": f"Bearer {token}"}
        body = {"person": self.subject, "date": "2026-12-21", "meal": "dinner",
                "feedback": "too heavy", "text": "pasta", "planned": "pasta", "agreed": True}
        unregistered = await self.api.post("/hooks/health/reshuffle", json=body, headers=headers)
        self.assertEqual(unregistered.status_code, 503, unregistered.text)

        calls, started, release = [], asyncio.Event(), asyncio.Event()

        async def stub(ctx):
            calls.append(ctx)
            started.set()
            await release.wait()
            return routines.RoutineResult("ok")

        routines.register_handler("dinner", stub)
        before = time.monotonic()
        accepted = await self.api.put("/hooks/health/reshuffle", json=body, headers=headers)
        elapsed = time.monotonic() - before
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(accepted.json()["status"], "accepted")
        slot = accepted.json()["slot"]
        self.assertRegex(slot, r"^2026-12-21@reshuffle:[0-9a-f-]{36}$")
        await asyncio.wait_for(started.wait(), 2)
        self.assertFalse(release.is_set())
        ctx = calls[0]
        self.assertEqual((ctx.person_key, ctx.routine.routine, ctx.slot),
                         (self.person, "dinner", slot))
        self.assertEqual(ctx.extra["meal"], "dinner")
        self.assertEqual(ctx.extra["feedback"], "too heavy")
        self.assertEqual(ctx.extra["trigger"], "reshuffle")
        self.assertEqual(ctx.extra["person"], self.subject)
        release.set()
        for _ in range(50):
            if not getattr(self.app.state, "health_webhook_tasks", set()):
                break
            await asyncio.sleep(0.02)
        self.assertFalse(getattr(self.app.state, "health_webhook_tasks", set()))
        self.assertNotIn(token, accepted.text)

        self.assertEqual((await self.api.post(
            "/hooks/health/reshuffle", headers=headers,
            json={**body, "person": "@nobody"})).status_code, 404)
        self.assertEqual((await self.api.post(
            "/hooks/health/reshuffle", headers=headers,
            json={**body, "date": "2026-13-45"})).status_code, 422)
        self.assertEqual((await self.api.post(
            "/hooks/health/reshuffle", headers=headers,
            json={**body, "meal": "brunch"})).status_code, 422)

    async def test_cycle_refresh_200_202_503_and_rate_limit_429(self):
        routines.unregister_handler("cycle")
        token = await self.rotate("cycle-refresh")
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual((await self.api.post(
            "/hooks/health/cycle-refresh", json={"trigger": "manual_refresh"},
            headers=headers)).status_code, 503)
        calls = []

        async def stub(ctx):
            calls.append(ctx)
            return routines.RoutineResult("ok")

        routines.register_handler("cycle", stub)
        done = await self.api.post("/hooks/health/cycle-refresh",
                                   json={"trigger": "manual_refresh", "person": self.subject},
                                   headers=headers)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json(), {"ok": True})
        self.assertEqual(calls[0].extra["trigger"], "manual_refresh")
        self.assertEqual(calls[0].person_key, self.person)

        webhooks.reset_rate_limits()
        for _ in range(6):
            allowed = await self.api.post(
                "/hooks/health/cycle-refresh",
                json={"trigger": "manual_refresh", "person": self.subject}, headers=headers)
            self.assertEqual(allowed.status_code, 200, allowed.text)
        limited = await self.api.post(
            "/hooks/health/cycle-refresh",
            json={"trigger": "manual_refresh", "person": self.subject}, headers=headers)
        self.assertEqual(limited.status_code, 429, limited.text)
        wrong = await self.api.post(
            "/hooks/health/cycle-refresh", json={"trigger": "manual_refresh"},
            headers={"Authorization": "Bearer wrong-token"})
        self.assertEqual(wrong.status_code, 401, wrong.text)

        webhooks.reset_rate_limits()
        gate = asyncio.Event()

        async def slow(ctx):
            await gate.wait()
            return routines.RoutineResult("ok")

        routines.register_handler("cycle", slow)
        original = webhooks.CYCLE_WAIT_SECONDS
        webhooks.CYCLE_WAIT_SECONDS = 0.02
        try:
            accepted = await self.api.post(
                "/hooks/health/cycle-refresh",
                json={"trigger": "manual_refresh", "person": self.subject}, headers=headers)
        finally:
            webhooks.CYCLE_WAIT_SECONDS = original
            gate.set()
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(accepted.json(), {"ok": False})
        for _ in range(50):
            if not getattr(self.app.state, "health_webhook_tasks", set()):
                break
            await asyncio.sleep(0.02)
        self.assertFalse(getattr(self.app.state, "health_webhook_tasks", set()))
        self.assertNotIn(token, limited.text)
