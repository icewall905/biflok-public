"""HB-26 morning routine (05 §5.2): weigh-in poll, Garmin-wins weight log, 09:00
fallback, trimmed ≤6-line brief, morning report and failure safety. DB tests skip
unless POSTGRES_DB is biflok_tool_test and clean their people, jobs and principles."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import bridge
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.health import models, prompt as health_prompt, routines, store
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
SEED_MEASURED = "2026-12-21T06:40:00+00:00"


class Model:
    """Fake chat model: records request bodies and answers the queued text."""

    def __init__(self, texts: list[str] | None = None) -> None:
        self.requests: list[dict] = []
        self.texts = list(texts or ["Brief line 1\nBrief line 2"])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        text = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": text}}]})


class MorningLogicUnits(unittest.TestCase):
    def test_trim_brief_keeps_whole_lines_and_at_most_six(self):
        eight = "\n".join(f"Line {index}" for index in range(1, 9))
        assert routines.trim_morning_brief(eight) == "\n".join(
            f"Line {index}" for index in range(1, 7))
        six = "a\nb\nc\nd\ne\nf"
        assert routines.trim_morning_brief(six) == six
        long_line = "word " * 200
        assert routines.trim_morning_brief(long_line) == long_line.strip()
        assert len(routines.trim_morning_brief(eight).splitlines()) == 6
        assert routines.trim_morning_brief("one\r\ntwo\r\nthree") == "one\ntwo\nthree"
        assert routines.trim_morning_brief("") == ""

    def test_morning_due_polls_every_two_minutes_then_falls_back(self):
        def local(hour: int, minute: int, second: int = 0) -> datetime:
            return datetime(2026, 12, 21, hour, minute, second, tzinfo=UTC)

        spec = routines.ROUTINE_SPECS["morning"]
        row = models.HealthRoutine(id=1, person_key="p", routine="morning")
        assert spec.due(local(4, 59), row) is None
        assert spec.due(local(5, 0), row) == "2026-12-21T05:00@weighin"
        assert spec.due(local(5, 1, 30), row) == "2026-12-21T05:00@weighin"
        assert spec.due(local(5, 2), row) == "2026-12-21T05:02@weighin"
        assert spec.due(local(8, 59), row) == "2026-12-21T08:58@weighin"
        assert spec.due(local(9, 0), row) == "2026-12-21@fallback"
        assert spec.due(local(10, 59), row) == "2026-12-21@fallback"
        skipped = SimpleNamespace(routine="morning", run=SimpleNamespace(
            slot="2026-12-21T08:58@weighin", status="skipped", started_at=None))
        assert spec.due(local(8, 59), row, [skipped]) == "2026-12-21T08:58@weighin"
        assert spec.due(local(9, 0), row, [skipped]) == "2026-12-21@fallback"
        ok = SimpleNamespace(routine="morning", run=SimpleNamespace(
            slot="2026-12-21T06:44@weighin", status="ok", started_at=None))
        assert spec.due(local(6, 46), row, [ok]) == "2026-12-21T06:46@weighin"
        assert spec.due(local(9, 2), row, [ok]) == "2026-12-21T09:02@weighin"
        assert spec.due(local(10, 58), row, [ok]) == "2026-12-21T10:58@weighin"
        assert spec.due(local(11, 0), row, [ok]) is None
        fallback = SimpleNamespace(routine="morning", run=SimpleNamespace(
            slot="2026-12-21@fallback", status="failed", started_at=None))
        assert spec.due(local(9, 2), row, [fallback]) == "2026-12-21T09:02@weighin"
        assert spec.due(local(11, 0), row, [fallback]) is None

    def test_new_weigh_in_detection_and_source_rules(self):
        today = "2026-12-21"
        seen = datetime(2026, 12, 21, 6, 40, tzinfo=UTC)
        snapshot = {"date": today, "weight_kg": 79.4, "source": "Garmin scale",
                    "measured_at": "2026-12-21T06:41:00+00:00"}
        assert routines._new_weigh_in(snapshot, today=today, last_seen=seen) == (
            datetime(2026, 12, 21, 6, 41, tzinfo=UTC), 79.4)
        assert routines._new_weigh_in({**snapshot, "measured_at": "2026-12-21T06:40:00+00:00"},
                                      today=today, last_seen=seen) is None
        assert routines._new_weigh_in({**snapshot, "measured_at": "2026-12-21T06:39:00+00:00"},
                                      today=today, last_seen=seen) is None
        assert routines._new_weigh_in({**snapshot, "date": "2026-12-20"},
                                      today=today, last_seen=None) is None
        assert routines._new_weigh_in({**snapshot, "measured_at": None},
                                      today=today, last_seen=None) is None
        assert routines._new_weigh_in({**snapshot, "weight_kg": 24.9},
                                      today=today, last_seen=None) is None
        assert routines._new_weigh_in({**snapshot, "weight_kg": True},
                                      today=today, last_seen=None) is None
        assert routines._weigh_in_source("Garmin scale") == "garmin"
        assert routines._weigh_in_source("garmin") == "garmin"
        assert routines._weigh_in_source("ha") == "ha"
        assert routines._weigh_in_source("Bluetooth scale") == "ha"

    def test_handler_registration_and_morning_allowlist(self):
        code = ("from biflok.health import routines; "
                "assert routines.handler_for('morning').__name__ == 'morning'; "
                "assert set(routines.MORNING_TOOLS) == {"
                "'health.day_log','health.meal_plan','health.weight_trend','health.wellness',"
                "'health.training_load','health.memory','health.experiments',"
                "'health.knowledge_search','weather'}; "
                "assert 'health.weight_log' not in routines.MORNING_TOOLS")
        subprocess.run([sys.executable, "-c", code],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=60)
        routines.validate_allowlists()


@requires_database
class MorningRoutineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb26-{uuid4().hex[:8]}"
        self.fake = FakeHealthHub()
        self.box = SecretBox(Fernet.generate_key().decode())
        self._registered = False
        if routines.handler_for("morning") is None:
            routines.register_handler("morning", routines.morning)
            self._registered = True
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Morning', 'adult', 'Europe/Copenhagen')"),
                {"k": self.person})
            self.account_id = int(await connection.scalar(text(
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
            self.turns = await connection.scalar(text("SELECT coalesce(max(id),0) FROM turns"))
        self.addAsyncCleanup(self.cleanup)
        await store.ensure_profile(self.engine, self.person)
        await store.set_connection(self.engine, self.person,
                                   healthhub_account_id=self.account_id,
                                   healthhub_subject="@a:test")

    async def cleanup(self) -> None:
        if self._registered:
            routines.unregister_handler("morning")
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner=:p"), {"p": self.person})
            await connection.execute(text("DELETE FROM turns WHERE id > :m"), {"m": self.turns})
            await connection.execute(text(
                "DELETE FROM prompt_overrides WHERE key='health.routine.morning'"))
            await connection.execute(text("DELETE FROM people WHERE key=:p"), {"p": self.person})
            if not self.had_stub:
                await connection.execute(text(
                    "DELETE FROM health_principles WHERE id='mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind='builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})
        hive_prompts.invalidate()

    def seed_weigh_in(self, *, weight: float = 79.4, source: str = "Garmin scale",
                      measured_at: str = SEED_MEASURED) -> None:
        self.fake.collections.setdefault("weight", {})["2026-12-21"] = {
            "date": "2026-12-21", "weight_kg": weight, "source": source,
            "recorded_at": measured_at}

    def state(self, model: Model | None = None, hub_transport=None):
        model = model or Model()
        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        self.model = model
        return SimpleNamespace(
            db=self.engine, settings=Settings(api_key="fixture", primary=Backend(
                url="http://model.test/v1", model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32),
            secret_box=self.box, configured_tools=[], model_overrides=None,
            model_role_endpoints={},
            health_transport=hub_transport or httpx.MockTransport(self.fake.handler),
            health_bee=dict(BEE))

    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    async def fetchrow(self, statement, **params):
        async with self.engine.connect() as connection:
            return (await connection.execute(text(statement), params)).mappings().one()

    def calls(self, method: str, path: str) -> list[dict]:
        return [call for call in self.fake.calls
                if call["method"] == method and call["path"] == path]

    async def test_new_weigh_in_logs_weight_saves_morning_report_and_one_trimmed_brief(self):
        self.seed_weigh_in()
        text_value = "\n".join(f"Brief line {index}" for index in range(1, 9))
        state = self.state(Model([text_value]))
        result = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:44@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 45, tzinfo=UTC))
        expected = "\n".join(f"Brief line {index}" for index in range(1, 7))
        assert result["status"] == "ok" and result["message_md"] == expected
        assert len(result["message_md"].splitlines()) == 6
        assert result["trace_id"] is not None
        weigh_ins = self.calls("GET", "/weigh-ins/latest")
        assert len(weigh_ins) == 2 and all(
            call["query"] == {"person": self.person} for call in weigh_ins)
        weights = self.calls("POST", "/weight")
        assert len(weights) == 1
        assert weights[0]["body"] == {"date": "2026-12-21", "weight_kg": 79.4,
                                      "source": "garmin"}
        assert weights[0]["query"] == {"person": self.person}
        assert weights[0]["idempotency_key"] and len(weights[0]["idempotency_key"]) <= 80
        reports = self.calls("POST", "/reports")
        assert len(reports) == 1
        assert reports[0]["body"] == {"date": "2026-12-21", "kind": "morning",
                                      "body_md": expected}
        assert reports[0]["query"] == {"person": self.person}
        assert len(self.model.requests) == 1
        names = {tool["function"]["name"] for tool in self.model.requests[0]["tools"]}
        assert "health.day_log" in names and names <= set(routines.MORNING_TOOLS)
        assert "health.weight_log" not in names
        system = self.model.requests[0]["messages"][0]["content"]
        assert health_prompt.HEALTH_ROUTINE_MORNING in system
        assert routines.MORNING_FALLBACK_NOTE not in system
        run = await self.fetchrow(
            "SELECT status, message_md, trace_id, job_id FROM health_routine_runs "
            "WHERE slot='2026-12-21T06:44@weighin'")
        assert run["status"] == "ok" and run["message_md"] == expected
        assert run["trace_id"] is not None
        job_msg = await self.scalar("SELECT message FROM jobs WHERE id=:id", id=run["job_id"])
        assert job_msg.startswith(expected) and job_msg.endswith("full text on the Health page")
        config = await self.scalar(
            "SELECT config FROM health_routines WHERE person_key=:p AND routine='morning'",
            p=self.person)
        assert config["last_weighin_at"] == SEED_MEASURED

    async def test_second_poll_same_weigh_in_does_nothing(self):
        self.seed_weigh_in()
        state = self.state(Model(["First brief"]))
        first = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:44@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 45, tzinfo=UTC))
        assert first["status"] == "ok"
        before = {
            "weights": len(self.calls("POST", "/weight")),
            "reports": len(self.calls("POST", "/reports")),
            "models": len(self.model.requests),
            "jobs": int(await self.scalar(
                "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
                p=self.person)),
        }
        second = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:46@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 47, tzinfo=UTC))
        assert second["status"] == "skipped" and second["reason"] == routines.MORNING_NO_NEW_WEIGH_IN
        assert second["message_md"] is None and second["job_id"] is None
        assert len(self.calls("POST", "/weight")) == before["weights"]
        assert len(self.calls("POST", "/reports")) == before["reports"]
        assert len(self.model.requests) == before["models"]
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == before["jobs"]
        assert len(self.calls("GET", "/weigh-ins/latest")) == 3

    async def test_no_weigh_in_before_0900_skips_and_fallback_saves_morning_report(self):
        state = self.state(Model(["Fallback line 1\nFallback line 2"]))
        early = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T08:58@weighin"}, state=state,
            now=datetime(2026, 12, 21, 7, 59, tzinfo=UTC))  # 08:59 CET
        assert early["status"] == "skipped" and early["reason"] == routines.MORNING_NO_NEW_WEIGH_IN
        assert self.model.requests == []
        assert not self.calls("POST", "/weight") and not self.calls("POST", "/reports")
        assert not self.calls("GET", "/context")
        fallback = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
            now=datetime(2026, 12, 21, 8, 0, tzinfo=UTC))  # 09:00 CET
        assert fallback["status"] == "ok" and fallback["message_md"] == "Fallback line 1\nFallback line 2"
        assert len(self.model.requests) == 1
        system = self.model.requests[0]["messages"][0]["content"]
        assert routines.MORNING_FALLBACK_NOTE in system
        assert not self.calls("POST", "/weight")
        reports = self.calls("POST", "/reports")
        assert len(reports) == 1 and reports[0]["body"]["kind"] == "morning"
        assert reports[0]["body"]["body_md"] == "Fallback line 1\nFallback line 2"

    async def test_timezone_boundary_uses_person_zone_for_fallback(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE people SET timezone='America/New_York' WHERE key=:p"), {"p": self.person})
        state = self.state(Model(["New York fallback"]))
        before = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T08:58@weighin"}, state=state,
            now=datetime(2026, 12, 21, 13, 59, tzinfo=UTC))  # 08:59 EST
        assert before["status"] == "skipped" and self.model.requests == []
        after = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
            now=datetime(2026, 12, 21, 14, 0, tzinfo=UTC))  # 09:00 EST
        assert after["status"] == "ok"
        assert routines.MORNING_FALLBACK_NOTE in self.model.requests[-1]["messages"][0]["content"]
        reports = self.calls("POST", "/reports")
        assert len(reports) == 1 and reports[0]["body"]["date"] == "2026-12-21"

    async def test_weigh_in_at_0859_is_logged_normal_brief_at_0900_not_fallback(self):
        self.seed_weigh_in(weight=79.1, measured_at="2026-12-21T08:59:00+00:00")
        state = self.state(Model(["Normal weigh-in brief"]))
        result = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
            now=datetime(2026, 12, 21, 8, 0, tzinfo=UTC))  # 09:00 CET
        assert result["status"] == "ok" and result["message_md"] == "Normal weigh-in brief"
        assert routines.MORNING_FALLBACK_NOTE not in (
            self.model.requests[0]["messages"][0]["content"])
        assert self.calls("POST", "/weight")[0]["body"]["weight_kg"] == 79.1
        reports = self.calls("POST", "/reports")
        assert len(reports) == 1 and reports[0]["body"]["body_md"] == "Normal weigh-in brief"
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == 1

    async def test_post_fallback_weigh_in_logs_updates_report_without_second_dm(self):
        state = self.state(Model(["Fallback brief", "Updated brief"]))
        first = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
            now=datetime(2026, 12, 21, 8, 0, tzinfo=UTC))  # 09:00 CET
        assert first["status"] == "ok" and first["message_md"] == "Fallback brief"
        self.seed_weigh_in(weight=79.0, measured_at="2026-12-21T08:10:00+00:00")
        second = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T08:14@weighin"}, state=state,
            now=datetime(2026, 12, 21, 8, 15, tzinfo=UTC))  # 09:15 CET
        assert second["status"] == "ok" and second["message_md"] is None
        assert second["job_id"] is None
        weights = self.calls("POST", "/weight")
        assert len(weights) == 1 and weights[0]["body"] == {
            "date": "2026-12-21", "weight_kg": 79.0, "source": "garmin"}
        reports = self.calls("POST", "/reports")
        assert len(reports) == 2
        assert reports[0]["body"]["body_md"] == "Fallback brief"
        assert reports[1]["body"]["body_md"] == "Updated brief"
        assert reports[1]["body"]["kind"] == "morning"
        assert reports[0]["idempotency_key"] != reports[1]["idempotency_key"]
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == 1
        assert routines.MORNING_FALLBACK_NOTE not in (
            self.model.requests[-1]["messages"][0]["content"])

    async def test_post_ok_1058_weigh_in_updates_report_without_second_brief(self):
        self.seed_weigh_in(weight=79.4, measured_at=SEED_MEASURED)
        state = self.state(Model(["Morning brief", "Later brief"]))
        first = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:44@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 45, tzinfo=UTC))
        assert first["status"] == "ok" and first["message_md"] == "Morning brief"
        self.seed_weigh_in(weight=79.2, measured_at="2026-12-21T09:57:00+00:00")
        second = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T10:58@weighin"}, state=state,
            now=datetime(2026, 12, 21, 9, 58, tzinfo=UTC))  # 10:58 CET
        assert second["status"] == "ok" and second["message_md"] is None
        assert second["job_id"] is None
        weights = self.calls("POST", "/weight")
        assert len(weights) == 2 and weights[1]["body"]["weight_kg"] == 79.2
        reports = self.calls("POST", "/reports")
        assert len(reports) == 2 and reports[1]["body"]["body_md"] == "Later brief"
        assert reports[0]["idempotency_key"] != reports[1]["idempotency_key"]
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == 1
        assert len(self.model.requests) == 2

    async def test_dry_run_reads_and_previews_without_healthhub_writes_or_state(self):
        self.seed_weigh_in()
        state = self.state(Model(["Dry run line"]))
        result = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:44@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 45, tzinfo=UTC), dry_run=True)
        assert result["status"] == "ok" and result["preview_md"] == "Dry run line"
        assert result["run_id"] is None
        assert all(call["method"] == "GET" for call in self.fake.calls)
        assert not self.calls("POST", "/weight") and not self.calls("POST", "/reports")
        assert self.calls("GET", "/weigh-ins/latest")
        assert len(self.model.requests) == 1
        names = {tool["function"]["name"] for tool in self.model.requests[0]["tools"]}
        assert names <= set(routines.MORNING_TOOLS) and "health.weight_log" not in names
        assert await self.scalar(
            "SELECT count(*) FROM health_routine_runs WHERE slot='2026-12-21T06:44@weighin'") == 0
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        config = await self.scalar(
            "SELECT config FROM health_routines WHERE person_key=:p AND routine='morning'",
            p=self.person)
        assert "last_weighin_at" not in (config or {})
        # A second dry run of the same weigh-in is still a preview (state was not saved).
        again = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:46@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 47, tzinfo=UTC), dry_run=True)
        assert again["status"] == "ok" and len(self.model.requests) == 2

    async def test_model_failure_is_safe_and_saves_nothing(self):
        state = self.state(Model(["unused"]))
        failed = {"outcome": "failed", "message": "", "summary": "no usable tools",
                  "error": "no usable tools", "trace_id": None}
        with mock.patch("biflok.hive.runner.run_instruction", mock.AsyncMock(return_value=failed)):
            result = await routines.run_now(
                self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
                now=datetime(2026, 12, 21, 8, 0, tzinfo=UTC))
        assert result["status"] == "failed" and result["reason"] == "model_did_not_answer"
        assert result["message_md"] is None
        assert not self.calls("POST", "/reports") and not self.calls("POST", "/weight")
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0

    async def test_healthhub_weigh_in_and_weight_log_failures_are_safe(self):
        seen: list[tuple[str, str]] = []

        def fail_latest(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/weigh-ins/latest"):
                return httpx.Response(503, json={"error": {
                    "code": "unavailable", "message": "down"}})
            return self.fake.handler(request)

        state = self.state(Model(["unused"]), hub_transport=httpx.MockTransport(fail_latest))
        failed = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:44@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 45, tzinfo=UTC))
        assert failed["status"] == "failed"
        assert failed["reason"] == routines.MORNING_WEIGH_IN_UNAVAILABLE
        assert self.model.requests == [] and not self.calls("POST", "/weight")
        assert "healthhub-fixture-token" not in (failed["reason"] or "")

        seen.clear()
        self.seed_weigh_in()

        def fail_weight(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.method == "POST" and request.url.path.endswith("/weight"):
                return httpx.Response(503, json={"error": {
                    "code": "unavailable", "message": "down"}})
            return self.fake.handler(request)

        state = self.state(Model(["unused"]), hub_transport=httpx.MockTransport(fail_weight))
        failed = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:46@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 47, tzinfo=UTC))
        assert failed["status"] == "failed"
        assert failed["reason"] == routines.MORNING_WEIGHT_LOG_FAILED
        assert self.model.requests == [] and not self.calls("POST", "/reports")
        assert seen == [("GET", "/api/agent/v1/weigh-ins/latest"),
                        ("POST", "/api/agent/v1/weight")]
        config = await self.scalar(
            "SELECT config FROM health_routines WHERE person_key=:p AND routine='morning'",
            p=self.person)
        assert "last_weighin_at" not in (config or {})

    async def test_report_save_failure_is_safe_failed_without_delivery(self):
        self.seed_weigh_in()

        def fail_report(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path.endswith("/reports"):
                return httpx.Response(503, json={"error": {
                    "code": "unavailable", "message": "down"}})
            return self.fake.handler(request)

        state = self.state(Model(["Saved nowhere"]),
                           hub_transport=httpx.MockTransport(fail_report))
        result = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21T06:44@weighin"}, state=state,
            now=datetime(2026, 12, 21, 6, 45, tzinfo=UTC))
        assert result["status"] == "failed" and result["reason"] == routines.MORNING_REPORT_FAILED
        assert result["message_md"] is None and result["trace_id"] is not None
        assert len(self.model.requests) == 1
        assert len(self.calls("POST", "/weight")) == 1
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == 0

    async def test_exact_six_lines_are_not_cut_mid_line(self):
        state = self.state(Model(["one\ntwo\nthree\nfour\nfive\nsix"]))
        first = await routines.run_now(
            self.person, "morning", {"slot": "2026-12-21@fallback"}, state=state,
            now=datetime(2026, 12, 21, 8, 0, tzinfo=UTC))
        assert first["status"] == "ok"
        assert first["message_md"] == "one\ntwo\nthree\nfour\nfive\nsix"


if __name__ == "__main__":
    unittest.main()
