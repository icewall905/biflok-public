"""One HealthHubClient method per 02 §2.5 route, each against the fake (HB-06c).

Every case runs on a fresh ``FakeHealthHub`` — an ``httpx.MockTransport`` app
answering from the contract fixtures in ``fixtures/healthhub/*.json`` (HH-14,
copied by HB-06r) — so the method's answer must equal its fixture, the recorded
call must name the contract's method and path, and every write must carry an
``Idempotency-Key`` while reads carry none. Each method that accepts ``person``
sends it as a query parameter (pinned below), a call record never carries an
Authorization header or the token, and no answer carries a private marker key.
The read-back tests then exercise the fake's §2.5 in-memory state: reminders
round-trip, a claim moves due reminders (86_agent_reminders.sql's ``now -
GREATEST(grace_min, 1) min < due <= now`` look-back window) into dispatch rows
exactly once with status ``claimed``, ``sent`` answers ``{id, status}`` and
stores the status on the dispatch row, cycle advice upserts per date, auto-log
writes only when tracking is active and no log exists that day, cycle answers
carry ``did`` and ``logs_that_day``, ingested workouts follow
82_agent_ingest.sql's two branches (Garmin ``garmin_activity_id`` DO NOTHING,
NULL ids skipped; non-Garmin sources dedupe on ``started_at`` and count as
``inserted_pebble``) and show in the workout list, and a logged weight becomes
the latest weigh-in in the contract's four-key snapshot shape. No network, no
real HealthHub (07 §7.7).
"""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from biflok.health.client import HealthHubClient, HealthHubError
from fixtures.fake_healthhub import (
    FIXTURES, ROUTES, ROUTES_25, ROUTE_SCOPES_25, FakeHealthHub,
)

TOKEN = "healthhub-fixture-token"
BASE = "https://health.example"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def call(fake: FakeHealthHub, method_name: str, **kwargs: Any) -> Any:
    """One method call on a client bound to the fake, closed afterwards."""

    async def exercise() -> Any:
        async with HealthHubClient(BASE, TOKEN, transport=httpx.MockTransport(fake.handler)) as client:
            return await getattr(client, method_name)(**kwargs)

    return run(exercise())


# name, kwargs, expected method, expected path (02 §2.5; the fake decodes %XX)
CASES: list[tuple[str, dict[str, Any], str, str]] = [
    ("get_sync_config", {"person": "@b:test"}, "GET", "/sync/config"),
    ("ingest_workouts", {"workouts": [{"garmin_activity_id": 9001, "date": "2026-12-20",
                                       "activity_type": "run", "duration_min": 30}]},
     "POST", "/ingest/workouts"),
    ("ingest_movement", {"day": "2026-12-20", "steps": 8000, "active_kcal": 320.0,
                         "source": "garmin"}, "POST", "/ingest/movement"),
    ("ingest_wellness", {"day": "2026-12-20", "fields": {"sleep_score": 72.0},
                         "source": "garmin"}, "POST", "/ingest/wellness"),
    ("ingest_pebble", {"days": [{"date": "2026-12-20", "steps": 8000}],
                       "sessions": [{"pebble_id": "p1", "date": "2026-12-20",
                                     "started_at": "2026-12-20T09:00:00+01:00",
                                     "activity_type": "walking", "duration_min": 20.0}]},
     "POST", "/ingest/pebble"),
    ("ingest_manual_bp", {"measured_at": "2026-12-20T08:00:00+01:00", "systolic": 120,
                          "diastolic": 80, "pulse": 60}, "POST", "/ingest/manual/bp"),
    ("ingest_manual_body_comp", {"day": "2026-12-20", "body_fat_pct": 20.5,
                                 "muscle_mass_kg": 31.0}, "POST", "/ingest/manual/body-comp"),
    ("ingest_manual_symptom", {"day": "2026-12-20", "symptom": "Headache", "severity": 2,
                               "notes": "After lunch"}, "POST", "/ingest/manual/symptom"),
    ("get_latest_weigh_in", {"person": "@b:test"}, "GET", "/weigh-ins/latest"),
    ("finalise", {"days": 3}, "POST", "/finalise"),
    ("refresh_nutrient_cache", {}, "POST", "/maintenance/refresh-nutrient-cache"),
    ("get_reminders", {}, "GET", "/reminders"),
    ("add_reminder", {"reminder": {"body": "Drink a glass of water",
                                   "due_at": "2026-12-20T08:00:00+01:00"}}, "POST", "/reminders"),
    ("delete_reminder", {"reminder_id": 1}, "DELETE", "/reminders/1"),
    ("claim_reminders", {"grace_min": 2}, "POST", "/reminders/claim"),
    ("mark_reminder_sent", {"dispatch_id": 1, "status": "sent"}, "POST", "/reminders/1/sent"),
    ("put_cycle_advice", {"day": "2026-12-20", "phase": "follicular",
                          "advice": "Keep training steady.",
                          "hormonal_summary": "Steady energy"}, "PUT", "/cycle/advice/2026-12-20"),
    ("get_cycle_settings", {}, "GET", "/cycle/settings"),
    ("cycle_auto_log", {"day": "2026-12-20"}, "POST", "/cycle/auto-log"),
    ("get_activity_hourly", {"days": 14}, "GET", "/activity/hourly"),
    ("get_oxygen", {}, "GET", "/oxygen"),
    ("get_derived", {"range": "7d"}, "GET", "/derived"),
]


