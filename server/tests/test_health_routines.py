"""HB-21a routine framework (05 §5.1): schedules/due slots, allowlists, conditions/zone,
run_now and the run_instruction wrapper. DB tests skip unless POSTGRES_DB is
biflok_tool_test and clean their people, jobs, principles and turns."""
from __future__ import annotations
import json
import os
import unittest
from unittest import mock
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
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

class Model:
    def __init__(self) -> None:
        self.requests: list[dict] = []
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": "Plain routine answer"}}]})

def row(routine: str = "track_guard") -> models.HealthRoutine:
    return models.HealthRoutine(id=1, person_key="p", routine=routine)

def run_entry(routine: str, slot: str, status: str, started_at: datetime | None = None) -> SimpleNamespace:
    return SimpleNamespace(routine=routine, run=SimpleNamespace(
        slot=slot, status=status, started_at=started_at))

def local(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo("UTC"))

class ScheduleAndAllowlistUnits(unittest.TestCase):
    def test_due_schedules_weekday_sunday_retry_and_slots(self):
        sunday, saturday = date(2026, 12, 20), date(2026, 12, 19)
        daily = routines.ROUTINE_SPECS["track_guard"]
        assert daily.due(local(sunday, 12, 59), row()) is None
        assert daily.due(local(sunday, 13, 0), row()) == "2026-12-20"
        weekly = routines.ROUTINE_SPECS["weekly"]
        assert models.ROUTINE_DEFAULTS["weekly"].weekday == 6  # 6 = Sunday
        assert weekly.due(local(saturday, 18, 0), row("weekly")) is None
        assert weekly.due(local(sunday, 17, 59), row("weekly")) is None
        assert weekly.due(local(sunday, 18, 0), row("weekly")) == "2026-12-20"
        evening = routines.ROUTINE_SPECS["evening"]
        assert evening.due(local(sunday, 20, 29), row("evening")) is None
        assert evening.due(local(sunday, 20, 30), row("evening")) == "2026-12-20"
        failed = [run_entry("evening", "2026-12-20", "failed")]
        assert evening.due(local(sunday, 21, 44), row("evening"), failed) is None
        assert evening.due(local(sunday, 21, 45), row("evening"), failed) == "2026-12-20@retry"
        assert evening.due(local(sunday, 21, 45), row("evening"),
                           [run_entry("evening", "2026-12-20", "ok")]) is None
        running = run_entry("evening", "2026-12-20", "running", datetime(2026, 12, 20, 20, 35, tzinfo=UTC))
        assert evening.due(local(sunday, 20, 50), row("evening"), [running]) is None
        assert evening.due(local(sunday, 20, 51), row("evening"), [running]) == "2026-12-20"
        assert evening.due(local(sunday, 21, 45), row("evening"), failed +
                           [run_entry("evening", "2026-12-20@retry", "failed")]) is None
        morning = routines.ROUTINE_SPECS["morning"]
        assert morning.due(local(sunday, 9, 0), row("morning")) == "2026-12-20@fallback"
        assert morning.due(local(sunday, 9, 0), row("morning"),
                           [run_entry("morning", "2026-12-20@weighin", "ok")]) is None
        assert morning.due(local(sunday, 9, 0), row("morning"),
                           [run_entry("morning", "2026-12-20@fallback", "failed")]) is None
        dinner = routines.ROUTINE_SPECS["dinner"]
        assert dinner.due(local(sunday, 20, 31), row("dinner")) is None
        assert dinner.due(local(sunday, 20, 31), row("dinner"),
                          [run_entry("evening", "2026-12-20", "ok")]) == "2026-12-20"
        twice = routines.ROUTINE_SPECS["cycle"]
        assert twice.due(local(sunday, 7, 11), row("cycle")) is None
        assert twice.due(local(sunday, 7, 12), row("cycle")) == "2026-12-20@07:12"
        assert twice.due(local(sunday, 19, 12), row("cycle")) == "2026-12-20@19:12"
        monthly = routines.ROUTINE_SPECS["about_reflection"]
        assert monthly.due(local(date(2026, 12, 2), 10, 0), row("about_reflection")) is None
        assert monthly.due(local(date(2026, 12, 1), 10, 0),
                           row("about_reflection")) == "2026-12-01"
        rem = routines.ROUTINE_SPECS["reminders"]
        assert rem.due(local(sunday, 12, 0), row("reminders")) == "2026-12-20T12:00"
        assert rem.due(local(sunday, 12, 1), row("reminders")) == "2026-12-20T12:00"
        assert rem.due(local(sunday, 12, 2), row("reminders")) == "2026-12-20T12:02"
    def test_allowlists_and_validation(self):
        routines.validate_allowlists()
        assert "health.thought" in routines.ROUTINE_SPECS["evening"].allowlist
        assert "health.workout_plan_set" in routines.ROUTINE_SPECS["evening"].allowlist
        assert "health.workout_plan_get" not in routines.ROUTINE_SPECS["evening"].allowlist
        assert routines.ROUTINE_SPECS["track_guard"].allowlist == ()
        weekly = set(routines.ROUTINE_SPECS["weekly"].allowlist)
        assert weekly == set(routines.WEEKLY_TOOLS) and len(weekly) == 9
        meal = set(routines.ROUTINE_SPECS["meal_week"].allowlist)
        assert {"pantry.low_stock", "pantry.expiring", "pantry.cook", "recipes.scale",
                "web_search", "web.fetch", "health.dinner_proposal"} <= meal
        assert not {"health.dinner_set", "health.meal_plan_set", "health.plan_week"} & meal
        assert routines.ROUTINE_SPECS["meal_week"].read_only is False
        assert routines.ROUTINE_SPECS["journal_summary"].allowlist == ()
        bad = {**routines.ROUTINE_SPECS, "morning": routines.RoutineSpec(
            "morning", "morning", routines.MORNING_TOOLS + ("health.nope",))}
        with self.assertRaises(routines.AllowlistError):
            routines.validate_allowlists(bad)
        with self.assertRaises(routines.AllowlistError):
            routines.validate_tool_ids(["health.thought"], routine="morning")
        with self.assertRaises(routines.AllowlistError):
            routines.validate_tool_ids(["health.day_log", "bogus.tool"])
        with self.assertRaises(routines.AllowlistError):
            routines.validate_allowlists({**routines.ROUTINE_SPECS, "morning": routines.RoutineSpec(
                "morning", "morning", routines.MORNING_TOOLS + ("health.thought",))})
        dry = routines.validate_tool_ids(None, routine="evening", dry_run=True)
        assert "health.thought" not in dry and "health.experiments" in dry
