"""HB-29 track guard rules, cool-down, weekly review and goals progress (05 §5.9-§5.10)."""
from __future__ import annotations
import json, os, subprocess, sys, unittest
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, bridge
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import delivery, models, prompt as health_prompt, routines, store, track_guard
from biflok.health.principles import BUILTIN_IDS
from biflok.hive import prompts as hive_prompts
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BEE = {"id": "", "prompt": "BEE PROMPT", "pack": None, "model_role": "primary", "budget": None,
       "tool_grants": ["health.*", "pantry.*", "web_search", "web.fetch", "weather",
                       "recipes.scale", "calendar.*"]}
TZ = ZoneInfo("Europe/Copenhagen")
TODAY = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)  # 13:00 Copenhagen
FAILED = {"outcome": "failed", "message": "", "summary": "no usable tools",
          "error": "no usable tools", "trace_id": None}


class Model:
    def __init__(self, texts: list[str] | None = None) -> None:
        self.requests: list[dict] = []
        self.texts = list(texts or ["Take a short walk today."])
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        body = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant",
                                                                   "content": body}}]})


class TrackGuardWiring(unittest.TestCase):
    def test_registration_due_and_allowlists(self):
        code = ("from biflok.health import routines; "
                "assert routines.handler_for('track_guard').__name__ == 'track_guard'; "
                "assert routines.handler_for('weekly').__name__ == 'weekly'; "
                "assert routines.ROUTINE_SPECS['track_guard'].allowlist == (); "
                "assert set(routines.ROUTINE_SPECS['weekly'].allowlist) == set(routines.WEEKLY_TOOLS); "
                "routines.validate_allowlists()")
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=60)
        daily, weekly = routines.ROUTINE_SPECS["track_guard"], routines.ROUTINE_SPECS["weekly"]
        row = models.HealthRoutine(id=1, person_key="p", routine="track_guard")
        local = lambda h, m: datetime(2026, 12, 21, h, m, tzinfo=TZ)
        assert daily.due(local(12, 59), row) is None and daily.due(local(13, 0), row) == "2026-12-21"
        assert weekly.due(datetime(2026, 12, 19, 18, 0, tzinfo=TZ),
                          models.HealthRoutine(id=2, person_key="p", routine="weekly")) is None
        assert weekly.due(datetime(2026, 12, 20, 17, 59, tzinfo=TZ),
                          models.HealthRoutine(id=2, person_key="p", routine="weekly")) is None
        assert weekly.due(datetime(2026, 12, 20, 18, 0, tzinfo=TZ),
                          models.HealthRoutine(id=2, person_key="p", routine="weekly")) == "2026-12-20"
        assert routines._trim_words("word " * 80, 50).split().__len__() == 50