@pytest.mark.parametrize("name, kwargs, method, path", CASES, ids=[case[0] for case in CASES])
def test_one_method_per_route(name: str, kwargs: dict[str, Any], method: str, path: str) -> None:
    fake = FakeHealthHub()
    if "person" in inspect.signature(getattr(HealthHubClient, name)).parameters \
            and "person" not in kwargs:
        kwargs = {**kwargs, "person": "@b:test"}
    result = call(fake, name, **kwargs)
    (recorded,) = fake.calls
    assert (recorded["method"], recorded["path"]) == (method, path)
    assert result == fake.fixture(name)
    if method == "GET":
        assert recorded["idempotency_key"] is None
    else:
        assert recorded["idempotency_key"]
    if "person" in kwargs:
        assert recorded["query"].get("person") == kwargs["person"]
    # HB-06b review flags, pinned here for HB-06r: a call record carries no
    # Authorization value, and an answer carries no fixture marker keys (the
    # equality above alone would not catch marker-stripping breaking).
    assert "authorization" not in {str(key).lower() for key in recorded}
    assert TOKEN not in str(recorded)
    assert all(not str(key).startswith("_") for key in result)


def test_every_section_25_route_has_a_fixture_and_a_pinned_scope() -> None:
    fake = FakeHealthHub()
    assert len(ROUTES_25) == len(CASES)
    patterns_25 = {(route[0], route[1]) for route in ROUTES_25}
    patterns_core = {(route[0], route[1]) for route in ROUTES}
    assert patterns_25.isdisjoint(patterns_core)  # the §2.3/§2.4 table is untouched
    assert set(ROUTE_SCOPES_25) == patterns_25
    for method, pattern, stem, _collection, _op, _arg in ROUTES_25:
        assert isinstance(fake.fixture(stem), dict)
        assert ROUTE_SCOPES_25[(method, pattern)] in {"read", "write", "ingest"}
        # contract fixtures (HH-14) order their keys and carry no marker keys
        raw = json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))
        assert all(not str(key).startswith("_") for key in raw)


def test_the_scope_expectations_match_the_02_section_25_table() -> None:
    # The fake answers without auth, so the contract's per-route scope is pinned as
    # data (02 §2.5): ingest for the sync/ingest/claim routes, read/write per the table.
    ingest = {key for key, scope in ROUTE_SCOPES_25.items() if scope == "ingest"}
    assert ingest == {
        ("GET", "/sync/config"),
        ("POST", "/ingest/workouts"),
        ("POST", "/ingest/movement"),
        ("POST", "/ingest/wellness"),
        ("POST", "/ingest/pebble"),
        ("POST", "/finalise"),
        ("POST", "/maintenance/refresh-nutrient-cache"),
        ("POST", "/reminders/claim"),
        ("POST", "/reminders/{dispatch_id}/sent"),
    }
    assert ROUTE_SCOPES_25[("POST", "/ingest/manual/bp")] == "write"
    assert ROUTE_SCOPES_25[("POST", "/ingest/manual/body-comp")] == "write"
    assert ROUTE_SCOPES_25[("POST", "/ingest/manual/symptom")] == "write"
    assert ROUTE_SCOPES_25[("GET", "/weigh-ins/latest")] == "read"
    assert ROUTE_SCOPES_25[("GET", "/reminders")] == "read"
    assert ROUTE_SCOPES_25[("POST", "/reminders")] == "write"
    assert ROUTE_SCOPES_25[("DELETE", "/reminders/{id}")] == "write"
    assert ROUTE_SCOPES_25[("PUT", "/cycle/advice/{date}")] == "write"
    assert ROUTE_SCOPES_25[("GET", "/cycle/settings")] == "read"
    assert ROUTE_SCOPES_25[("POST", "/cycle/auto-log")] == "write"  # the table's scope
    assert ROUTE_SCOPES_25[("GET", "/activity/hourly")] == "read"
    assert ROUTE_SCOPES_25[("GET", "/oxygen")] == "read"
    assert ROUTE_SCOPES_25[("GET", "/derived")] == "read"