@requires_database
class RoutineCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person = f"hb21a-{uuid4().hex[:8]}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:k, 'Routine', 'adult')"),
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
        self.addCleanup(routines.HANDLERS.clear)
    async def cleanup(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner=:p"), {"p": self.person})
            await connection.execute(text("DELETE FROM turns WHERE id > :m"), {"m": self.turns})
            await connection.execute(text("DELETE FROM prompt_overrides WHERE key='health.routine.morning'"))
            await connection.execute(text("DELETE FROM people WHERE key=:p"), {"p": self.person})
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id='mediterranean'"))
            await connection.execute(text(
                "DELETE FROM health_principles WHERE kind='builtin' "
                "AND id = ANY(CAST(:ids AS text[])) AND id <> ALL(CAST(:kept AS text[]))"),
                {"ids": list(BUILTIN_IDS), "kept": self.had_builtins})
        hive_prompts.invalidate()
    async def connect(self) -> None:
        await store.ensure_profile(self.engine, self.person)
        await store.set_connection(self.engine, self.person,
                                   healthhub_account_id=self.account_id, healthhub_subject="@a:test")
    def state(self) -> SimpleNamespace:
        model = Model()
        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        self.addAsyncCleanup(client.aclose)
        self.model = model
        return SimpleNamespace(
            db=self.engine, settings=Settings(api_key="fixture", primary=Backend(
                url="http://model.test/v1", model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32),
            secret_box=self.box, configured_tools=[], model_overrides=None,
            model_role_endpoints={}, health_transport=httpx.MockTransport(self.fake.handler),
            health_bee=dict(BEE))
    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    async def execute(self, statement, **params):
        async with self.engine.begin() as connection:
            await connection.execute(text(statement), params)
    async def test_conditions_resolution_and_timezone_fallback(self):
        await self.connect()
        await self.execute("UPDATE people SET timezone='' WHERE key=:p", p=self.person)
        self.fake.profile = {"want_morning_brief": True, "want_evening_review": False,
                             "timezone": "Europe/Copenhagen"}
        self.fake.cycle_settings = {"period_tracking_active": True}
        state = self.state()
        state.lifehub_has_data = True
        conditions = await routines.resolve_conditions(state, self.person)
        assert conditions == {"morning": True, "evening": False, "cycle": True,
                              "lifehub_insights": True, "journal_summary": None}
        # Between periods the owner's cycle advice stays on.
        self.fake.cycle_settings = {"period_tracking_active": False}
        assert (await routines.resolve_conditions(state, self.person))["cycle"] is True
        assert await routines.person_zone(state, self.person) == "Europe/Copenhagen"
        await store.ensure_profile(self.engine, self.person)
        # No account is a known no; None is "nobody could say".
        state.lifehub_has_data = state.journal_has_entries = False
        other = f"hb21a-{uuid4().hex[:8]}"
        assert await routines.resolve_conditions(state, other) == {k: False for k in
                                                                   routines.CONDITIONAL_ROUTINES}
    async def test_run_now_unknown_unregistered_stub_and_unsupported_skip(self):
        await self.connect()
        state = self.state()
        async def stub(ctx):
            return "Stub brief"
        routines.register_handler("morning", stub)
        result = await routines.run_now(self.person, "morning", {"slot": "2026-12-21@manual"},
                                        state=state, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        assert result["status"] == "ok" and result["message_md"] == "Stub brief"
        assert await self.scalar("SELECT message_md FROM health_routine_runs WHERE id=:i",
                                 i=result["run_id"]) == "Stub brief"
        assert result["slot"] == "2026-12-21@manual"
        dated = await routines.run_now(self.person, "morning", {"date": "2026-12-20", "trigger": "reshuffle"},
                                       state=state, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        assert dated["slot"].startswith("2026-12-20@reshuffle:")
        dry = await routines.run_now(self.person, "morning", {"slot": "2026-12-21@dry"},
                                     state=state, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC), dry_run=True)
        assert dry["run_id"] is None and dry["slot"] == "2026-12-21@dry" and dry["status"] == "ok"
        assert await self.scalar("SELECT count(*) FROM health_routine_runs WHERE slot='2026-12-21@dry'") == 0
        with self.assertRaises(ValueError):
            await routines.run_now(self.person, "morning", {"slot": "not-a-slot"}, state=state)
        with self.assertRaises(routines.RoutineUnavailable):
            await routines.run_now(self.person, "brunch", state=state)
        routines.unregister_handler("meal_week")  # HG-09 registered it; restore below
        try:
            with self.assertRaises(routines.RoutineUnavailable):
                await routines.run_now(self.person, "meal_week", state=state)
        finally:
            routines.register_handler("meal_week", routines.meal_week)
        routines.unregister_handler("morning")
        with self.assertRaises(routines.RoutineUnavailable):
            await routines.run_now(self.person, "morning", state=state)
        async def unsupported(ctx):
            return await ctx.run_model()
        # meal_week has context since HG-09; mark it unsupported for this check only.
        routines.register_handler("meal_week", unsupported)
        saved_unsupported = routines.UNSUPPORTED_CONTEXT_RUNS
        routines.UNSUPPORTED_CONTEXT_RUNS = saved_unsupported | {"meal_week"}
        before = len(self.fake.calls)
        try:
            result = await routines.run_now(self.person, "meal_week",
                                            {"slot": "2026-12-21@meal"}, state=state,
                                            now=datetime(2026, 12, 21, 7, 0, tzinfo=UTC))
        finally:
            routines.UNSUPPORTED_CONTEXT_RUNS = saved_unsupported
            routines.register_handler("meal_week", routines.meal_week)
        assert result["status"] == "skipped" and len(self.fake.calls) == before
    async def test_run_model_writes_without_tools_after_the_lookups_spent_the_budget(self):
        await self.connect()
        state = self.state()
        async def model_evening(ctx):
            return await ctx.run_model()
        spent = {"outcome": "budget_exceeded", "raw": "", "trace_id": 1}
        written = {"outcome": "success", "raw": "The review.", "trace_id": 2}
        slot, now = {"slot": "2026-12-21@budget"}, datetime(2026, 12, 21, 20, 0, tzinfo=UTC)
        with mock.patch.dict(routines.HANDLERS, {"evening": model_evening}):
            with mock.patch("biflok.hive.runner.run_instruction",
                            mock.AsyncMock(side_effect=[spent, written])) as run:
                result = await routines.run_now(self.person, "evening", slot, state=state, now=now, dry_run=True)
            assert (result["status"], result["message_md"]) == ("ok", "The review.")
            first, second = run.await_args_list
            assert first.args[3] and second.args[3] == []
            assert routines.LOOKUPS_DONE in second.kwargs["user_context"]
            with mock.patch("biflok.hive.runner.run_instruction", mock.AsyncMock(return_value=spent)) as run:
                result = await routines.run_now(self.person, "evening", slot, state=state, now=now, dry_run=True)
            assert result["reason"] == "budget_exceeded" and run.await_count == 2
    async def test_run_model_treats_runner_failure_without_raw_as_failed(self):
        await self.connect()
        state = self.state()
        async def model_morning(ctx):
            return await ctx.run_model()
        routines.register_handler("morning", model_morning)
        failed = {"outcome": "failed", "message": "", "summary": "no usable tools", "error": "no usable tools", "trace_id": None}
        with mock.patch("biflok.hive.runner.run_instruction", mock.AsyncMock(return_value=failed)):
            result = await routines.run_now(self.person, "morning", {"slot": "2026-12-21@fail"},
                                            state=state, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        assert result["status"] == "failed" and result["reason"] == "model_did_not_answer"
    async def test_run_instruction_narrows_tools_and_uses_routine_prompt(self):
        await self.connect()
        state = self.state()
        result = await routines.run_instruction(
            state, self.person, "Routine instruction", routine="morning",
            bee=state.health_bee, user_context="CTX BLOCK")
        assert result.get("raw") == "Plain routine answer"
        request = self.model.requests[-1]
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert "health.day_log" in names and names <= set(routines.MORNING_TOOLS)
        assert "health.meal_plan_set" not in names
        assert request["response_format"] == {"type": "text"}
        system = request["messages"][0]["content"]
        assert "BEE PROMPT" in system and "Routine instruction" in system
        assert any("CTX BLOCK" in m["content"] for m in request["messages"] if m["role"] == "user")
        await routines.run_instruction(state, self.person, "Evening", routine="evening",
                                       bee=state.health_bee, dry_run=True)
        names = {tool["function"]["name"] for tool in self.model.requests[-1]["tools"]}
        assert "health.thought" not in names and "health.meal_plan_set" not in names
        assert names <= set(routines.EVENING_TOOLS) - {"health.thought", "health.meal_plan_set",
                                                       "health.workout_plan_set"}
        async def model_morning(ctx):
            return await ctx.run_model()
        routines.register_handler("morning", model_morning)
        done = await routines.run_now(self.person, "morning", {"slot": "2026-12-21@weighin"},
                                      state=state, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        assert done["status"] == "ok" and done["message_md"] == "Plain routine answer" and done["trace_id"] is not None
        assert any(call["method"] == "GET" and call["path"] == "/context"
                   for call in self.fake.calls)
        assert health_prompt.HEALTH_ROUTINE_MORNING in self.model.requests[-1]["messages"][0]["content"]
        await self.execute("INSERT INTO prompt_overrides (key, body, rev, updated_at) "
                           "VALUES ('health.routine.morning', 'OVERRIDE BODY', 11, now()) "
                           "ON CONFLICT (key) DO UPDATE SET body=EXCLUDED.body")
        over = await routines.run_now(self.person, "morning", {"slot": "2026-12-21@override"},
                                      state=state, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        system = self.model.requests[-1]["messages"][0]["content"]
        assert over["status"] == "ok" and "OVERRIDE BODY" in system and health_prompt.HEALTH_ROUTINE_MORNING not in system
        long_text = "START " + "x" * 9000 + " LONG END"
        await routines.run_instruction(state, self.person, long_text, routine="track_guard",
                                       bee=state.health_bee)
        request = self.model.requests[-1]
        assert long_text in request["messages"][0]["content"]
        assert request["messages"][1]["content"].startswith("Run the scheduled track_guard routine.")
if __name__ == "__main__":
    unittest.main()
