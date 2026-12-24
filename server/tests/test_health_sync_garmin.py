"""HB-25a Garmin sync (05 §5.8): n8n ``dietcoachGarmin1`` port against fakes.

The HA fake answers recorded template renders from ``fixtures/ha_health``, asserts
that no Home Assistant ``/api/services/`` call ever happens, and the HealthHub
fake records every ingest payload against the HH-14 contract fixtures. DB tests
skip unless POSTGRES_DB is biflok_tool_test and clean their person/account/settings.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok.db import database_url
from biflok.health import routines, sync
from biflok.settings_store import SecretBox, save_home_assistant
from fixtures.fake_healthhub import FakeHealthHub

requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
FIXTURES = Path(__file__).parent / "fixtures" / "ha_health"
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

WATCH_SETTINGS = {"BIFLOK_ACTIVITY_NAMES": "tennis=High Intensity BeatSaber",
                  "BIFLOK_GARMIN_FALLBACK": "garmin_connect_hugo=garmin_connect"}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeHome:
    """A fake Home Assistant: recorded template renders, no service calls."""

    def __init__(self, main: dict | None = None, wellness: dict | None = None) -> None:
        self.main, self.wellness = main, wellness
        self.requests: list[httpx.Request] = []
        self.mode: int | str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert "/api/services/" not in request.url.path, "Home Assistant service calls are forbidden"
        if self.mode == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if isinstance(self.mode, int):
            return httpx.Response(self.mode, json={"message": "refused"})
        if request.method == "POST" and request.url.path == "/api/template":
            template = json.loads(request.content).get("template", "")
            payload = self.main if "last_activities" in template else self.wellness
            return httpx.Response(200, text=json.dumps(payload),
                                  headers={"content-type": "text/plain"})
        return httpx.Response(404)


class TemplateAndMappingUnits(unittest.TestCase):
    def test_importing_routines_registers_sync_garmin(self) -> None:
        code = ("from biflok.health import routines; "
                "handler = routines.handler_for('sync_garmin'); "
                "assert handler is not None and handler.__name__ == 'sync_garmin'")
        subprocess.run([sys.executable, "-c", code],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=60)

    @patch.dict(os.environ, WATCH_SETTINGS)
    def test_golden_templates_and_garmin_ingest_payloads(self) -> None:
        config = fixture("garmin_sync_config.json")
        expected = fixture("garmin_expected.json")
        meta = sync.build_templates(config)
        assert meta["template"] == expected["main_template"]
        assert meta["wellness_template"] == expected["wellness_template"]
        parsed = sync.parse_garmin(fixture("garmin_main_rendered.json"), meta,
                                   now=NOW, zone="Europe/Copenhagen")
        assert parsed["workouts"] == expected["workouts"]
        assert parsed["steps"] == expected["movement"]["steps"]
        assert parsed["active_kcal"] == expected["movement"]["active_kcal"]
        assert parsed["baseline"] == expected["movement"]["baseline_kcal"]
        assert parsed["factor"] == expected["movement"]["credit_factor"]

    def test_templates_accept_contract_string_map_and_validate_entities(self) -> None:
        cfg = fixture("garmin_sync_config.json")
        cfg["wellness_entity_map"] = {
            "resting_hr": "sensor.hugo_rhr",
            "sleep_total": ["bad.entity", "sensor.hugo_sleep"],
        }
        meta = sync.build_templates(cfg)
        assert meta["wellness_mapped"] == ["sleep_total", "resting_hr"]
        template = meta["wellness_template"]
        assert "m_sleep_total__1': states('sensor.hugo_sleep')" in template
        assert "m_resting_hr': states('sensor.hugo_rhr')" in template
        assert "m_sleep_total':" not in template
        assert "ha_started" in template

    def test_pebble_session_overlap_age_and_overlay_movement(self) -> None:
        cfg = {**fixture("garmin_sync_config.json"), "movement_provider": "pebble",
               "workout_last_type_entity": "sensor.hugo_wo_type",
               "workout_last_duration_entity": "sensor.hugo_wo_dur",
               "workout_last_start_entity": "sensor.hugo_wo_start#start",
               "workout_count_entity": "sensor.hugo_wo_count",
               "workout_last_distance_entity": "sensor.hugo_wo_dist",
               "workout_last_calories_entity": "sensor.hugo_wo_cal"}
        meta = sync.build_templates(cfg)
        meta["pebble"] = {"steps": 4321, "active_kcal": 220}
        rendered = {
            "activities": [{"id": "1", "name": "Walk", "type": "walking",
                            "start": "2026-12-21T08:00:00+01:00", "duration": 600,
                            "distance": 0, "calories": 0, "avg_hr": 0, "max_hr": 0,
                            "load": 0, "aer": 0, "anaer": 0}],
            "steps_primary": "7000", "kcal_primary": "350",
            "wo_type": "run", "wo_dur": "30", "wo_dur_unit": "min",
            "wo_start": "2026-12-21T10:30:00+01:00", "wo_count": "2",
            "wo_dist": "unknown", "wo_cal": "unavailable",
        }
        parsed = sync.parse_garmin(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        assert parsed["steps"] == 4321 and parsed["active_kcal"] == 220
        assert parsed["pebble_activity_count"] == 1 and parsed["pebble_sessions_today"] == 2
        session = parsed["workouts"][1]
        assert session["source"] == "pebble" and session["garmin_activity_id"] is None
        assert session["date"] == "2026-12-21"
        assert session["started_at"] == "2026-12-21T09:30:00.000Z"
        assert session["activity_type"] == "running" and session["activity_name"] == "Run"
        assert session["duration_min"] == 30 and session["distance_m"] == 0
        assert session["calories"] == 0 and session["avg_hr"] is None
        # Within 20 minutes of a Garmin activity the session is dropped.
        clash = {**rendered, "wo_start": "2026-12-21T08:10:00+01:00"}
        assert sync.parse_garmin(clash, meta, now=NOW, zone="Europe/Copenhagen")[
            "pebble_activity_count"] == 0
        # Sessions older than 30 days are backfill and dropped.
        old = {**rendered, "wo_start": "2026-11-01T10:30:00+01:00"}
        assert sync.parse_garmin(old, meta, now=NOW, zone="Europe/Copenhagen")[
            "pebble_activity_count"] == 0

    def test_stale_garmin_wellness_nulls_daily_fields_but_keeps_mapped_today(self) -> None:
        meta = sync.build_templates(fixture("garmin_sync_config.json"))
        rendered = fixture("garmin_wellness_rendered.json")
        rendered["wake_time"] = "2026-12-20T06:00:00+01:00"
        parsed = sync.parse_wellness(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        assert parsed["garmin_freshness"] == "stale" and parsed["sleep_state"] == "garmin"
        fields = parsed["fields"]
        assert fields["sleep_score"] is None and fields["sleep_minutes"] is None
        assert fields["deep_sleep_min"] is None and fields["body_battery_high"] is None
        assert fields["stress_avg"] is None and fields["hrv_status"] is None
        assert fields["resting_hr"] == 55 and fields["vo2_max"] == 51.5
        assert fields["bp_systolic"] == 124 and fields["body_fat_pct"] == 22.5
        assert fields["fat_mass_kg"] == 18.5 and fields["fat_free_mass_kg"] == 63.9

    def test_mapped_primary_sleep_uses_estimates_and_mapped_source(self) -> None:
        cfg = fixture("garmin_sync_config.json")
        cfg["wellness_entity_map"] = {**cfg["wellness_entity_map"],
                                      "sleep_total": {"entity": "sensor.hugo_sleep_total"}}
        meta = sync.build_templates(cfg)
        rendered = fixture("garmin_wellness_rendered.json")
        rendered.update({"m_sleep_total": "450", "m_sleep_total_unit": "min",
                         "m_sleep_deep": "100", "m_sleep_rem": "90",
                         "m_sleep_light": "250", "m_sleep_awake": "10",
                         "m_bedtime": "2026-12-20T22:30:00+01:00",
                         "m_wake_time": "2026-12-21T06:00:00+01:00"})
        parsed = sync.parse_wellness(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        assert parsed["sleep_state"] == "primary" and parsed["sleep_source"] == "mapped"
        assert parsed["score_model"] == "total+restorative"
        fields = parsed["fields"]
        assert fields["sleep_score"] == 84 and fields["sleep_minutes"] == 450
        assert fields["deep_sleep_min"] == 100 and fields["rem_sleep_min"] == 90
        assert fields["light_sleep_min"] == 250 and fields["awake_min"] == 10
        assert fields["bedtime"] == "2026-12-20T21:30:00.000Z"

    def test_awake_minutes_are_the_nights_not_the_time_since_getting_up(self) -> None:
        meta = sync.build_templates(fixture("garmin_sync_config.json"))
        rendered = fixture("garmin_wellness_rendered.json")
        rendered.update({"awake_duration": "741", "awake_time": "16"})
        parsed = sync.parse_wellness(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        assert parsed["fields"]["awake_min"] == 16
        rendered["awake_time"] = "unknown"
        parsed = sync.parse_wellness(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        assert parsed["fields"]["awake_min"] is None

    def test_a_watch_no_longer_worn_does_not_hide_last_nights_garmin_sleep(self) -> None:
        cfg = fixture("garmin_sync_config.json")
        cfg["wellness_entity_map"] = {**cfg["wellness_entity_map"],
                                      "sleep_total": {"entity": "sensor.old_watch_sleep"}}
        meta = sync.build_templates(cfg)
        plain = sync.parse_wellness(fixture("garmin_wellness_rendered.json"),
                                    sync.build_templates(fixture("garmin_sync_config.json")),
                                    now=NOW, zone="Europe/Copenhagen")
        rendered = fixture("garmin_wellness_rendered.json")
        rendered.update({"m_sleep_total": "6.83", "m_sleep_total_unit": "h",
                         "m_hrv_last_night": "48.9", "m_resting_hr": "51",
                         "m_bedtime": "2026-10-06T19:23:40+00:00",
                         "m_wake_time": "2026-10-07T02:26:45+00:00"})
        parsed = sync.parse_wellness(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        fields = parsed["fields"]
        assert parsed["sleep_state"] == "garmin" and fields["sleep_minutes"] is not None
        for name in ("sleep_minutes", "sleep_score", "bedtime", "wake_time"):
            assert fields[name] == plain["fields"][name], name
        assert fields["hrv_last_night_ms"] == 48 and fields["resting_hr"] != 51
        # The scale and the cuff are other devices and stay mapped.
        assert fields["body_fat_pct"] == 22.5 and fields["bp_systolic"] == 124
        # Garmin old too: no night at all, never the old one.
        rendered["wake_time"] = "2026-12-19T06:00:00+01:00"
        parsed = sync.parse_wellness(rendered, meta, now=NOW, zone="Europe/Copenhagen")
        assert parsed["fields"]["sleep_minutes"] is None and parsed["fields"]["resting_hr"] is None


@requires_database
class GarminSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb25a-{uuid4().hex[:8]}"
        self.box = SecretBox(Fernet.generate_key().decode())
        self.fake: FakeHealthHub | None = None
        self.home: FakeHome | None = None
        sync._last_cache_refresh = None
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Sync', 'adult')"),
                {"k": self.person})
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self) -> None:
        sync._last_cache_refresh = None
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM person_accounts WHERE person_key = :k"),
                                     {"k": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :k"), {"k": self.person})
            await connection.execute(text("DELETE FROM settings_revisions WHERE author = 'hb25a-fixture'"))
            await connection.execute(text(
                "DELETE FROM settings WHERE key = 'home_assistant' AND updated_by = 'hb25a-fixture'"))

    async def account(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec)"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "sec": self.box.encrypt("healthhub-fixture-token")})

    async def home_settings(self) -> None:
        await save_home_assistant(self.engine, "hb25a-fixture", url="https://ha.test",
                                  token="ha-fixture-token", box=self.box)

    def hub(self, config: dict | None = None) -> FakeHealthHub:
        fake = FakeHealthHub()
        if config is not None:
            original = fake.fixture
            fake.fixture = lambda stem: config if stem == "get_sync_config" else original(stem)
        self.fake = fake
        return fake

    def state(self) -> SimpleNamespace:
        return SimpleNamespace(
            db=self.engine, secret_box=self.box, configured_tools=[],
            health_transport=httpx.MockTransport(self.fake.handler),
            ha_transport=httpx.MockTransport(self.home.handler))

    async def run_sync(self, state: SimpleNamespace, *, dry_run: bool = False,
                       now: datetime = NOW) -> routines.RoutineResult:
        ctx = routines.RoutineContext(
            state=state, person_key=self.person,
            profile=SimpleNamespace(partner_person_key=None),
            routine=SimpleNamespace(routine="sync_garmin"),
            slot="2026-12-21T12:00", now=now, now_local=now,
            zone="Europe/Copenhagen", dry_run=dry_run)
        try:
            return await sync.sync_garmin(ctx)
        finally:
            await ctx.close()

    @patch.dict(os.environ, WATCH_SETTINGS)
    async def test_fake_home_assistant_ingests_exact_golden_payloads(self) -> None:
        expected = fixture("garmin_expected.json")
        await self.account()
        await self.home_settings()
        self.hub(fixture("garmin_sync_config.json"))
        self.home = FakeHome(fixture("garmin_main_rendered.json"),
                             fixture("garmin_wellness_rendered.json"))
        result = await self.run_sync(self.state())
        assert result.status == "ok" and result.reason is None
        sent = [json.loads(r.content)["template"] for r in self.home.requests]
        assert sent == [expected["main_template"], expected["wellness_template"]]
        assert all(r.method == "POST" and r.url.path == "/api/template"
                   for r in self.home.requests)
        assert self.home.requests[0].headers["authorization"] == "Bearer ha-fixture-token"
        calls = self.fake.calls
        assert [(c["method"], c["path"]) for c in calls] == [
            ("GET", "/sync/config"), ("POST", "/ingest/workouts"),
            ("POST", "/ingest/movement"), ("POST", "/ingest/wellness"),
            ("POST", "/maintenance/refresh-nutrient-cache")]
        assert calls[1]["body"] == {"workouts": expected["workouts"]}
        assert calls[2]["body"] == expected["movement"]
        assert calls[3]["body"] == expected["wellness"]
        assert all(c["query"].get("person") == self.person for c in calls)
        assert all(c["idempotency_key"] for c in calls[1:])

    async def test_repeat_run_is_idempotent_and_refresh_is_hourly(self) -> None:
        await self.account()
        await self.home_settings()
        self.hub(fixture("garmin_sync_config.json"))
        self.home = FakeHome(fixture("garmin_main_rendered.json"),
                             fixture("garmin_wellness_rendered.json"))
        state = self.state()
        assert (await self.run_sync(state, now=NOW)).status == "ok"
        assert (await self.run_sync(state, now=NOW + timedelta(minutes=5))).status == "ok"
        ingests = [c for c in self.fake.calls if c["path"].startswith("/ingest/")]
        assert len(ingests) == 6
        assert [c["body"] for c in ingests[:3]] == [c["body"] for c in ingests[3:]]
        assert len(self.fake.rows("workouts")) == 3
        refreshes = [c for c in self.fake.calls
                     if c["path"] == "/maintenance/refresh-nutrient-cache"]
        assert len(refreshes) == 1
        assert (await self.run_sync(state, now=NOW + timedelta(minutes=70))).status == "ok"
        assert len([c for c in self.fake.calls
                    if c["path"] == "/maintenance/refresh-nutrient-cache"]) == 2

    async def test_ha_down_401_500_timeout_skip_without_writes(self) -> None:
        await self.account()
        await self.home_settings()
        for mode in (401, 500, "timeout"):
            self.hub(fixture("garmin_sync_config.json"))
            self.home = FakeHome(fixture("garmin_main_rendered.json"),
                                 fixture("garmin_wellness_rendered.json"))
            self.home.mode = mode
            result = await self.run_sync(self.state())
            assert result.status == "skipped", mode
            assert result.reason == "Home Assistant is not reachable", mode
            assert [(c["method"], c["path"]) for c in self.fake.calls] == [
                ("GET", "/sync/config")]
            assert self.home.requests and all(
                r.method == "POST" and r.url.path == "/api/template"
                for r in self.home.requests)

    async def test_missing_ha_connection_skips_before_any_render(self) -> None:
        await self.account()
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM settings WHERE key = 'home_assistant'"))
        self.hub(fixture("garmin_sync_config.json"))
        self.home = FakeHome(fixture("garmin_main_rendered.json"),
                             fixture("garmin_wellness_rendered.json"))
        result = await self.run_sync(self.state())
        assert result.status == "skipped" and result.reason == "Home Assistant is not connected"
        assert self.home.requests == []
        assert [(c["method"], c["path"]) for c in self.fake.calls] == [("GET", "/sync/config")]

    async def test_missing_healthhub_account_and_sync_config_unavailable_skip(self) -> None:
        self.fake = FakeHealthHub()
        self.home = FakeHome(fixture("garmin_main_rendered.json"),
                             fixture("garmin_wellness_rendered.json"))
        result = await self.run_sync(self.state())
        assert result.status == "skipped" and result.reason == "HealthHub account is not connected"
        assert self.fake.calls == [] and self.home.requests == []
        await self.account()
        broken = httpx.MockTransport(lambda request: httpx.Response(
            503, json={"error": {"code": "unavailable", "message": "down"}}))
        state = self.state()
        state.health_transport = broken
        result = await self.run_sync(state)
        assert result.status == "skipped" and result.reason == "HealthHub sync config is unavailable"
        assert self.home.requests == []

    async def test_inactive_or_unconfigured_garmin_sync_skips(self) -> None:
        await self.account()
        await self.home_settings()
        for patch in ({"garmin_prefix": None}, {"active": False},
                      {"garmin_prefix": "Bad Prefix!"}):
            self.hub({**fixture("garmin_sync_config.json"), **patch})
            self.home = FakeHome(fixture("garmin_main_rendered.json"),
                                 fixture("garmin_wellness_rendered.json"))
            result = await self.run_sync(self.state())
            assert result.status == "skipped" and result.reason == "Garmin sync is not configured"
            assert self.home.requests == []
            assert [(c["method"], c["path"]) for c in self.fake.calls] == [
                ("GET", "/sync/config")]

    async def test_dry_run_reads_only_and_writes_nothing_to_healthhub(self) -> None:
        await self.account()
        await self.home_settings()
        self.hub(fixture("garmin_sync_config.json"))
        self.home = FakeHome(fixture("garmin_main_rendered.json"),
                             fixture("garmin_wellness_rendered.json"))
        result = await self.run_sync(self.state(), dry_run=True)
        assert result.status == "ok" and result.text.startswith("Dry run:")
        assert [(c["method"], c["path"]) for c in self.fake.calls] == [
            ("GET", "/sync/config")]
        assert self.fake.calls[0]["idempotency_key"] is None
        assert len(self.home.requests) == 2

    async def test_empty_rendered_data_writes_no_ingest_payloads(self) -> None:
        await self.account()
        await self.home_settings()
        self.hub(fixture("garmin_sync_config.json"))
        self.home = FakeHome({}, {})
        result = await self.run_sync(self.state())
        assert result.status == "ok"
        assert [c["path"] for c in self.fake.calls] == [
            "/sync/config", "/maintenance/refresh-nutrient-cache"]


if __name__ == "__main__":
    unittest.main()