def test_reminders_round_trip_claim_once_then_sent() -> None:
    fake = FakeHealthHub()
    call(fake, "add_reminder", reminder={"body": "Drink a glass of water"})
    call(fake, "add_reminder", reminder={"body": "Take a walk"})
    listed = call(fake, "get_reminders")["reminders"]
    assert [row["body"] for row in listed] == ["Drink a glass of water", "Take a walk"]
    # 02 §2.5: a claim inserts one permanent dispatch row per due reminder ...
    due = call(fake, "claim_reminders", grace_min=2)["due"]
    assert [row["body"] for row in due] == ["Drink a glass of water", "Take a walk"]
    assert all(row["dispatch_id"] and row["reminder_id"] for row in due)
    assert fake.calls[-1]["body"] == {"grace_min": 2}
    # ... and a second claim returns none (the dispatch rows exist).
    assert call(fake, "claim_reminders", grace_min=2)["due"] == []
    # sent answers the contract {id, status} and stores the status (and the error).
    first, second = due[0]["dispatch_id"], due[1]["dispatch_id"]
    assert call(fake, "mark_reminder_sent", dispatch_id=first, status="failed",
                error="queue down") == {"id": first, "status": "failed"}
    dispatches = {row["dispatch_id"]: row for row in fake.rows("dispatches")}
    assert dispatches[first]["status"] == "failed"
    assert dispatches[first]["error"] == "queue down"
    assert dispatches[second]["status"] == "claimed"
    call(fake, "delete_reminder", reminder_id=listed[0]["id"])
    assert [row["body"] for row in call(fake, "get_reminders")["reminders"]] == ["Take a walk"]


def test_a_logged_weight_becomes_the_latest_weigh_in() -> None:
    fake = FakeHealthHub()
    snapshot = call(fake, "get_latest_weigh_in")
    assert set(snapshot) == {"date", "measured_at", "source", "weight_kg"}
    assert snapshot["date"] == "2026-02-02"  # the contract fixture snapshot
    call(fake, "log_weight", day="2026-12-21", weight_kg=79.6, source="scale")
    latest = call(fake, "get_latest_weigh_in")
    assert set(latest) == {"date", "measured_at", "source", "weight_kg"}
    assert latest["date"] == "2026-12-21"
    assert latest["weight_kg"] == 79.6
    assert latest["source"] == "scale"


def test_ingested_workouts_upsert_do_nothing_and_show_in_the_workout_list() -> None:
    fake = FakeHealthHub()
    activity = {"garmin_activity_id": 9001, "date": "2026-12-20", "activity_type": "run",
                "duration_min": 30, "calories": 300.0}
    assert call(fake, "ingest_workouts", workouts=[activity]) == {
        "inserted": 1, "inserted_pebble": 0, "seen": 1}
    # rule 26: a repeat ingest stores nothing and an edited row is not overwritten.
    edited = {**activity, "duration_min": 99}
    other = {**activity, "garmin_activity_id": 9002}
    assert call(fake, "ingest_workouts", workouts=[activity, edited, other]) == {
        "inserted": 1, "inserted_pebble": 0, "seen": 3}
    workouts = call(fake, "get_workouts")["workouts"]
    assert [row["garmin_activity_id"] for row in workouts] == [9001, 9002]
    assert workouts[0]["duration_min"] == 30
    assert workouts[0]["source"] == "garmin"  # stored with the SQL's literal source