@requires_database
class TrackGuardOverviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url()); self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db, self.app.state.settings = self.engine, Settings(
            api_key="hb29-overview", primary=Backend(url="http://model.test/v1", model="x"))
        self.box = SecretBox(Fernet.generate_key().decode()); self.app.state.secret_box = self.box
        self.fake = FakeHealthHub()
        self.person, self.user = f"hb29o-{uuid4().hex[:8]}", f"hb29o-u-{uuid4().hex[:8]}"
        self.today = datetime.now(TZ).date()
        async with self.engine.begin() as connection:
            await connection.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Overview', 'adult', 'Europe/Copenhagen')"), {"k": self.person})
            await connection.execute(text("INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:k, 'console_user', :u, 'verified')"), {"k": self.person, "u": self.user})
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
            await connection.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :s)"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "s": self.box.encrypt("healthhub-fixture-token")})
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner=:p"), {"p": self.person})
            await connection.execute(text("DELETE FROM people WHERE key=:p"), {"p": self.person})
            await connection.execute(text("DELETE FROM health_principles WHERE kind='builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})
        self.app.dependency_overrides.clear()

    @asynccontextmanager
    async def signed(self):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.user, "role": "viewer"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            yield api

    def payload(self, *, partial: bool, bp: bool = False, spike: bool = False):
        day = self.today.isoformat()
        blocks = {"profile": {"protein_floor_g": 100, "target_rate_kg_wk": 0.4},
                  "summaries": [{"date": (self.today - timedelta(days=1)).isoformat(), "kcal_in": 1800, "protein_g": 150,
                                 "protein_floor_g": 100, "fiber_g": 40}],
                  "training": {"days_since_last": 0, "load_7d": 50, "load_prev_7d": 50},
                  "bp": [], "experiments": [], "wellness": [], "weight": []}
        if partial:
            blocks["summaries"] = [{"date": (self.today - timedelta(days=1)).isoformat(),
                                    "kcal_in": 1800, "partial": True}]
        if spike:
            blocks["training"] = {"days_since_last": 0, "load_7d": 200, "load_prev_7d": 100}
        if bp:
            blocks["bp"] = [{"date": day, "readings": [{"sys": 150, "dia": 95}] * 3}]
        return {"date": day, "blocks": blocks}

    def transport(self, payload):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path.endswith("/context"):
                self.fake.calls.append({"method": "GET", "path": "/context",
                                        "query": dict(request.url.params)})
                return httpx.Response(200, json=payload)
            return self.fake.handler(request)
        return httpx.MockTransport(handler)

    def reset(self, payload):
        self.app.state.health_transport = self.transport(payload)
        self.app.state.health_overview_cache, self.app.state.health_goal_values_cache = {}, {}
        self.fake.calls.clear()

    async def test_overview_findings_clean_ed_cooldown_and_cache(self):
        self.reset(self.payload(partial=False))
        async with self.signed() as api:
            clean = await api.get("/admin/api/health/overview")
            assert clean.status_code == 200 and clean.json()["track_guard"] == []
            await api.get("/admin/api/health/overview")
        assert sum(1 for c in self.fake.calls if c["path"] == "/context") == 1
        self.reset(self.payload(partial=True, bp=True, spike=True))
        async with self.signed() as api:
            firing = await api.get("/admin/api/health/overview")
        findings = firing.json()["track_guard"]
        assert [f["id"] for f in findings] == ["bp_raised", "logging_gap", "training_spike"]
        assert [f["severity"] for f in findings] == [3, 2, 2]
        fact = await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="condition", title="Eating disorder"))
        self.reset(self.payload(partial=True, spike=True))
        async with self.signed() as api:
            ed = (await api.get("/admin/api/health/overview")).json()["track_guard"]
        assert [f["id"] for f in ed] == ["training_spike"]  # logging_gap suppressed
        await store.delete_fact(self.engine, self.person, fact.id)
        row = next(r for r in await store.list_routines(self.engine, self.person)
                   if r.routine == "track_guard")
        await store.update_routine(self.engine, self.person, "track_guard", models.RoutineUpdate(
            version=row.version, config={"last_fired": {"logging_gap": self.today.isoformat()}}))
        self.reset(self.payload(partial=True, bp=True))
        async with self.signed() as api:
            cooled = (await api.get("/admin/api/health/overview")).json()["track_guard"]
        assert [f["id"] for f in cooled] == ["bp_raised"]  # cooled logging_gap hidden


