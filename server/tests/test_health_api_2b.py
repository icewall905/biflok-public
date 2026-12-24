"""HB-23b console facts and goals (06 §6.2): CRUD, confirm, partner read-only, progress."""
from __future__ import annotations

import json
import os
import unittest
from contextlib import asynccontextmanager
from datetime import date, timedelta
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import models, store
from biflok.health.principles import BUILTIN_IDS
from biflok.settings_store import SecretBox
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BASE = "/admin/api/health"
TOKEN = "healthhub-fixture-token"
SECRET = "sk-" + "a" * 24
UNIT_SECRET = "api_key=abcdef"


def raw_json(payload: dict) -> dict:
    return {"content": json.dumps(payload), "headers": {"Content-Type": "application/json"}}


def day(offset: int) -> date:
    return date.today() + timedelta(days=offset)


@requires_database
class FactsGoalsApiCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="health-facts-goals-fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"))
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.fake = FakeHealthHub()
        self.app.state.health_transport = httpx.MockTransport(self.fake.handler)
        self.person, self.other = (f"hb23b-{uuid4().hex[:8]}" for _ in range(2))
        self.users = [f"hb23b-u-{uuid4().hex[:8]}" for _ in range(3)]
        async with self.engine.begin() as c:
            for key in (self.person, self.other):
                await c.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, 'Facts goals fixture', 'adult', 'Europe/Copenhagen')"), {"k": key})
            for key, username in ((self.person, self.users[0]), (self.other, self.users[1]),
                                  (self.person, self.users[2])):
                await c.execute(text("INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:k, 'console_user', :u, 'verified')"), {"k": key, "u": username})
            self.had_builtins = [row[0] for row in await c.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as c:
            await c.execute(text("DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"),
                            {"k": [self.person, self.other]})
            await c.execute(text("DELETE FROM health_principles WHERE kind = 'builtin' AND "
                "id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})
        self.app.dependency_overrides.clear()

    @asynccontextmanager
    async def signed(self, username=None, role="viewer"):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": username or self.users[0], "role": role}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            yield api

    async def add_account(self, person=None):
        async with self.engine.begin() as c:
            await c.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'Test', CAST(:cfg AS jsonb), :s)"),
                {"p": person or self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "s": self.box.encrypt(TOKEN)})

    async def link_partner(self):
        for key, partner in ((self.person, self.other), (self.other, self.person)):
            profile = await store.ensure_profile(self.engine, key)
            await store.update_profile(self.engine, key, models.ProfileUpdate(
                version=profile.version, partner_person_key=partner))

    async def test_facts_crud_partner_readonly_confirm_and_scope(self):
        await self.link_partner()
        async with self.signed() as api:
            made = await api.post(f"{BASE}/facts", json={
                "kind": "lab_result", "title": "Vitamin D", "detail": "low", "value_num": 42.5,
                "unit": "nmol/L", "observed_on": "2026-01-02", "severity": "low"})
            assert made.status_code == 200, made.text
            fact = made.json(); fid = fact["id"]
            assert fact["source"] == "user" and fact["confirmed_at"] and fact["version"] == 1
            assert fid in {f["id"] for f in (await api.get(f"{BASE}/facts")).json()}
            shared = await store.create_fact(self.engine, self.person, models.FactCreate(
                kind="allergy", title="Penicillin", visibility="partner"))
            proposal = await store.create_fact(self.engine, self.person, models.FactCreate(
                kind="note", title="Hale proposal", visibility="partner"), source="hale")
            other_own = await store.create_fact(self.engine, self.other, models.FactCreate(
                kind="note", title="Partner own"))
            owner = await api.get(f"{BASE}/facts")
            assert {fid, shared.id, proposal.id} <= {f["id"] for f in owner.json()}
            assert next(f for f in owner.json() if f["id"] == proposal.id)["confirmed_at"] is None
            updated = await api.put(f"{BASE}/facts/{fid}", json={
                "version": 1, "value_num": None, "unit": None, "severity": None,
                "observed_on": None, "detail": "cleared"})
            assert updated.status_code == 200, updated.text
            assert updated.json()["version"] == 2 and updated.json()["value_num"] is None
            assert updated.json()["unit"] is None and updated.json()["detail"] == "cleared"
            stale = await api.put(f"{BASE}/facts/{fid}", json={"version": 1, "detail": "stale"})
            assert stale.status_code == 409 and stale.json()["current"]["version"] == 2
            assert stale.json()["current"]["detail"] == "cleared"
            for bad in ({"version": 2, "title": None}, {"version": 2, "detail": None},
                        {"version": 2, "visibility": None}, {"version": 2, "kind": "allergy"}):
                assert (await api.put(f"{BASE}/facts/{fid}", json=bad)).status_code == 422, bad
            assert (await api.get(f"{BASE}/facts", params={"person": self.other})).status_code == 403
            assert (await api.put(f"{BASE}/facts/{other_own.id}",
                                  json={"version": 1, "title": "x"})).status_code == 404
            assert (await api.delete(f"{BASE}/facts/{other_own.id}")).status_code == 404
            assert (await api.put(f"{BASE}/facts/999999999",
                                  json={"version": 1, "title": "x"})).status_code == 404
            again = await api.post(f"{BASE}/facts/{fid}/confirm")
            assert again.status_code == 200 and again.json()["version"] == 2
            assert TOKEN not in owner.text
        async with self.signed(self.users[1]) as api:
            partner = await api.get(f"{BASE}/facts")
            assert {f["id"] for f in partner.json()} == {other_own.id, shared.id}
            for resp in (
                await api.put(f"{BASE}/facts/{shared.id}", json={"version": 1, "title": "Hijack"}),
                await api.delete(f"{BASE}/facts/{shared.id}"),
                await api.post(f"{BASE}/facts/{shared.id}/confirm"),
            ):
                assert resp.status_code == 403 and "read-only" in resp.text
                assert TOKEN not in resp.text
            assert (await api.put(f"{BASE}/facts/{proposal.id}",
                                  json={"version": 1, "title": "x"})).status_code == 404
            assert (await api.delete(f"{BASE}/facts/{proposal.id}")).status_code == 404
            assert (await api.put(f"{BASE}/facts/{fid}",
                                  json={"version": 2, "title": "x"})).status_code == 404
        async with self.signed() as api:
            before = proposal.version
            confirmed = await api.post(f"{BASE}/facts/{proposal.id}/confirm")
            assert confirmed.status_code == 200, confirmed.text
            row = confirmed.json()
            assert row["confirmed_at"] and row["version"] == before + 1 and row["source"] == "hale"
            repeat = await api.post(f"{BASE}/facts/{proposal.id}/confirm")
            assert repeat.status_code == 200 and repeat.json()["version"] == before + 1
            deleted = await api.delete(f"{BASE}/facts/{fid}")
            assert deleted.status_code == 200 and deleted.json() == {"deleted": fid}
            assert (await api.delete(f"{BASE}/facts/{fid}")).status_code == 404
            assert fid not in {f["id"] for f in (await api.get(f"{BASE}/facts")).json()}
        async with self.signed(self.users[1]) as api:
            assert proposal.id in {f["id"] for f in (await api.get(f"{BASE}/facts")).json()}
        async with self.signed(self.users[2], "admin") as api:
            admin = await api.get(f"{BASE}/facts", params={"person": self.other})
            assert admin.status_code == 200
            assert other_own.id in {f["id"] for f in admin.json()}

    async def test_facts_validation_secrets_finite_and_dates(self):
        async with self.signed() as api:
            for body in (
                {"kind": "note", "title": "x " + SECRET},
                {"kind": "note", "title": "ok", "detail": "secret " + SECRET},
                {"kind": "note", "title": "ok", "unit": UNIT_SECRET},
                {"kind": "note", "title": "   "},
                {"kind": "note", "title": "ok", "observed_on": "2026-02-02",
                 "valid_until": "2026-02-01"},
                {"kind": "note", "title": "ok", "severity": "critical"},
                {"kind": "note", "title": "ok", "visibility": "household"},
                {"kind": "note", "title": "ok", "observed_on": "not-a-date"},
                {"kind": "bogus", "title": "ok"},
            ):
                refused = await api.post(f"{BASE}/facts", json=body)
                assert refused.status_code == 422, (body, refused.text)
                assert SECRET not in refused.text and UNIT_SECRET not in refused.text
            for bad in (float("nan"), float("inf"), -float("inf")):
                refused = await api.post(f"{BASE}/facts", **raw_json(
                    {"kind": "lab_result", "title": "Value", "value_num": bad}))
                assert refused.status_code == 422 and "finite" in refused.text
            assert (await api.get(f"{BASE}/facts")).json() == []
            made = await api.post(f"{BASE}/facts", json={
                "kind": "note", "title": "Editable", "value_num": 1.5})
            fid = made.json()["id"]
            for body in ({"version": 1, "title": "x " + SECRET},
                         {"version": 1, "detail": SECRET},
                         {"version": 1, "unit": UNIT_SECRET}):
                refused = await api.put(f"{BASE}/facts/{fid}", json=body)
                assert refused.status_code == 422
                assert SECRET not in refused.text and UNIT_SECRET not in refused.text
            for bad in (float("nan"), float("inf")):
                refused = await api.put(f"{BASE}/facts/{fid}", **raw_json(
                    {"version": 1, "value_num": bad}))
                assert refused.status_code == 422 and "finite" in refused.text
            refused = await api.put(f"{BASE}/facts/{fid}", json={
                "version": 1, "observed_on": "2021-01-01", "valid_until": "2020-01-01"})
            assert refused.status_code == 422
            rows = (await api.get(f"{BASE}/facts")).json()
            assert rows[0]["title"] == "Editable" and rows[0]["version"] == 1

    async def test_goals_crud_validation_conflict_and_scope(self):
        await self.add_account()
        d0, d1 = day(-5), day(5)
        async with self.signed() as api:
            made = await api.post(f"{BASE}/goals", json={
                "metric": "protein_g_avg", "title": "Protein", "start_value": 5,
                "target_value": 13, "start_on": str(d0), "target_on": str(d1)})
            assert made.status_code == 200, made.text
            goal = made.json(); gid = goal["id"]
            assert goal["status"] == "active" and goal["version"] == 1
            assert goal["progress_pct"] == 50.0 and goal["current_value"] == 9.0
            for body in (
                {"metric": "custom", "title": "Bad dates", "start_on": str(d1),
                 "target_on": str(d0)},
                {"metric": "custom", "title": "   ", "start_on": str(d0), "target_on": str(d1)},
                {"metric": "custom", "title": "Secret " + SECRET, "start_on": str(d0),
                 "target_on": str(d1)},
                {"metric": "bogus", "title": "x", "start_on": str(d0), "target_on": str(d1)},
                {"metric": "custom", "title": "x", "start_on": str(d0), "target_on": str(d1),
                 "bogus": 1},
            ):
                refused = await api.post(f"{BASE}/goals", json=body)
                assert refused.status_code == 422, (body, refused.text)
                assert SECRET not in refused.text
            for bad in (float("nan"), float("inf"), -float("inf")):
                refused = await api.post(f"{BASE}/goals", **raw_json({
                    "metric": "custom", "title": "N", "start_value": bad,
                    "start_on": str(d0), "target_on": str(d1)}))
                assert refused.status_code == 422 and "finite" in refused.text
            met = await api.put(f"{BASE}/goals/{gid}", json={
                "version": 1, "status": "met", "target_value": None})
            assert met.status_code == 200, met.text
            row = met.json()
            assert row["version"] == 2 and row["status"] == "met"
            assert row["progress_pct"] == 100.0 and row["target_value"] is None
            stale = await api.put(f"{BASE}/goals/{gid}", json={"version": 1, "status": "active"})
            assert stale.status_code == 409
            assert stale.json()["current"]["version"] == 2
            assert stale.json()["current"]["progress_pct"] == 100.0
            for bad in ({"version": 2, "title": None}, {"version": 2, "status": None},
                        {"version": 2, "start_on": None}, {"version": 2, "target_on": None},
                        {"version": 2, "metric": "custom"}, {"version": 2, "title": "   "}):
                assert (await api.put(f"{BASE}/goals/{gid}", json=bad)).status_code == 422, bad
            refused = await api.put(f"{BASE}/goals/{gid}",
                                    json={"version": 2, "title": "Secret " + SECRET})
            assert refused.status_code == 422 and SECRET not in refused.text
            refused = await api.put(f"{BASE}/goals/{gid}", **raw_json(
                {"version": 2, "start_value": float("nan")}))
            assert refused.status_code == 422 and "finite" in refused.text
            assert (await api.put(f"{BASE}/goals/{gid}",
                                  json={"version": 2, "target_on": str(day(-10))})).status_code == 422
            other_goal = await store.create_goal(self.engine, self.other, models.GoalCreate(
                metric="custom", title="Theirs", start_on=d0, target_on=d1))
            assert (await api.put(f"{BASE}/goals/{other_goal.id}",
                                  json={"version": 1, "title": "Mine"})).status_code == 404
            assert (await api.delete(f"{BASE}/goals/{other_goal.id}")).status_code == 404
            assert (await api.get(f"{BASE}/goals",
                                  params={"person": self.other})).status_code == 403
            assert gid in {g["id"] for g in (await api.get(f"{BASE}/goals")).json()}
            deleted = await api.delete(f"{BASE}/goals/{gid}")
            assert deleted.status_code == 200 and deleted.json() == {"deleted": gid}
            assert (await api.delete(f"{BASE}/goals/{gid}")).status_code == 404
            assert gid not in {g["id"] for g in (await api.get(f"{BASE}/goals")).json()}
        async with self.signed(self.users[2], "admin") as api:
            listed = await api.get(f"{BASE}/goals", params={"person": self.other})
            assert listed.status_code == 200
            assert other_goal.id in {g["id"] for g in listed.json()}
            edited = await api.put(f"{BASE}/goals/{other_goal.id}",
                params={"person": self.other}, json={"version": 1, "title": "Admin edit"})
            assert edited.status_code == 200 and edited.json()["title"] == "Admin edit"

    async def test_goals_progress_directions_metrics_fallback_and_status(self):
        await self.add_account()
        today = date.today()
        past, future = today - timedelta(days=5), today + timedelta(days=5)
        specs = [
            ("weight_kg", None, None, 8.3, 67.5),
            ("weight_kg", 67, 68, 50.0, 67.5),
            ("weight_kg", 68, 62, 8.3, 67.5),
            ("weight_kg", 60, 70, 75.0, 67.5),
            ("weight_kg", 70, 60, 25.0, 67.5),
            ("protein_g_avg", 5, 8, 100.0, 9.0),
            ("protein_g_avg", 10, 12, 0.0, 9.0),
            ("fiber_g_avg", 5, 10, 51.0, 7.55),
            ("sleep_score_avg", 70, 90, 50.0, 80.0),
            ("sessions_per_week", 0, 2, 50.0, 1.0),
            ("bp_systolic_avg", 100, 120, 50.0, None),
            ("steps_avg", 1000, 3000, 50.0, None),
            ("custom", None, None, 50.0, None),
        ]
        async with self.signed() as api:
            entries = {}
            for metric, start, target, pct, current in specs:
                body = {"metric": metric, "title": f"{metric}-{start}-{target}",
                        "start_on": str(past), "target_on": str(future)}
                if start is not None:
                    body["start_value"] = start
                if target is not None:
                    body["target_value"] = target
                made = await api.post(f"{BASE}/goals", json=body)
                assert made.status_code == 200, (body, made.text)
                entry = made.json()
                assert entry["progress_pct"] == pct, (metric, start, target, entry)
                assert entry["current_value"] == current, (metric, start, target, entry)
                entries[(metric, start, target)] = entry
            profile_goal = entries[("weight_kg", None, None)]
            assert profile_goal["start_value"] == 68.0 and profile_goal["target_value"] == 62.0
            stored = next(g for g in await store.list_goals(self.engine, self.person)
                          if g.id == profile_goal["id"])
            assert stored.start_value is None and stored.target_value is None
            met = await api.put(f"{BASE}/goals/{profile_goal['id']}",
                                json={"version": 1, "status": "met"})
            assert met.status_code == 200 and met.json()["progress_pct"] == 100.0
            losing = entries[("weight_kg", 68, 62)]
            dropped = await api.put(f"{BASE}/goals/{losing['id']}",
                                    json={"version": 1, "status": "dropped"})
            assert dropped.status_code == 200 and dropped.json()["progress_pct"] == 8.3
            self.fake.calls.clear()
            listed = (await api.get(f"{BASE}/goals")).json()
            assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 1
            assert len(listed) == len(specs) and all("progress_pct" in g for g in listed)
            for title, start_on, target_on, expected in (
                ("past", today + timedelta(days=2), today + timedelta(days=4), 0.0),
                ("done", today - timedelta(days=4), today - timedelta(days=2), 100.0),
            ):
                made = await api.post(f"{BASE}/goals", json={
                    "metric": "custom", "title": title,
                    "start_on": str(start_on), "target_on": str(target_on)})
                assert made.status_code == 200 and made.json()["progress_pct"] == expected

    async def test_goals_no_context_fallback_error_and_overview_consistency(self):
        today = date.today()
        async with self.signed() as api:
            made = await api.post(f"{BASE}/goals", json={
                "metric": "weight_kg", "title": "No context", "start_value": 68,
                "target_value": 62, "start_on": str(today - timedelta(days=5)),
                "target_on": str(today + timedelta(days=5))})
            assert made.status_code == 200, made.text
            assert made.json()["current_value"] is None and made.json()["progress_pct"] == 50.0
            assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 0
        await self.add_account()

        def broken(request):
            if request.url.path.endswith("/context"):
                return httpx.Response(500, json={"error": {"code": "unavailable",
                                                           "message": "down " + TOKEN}})
            return self.fake.handler(request)

        self.app.state.health_transport = httpx.MockTransport(broken)
        async with self.signed() as api:
            failed = await api.get(f"{BASE}/goals")
            assert failed.status_code == 200 and TOKEN not in failed.text
            assert failed.json()[0]["current_value"] is None
            assert failed.json()[0]["progress_pct"] == 50.0
        self.app.state.health_transport = httpx.MockTransport(self.fake.handler)
        async with self.signed() as api:
            listed = (await api.get(f"{BASE}/goals")).json()
            self.fake.calls.clear()
            overview = await api.get(f"{BASE}/overview")
            assert overview.status_code == 200, overview.text
            assert overview.json()["goals"] == listed
            assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 1
            self.fake.calls.clear()
            again = await api.get(f"{BASE}/overview")
            assert again.status_code == 200 and again.json()["goals"] == listed
            assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 0
            assert all({"title", "progress_pct", "current_value"} <= set(g)
                       for g in overview.json()["goals"])
            assert TOKEN not in overview.text

    async def test_goals_sessions_missing_context_and_workouts_fallback(self):
        today = date.today()
        goal = {"metric": "sessions_per_week", "title": "Sessions", "start_value": 0,
                "target_value": 2, "start_on": str(today - timedelta(days=5)),
                "target_on": str(today + timedelta(days=5))}
        async with self.signed() as api:
            made = await api.post(f"{BASE}/goals", json=goal)
            assert made.status_code == 200, made.text
            assert made.json()["current_value"] is None and made.json()["progress_pct"] == 50.0
            assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 0
        await self.add_account()
        base = self.fake.fixture("context")
        workouts = {**base, "blocks": {**base["blocks"], "training": {}, "workouts": [
            {"date": base["date"]}, {"date": "2026-02-01"}, {"date": "2020-01-01"}]}}

        def custom(payload=None, status=200):
            body = {"error": {"message": "down " + TOKEN}} if status != 200 else payload

            def handle(request):
                if request.url.path.endswith("/context"):
                    return httpx.Response(status, json=body)
                return self.fake.handler(request)
            return httpx.MockTransport(handle)

        for transport, current, pct in (
            (custom(status=500), None, 50.0),
            (custom({}), None, 50.0),
            (custom({"blocks": {}}), None, 50.0),
            (custom(workouts), 2.0, 100.0),
        ):
            self.app.state.health_transport = transport
            async with self.signed() as api:
                row = (await api.get(f"{BASE}/goals")).json()[0]
                assert row["current_value"] == current and row["progress_pct"] == pct, row
                assert TOKEN not in json.dumps(row)
        mapped = {**base, "blocks": {**base["blocks"],
            "summaries": [{"steps": 1000}, {"steps": None}, {"steps": 3000}],
            "today_wearable": {"steps": 2000},
            "bp": [{"systolic": 120}, {"bp_systolic": 130}, {"systolic": 140, "bp_systolic": 150}],
            "wellness": [{"bp_systolic": 160}, {"bp_systolic": None}]}}
        self.app.state.health_transport = custom(mapped)
        async with self.signed() as api:
            for metric, current in (("steps_avg", 2000.0), ("bp_systolic_avg", 137.5)):
                body = {**goal, "metric": metric, "title": metric}
                made = await api.post(f"{BASE}/goals", json=body)
                assert made.status_code == 200, made.text
                assert made.json()["current_value"] == current, made.json()

    async def test_partner_nonreciprocal_facts_stay_unshared(self):
        profile = await store.ensure_profile(self.engine, self.person)
        await store.update_profile(self.engine, self.person, models.ProfileUpdate(
            version=profile.version, partner_person_key=self.other))
        mine = await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="note", title="Mine shared", visibility="partner"))
        theirs = await store.create_fact(self.engine, self.other, models.FactCreate(
            kind="note", title="Theirs shared", visibility="partner"))
        async with self.signed() as api:
            assert [f["id"] for f in (await api.get(f"{BASE}/facts")).json()] == [mine.id]
            for resp in (
                await api.put(f"{BASE}/facts/{theirs.id}", json={"version": 1, "title": "x"}),
                await api.delete(f"{BASE}/facts/{theirs.id}"),
                await api.post(f"{BASE}/facts/{theirs.id}/confirm"),
            ):
                assert resp.status_code == 404, resp.text
        async with self.signed(self.users[1]) as api:
            assert [f["id"] for f in (await api.get(f"{BASE}/facts")).json()] == [theirs.id]