def test_ingested_garmin_rows_without_an_activity_id_are_skipped() -> None:
    fake = FakeHealthHub()
    answer = call(fake, "ingest_workouts", workouts=[
        {"date": "2026-12-20", "activity_type": "walk"},
        {"source": "garmin", "date": "2026-12-20", "activity_type": "run"}])
    # 82_agent_ingest.sql: Garmin/null-source rows need a non-null id; without
    # one they are neither inserted nor counted (only seen).
    assert answer == {"inserted": 0, "inserted_pebble": 0, "seen": 2}
    assert fake.rows("workouts") == []


def test_ingested_non_garmin_rows_count_as_pebble_and_dedupe_on_started_at() -> None:
    fake = FakeHealthHub()
    pebble = {"source": "pebble", "date": "2026-12-20",
              "started_at": "2026-12-20T18:00:00+01:00",
              "activity_type": "walking", "duration_min": 20.0}
    manual = {"source": "manual", "date": "2026-12-20",
              "started_at": "2026-12-20T19:00:00+01:00",
              "activity_type": "walk"}
    # Any non-Garmin source counts as inserted_pebble, not inserted.
    assert call(fake, "ingest_workouts", workouts=[pebble, manual]) == {
        "inserted": 0, "inserted_pebble": 2, "seen": 2}
    # Non-Garmin rows dedupe on (person, started_at), whatever their source.
    assert call(fake, "ingest_workouts", workouts=[
        pebble, {**manual, "source": "pebble"}]) == {
        "inserted": 0, "inserted_pebble": 0, "seen": 2}
    assert len(fake.rows("workouts")) == 2
    # A NULL started_at never matches NOT EXISTS, so it inserts every time.
    undated = {"source": "pebble", "date": "2026-12-20", "activity_type": "walk"}
    assert call(fake, "ingest_workouts", workouts=[undated]) == {
        "inserted": 0, "inserted_pebble": 1, "seen": 1}
    assert call(fake, "ingest_workouts", workouts=[undated]) == {
        "inserted": 0, "inserted_pebble": 1, "seen": 1}
    assert len(fake.rows("workouts")) == 4


def test_cycle_advice_upserts_per_date_and_auto_log_only_without_a_log_that_day() -> None:
    fake = FakeHealthHub()
    call(fake, "put_cycle_advice", day="2026-12-20", phase="follicular", advice="Keep steady.")
    call(fake, "put_cycle_advice", day="2026-12-20", phase="ovulation", advice="Rest day.",
         hormonal_summary="High energy")
    advice = fake.rows("cycle_advice")
    assert len(advice) == 1
    assert advice[0]["phase"] == "ovulation"
    assert advice[0]["hormonal_summary"] == "High energy"
    # n8n rule: auto-log writes only when no cycle log exists that day, with the
    # server's defaults (flow Medium, mood Neutral, note 'Auto-logged by Hale').
    assert call(fake, "cycle_auto_log", day="2026-12-20")["logged"] is True
    assert call(fake, "cycle_auto_log", day="2026-12-20") == {
        "logged": False, "id": None, "date": "2026-12-20"}
    cycle = call(fake, "get_cycle")
    assert cycle["did"] and cycle["status"] == "done"
    logs = cycle["logs_that_day"]
    assert len(logs) == 1
    assert (logs[0]["flow"], logs[0]["mood"], logs[0]["notes"], logs[0]["symptoms"]) == (
        "Medium", "Neutral", "Auto-logged by Hale", [])
    assert fake.rows("cycle")[0]["date"] == "2026-12-20"


def test_auto_log_requires_active_tracking() -> None:
    fake = FakeHealthHub()
    fake.cycle_settings = {"period_tracking_active": False}
    assert call(fake, "get_cycle_settings") == {"period_tracking_active": False}
    assert call(fake, "cycle_auto_log", day="2026-12-20") == {
        "logged": False, "id": None, "date": "2026-12-20"}
    assert fake.rows("cycle") == []


