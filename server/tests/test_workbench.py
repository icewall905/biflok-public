"""Operational workbench checks against an isolated PostgreSQL instance."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from sqlalchemy import text

from biflok.api import create_app
from biflok.bridge import EntityState
from biflok.config import Backend, Settings
from biflok.memory import Curator, MemoryStore, NewMemory
from disposable import console_admin
from migration_head import migration_head


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires disposable PostgreSQL")
class WorkbenchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        login = await self.enterAsyncContext(console_admin())
        self.app = create_app(Settings(
            api_key="fixture", primary=Backend(url="http://fixture.test/v1", model="fixture"), secure_cookie=False,
        ))
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://fixture.test",
        ))
        self.owner = login["username"]
        self.base = "/admin/api/workbench"
        response = await self.client.get(self.base + "/status")
        self.assertEqual(response.status_code, 401)
        reply = await self.client.post("/admin/api/login", json=login)
        self.assertEqual(reply.status_code, 200)

    async def get(self, resource, **params):
        response = await self.client.get(self.base + resource, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_trace_filters_detail_and_csv(self):
        turn = uuid4()
        async with self.app.state.db.begin() as conn:
            ident = await conn.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans)
                VALUES (:turn, 'stream', 'model_error', 400, 1, '[]'::jsonb) RETURNING id
            """), {"turn": turn})
        result = await self.get("/traces", source="stream", outcome="failed", min_ms=399, turn_id=str(turn))
        self.assertEqual([row["id"] for row in result], [ident])
        self.assertEqual(await self.get("/traces", turn_id=str(turn), min_ms=401), [])
        self.assertEqual(await self.get("/traces", turn_id=str(turn), before=ident), [])
        self.assertEqual(await self.get("/traces", turn_id=str(turn), until="2000-01-01T00:00:00Z"), [])
        self.assertEqual((await self.get(f"/traces/{ident}"))["turn_id"], str(turn))
        response = await self.client.get(self.base + "/traces.csv", params={"turn_id": str(turn)})
        self.assertEqual(response.status_code, 200)
        self.assertIn(str(turn), response.text)
        self.assertNotIn("spans", response.text)

    async def test_memory_search_edit_history_and_recovery(self):
        person = "person:fixture-" + uuid4().hex
        saved = await self.client.post("/admin/api/memories", params={"person": person}, json={
            "content": "Orchid care", "category": "fact", "importance": .7,
        })
        self.assertEqual(saved.status_code, 201)
        row = saved.json()
        ident = row["id"]
        self.assertEqual((await self.get("/memories", person=person, search="ORCHID", category="fact", importance=.6))[0]["id"], ident)
        self.assertEqual(await self.get("/memories", person=person, importance=.9), [])
        payload = {"content": "Water the orchid", "category": "routine", "importance": .9, "expected_updated_at": row["updated_at"]}
        edited = await self.client.put(self.base + f"/memories/{ident}", params={"person": person}, json=payload)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["category"], "routine")
        stale = await self.client.put(self.base + f"/memories/{ident}", params={"person": person}, json=payload)
        self.assertEqual(stale.status_code, 409)
        events = await self.get(f"/memories/{ident}/events", person=person)
        self.assertEqual(events[0]["detail"]["action"], "edit")
        self.assertEqual(await self.get(f"/memories/{ident}/events", person="another-person"), [])
        self.assertEqual((await self.client.delete(f"/admin/api/memories/{ident}", params={"person": person})).status_code, 200)
        self.assertEqual(await self.get("/memories", person=person), [])
        trash = (await self.get("/memories", person=person, forgotten="true"))[0]
        self.assertIn(person, {row["person"] for row in await self.get("/memory-people")})
        restored = await self.client.post(self.base + f"/memories/{ident}/restore", params={"person": person},
                                          json={"expected_updated_at": trash["updated_at"]})
        self.assertEqual(restored.status_code, 200)
        self.assertIsNone(restored.json()["deleted_at"])

    async def test_curation_skips_a_duplicate_whose_keeper_changed_after_planning(self):
        person = "fixture-" + uuid4().hex
        store = MemoryStore(self.app.state.db)
        candidate = await store.remember(NewMemory(category="fact", content="Fixture", importance=.1), person=person)
        keeper = await store.remember(NewMemory(category="fact", content="Fixture", importance=.8), person=person)
        curator = Curator(store)
        plan = await curator.plan(person)
        self.assertEqual([entry.memory_id for entry in plan], [candidate.id])
        edited = await self.client.put(self.base + f"/memories/{keeper.id}", params={"person": person}, json={
            "content": "Updated fixture", "category": "fact", "importance": .8,
            "expected_updated_at": keeper.updated_at.isoformat(),
        })
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(await curator.apply_decisions(plan), 0)
        self.assertEqual(len(await store.live(person)), 2)

    async def test_queue_filters_csv_and_owner_scoped_bulk_cancel(self):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        result = await self.client.post("/admin/api/jobs", json={
            "kind": "timer", "message": "=fixture", "due_at": future.isoformat(), "idempotency_key": str(uuid4()),
        })
        self.assertEqual(result.status_code, 201)
        ident = result.json()["id"]
        self.assertIn(ident, {row["id"] for row in await self.get("/jobs", scope="upcoming", kind="timer",
            due_from=(future - timedelta(hours=1)).isoformat())})
        self.assertNotIn(ident, {row["id"] for row in await self.get("/jobs", scope="overdue")})
        self.assertNotIn(ident, {row["id"] for row in await self.get("/jobs", notify="uncertain")})
        exported = await self.client.get(self.base + "/jobs.csv", params={"scope": "upcoming"})
        self.assertIn("'=fixture", exported.text)
        missing = 2**63 - 1
        preview = await self.client.post(self.base + "/jobs/cancel", json={"ids": [ident, missing]})
        self.assertEqual(preview.json(), {"selected": [ident], "unavailable": [missing], "preview": True})
        cancelled = await self.client.post(self.base + "/jobs/cancel?preview=false", json={"ids": [ident]})
        self.assertEqual(cancelled.json()["selected"], [ident])
        repeat = await self.client.post(self.base + "/jobs/cancel?preview=false", json={"ids": [ident]})
        self.assertEqual(repeat.json()["unavailable"], [ident])
        self.assertIn("p95_seconds", await self.get("/jobs/delivery"))

    async def test_bridge_reads_local_snapshot_only(self):
        cache = self.app.state.bridge
        cache.snapshots["fixture"] = (object(), {
            "light.desk": EntityState(state="on", area_id="office"),
            "sensor.window": EntityState(state="closed", area_id="hall"),
        })
        self.assertEqual((await self.get("/bridges"))["bridges"], {"fixture": 2})
        snapshot = await self.get("/bridges/fixture", domain="light", area="office", search="DESK")
        self.assertEqual(snapshot["entities"], [{"id": "light.desk", "state": "on", "area_id": "office"}])
        self.assertEqual(snapshot["areas"], ["hall", "office"])
        self.assertEqual((await self.client.get(self.base + "/bridges/missing")).status_code, 404)

    async def test_analytics_and_redacted_diagnostics(self):
        async with self.app.state.db.begin() as conn:
            await conn.execute(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans)
                VALUES (:turn, 'stream', 'ok', 180, 1, CAST(:spans AS jsonb))
            """), {"turn": uuid4(), "spans": '[{"stage":"first_token","duration_ms":60},{"stage":"model.fallback.1"}]'})
        report = await self.get("/analytics", days=1)
        self.assertGreaterEqual(report["summary"]["first_token_samples"], 1)
        self.assertGreaterEqual(report["summary"]["fallback_turns"], 1)
        self.assertGreaterEqual(report["summary"]["p99_ms"], 1)
        self.assertTrue(report["days"])
        self.assertIn("stream", {row["source"] for row in report["sources"]})
        status = await self.get("/status")
        self.assertEqual(status["schema"], [migration_head()])
        self.assertFalse(status["tool_loop_enabled"])
        self.assertNotIn("api_key", status)

    async def test_route_draft_and_policy_fixture_evaluation(self):
        saved = (await self.client.get("/admin/api/routing/revision")).json()
        draft = saved["definition"]
        draft["capabilities"]["weather"]["expert"] = "home"
        response = await self.client.post(self.base + "/evaluate/routes", json={
            "draft": draft, "cases": [{"turn": {"text": "What is the weather tomorrow?"}, "expert": "research"}],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["regressions"], 1)
        self.assertNotIn("weather tomorrow", response.text)
        report = await self.client.post(self.base + "/evaluate/policy", json={
            "cases": [{"utterance": "Turn off the light", "role": "adult", "allow_writes": False}],
        })
        self.assertEqual(report.status_code, 200)
        self.assertEqual((report.json()["writes"], report.json()["outcomes"]), (0, {"denied": 1}))
