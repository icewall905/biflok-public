"""HB-24: the agent API health log routes (06 §6.3), scoped to the token person."""
from __future__ import annotations

import os
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import api_tokens, db
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.health import models, store
from biflok.health.principles import BUILTIN_IDS
from biflok.settings_store import SecretBox

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
AGENT = "/agent/api"
TOKEN = "health-agent-fixture-token-0123456789"
SECRET = "hh-secret-token-never-shown"


@requires_database
class HealthAgentApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", agent_token=TOKEN,
            primary=Backend(url="http://model.test/v1", model="fixture"))
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.person = f"hb24-api-{uuid4().hex[:8]}"
        self.other = f"hb24-api-{uuid4().hex[:8]}"
        suffix = uuid4().hex[:8]
        self.admin = f"hb24-admin-{suffix}"
        self.viewer = f"hb24-viewer-{suffix}"
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:k, 'API', 'adult')"),
                    {"k": key})
            for username, role in ((self.admin, "admin"), (self.viewer, "viewer")):
                await connection.execute(text(
                    "INSERT INTO local_users (username, role, password_hash) "
                    "VALUES (:u, :r, 'not-a-real-hash')"), {"u": username, "r": role})
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:p, 'console_user', :u, 'verified')"),
                {"p": self.person, "u": self.viewer})
            await connection.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST('{\"url\": \"https://health.example\"}' AS jsonb), :s)"),
                {"p": self.person, "s": self.box.encrypt(SECRET)})
        for key, subject in ((self.person, "@hb24:test"), (self.other, "@hb24-other:test")):
            await store.ensure_profile(self.engine, key)
            await store.set_connection(self.engine, key, healthhub_subject=subject)
        self.runs = {}
        for key, status, reason, trace, age in (
            (self.person, "failed", "HealthHub unavailable", 77, 0),
            (self.person, "ok", None, 78, 1),
            (self.person, "failed", "old failure", 79, 72),
            (self.other, "failed", "other failure", 80, 0),
        ):
            routine = next(r for r in await store.list_routines(self.engine, key)
                           if r.routine == "evening")
            slot = f"2026-12-21@{status}:{uuid4().hex[:8]}"
            run_id = await store.claim_slot(self.engine, routine.id, slot)
            await store.finish_run(self.engine, run_id, status, reason=reason,
                                   trace_id=trace, now=datetime.now(UTC) - timedelta(hours=age))
            if age:
                async with self.engine.begin() as connection:
                    await connection.execute(text(
                        "UPDATE health_routine_runs SET started_at = started_at - make_interval(hours => :h) "
                        "WHERE id = :id"), {"h": age, "id": run_id})
            self.runs[(key, status, trace)] = run_id
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE health_routines SET last_error = 'HealthHub 503', last_status = 'failed', "
                "failures = 1, last_run_at = now() WHERE person_key = :p AND routine = 'evening'"),
                {"p": self.person})
            await connection.execute(text(
                "UPDATE health_routines SET last_error = 'Other HealthHub error', last_status = 'failed', "
                "failures = 2, last_run_at = now() WHERE person_key = :p AND routine = 'evening'"),
                {"p": self.other})
        self.limited = (await api_tokens.create(
            self.engine, name=f"HB-24 limited {suffix}", scope="limited",
            person_key=self.person, created_by=self.viewer))["token"]
        self.full = (await api_tokens.create(
            self.engine, name=f"HB-24 full {suffix}", scope="full",
            person_key=None, created_by=self.admin))["token"]
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test"))
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            keys = [self.person, self.other]
            await connection.execute(text(
                "DELETE FROM api_tokens WHERE name LIKE 'HB-24 %'"))
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"), {"k": keys})
            await connection.execute(text(
                "DELETE FROM local_users WHERE username = ANY(CAST(:u AS text[]))"),
                {"u": [self.admin, self.viewer]})
            if not self.had_stub:
                await connection.execute(text(
                    "DELETE FROM health_principles WHERE id = 'mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind = 'builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})

    def auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    async def test_routines_scoped_to_token_person_and_fields(self):
        limited = await self.api.get(f"{AGENT}/health/routines?limit=100",
                                     headers=self.auth(self.limited))
        self.assertEqual(limited.status_code, 200, limited.text)
        body = limited.json()
        self.assertEqual({run["person_key"] for run in body["runs"]}, {self.person})
        self.assertEqual(len(body["runs"]), 3)
        failed = next(r for r in body["runs"] if r["trace_id"] == 77)
        self.assertEqual((failed["routine"], failed["status"], failed["reason"]),
                         ("evening", "failed", "HealthHub unavailable"))
        self.assertNotIn(SECRET, limited.text)
        full = await self.api.get(f"{AGENT}/health/routines?limit=100", headers=self.auth(self.full))
        self.assertLessEqual({self.person, self.other}, {r["person_key"] for r in full.json()["runs"]})
        recent = await self.api.get(f"{AGENT}/health/routines?since_hours=24",
                                    headers=self.auth(self.full))
        self.assertTrue(all(r["trace_id"] != 79 for r in recent.json()["runs"]))
        text_body = await self.api.get(f"{AGENT}/health/routines?format=text",
                                       headers=self.auth(self.limited))
        self.assertIn("health routines", text_body.text)
        bad = await self.api.get(f"{AGENT}/health/routines", headers=self.auth("wrong-token"))
        self.assertEqual(bad.status_code, 401)
        index = await self.api.get(AGENT, headers=self.auth(self.limited))
        paths = {route["path"] for route in index.json()["routes"]}
        self.assertTrue({f"{AGENT}/health/routines", f"{AGENT}/health/errors",
                         f"{AGENT}/health/profiles"} <= paths)

    async def test_errors_failed_runs_and_routine_last_error(self):
        limited = await self.api.get(f"{AGENT}/health/errors?since_hours=24&limit=50",
                                     headers=self.auth(self.limited))
        self.assertEqual(limited.status_code, 200, limited.text)
        body = limited.json()
        self.assertEqual({r["person_key"] for r in body["failed_runs"]}, {self.person})
        self.assertEqual([r["trace_id"] for r in body["failed_runs"]], [77])
        self.assertEqual(body["failed_runs"][0]["reason"], "HealthHub unavailable")
        self.assertEqual([(e["person_key"], e["last_error"]) for e in body["healthhub_errors"]],
                         [(self.person, "HealthHub 503")])
        self.assertNotIn(SECRET, limited.text)
        full = await self.api.get(f"{AGENT}/health/errors?since_hours=24",
                                  headers=self.auth(self.full))
        self.assertLessEqual({self.person, self.other},
                             {r["person_key"] for r in full.json()["failed_runs"]})
        self.assertLessEqual({self.person, self.other},
                             {e["person_key"] for e in full.json()["healthhub_errors"]})
        old = await self.api.get(f"{AGENT}/health/errors?since_hours=96",
                                 headers=self.auth(self.limited))
        self.assertIn(79, [r["trace_id"] for r in old.json()["failed_runs"]])
        text_body = await self.api.get(f"{AGENT}/health/errors?format=text",
                                       headers=self.auth(self.full))
        self.assertIn("HealthHub errors", text_body.text)

    async def test_profiles_connection_status_no_secrets_and_scope(self):
        limited = await self.api.get(f"{AGENT}/health/profiles",
                                     headers=self.auth(self.limited))
        self.assertEqual(limited.status_code, 200, limited.text)
        profiles = limited.json()["profiles"]
        self.assertEqual([p["person_key"] for p in profiles], [self.person])
        row = profiles[0]
        self.assertTrue(row["healthhub_connected"])
        self.assertFalse(row["lifehub_connected"])
        self.assertEqual(row["healthhub_subject"], "@hb24:test")
        for forbidden in (SECRET, "secret", "notes"):
            self.assertNotIn(forbidden, limited.text)
        full = await self.api.get(f"{AGENT}/health/profiles", headers=self.auth(self.full))
        self.assertLessEqual({self.person, self.other},
                             {p["person_key"] for p in full.json()["profiles"]})
        self.assertNotIn(SECRET, full.text)


if __name__ == "__main__":
    unittest.main()