def test_claim_respects_due_time_and_lookback_grace_minutes() -> None:
    fake = FakeHealthHub()
    now = datetime.now(timezone.utc)
    call(fake, "add_reminder", reminder={
        "body": "Future", "next_due": (now + timedelta(seconds=30)).isoformat()})
    call(fake, "add_reminder", reminder={
        "body": "Recent", "next_due": (now - timedelta(seconds=30)).isoformat()})
    call(fake, "add_reminder", reminder={
        "body": "Old", "next_due": (now - timedelta(minutes=5)).isoformat()})
    # 86_agent_reminders.sql: due = now - GREATEST(grace_min, 1) min < occ <= now,
    # so a recent past-due reminder is claimed, an older one only with a larger
    # grace, and a future one never.
    assert [row["body"] for row in call(fake, "claim_reminders", grace_min=2)["due"]] == [
        "Recent"]
    assert call(fake, "claim_reminders", grace_min=2)["due"] == []
    assert call(fake, "claim_reminders", grace_min=4)["due"] == []
    assert [row["body"] for row in call(fake, "claim_reminders", grace_min=10)["due"]] == [
        "Old"]
    assert call(fake, "claim_reminders", grace_min=100)["due"] == []
    # grace_min=0 clamps to GREATEST(0, 1) = 1 minute.
    call(fake, "add_reminder", reminder={
        "body": "Clamped", "next_due": (now - timedelta(seconds=30)).isoformat()})
    assert [row["body"] for row in call(fake, "claim_reminders", grace_min=0)["due"]] == [
        "Clamped"]


def test_ingest_pebble_sends_the_shaped_hh09a_contract_body() -> None:
    fake = FakeHealthHub()
    days = [{"date": "2026-12-20", "steps": 8000, "active_kcal": 320.5}]
    sessions = [{"pebble_id": "p1", "date": "2026-12-20",
                 "started_at": "2026-12-20T09:00:00+01:00",
                 "activity_type": "walking", "duration_min": 35.5}]
    assert call(fake, "ingest_pebble", days=days, sessions=sessions,
                person="@b:test") == fake.fixture("ingest_pebble")
    (recorded,) = fake.calls
    assert recorded["body"] == {"days": days, "sessions": sessions}
    assert recorded["query"].get("person") == "@b:test"
    # HH-09a PebbleBody defaults both lists, so an empty call is a valid no-op.
    assert call(fake, "ingest_pebble") == fake.fixture("ingest_pebble")
    assert fake.calls[-1]["body"] == {"days": [], "sessions": []}


def test_path_segments_are_validated_before_any_call() -> None:
    fake = FakeHealthHub()
    refused: list[tuple[str, dict[str, Any]]] = [
        ("put_cycle_advice", {"day": "20-12-2026", "phase": "x", "advice": "y"}),
        ("put_cycle_advice", {"day": "2026-02-30", "phase": "x", "advice": "y"}),
        ("delete_reminder", {"reminder_id": 0}),
        ("delete_reminder", {"reminder_id": True}),
        ("mark_reminder_sent", {"dispatch_id": -1, "status": "sent"}),
    ]
    for name, kwargs in refused:
        with pytest.raises(ValueError):
            call(fake, name, **kwargs)
    assert fake.calls == []  # the refused calls never reached the fake


def test_query_parameters_ride_along_recorded() -> None:
    fake = FakeHealthHub()
    call(fake, "get_activity_hourly", days=7, person="@b:test")
    call(fake, "get_derived", range="30d")
    assert fake.calls[0]["query"] == {"person": "@b:test", "days": "7"}
    assert fake.calls[1]["query"] == {"range": "30d"}


def test_a_section_25_error_raises_with_the_token_redacted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {
            "code": "rate_limited", "message": f"slow down, {TOKEN}"}})

    async def exercise() -> None:
        async with HealthHubClient(BASE, TOKEN, transport=httpx.MockTransport(handler)) as client:
            await client.refresh_nutrient_cache()

    with pytest.raises(HealthHubError) as caught:
        run(exercise())
    assert caught.value.kind == "rate_limited"
    assert caught.value.status == 429
    assert TOKEN not in str(caught.value)


def test_ingest_wellness_keeps_fields_nested_and_optional_keys() -> None:
    fake = FakeHealthHub()
    call(fake, "ingest_wellness", day="2026-12-20", fields={"sleep_score": 72.0},
         source="garmin", person="@b:test", sleep_state="primary",
         garmin_freshness="stale", raw={"sleep_source": {"state": "primary"}})
    (recorded,) = fake.calls
    assert recorded["body"] == {
        "date": "2026-12-20", "fields": {"sleep_score": 72.0}, "source": "garmin",
        "sleep_state": "primary", "garmin_freshness": "stale",
        "raw": {"sleep_source": {"state": "primary"}}}