@requires_database
class TrackGuardWeeklyRoutineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url()); self.addAsyncCleanup(self.engine.dispose)
        self.person, self.subject = f"hb29-{uuid4().hex[:8]}", f"@hb29:{uuid4().hex[:8]}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        self.registered = []
        for name, function in (("track_guard", routines.track_guard), ("weekly", routines.weekly)):
            if routines.handler_for(name) is None:
                routines.register_handler(name, function); self.registered.append(name)
        async with self.engine.begin() as connection:
            await connection.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Tess', 'adult', 'Europe/Copenhagen')"), {"k": self.person})
            account = int(await connection.scalar(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec) RETURNING id"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "sec": self.box.encrypt("healthhub-fixture-token")}))
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"),
                {"ids": list(BUILTIN_IDS)})]
            self.max_turn = await connection.scalar(text("SELECT coalesce(max(id),0) FROM turns"))
        self.addAsyncCleanup(self.cleanup)
        await store.ensure_profile(self.engine, self.person)
        await store.set_connection(self.engine, self.person, healthhub_account_id=account,
                                   healthhub_subject=self.subject)

    async def cleanup(self):
        for name in self.registered:
            routines.unregister_handler(name)
        async with self.engine.begin() as connection:
            for sql, params in [
                ("DELETE FROM jobs WHERE owner=:p", {"p": self.person}),
                ("DELETE FROM turns WHERE id > :m", {"m": self.max_turn}),
                ("DELETE FROM people WHERE key=:p", {"p": self.person}),
                ("DELETE FROM health_principles WHERE kind='builtin' AND id = ANY(CAST(:ids AS text[])) "
                 "AND id <> ALL(CAST(:kept AS text[]))",
                 {"ids": list(BUILTIN_IDS), "kept": self.had_builtins}),
            ]:
                await connection.execute(text(sql), params)
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id='mediterranean'"))
        hive_prompts.invalidate()

    def transport(self, payload=None, *, context_error=False, report_error=False):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path.endswith("/context"):
                self.fake.calls.append({"method": "GET", "path": "/context",
                                        "query": dict(request.url.params)})
                if context_error:
                    return httpx.Response(503, json={"error": {"code": "unavailable"}})
                return httpx.Response(200, json=payload or {"blocks": {}})
            if report_error and request.method == "POST" and request.url.path.endswith("/reports"):
                self.fake.calls.append({"method": "POST", "path": "/reports"})
                return httpx.Response(503, json={"error": {"code": "unavailable"}})
            return self.fake.handler(request)
        return httpx.MockTransport(handler)

    def state(self, model: Model | None = None, transport=None):
        self.model = model or Model()
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.model))
        self.addAsyncCleanup(client.aclose)
        scope = SimpleNamespace(
            db=self.engine, settings=Settings(api_key=SecretStr("fixture"), primary=Backend(
                url=AnyHttpUrl("http://model.test/v1"), model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32), secret_box=self.box,
            configured_tools=[], model_overrides=None, model_role_endpoints={},
            health_transport=transport or httpx.MockTransport(self.fake.handler),
            health_bee=dict(BEE))
        scope.model = self.model
        return scope

    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    def calls(self, method: str, path: str | None = None, *, prefix: str | None = None):
        return [c for c in self.fake.calls if c["method"] == method and (
            c["path"].startswith(prefix) if prefix else path is None or c["path"] == path)]

    def clean_payload(self):
        return {"date": TODAY.isoformat(), "blocks": {
            "profile": {"protein_floor_g": 100, "target_rate_kg_wk": 0.4},
            "summaries": [{"date": (TODAY - timedelta(days=1)).isoformat(), "kcal_in": 1800, "protein_g": 150,
                           "protein_floor_g": 100, "fiber_g": 40}],
            "training": {"days_since_last": 0, "load_7d": 50, "load_prev_7d": 50},
            "bp": [], "experiments": [], "wellness": [], "weight": []}}

    def firing_payload(self, *, bp: bool = False, logging: bool = True):
        payload = self.clean_payload()
        blocks = payload["blocks"]
        if logging:
            blocks["summaries"] = [{"date": "2026-12-20", "kcal_in": 1800, "partial": True}]
        blocks["training"] = {"days_since_last": 0, "load_7d": 200, "load_prev_7d": 100}
        if bp:
            blocks["bp"] = [{"date": TODAY.isoformat(), "readings": [
                {"sys": 150, "dia": 95}, {"sys": 150, "dia": 95}, {"sys": 150, "dia": 95}]}]
        return payload

    async def test_track_guard_max_two_one_call_delivery_and_cooldown(self):
        state = self.state(Model(["Notice " + "word " * 80]), self.transport(self.firing_payload(bp=True)))
        result = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21"}, state=state, now=NOW)
        assert result["status"] == "ok" and len(result["message_md"].split()) == 50
        assert len(self.model.requests) == 1
        request = self.model.requests[0]
        assert health_prompt.HEALTH_ROUTINE_TRACK_GUARD in request["messages"][0]["content"]
        names = {tool["function"]["name"] for tool in request.get("tools") or []}
        assert routines.ROUTINE_SPECS["track_guard"].allowlist == ()
        # No household tools at all: not health reads, not web_search or web.fetch.
        assert names <= {"life.note"}, names
        user = request["messages"][1]["content"]
        findings = json.loads(user.split("FINDINGS: ", 1)[1].split("\n", 1)[0])
        assert [f["id"] for f in findings] == ["bp_raised", "logging_gap"]
        job = await self.scalar("SELECT message FROM jobs WHERE owner=:p", p=self.person)
        assert job == delivery.job_message(result["message_md"])
        config = await self.scalar("SELECT config FROM health_routines WHERE person_key=:p "
                                   "AND routine='track_guard'", p=self.person)
        assert config["last_fired"] == {"bp_raised": TODAY.isoformat(),
                                        "logging_gap": TODAY.isoformat()}
        # logging_gap alone now repeats within 3 days -> skipped, no model, no new job.
        one = self.firing_payload()
        one["blocks"]["training"] = {"days_since_last": 0, "load_7d": 50, "load_prev_7d": 50}
        state = self.state(Model(["Again."]), self.transport(one))
        cooled = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@two"},
                                        state=state, now=NOW)
        assert cooled["status"] == "skipped" and cooled["reason"] == routines.TRACK_GUARD_NO_FINDINGS
        assert state.model.requests == [] and await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 1
        later = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-24"},
                                       state=self.state(Model(["Later."]), self.transport(one)),
                                       now=NOW + timedelta(days=3))
        assert later["status"] == "ok" and len(self.model.requests) == 1
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 2

    async def test_track_guard_no_finding_ed_suppression_dry_run_and_failure(self):
        state = self.state(Model(["Unused."]), self.transport(self.clean_payload()))
        clean = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@clean"},
                                       state=state, now=NOW)
        assert clean["status"] == "skipped" and state.model.requests == []
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        assert not self.calls("POST", "/reports")
        await store.create_fact(self.engine, self.person, models.FactCreate(
            kind="condition", title="Eating disorder", detail="history"))
        ed_payload = self.firing_payload()
        ed_payload["blocks"]["training"] = {"days_since_last": 0, "load_7d": 50, "load_prev_7d": 50}
        state = self.state(Model(["Unused."]), self.transport(ed_payload))
        suppressed = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@ed"},
                                            state=state, now=NOW)
        assert suppressed["status"] == "skipped" and state.model.requests == []
        ed_other = self.firing_payload(bp=False, logging=False)
        ed_other["blocks"]["summaries"] = []
        ed_other["blocks"]["training"] = {"days_since_last": 0, "load_7d": 200, "load_prev_7d": 100}
        state = self.state(Model(["Easy session."]), self.transport(ed_other))
        other = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@ed2"},
                                       state=state, now=NOW)
        user = state.model.requests[0]["messages"][1]["content"]
        findings = json.loads(user.split("FINDINGS: ", 1)[1].split("\n", 1)[0])
        assert other["status"] == "ok" and [f["id"] for f in findings] == ["training_spike"]
        blocked = await self.scalar("SELECT config FROM health_routines WHERE person_key=:p "
                                    "AND routine='track_guard'", p=self.person)
        jobs = await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person)
        assert jobs == 1 and blocked["last_fired"] == {"training_spike": TODAY.isoformat()}
        self.fake.calls.clear()
        state = self.state(Model(["Dry nudge."]), self.transport(self.firing_payload(bp=True)))
        dry = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@dry"},
                                     state=state, now=NOW, dry_run=True)
        assert dry["run_id"] is None and dry["status"] == "ok" and dry["preview_md"]
        assert all(c["method"] == "GET" for c in self.fake.calls)
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 1
        config = await self.scalar("SELECT config FROM health_routines WHERE person_key=:p "
                                   "AND routine='track_guard'", p=self.person)
        assert config == blocked
        state = self.state(Model(["Never."]), self.transport(context_error=True))
        down = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@down"},
                                      state=state, now=NOW)
        assert down["status"] == "failed" and down["reason"] == "context_unavailable"
        state = self.state(Model(["Never."]), self.transport(self.firing_payload(bp=True)))
        with mock.patch("biflok.hive.runner.run_instruction", mock.AsyncMock(return_value=FAILED)):
            failed = await routines.run_now(self.person, "track_guard", {"slot": "2026-12-21@fail"},
                                            state=state, now=NOW)
        assert failed["status"] == "failed" and failed["reason"] == "model_did_not_answer"
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 1
        assert "healthhub-fixture-token" not in json.dumps(failed)

    async def test_weekly_review_saves_report_dm_goals_progress_and_dry_run(self):
        goal = await store.create_goal(self.engine, self.person, models.GoalCreate(
            metric="weight_kg", title="Reach 62", start_value=68, target_value=62,
            start_on=date(2026, 12, 1), target_on=date(2027, 3, 1)))
        payload = self.clean_payload()
        payload["blocks"]["weight"] = [{"date": TODAY.isoformat(), "weight_kg": 65}]
        state = self.state(Model(["Weekly " + "word " * 200]), self.transport(payload))
        result = await routines.run_now(self.person, "weekly", {"slot": "2026-12-21"},
                                        state=state, now=NOW)
        assert result["status"] == "ok" and len(result["message_md"].split()) == 150
        assert len(self.model.requests) == 1
        request = self.model.requests[0]
        assert health_prompt.HEALTH_ROUTINE_WEEKLY in request["messages"][0]["content"]
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert names <= set(routines.WEEKLY_TOOLS) and len(names) == 9
        user = request["messages"][1]["content"]
        assert "GOALS" in user and "Reach 62" in user and '"current_value": 65.0' in user
        assert '"progress_pct": 50.0' in user
        reports = self.calls("POST", "/reports")
        assert len(reports) == 1 and reports[0]["body"] == {
            "date": "2026-12-21", "kind": "weekly", "body_md": result["message_md"]}
        assert reports[0]["query"] == {"person": self.person} and reports[0]["idempotency_key"]
        job = await self.scalar("SELECT message FROM jobs WHERE owner=:p", p=self.person)
        assert job == delivery.job_message(result["message_md"])
        stored = await store.list_goals(self.engine, self.person)
        assert stored[0].status == "active" and stored[0].version == goal.version  # read-only review
        self.fake.calls.clear()
        state = self.state(Model(["Dry weekly."]), self.transport(payload))
        dry = await routines.run_now(self.person, "weekly", {"slot": "2026-12-21@dry"},
                                     state=state, now=NOW, dry_run=True)
        assert dry["run_id"] is None and dry["status"] == "ok" and dry["preview_md"] == "Dry weekly."
        assert all(c["method"] == "GET" for c in self.fake.calls)
        assert len(self.model.requests) == 1 and not self.calls("POST", "/reports")
        state = self.state(Model(["Never."]), self.transport(payload, context_error=True))
        down = await routines.run_now(self.person, "weekly", {"slot": "2026-12-21@down"},
                                      state=state, now=NOW)
        assert down["status"] == "failed" and down["reason"] == "context_unavailable"
        state = self.state(Model(["No save."]), self.transport(payload, report_error=True))
        failed = await routines.run_now(self.person, "weekly", {"slot": "2026-12-21@fail"},
                                        state=state, now=NOW)
        assert failed["status"] == "failed" and failed["reason"] == routines.WEEKLY_REPORT_FAILED
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND message LIKE 'No save.%'",
                                 p=self.person) == 0


if __name__ == "__main__":
    unittest.main()
