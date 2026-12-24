"""HB-25b Pebble sync and finalise (05 §5.8): n8n 2pqHDNWPC0ZXCfS7 + dietcoachFinal01.

Fake Pebble Health answers are recorded JSON parsed by the n8n Shape port; the
fake HealthHub records the exact ``{days, sessions}`` ingest and finalise calls.
DB tests skip unless POSTGRES_DB is biflok_tool_test and clean their rows.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health import models, routines, sync
from biflok.settings_store import SecretBox
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
TZ = ZoneInfo("Europe/Copenhagen")
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)  # 13:00 Copenhagen


def ts(y: int, m: int, d: int, h: int, mi: int = 0) -> int:
    return int(datetime(y, m, d, h, mi, tzinfo=TZ).timestamp())


def iso(y: int, m: int, d: int, h: int, mi: int = 0) -> str:
    return datetime(y, m, d, h, mi, tzinfo=TZ).isoformat(timespec="milliseconds")


def pebble_answers() -> dict:
    return {
        "daily": {"items": [
            {"date": "2026-12-20", "steps": 8123, "active_kcal": 645.5,
             "resting_kcal": 1720, "resting_hr": 58, "hr_avg": 71.4, "minutes": 1320},
            {"date": "2026-12-21", "steps": 1200, "active_kcal": 90,
             "resting_kcal": 500, "minutes": 0},
        ]},
        "sleep": {"items": [
            {"kind": "sleep", "start": ts(2026, 12, 18, 23), "seconds": 27000},
            {"kind": "restful_sleep", "start": ts(2026, 12, 19, 1), "seconds": 5400},
            {"kind": "sleep", "start": ts(2026, 12, 19, 23), "seconds": 14400},
            {"kind": "sleep", "start": ts(2026, 12, 20, 3, 30), "seconds": 10800},
            {"kind": "restful_sleep", "start": ts(2026, 12, 20, 1), "seconds": 5400},
            {"kind": "sleep", "start": ts(2026, 12, 20, 17), "seconds": 3600},
            {"kind": "sleep", "start": ts(2026, 11, 14, 23), "seconds": 28800},
            {"kind": "sleep", "start": ts(2026, 12, 21, 17), "seconds": 3600},
            {"kind": "restful_sleep", "start": ts(2026, 12, 17, 23), "seconds": 3600},
        ]},
        "insights": {
            "metrics": {"rmssd_ms": {"baseline_median": 42}},
            "days": [
                {"date": "2026-12-18", "rmssd_ms": 48, "overnight_pulse": 54},
                {"date": "2026-12-19", "rmssd_ms": 40},
                {"date": "2026-12-17", "overnight_pulse": 57},
                {"date": "2026-12-15", "rmssd_ms": None, "overnight_pulse": None},
                {"date": "2026-11-15", "rmssd_ms": 50},
                {"date": "2026-12-22", "rmssd_ms": 55},
            ],
        },
        "summary": {"metrics": {
            "hrv_rmssd": {"value": 44},
            "overnight_pulse": {"value": 56},
            "spo2": {"value": 97, "observed_at": ts(2026, 12, 21, 8)},
        }},
        "workouts": {"items": [
            {"id": "p1", "start": ts(2026, 12, 20, 8), "seconds": 1800, "kind": "run",
             "rpe": 4, "ignored": False, "source": "phone"},
            {"id": "p2", "start": ts(2026, 12, 20, 17, 30), "seconds": 2705,
             "kind": "strength training - bench press + curls", "rpe": 8,
             "ignored": False, "source": "watch"},
            {"id": "p3", "start": ts(2026, 12, 19, 10), "seconds": 600, "kind": "Beat Saber",
             "rpe": 12, "ignored": True, "source": None},
            {"id": "p4", "start": ts(2026, 12, 21, 7), "seconds": 0, "kind": "run"},
            {"id": "p5", "start": "not-a-number", "seconds": 100, "kind": "run"},
            {"id": "p6", "start": ts(2026, 12, 21, 9), "seconds": 900, "kind": "foobar",
             "rpe": 0, "source": ""},
            {"id": "p7", "start": ts(2026, 12, 21, 10), "seconds": 900},
            {"id": "p8", "start": ts(2026, 12, 18, 9), "seconds": 1500,
             "kind": "stationary bike ride", "rpe": 7.0, "source": "watch"},
        ]},
    }


def expected_days() -> list[dict]:
    return [
        {"date": "2026-12-20", "steps": 8123, "active_kcal": 645.5, "resting_kcal": 1720,
         "resting_hr": 58, "hr_avg": 71.4, "coverage_pct": 92, "sleep_min": 420,
         "restful_min": 90, "bedtime": iso(2026, 12, 19, 23),
         "wake_time": iso(2026, 12, 20, 6, 30)},
        {"date": "2026-12-21", "steps": 1200, "active_kcal": 90, "resting_kcal": 500,
         "resting_hr": None, "hr_avg": None, "coverage_pct": 0, "sleep_min": 60,
         "restful_min": 0, "bedtime": iso(2026, 12, 20, 17),
         "wake_time": iso(2026, 12, 20, 18), "hrv_rmssd_ms": 44,
         "hrv_baseline_ms": 42, "overnight_pulse": 56, "spo2_pct": 97},
        {"date": "2026-12-19", "sleep_min": 450, "restful_min": 90,
         "bedtime": iso(2026, 12, 18, 23), "wake_time": iso(2026, 12, 19, 6, 30),
         "hrv_rmssd_ms": 40, "overnight_pulse": None, "hrv_baseline_ms": 42},
        {"date": "2026-12-18", "hrv_rmssd_ms": 48, "overnight_pulse": 54,
         "hrv_baseline_ms": 42},
        {"date": "2026-12-17", "hrv_rmssd_ms": None, "overnight_pulse": 57},
    ]


def expected_sessions() -> list[dict]:
    return [
        {"pebble_id": "p1", "date": "2026-12-20", "started_at": iso(2026, 12, 20, 8),
         "activity_type": "running", "activity_name": "Run", "duration_min": 30.0,
         "rpe": 4, "ignored": False, "origin": "phone"},
        {"pebble_id": "p2", "date": "2026-12-20",
         "started_at": iso(2026, 12, 20, 17, 30), "activity_type": "strength",
         "activity_name": "strength training - bench press + curls", "duration_min": 45.1,
         "rpe": 8, "ignored": False, "origin": "watch"},
        {"pebble_id": "p3", "date": "2026-12-19", "started_at": iso(2026, 12, 19, 10),
         "activity_type": "sport", "activity_name": "Beat Saber", "duration_min": 10.0,
         "rpe": None, "ignored": True, "origin": None},
        {"pebble_id": "p6", "date": "2026-12-21", "started_at": iso(2026, 12, 21, 9),
         "activity_type": "other", "activity_name": "foobar", "duration_min": 15.0,
         "rpe": None, "ignored": False, "origin": None},
        {"pebble_id": "p7", "date": "2026-12-21", "started_at": iso(2026, 12, 21, 10),
         "activity_type": "other", "activity_name": "other", "duration_min": 15.0,
         "rpe": None, "ignored": False, "origin": None},
        {"pebble_id": "p8", "date": "2026-12-18", "started_at": iso(2026, 12, 18, 9),
         "activity_type": "cycling", "activity_name": "stationary bike ride",
         "duration_min": 25.0, "rpe": 7, "ignored": False, "origin": "watch"},
    ]


os.environ.setdefault("BIFLOK_PEBBLE_URL", "http://pebble.example:8790")
class PebbleMappingUnits(unittest.TestCase):
    def test_golden_five_answers_shape_and_plan_calls(self) -> None:
        shaped = sync.shape_pebble(pebble_answers(), from_date="2026-11-16",
                                   today="2026-12-21", zone="Europe/Copenhagen")
        assert shaped["days"] == expected_days()
        assert shaped["sessions"] == expected_sessions()
        start = int(datetime(2026, 11, 16, tzinfo=TZ).timestamp())
        end = int(NOW.timestamp()) + 60
        plan = sync.pebble_plan_calls(NOW, "Europe/Copenhagen")
        assert plan == [
            ("daily", "/api/v1/daily", {"from": "2026-11-16", "to": "2026-12-21"}),
            ("sleep", "/api/v1/sleep",
             {"start": str(start - 43200), "end": str(end), "limit": "1000"}),
            ("workouts", "/api/v1/workouts",
             {"start": str(start), "end": str(end), "limit": "1000"}),
            ("insights", "/api/v1/insights", {}),
            ("summary", "/api/v1/summary", {}),
        ]

    def test_night_end_date_boundary_and_dst(self) -> None:
        answers = {
            "daily": {"items": []}, "insights": {}, "workouts": {"items": []},
            "summary": {"metrics": {}},
            "sleep": {"items": [
                {"kind": "sleep", "start": ts(2026, 12, 21, 8), "seconds": 28740},  # 15:59
                {"kind": "sleep", "start": ts(2026, 12, 21, 8), "seconds": 28800},  # 16:00
                {"kind": "sleep", "start": ts(2026, 3, 28, 23),
                 "seconds": ts(2026, 3, 29, 7) - ts(2026, 3, 28, 23)},
            ]},
        }
        shaped = sync.shape_pebble(answers, from_date="2026-03-01", today="2026-12-23",
                                   zone="Europe/Copenhagen")
        rows = {row["date"]: row for row in shaped["days"]}
        assert rows["2026-12-21"]["sleep_min"] == 479  # ends 15:59 -> same date
        assert rows["2026-12-22"]["sleep_min"] == 480  # ends 16:00 -> next date
        assert rows["2026-03-29"] == {
            "date": "2026-03-29", "sleep_min": 420, "restful_min": 0,
            "bedtime": "2026-03-28T23:00:00.000+01:00",
            "wake_time": "2026-03-29T07:00:00.000+02:00",
        }
        assert rows["2026-12-23"] == {"date": "2026-12-23"}  # summary row always exists
        summer = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)
        plan = sync.pebble_plan_calls(summer, "Europe/Copenhagen")
        assert plan[0][2] == {"from": "2026-05-27", "to": "2026-07-01"}
        assert plan[2][2]["start"] == str(int(datetime(2026, 5, 27, tzinfo=TZ).timestamp()))
        assert plan[1][2]["start"] == str(int(datetime(2026, 5, 27, tzinfo=TZ).timestamp()) - 43200)

    def test_summary_spo2_needs_today_and_handlers_registered(self) -> None:
        answers = {
            "daily": {"items": []}, "sleep": {"items": []}, "workouts": {"items": []},
            "insights": {"days": []},
            "summary": {"metrics": {"spo2": {"value": 96,
                                              "observed_at": ts(2026, 12, 20, 23)}}},
        }
        shaped = sync.shape_pebble(answers, from_date="2026-11-16", today="2026-12-21",
                                   zone="Europe/Copenhagen")
        assert shaped["days"] == [{"date": "2026-12-21"}]
        code = ("from biflok.health import routines; "
                "assert routines.handler_for('sync_pebble').__name__ == 'sync_pebble'; "
                "assert routines.handler_for('finalise').__name__ == 'finalise'; "
                "assert routines.ROUTINE_SPECS['sync_pebble'].uses_model is False; "
                "assert routines.ROUTINE_SPECS['sync_pebble'].interval == 300; "
                "assert routines.ROUTINE_SPECS['finalise'].uses_model is False")
        subprocess.run([sys.executable, "-c", code],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=60)


class FakePebble:
    def __init__(self, answers: dict | None = None) -> None:
        self.answers = answers or pebble_answers()
        self.requests: list[httpx.Request] = []
        self.mode: int | str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.mode == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if self.mode == "badjson":
            return httpx.Response(200, text="not json")
        if isinstance(self.mode, int):
            return httpx.Response(self.mode, json={"error": "refused"})
        stem = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=self.answers[stem])


@requires_database
class PebbleSyncAndFinaliseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb25b-{uuid4().hex[:8]}"
        self.box = SecretBox(Fernet.generate_key().decode())
        self.fake = FakeHealthHub()
        self._registered = []
        for name in ("sync_pebble", "finalise"):
            if routines.handler_for(name) is None:
                routines.register_handler(name, getattr(sync, name))
                self._registered.append(name)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Sync', 'adult')"),
                {"k": self.person})
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self) -> None:
        for name in self._registered:
            routines.unregister_handler(name)
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM person_accounts WHERE person_key = :k"),
                                     {"k": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :k"), {"k": self.person})

    async def account(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec)"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "sec": self.box.encrypt("healthhub-fixture-token")})

    def state(self, pebble: FakePebble, *, hub_transport=None, token: str | None = None):
        state = SimpleNamespace(
            db=self.engine, secret_box=self.box, configured_tools=[],
            health_transport=hub_transport or httpx.MockTransport(self.fake.handler),
            pebble_transport=httpx.MockTransport(pebble.handler))
        if token is not None:
            state.pebble_token = token
        return state

    async def run_routine(self, state, name: str, *, config: dict | None = None,
                          extra: dict | None = None, dry_run: bool = False,
                          now: datetime = NOW, slot: str = "2026-12-21T12:00"):
        ctx = routines.RoutineContext(
            state=state, person_key=self.person,
            profile=SimpleNamespace(partner_person_key=None),
            routine=SimpleNamespace(routine=name, config=config or {}), slot=slot,
            now=now, now_local=now.astimezone(TZ), zone="Europe/Copenhagen",
            extra=extra, dry_run=dry_run)
        try:
            function = routines.handler_for(name)
            return await function(ctx)
        finally:
            await ctx.close()

    async def test_golden_pebble_payloads_all_five_endpoints_and_idempotency(self) -> None:
        await self.account()
        pebble = FakePebble()
        result = await self.run_routine(self.state(pebble), "sync_pebble",
                                        config={"base_url": "http://pebble.test:8790"})
        assert result.status == "ok" and result.reason is None
        assert len(pebble.requests) == 5
        assert [(r.url.path, dict(r.url.params)) for r in pebble.requests] == [
            (path, params) for _, path, params in sync.pebble_plan_calls(NOW)]
        assert all(str(r.url).startswith("http://pebble.test:8790/api/v1/") for r in pebble.requests)
        assert all(r.headers["accept"] == "application/json" for r in pebble.requests)
        assert len(self.fake.calls) == 1
        call = self.fake.calls[0]
        assert (call["method"], call["path"]) == ("POST", "/ingest/pebble")
        assert call["query"] == {"person": self.person}
        assert call["body"] == {"days": expected_days(), "sessions": expected_sessions()}
        assert call["idempotency_key"] and len(call["idempotency_key"]) <= 80
        key = call["idempotency_key"]
        again = await self.run_routine(self.state(pebble), "sync_pebble",
                                       config={"base_url": "http://pebble.test:8790"})
        assert again.status == "ok" and self.fake.calls[1]["idempotency_key"] == key
        assert self.fake.calls[1]["body"] == call["body"]

    async def test_default_url_token_header_dry_run_and_skip_paths(self) -> None:
        pebble = FakePebble()
        result = await self.run_routine(self.state(pebble), "sync_pebble")
        assert result.status == "skipped" and result.reason == "HealthHub account is not connected"
        assert pebble.requests == [] and self.fake.calls == []
        await self.account()
        state = self.state(pebble, token="pebble-secret-token")
        with patch.dict(os.environ, {"BIFLOK_PEBBLE_URL": ""}):
            unset = await self.run_routine(state, "sync_pebble", dry_run=True)
        assert unset.status == "skipped" and pebble.requests == []
        with patch.dict(os.environ, {"BIFLOK_PEBBLE_URL": "http://pebble.example:8790"}):
            result = await self.run_routine(state, "sync_pebble", dry_run=True)
        assert result.status == "ok" and result.text.startswith("Dry run:")
        assert self.fake.calls == [] and len(pebble.requests) == 5
        assert all(str(r.url).startswith("http://pebble.example:8790/api/v1/")
                   for r in pebble.requests)
        assert all(r.headers["authorization"] == "Bearer pebble-secret-token"
                   for r in pebble.requests)
        bad = FakePebble()
        result = await self.run_routine(self.state(bad), "sync_pebble",
                                        config={"base_url": "ftp://bad.example"})
        assert result.status == "skipped" and result.reason == sync.PEBBLE_NOT_CONFIGURED
        assert bad.requests == [] and self.fake.calls == []

    async def test_pebble_errors_are_safe_failed_without_writes(self) -> None:
        await self.account()
        for mode, expected_requests in ((500, 5), ("timeout", 1), ("badjson", 5)):
            pebble = FakePebble()
            pebble.mode = mode
            result = await self.run_routine(self.state(pebble), "sync_pebble")
            assert result.status == "failed", mode
            assert result.reason == sync.PEBBLE_UNAVAILABLE, mode
            assert len(pebble.requests) == expected_requests, mode
            assert self.fake.calls == [], mode
            assert "pebble-fixture" not in (result.reason or "") and result.text is None

    async def test_finalise_days_config_extra_refresh_and_dry_run(self) -> None:
        await self.account()
        pebble = FakePebble()
        result = await self.run_routine(self.state(pebble), "finalise", config={"days": 5})
        assert result.status == "ok" and result.reason is None
        assert [(c["method"], c["path"]) for c in self.fake.calls] == [
            ("POST", "/finalise"), ("POST", "/maintenance/refresh-nutrient-cache")]
        assert self.fake.calls[0]["body"] == {"days": 5}
        assert self.fake.calls[0]["query"] == {"person": self.person}
        assert all(c["idempotency_key"] and len(c["idempotency_key"]) <= 80
                   for c in self.fake.calls)
        assert self.fake.calls[0]["idempotency_key"] != self.fake.calls[1]["idempotency_key"]
        # extra overrides config; empty config defaults to 3; invalid days skips.
        await self.run_routine(self.state(pebble), "finalise",
                               config={"days": 5}, extra={"days": 2}, slot="2026-12-21T12:05")
        assert self.fake.calls[2]["body"] == {"days": 2}
        before = len(self.fake.calls)
        await self.run_routine(self.state(pebble), "finalise", slot="2026-12-21T12:10")
        assert self.fake.calls[before]["body"] == {"days": 3}
        before = len(self.fake.calls)
        bad = await self.run_routine(self.state(pebble), "finalise", config={"days": 40})
        assert bad.status == "skipped" and bad.reason == sync.FINALISE_INVALID_DAYS
        assert len(self.fake.calls) == before
        dry = await self.run_routine(self.state(pebble), "finalise", dry_run=True)
        assert dry.status == "ok" and dry.text.startswith("Dry run:")
        assert len(self.fake.calls) == before
        assert pebble.requests == []

    async def test_finalise_missing_account_error_and_refresh_failure(self) -> None:
        pebble = FakePebble()
        missing = await self.run_routine(self.state(pebble), "finalise")
        assert missing.status == "skipped"
        assert missing.reason == "HealthHub account is not connected"
        assert self.fake.calls == []
        await self.account()

        seen: list[tuple[str, str]] = []

        def fail_finalise(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/finalise"):
                return httpx.Response(503, json={"error": {
                    "code": "unavailable", "message": "down"}})
            return self.fake.handler(request)

        failed = await self.run_routine(
            self.state(pebble, hub_transport=httpx.MockTransport(fail_finalise)), "finalise")
        assert failed.status == "failed" and failed.reason == "unavailable"
        assert seen == [("POST", "/api/agent/v1/finalise")]
        assert "healthhub-fixture-token" not in (failed.reason or "")

        seen.clear()

        def fail_refresh(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/maintenance/refresh-nutrient-cache"):
                return httpx.Response(429, json={"error": {
                    "code": "rate_limited", "message": "slow down"}})
            return self.fake.handler(request)

        refreshed = await self.run_routine(
            self.state(pebble, hub_transport=httpx.MockTransport(fail_refresh)), "finalise",
            slot="2026-12-21T12:05")
        assert refreshed.status == "ok"
        assert seen == [("POST", "/api/agent/v1/finalise"),
                        ("POST", "/api/agent/v1/maintenance/refresh-nutrient-cache")]


if __name__ == "__main__":
    unittest.main()
