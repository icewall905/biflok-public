"""HB-22 console API part 1: overview, profile, routines, connections, activity, memory.

The console's ``session_user`` is overridden and HealthHub/accounts use MockTransport fakes.
"""
from __future__ import annotations

import json
import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from datetime import UTC, date, datetime, time, timedelta
from unittest import mock
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import models, routines, store
from biflok.health.api import CONNECTION_KEYS, _next_due
from biflok.health.principles import BUILTIN_IDS
from biflok.settings_store import SecretBox
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BASE = "/admin/api/health"
TOKEN = "healthhub-fixture-token"

@requires_database
class ApiCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db, self.app.state.settings = self.engine, Settings(
            api_key="health-api-fixture", primary=Backend(url="http://model.test/v1", model="x"))
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.fake = FakeHealthHub()
        self.app.state.health_transport = httpx.MockTransport(self.fake.handler)
        self.person, self.other = (f"hb22-{uuid4().hex[:8]}" for _ in range(2))
        self.users = [f"hb22-u-{uuid4().hex[:8]}" for _ in range(3)]
        async with self.engine.begin() as c:
            for key, username in zip((self.person, self.other), self.users):
                await c.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, 'Health fixture', 'adult', 'Europe/Copenhagen')"), {"k": key})
                await c.execute(text("INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:k, 'console_user', :u, 'verified')"), {"k": key, "u": username})
            await c.execute(text("INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:k, 'console_user', :u, 'verified')"), {"k": self.person, "u": self.users[2]})
            self.had_stub = await c.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await c.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
        self.addAsyncCleanup(self.cleanup)
        self.addCleanup(routines.HANDLERS.clear)

    async def cleanup(self):
        async with self.engine.begin() as c:
            keys = [self.person, self.other]
            await c.execute(text("DELETE FROM jobs WHERE owner = ANY(CAST(:k AS text[]))"), {"k": keys})
            await c.execute(text("DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))"), {"k": keys})
            if not self.had_stub:
                await c.execute(text("DELETE FROM health_principles WHERE id = 'mediterranean'"))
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

    async def add_account(self, person=None, kind="healthhub", url="https://health.example",
                          token=TOKEN, config=None):
        async with self.engine.begin() as c:
            return await c.scalar(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, :k, 'Test', CAST(:cfg AS jsonb), :s) RETURNING id"),
                {"p": person or self.person, "k": kind, "cfg": json.dumps(config or {"url": url}),
                 "s": self.box.encrypt(token)})

    async def test_scope_profile_merge_split_and_version(self):
        await self.add_account()
        async with self.signed() as api:
            got = await api.get(f"{BASE}/profile")
            assert got.status_code == 200, got.text
            assert got.json()["person_key"] == self.person
            assert got.json()["healthhub"]["matrix_user_id"] == "@a:test"
            assert TOKEN not in got.text
            assert (await api.get(f"{BASE}/profile", params={"person": self.other})).status_code == 403
            version = got.json()["version"]
            put = await api.put(f"{BASE}/profile", json={"version": version, "notes": "Be gentle",
                "quiet_start": "22:00", "quiet_end": "07:00", "partner_person_key": self.other,
                "matrix_room": "!health:test", "share_with_partner": True, "coach_tone": "gentle",
                "reply_length": "short", "want_morning_brief": False, "want_evening_review": True,
                "kcal_target": 1800, "protein_floor_g": 110, "goal_weight_kg": 60,
                "target_rate_kg_wk": 0.5})
            assert put.status_code == 200, put.text
            row = put.json()
            assert row["notes"] == "Be gentle" and row["quiet_start"] == "22:00:00"
            assert row["partner_person_key"] == self.other and row["version"] == version + 1
            assert row["healthhub"] is not None
            patch = next(c for c in self.fake.calls
                         if c["method"] == "PATCH" and c["path"] == "/profile")
            assert patch["body"] == {"coach_tone": "gentle", "reply_length": "short",
                "want_morning_brief": False, "want_evening_review": True, "kcal_target": 1800,
                "protein_floor_g": 110, "goal_weight_kg": 60, "target_rate_kg_wk": 0.5}
            for field in ("notes", "quiet_start", "quiet_end", "partner_person_key",
                          "matrix_room", "share_with_partner"):
                assert field not in patch["body"]
            stored = await store.get_profile(self.engine, self.person)
            assert stored.partner_person_key == self.other and stored.notes == "Be gentle"
            stale = await api.put(f"{BASE}/profile", json={"version": version, "kcal_target": 1700})
            assert stale.status_code == 409 and stale.json()["current"]["version"] == version + 1
            assert sum(1 for c in self.fake.calls
                       if c["method"] == "PATCH" and c["path"] == "/profile") == 1
        async with self.signed(self.users[2], "admin") as api:
            admin_view = await api.get(f"{BASE}/profile", params={"person": self.other})
            assert admin_view.status_code == 200, admin_view.text
            assert admin_view.json()["person_key"] == self.other
            assert admin_view.json()["healthhub"] is None

    async def test_conditions_resolution_and_no_auto_enable(self):
        await self.add_account()
        self.fake.profile = {"want_morning_brief": True, "want_evening_review": False}
        self.fake.cycle_settings = {"period_tracking_active": True}
        async with self.signed() as api:
            assert (await api.get(f"{BASE}/profile")).status_code == 200
            rows = {r["routine"]: r for r in (await api.get(f"{BASE}/routines")).json()}
            assert rows["morning"]["enabled"] is True and rows["evening"]["enabled"] is False
            assert rows["cycle"]["enabled"] is True
            assert rows["lifehub_insights"]["enabled"] is False
            assert rows["journal_summary"]["enabled"] is False
            disabled = await api.put(f"{BASE}/routines/morning", json={
                "version": rows["morning"]["version"], "enabled": False})
            assert disabled.status_code == 200, disabled.text
            assert (await api.get(f"{BASE}/overview")).status_code == 200
            rows = {r["routine"]: r for r in (await api.get(f"{BASE}/routines")).json()}
            assert rows["morning"]["enabled"] is False
        async with self.signed(self.users[2], "admin") as api:
            empty = await api.get(f"{BASE}/overview", params={"person": self.other})
            assert empty.status_code == 200, empty.text
            assert empty.json()["connection"]["healthhub"] is False
            assert all(value is None for value in empty.json()["today"].values())
            other_rows = {r["routine"]: r for r in (await api.get(
                f"{BASE}/routines", params={"person": self.other})).json()}
            for name in routines.CONDITIONAL_ROUTINES:
                assert other_rows[name]["enabled"] is False, name

    async def test_overview_shape_cache_and_rollups(self):
        await self.add_account()
        await store.ensure_profile(self.engine, self.person)
        await store.create_goal(self.engine, self.person, models.GoalCreate(
            metric="weight_kg", title="Reach 60", start_on=date(2026, 1, 1),
            target_on=date(2026, 3, 1)))
        async with self.signed() as api:
            got = await api.get(f"{BASE}/overview")
            assert got.status_code == 200, got.text
            data = got.json()
            assert set(data) == {"profile", "connection", "today", "track_guard", "routines", "goals"}
            assert set(data["connection"]) == set(CONNECTION_KEYS)
            assert data["connection"]["healthhub"] is True
            assert data["today"] == {"weight": 67.5, "kcal_in": 255, "kcal_target": 1900,
                                     "protein": 9, "steps": None, "sleep_score": 80}
            assert data["track_guard"] and all(
                set(f) == {"id", "severity", "evidence"} for f in data["track_guard"])
            assert [f["severity"] for f in data["track_guard"]] == sorted(
                [f["severity"] for f in data["track_guard"]], reverse=True)
            assert all(set(r) == {"routine", "enabled", "last_status", "next_due"}
                       for r in data["routines"])
            rows = {r["routine"]: r for r in data["routines"]}
            assert rows["track_guard"]["next_due"] and rows["meal_week"]["next_due"] is None
            assert [g["title"] for g in data["goals"]] == ["Reach 60"]
            assert TOKEN not in got.text
        assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 1
        async with self.signed() as api:
            assert (await api.get(f"{BASE}/overview")).status_code == 200
        assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 1
        self.app.state.health_overview_cache[self.person] = (0, data["today"])
        async with self.signed() as api:
            assert (await api.get(f"{BASE}/overview")).status_code == 200
        assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 2

    async def test_routines_put_validation_conflict_and_run(self):
        await self.add_account()
        async with self.signed() as api:
            assert (await api.get(f"{BASE}/profile")).status_code == 200
            rows = {r["routine"]: r for r in (await api.get(f"{BASE}/routines")).json()}
            assert len(rows) == 15
            row = rows["morning"]
            for bad in ({"weekday": 7}, {"delivery": "message"}, {"config": {"bogus": 1}},
                        {"at_time": "25:00"}):
                refused = await api.put(f"{BASE}/routines/morning", json={"version": row["version"], **bad})
                assert refused.status_code == 422, (bad, refused.text)
            assert (await api.put(f"{BASE}/routines/brunch", json={"version": 1})).status_code == 404
            saved = await api.put(f"{BASE}/routines/morning", json={"version": row["version"],
                "enabled": False, "at_time": "08:30", "delivery": "inbox", "config": {}})
            assert saved.status_code == 200, saved.text
            data = saved.json()
            assert data["enabled"] is False and data["delivery"] == "inbox"
            assert data["at_time"] == "08:30:00"
            stale = await api.put(f"{BASE}/routines/morning",
                                  json={"version": row["version"], "enabled": True})
            assert stale.status_code == 409 and stale.json()["current"]["version"] == data["version"]
            calls = []
            async def stub(ctx):
                calls.append(ctx.person_key)
                return routines.RoutineResult("ok", text="Stub preview")
            routines.register_handler("track_guard", stub)
            ran = await api.post(f"{BASE}/routines/track_guard/run", json={"dry_run": True})
            assert ran.status_code == 200, ran.text
            assert ran.json() == {"run_id": None, "status": "ok", "preview_md": "Stub preview"}
            assert calls == [self.person]
            routines.unregister_handler("meal_week")  # HG-09 registered it; restore below
            try:
                assert (await api.post(f"{BASE}/routines/meal_week/run",
                                       json={"dry_run": True})).status_code == 503
            finally:
                routines.register_handler("meal_week", routines.meal_week)
            assert (await api.post(f"{BASE}/routines/brunch/run",
                                   json={"dry_run": True})).status_code == 404
            with mock.patch("biflok.health.routines.run_now",
                            side_effect=ValueError("Invalid routine slot")):
                malformed = await api.post(f"{BASE}/routines/track_guard/run", json={"dry_run": True})
            assert malformed.status_code == 400, malformed.text

    async def test_connections_test_memory_and_scope(self):
        hh_id = await self.add_account()
        async with self.engine.begin() as c:
            await c.execute(text("INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:k, 'matrix', '@b:test', 'verified')"), {"k": self.other})

        def dispatch(request):
            if request.url.host == "health.example":
                return self.fake.handler(request)
            if request.url.host == "life.example":
                method = json.loads(request.content or b"{}").get("method")
                if method == "initialize":
                    return httpx.Response(200, headers={"Mcp-Session-Id": "s1"}, json={
                        "jsonrpc": "2.0", "id": 1,
                        "result": {"serverInfo": {"name": "healthhub-readonly", "version": "1"}}})
                if method == "notifications/initialized":
                    return httpx.Response(202)
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {
                    "tools": [{"name": n} for n in ("get_metrics", "get_symptoms",
                                                    "get_medications", "get_today_summary")]}})
            return httpx.Response(404)

        await self.add_account(kind="lifehub_mcp", url="https://life.example/mcp", token="lh-token")
        self.app.state.health_transport = httpx.MockTransport(dispatch)
        async with self.signed() as api:
            result = await api.get(f"{BASE}/connections/test")
            assert result.status_code == 200, result.text
            data = result.json()
            assert set(data) == set(CONNECTION_KEYS)
            assert data["healthhub"]["ok"] is True and data["healthhub"]["subject"] == "@a:test"
            assert data["lifehub_mcp"]["ok"] is True
            assert TOKEN not in result.text and "lh-token" not in result.text
            profile = await store.get_profile(self.engine, self.person)
            assert profile.healthhub_subject == "@a:test" and profile.healthhub_account_id == hh_id
            assert profile.lifehub_account_id is not None
            assert profile.partner_person_key == self.other
            assert any(c["method"] == "GET" and c["path"] == "/people" for c in self.fake.calls)
            mem = await api.get(f"{BASE}/memory")
            assert mem.status_code == 200, mem.text
            assert mem.json()["memories"][0]["key"] == "contract-diet"
            assert mem.json()["note"]["summary"] == "Contract note line"
            assert TOKEN not in mem.text
            deleted = await api.delete(f"{BASE}/memory/contract-diet")
            assert deleted.status_code == 200 and deleted.json() == {"forgotten": "contract-diet"}
            assert any(c["method"] == "DELETE" and c["path"] == "/memories/contract-diet"
                       for c in self.fake.calls)
            assert (await api.get(f"{BASE}/memory", params={"person": self.other})).status_code == 403

        def missing(request):
            if request.method == "DELETE":
                return httpx.Response(404, json={"error": {
                    "code": "not_found", "message": "no such memory token " + TOKEN}})
            return self.fake.handler(request)

        self.app.state.health_transport = httpx.MockTransport(missing)
        async with self.signed() as api:
            gone = await api.delete(f"{BASE}/memory/not-mine")
            assert gone.status_code == 404 and TOKEN not in gone.text
        async with self.signed(self.users[2], "admin") as api:
            empty = await api.get(f"{BASE}/memory", params={"person": self.other})
            assert empty.status_code == 200 and empty.json() == {"memories": [], "note": None}
            assert (await api.delete(f"{BASE}/memory/not-mine",
                                     params={"person": self.other})).status_code == 404

    async def test_overview_cache_ttl_and_per_person_isolation(self):
        await self.add_account()
        await self.add_account(person=self.other)
        count = lambda: sum(1 for c in self.fake.calls if c["path"] == "/context")
        with mock.patch("biflok.health.api.monotonic", return_value=1000.0):
            async with self.signed() as api:
                assert (await api.get(f"{BASE}/overview")).status_code == 200
                assert (await api.get(f"{BASE}/overview")).status_code == 200
        assert count() == 1
        with mock.patch("biflok.health.api.monotonic", return_value=1030.0):
            async with self.signed() as api:
                assert (await api.get(f"{BASE}/overview")).status_code == 200
        assert count() == 1
        with mock.patch("biflok.health.api.monotonic", return_value=1061.0):
            async with self.signed() as api:
                assert (await api.get(f"{BASE}/overview")).status_code == 200
        assert count() == 2
        with mock.patch("biflok.health.api.monotonic", return_value=1000.0):
            async with self.signed(self.users[2], "admin") as api:
                assert (await api.get(f"{BASE}/overview",
                                      params={"person": self.other})).status_code == 200
                assert (await api.get(f"{BASE}/overview",
                                      params={"person": self.other})).status_code == 200
        assert count() == 3

    def test_next_due_aligned_intervals_and_stateful_kinds(self):
        row = lambda enabled=True, **kw: SimpleNamespace(
            enabled=enabled, at_time=None, weekday=None, **kw)
        entry = lambda routine, slot, status="ok", started=None: SimpleNamespace(
            routine=routine, run=SimpleNamespace(slot=slot, status=status, started_at=started))
        now = datetime(2026, 2, 5, 10, 0, 30, tzinfo=UTC)
        assert _next_due(row(), routines.ROUTINE_SPECS["reminders"], now, []) == (
            "2026-02-05T10:02:00+00:00")
        evening = datetime(2026, 2, 5, 21, 0, tzinfo=UTC)
        failed = [entry("evening", "2026-02-05", "failed", evening.replace(hour=20, minute=30))]
        assert _next_due(row(), routines.ROUTINE_SPECS["evening"], evening,
                         failed).endswith("T21:45:00+00:00")
        succeeded = [entry("evening", "2026-02-05", "ok", evening.replace(hour=20, minute=30))]
        at = routines.ROUTINE_SPECS["evening"].at_time(row())
        assert _next_due(row(), routines.ROUTINE_SPECS["evening"], evening, succeeded) == (
            datetime.combine(date(2026, 2, 6), at, tzinfo=UTC).isoformat())
        morning = row()
        morning_at = routines.ROUTINE_SPECS["morning"].at_time(morning)
        early = datetime.combine(date(2026, 2, 5), time(6, 0), tzinfo=UTC)
        assert _next_due(morning, routines.ROUTINE_SPECS["morning"], early, []) == (
            datetime.combine(date(2026, 2, 5), morning_at, tzinfo=UTC).isoformat())
        done = [entry("morning", "2026-02-05@fallback", "ok", early)]
        assert _next_due(morning, routines.ROUTINE_SPECS["morning"],
                         early + timedelta(hours=2), done) == (
            datetime.combine(date(2026, 2, 6), morning_at, tzinfo=UTC).isoformat())
        assert _next_due(row(enabled=False), routines.ROUTINE_SPECS["reminders"], now, []) is None

    async def test_recent_runs_for_next_due_ignore_busy_interval_routines(self):
        await self.add_account()
        await store.ensure_profile(self.engine, self.person)
        rows = {r.routine: r for r in await store.list_routines(self.engine, self.person)}
        base = datetime.now(UTC)
        run_id = await store.claim_slot(self.engine, rows["morning"].id, "2026-02-05@fallback",
                                        now=base)
        await store.finish_run(self.engine, run_id, "ok", message_md="morning", now=base)
        for index in range(205):
            rid = await store.claim_slot(self.engine, rows["reminders"].id,
                                         f"2026-02-05T10:{index:03d}", now=base)
            await store.finish_run(self.engine, rid, "skipped", message_md="", now=base)
        entries = await store.list_recent_runs(
            self.engine, self.person, base - timedelta(days=2),
            routines=("morning", "evening", "dinner"))
        assert [e.routine for e in entries] == ["morning"]

    async def test_connections_partner_unresolved_and_duplicate_subject(self):
        await self.add_account()
        async with self.signed() as api:
            result = await api.get(f"{BASE}/connections/test")
            assert result.status_code == 200, result.text
        profile = await store.get_profile(self.engine, self.person)
        assert profile.partner_person_key is None
        assert any(c["path"] == "/people" for c in self.fake.calls)
        await self.add_account(person=self.other)
        async with self.signed(self.users[2], "admin") as api:
            dup = await api.get(f"{BASE}/connections/test", params={"person": self.other})
            assert dup.status_code == 409, dup.text
            assert TOKEN not in dup.text
        other_profile = await store.get_profile(self.engine, self.other)
        assert other_profile is not None and other_profile.healthhub_subject is None

    async def test_activity_keyset_merges_runs_and_turns(self):
        await self.add_account()
        await store.ensure_profile(self.engine, self.person)
        rows = {r.routine: r for r in await store.list_routines(self.engine, self.person)}
        base = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
        for index, (routine, hour) in enumerate((("track_guard", 10), ("weekly", 12))):
            run_id = await store.claim_slot(self.engine, rows[routine].id, f"s{index}",
                                            now=base.replace(hour=hour))
            await store.finish_run(self.engine, run_id, "ok", message_md=f"run {routine}",
                                   now=base.replace(hour=hour))
        self.fake.collections["chat_turns"] = {
            "1": {"id": 1, "sent_at": "2026-02-01T11:00:00+00:00", "user_text": "a",
                  "reply_text": "b", "writes": "health.log_food ok"},
            "2": {"id": 2, "sent_at": "2026-02-01T13:00:00+00:00", "user_text": "c",
                  "reply_text": "d"}}
        await store.ensure_profile(self.engine, self.other)
        other_row = next(r for r in await store.list_routines(self.engine, self.other)
                         if r.routine == "track_guard")
        other_run = await store.claim_slot(self.engine, other_row.id, "other-slot",
                                           now=base.replace(hour=15))
        await store.finish_run(self.engine, other_run, "ok", message_md="other",
                               now=base.replace(hour=15))
        async with self.signed() as api:
            first = await api.get(f"{BASE}/activity", params={"limit": 2})
            assert first.status_code == 200, first.text
            page = first.json()
            assert page["next_cursor"] and len(page["entries"]) == 2
            assert [(e["kind"], e["at"][11:13]) for e in page["entries"]] == [
                ("chat_turn", "13"), ("routine_run", "12")]
            assert page["entries"][1]["routine"] == "weekly"
            second = await api.get(f"{BASE}/activity",
                                   params={"limit": 2, "cursor": page["next_cursor"]})
            assert second.status_code == 200, second.text
            rows_out = second.json()["entries"]
            assert [(e["kind"], e["at"][11:13]) for e in rows_out] == [
                ("chat_turn", "11"), ("routine_run", "10")]
            assert rows_out[1]["routine"] == "track_guard"
            assert all(e.get("routine") != "track_guard" or e["at"][11:13] != "15"
                       for e in page["entries"] + rows_out)
            bad = await api.get(f"{BASE}/activity", params={"cursor": "not-a-cursor"})
            assert bad.status_code == 400, bad.text
