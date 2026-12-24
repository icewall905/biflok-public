"""HB-27 evening review and dinner proposal routines (05 §5.3-§5.4, n8n dietcoachEve001)."""
from __future__ import annotations
import asyncio, json, os, subprocess, sys, unittest
from datetime import UTC, datetime, timedelta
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
from biflok.health import delivery, models, pii, prompt as health_prompt, routines, store, webhooks
from biflok.health.principles import BUILTIN_IDS
from biflok.hive import prompts as hive_prompts
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from fixtures.fake_healthhub import FakeHealthHub
from test_calendar import icalendar, multistatus
requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BEE = {"id": "", "prompt": "BEE PROMPT", "pack": None, "model_role": "primary", "budget": None,
       "tool_grants": ["health.*", "pantry.*", "web_search", "web.fetch", "weather",
                       "recipes.scale", "calendar.*"]}
TZ = ZoneInfo("Europe/Copenhagen")
LINE = 'Proposed "Torsk med kartofler" for dinner on 2026-12-22.'
VALID_PROPOSAL = {
    "name": "Torsk med kartofler", "notes": "Bake the cod 18 min. 220 g cod for Alice, 160 g for Bob.",
    "ingredients": [{"name": "torsk", "g": 400}, {"name": "olive oil", "g": 15}], "effort_min": 25,
    "macros": {"@a:test": {"kcal": 420, "protein_g": 38, "carbs_g": 30, "fat_g": 18, "fiber_g": 4},
               "@b:test": {"kcal": 310, "protein_g": 28}}}
EVENING_FAILED = {"outcome": "failed", "message": "", "summary": "no usable tools",
                  "error": "no usable tools", "trace_id": None}
class Model:
    def __init__(self, texts: list[str] | None = None) -> None:
        self.requests: list[dict] = []; self.texts = list(texts or ["## Numbers\nEvening line"])
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        text = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})
class EveningDinnerUnits(unittest.TestCase):
    def test_registration_due_slots_and_allowlists(self):
        code = ("from biflok.health import routines; "
                "assert routines.handler_for('evening').__name__ == 'evening'; "
                "assert routines.handler_for('dinner').__name__ == 'dinner'; "
                "assert {'health.thought','health.workout_plan_set'} <= set(routines.EVENING_TOOLS); "
                "assert 'health.dinner_proposal' in routines.DINNER_TOOLS; "
                "assert 'health.dinner_set' not in routines.DINNER_TOOLS; routines.validate_allowlists()")
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=60)
        evening, dinner = routines.ROUTINE_SPECS["evening"], routines.ROUTINE_SPECS["dinner"]
        row = models.HealthRoutine(id=1, person_key="p", routine="evening")
        drow = models.HealthRoutine(id=2, person_key="p", routine="dinner")
        local = lambda h, m: datetime(2026, 12, 21, h, m, tzinfo=TZ)
        entry = lambda r, s, st: SimpleNamespace(routine=r, run=SimpleNamespace(slot=s, status=st, started_at=None))
        assert evening.due(local(20, 29), row) is None; assert evening.due(local(20, 30), row) == "2026-12-21"
        failed = [entry("evening", "2026-12-21", "failed")]
        assert evening.due(local(21, 44), row, failed) is None
        assert evening.due(local(21, 45), row, failed) == "2026-12-21@retry"
        done = [entry("evening", "2026-12-21", "ok")]
        assert evening.due(local(21, 45), row, done) is None
        assert evening.due(local(21, 45), row, failed + [entry("evening", "2026-12-21@retry", "ok")]) is None
        assert dinner.due(local(20, 31), drow) is None; assert dinner.due(local(20, 31), drow, done) == "2026-12-21"
        assert dinner.due(local(20, 31), drow, done + [entry("dinner", "2026-12-21", "ok")]) is None
        utc = datetime(2026, 12, 21, 19, 30, tzinfo=UTC).astimezone(TZ)
        assert utc.strftime("%H:%M") == "20:30" and evening.due(utc, row) == "2026-12-21"
    def test_evening_context_projection_and_trim(self):
        payload = {"blocks": {"profile": {"kcal_target": 1900, "protein_floor_g": 140},
            "day_open": {"written_at": "20:30", "day_is_over": False, "logged_kcal_so_far": 1200,
                         "logged_protein_so_far": 80, "planned_still_to_come_kcal": 300,
                         "habit_after_2030": {"median_kcal": 200, "days_with_late_intake": 6},
                         "plan_today": [{"meal_type": "snack", "recipe_name": "Yoghurt", "logged": False}]},
            "dashboard_plan": [{"date": "2026-12-21", "meal": "snack", "kcal": 150}]}}
        note = routines.evening_context_note(payload, "2026-12-21", written_at="20:30")
        assert "THE DAY IS NOT OVER:" in note and "PROJECTED END OF DAY:" in note
        assert "plan_today" in note and "150 kcal" in note
        assert "1350 kcal by bedtime" in note and "1900" in note and "140 g" in note
        fallback = routines.evening_context_note({"blocks": {
            "summaries": [{"date": "2026-12-21", "kcal_in": 900, "protein_g": 60}],
            "week_board": [{"date": "2026-12-21", "slots": [
                {"state": "PLANNED", "kcal": 300}, {"state": "EATEN", "kcal": 500}, {"state": "EMPTY", "kcal": 100}]}],
            "food": [{"date": "2026-12-19", "time": "21:00", "kcal": 100},
                     {"date": "2026-12-20", "time": "20:45", "kcal": 200}],
            "profile": {"kcal_target": 2000}}}, "2026-12-21")
        assert "THE DAY IS NOT OVER:" in fallback and "900 kcal logged so far" in fallback
        assert "300 kcal of today's plan not yet logged" in fallback and "1200 kcal by bedtime" in fallback
        assert "2000" in fallback
        # HealthHub's real shape: no day_open, and the same meals in both plan and week_board.
        meals = [("breakfast", 430), ("lunch", 750), ("snack", 300)]
        plan = [{"date": "2026-12-21", "meal_type": meal, "kcal": kcal} for meal, kcal in meals]
        def board(*eaten: str) -> list[dict]:
            return [{"date": "2026-12-21", "slots": [
                {"meal": meal, "kcal": kcal, "state": "eaten" if meal in eaten else "planned"}
                for meal, kcal in meals] + [{"meal": "dinner", "kcal": None, "state": "EMPTY"}]}]
        logged = [{"meal_type": "breakfast", "logged_items": "skyr", "logged_kcal": 430}]
        for name, blocks, expected in (
            ("both, nothing eaten", {"plan": plan, "week_board": board()}, "1480 kcal of today's plan"),
            ("both, breakfast eaten", {"plan": plan, "week_board": board("breakfast"),
                                       "today_meals": logged}, "1050 kcal of today's plan"),
            ("all eaten", {"plan": plan, "week_board": board("breakfast", "lunch", "snack")},
             "nothing expected after this"),
            ("plan only", {"plan": plan, "today_meals": logged}, "1050 kcal of today's plan"),
        ):
            with self.subTest(name):
                assert expected in routines.evening_context_note({"blocks": blocks}, "2026-12-21")
        habit = routines.evening_context_note({"blocks": {
            "summaries": [{"date": "2026-12-21", "kcal_in": 900, "protein_g": 60}],
            "food": [{"date": "2026-12-19", "time": "21:00", "kcal": 100},
                     {"date": "2026-12-20", "time": "20:45", "kcal": 200}],
            "profile": {"kcal_target": 2000}}}, "2026-12-21")
        assert "150 kcal typical after 20:30 (seen on 2 of the last 21 days)" in habit
        assert "1050 kcal by bedtime" in habit
        assert routines.trim_evening_review("  <think>secret</think>\n## Numbers\nGood  ") == "## Numbers\nGood"
    def test_dinner_proposal_validation_requires_grams_and_accepts_macro_superset(self):
        parsed = routines.parse_dinner_proposal("```json\n" + json.dumps(VALID_PROPOSAL) + "\n```")
        assert parsed.name == VALID_PROPOSAL["name"]
        assert parsed.macros["@a:test"].fiber_g == 4 and parsed.macros["@b:test"].carbs_g is None
        assert routines.parse_dinner_proposal(
            "<think>plan</think>Here it is: " + json.dumps(VALID_PROPOSAL)).name == VALID_PROPOSAL["name"]
        bad = [{**VALID_PROPOSAL, "ingredients": [{"name": "torsk"}]},
               {**VALID_PROPOSAL, "ingredients": [{"name": "torsk", "g": 0}]},
               {**VALID_PROPOSAL, "ingredients": [{"name": "torsk", "g": True}]},
               {**VALID_PROPOSAL, "ingredients": [{"name": "", "g": 400}]},
               {**VALID_PROPOSAL, "ingredients": []}, {**VALID_PROPOSAL, "name": "  "},
               {**VALID_PROPOSAL, "notes": ""}, {**VALID_PROPOSAL, "macros": {}},
               {**VALID_PROPOSAL, "macros": {"@a:test": {"kcal": 400}}},
               {**VALID_PROPOSAL, "effort_min": -1}, {**VALID_PROPOSAL, "extra": "nope"}]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                routines.parse_dinner_proposal(json.dumps(value))
        for raw in ("not json at all", "", None, {"name": "x"}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                routines.parse_dinner_proposal(raw)
@requires_database
class EveningDinnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # Names of people an earlier run left behind would be masked in the prompts too.
        names = mock.patch.object(pii, "household_names", mock.AsyncMock(return_value=("Mona",)))
        names.start(); self.addCleanup(names.stop)
        webhooks.reset_rate_limits()
        self.engine = create_async_engine(database_url()); self.addAsyncCleanup(self.engine.dispose)
        self.person, self.other = f"hb27-{uuid4().hex[:8]}", f"hb27-{uuid4().hex[:8]}"
        self.subject, self.other_subject = f"@hb27:{uuid4().hex[:8]}", f"@hb27:{uuid4().hex[:8]}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        self.registered = []
        for name, function in (("evening", routines.evening), ("dinner", routines.dinner)):
            if routines.handler_for(name) is None:
                routines.register_handler(name, function); self.registered.append(name)
        self.accounts = {}
        for key in (self.person, self.other):
            async with self.engine.begin() as connection:
                await connection.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, 'Mona', 'adult', 'Europe/Copenhagen')"), {"k": key})
                self.accounts[key] = int(await connection.scalar(
                    text("INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                         "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec) RETURNING id"),
                    {"p": key, "cfg": json.dumps({"url": "https://health.example"}),
                     "sec": self.box.encrypt("healthhub-fixture-token")}))
        async with self.engine.connect() as connection:
            self.had_stub = await connection.scalar(text(
                "SELECT count(*) FROM health_principles WHERE id = 'mediterranean'")) or 0
            self.had_builtins = [r[0] for r in await connection.execute(text(
                "SELECT id FROM health_principles WHERE id = ANY(CAST(:ids AS text[]))"), {"ids": list(BUILTIN_IDS)})]
            self.turns = await connection.scalar(text("SELECT coalesce(max(id),0) FROM turns"))
        self.addAsyncCleanup(self.cleanup); await self.connect(self.person, self.subject)
    async def connect(self, person: str, subject: str) -> None:
        await store.ensure_profile(self.engine, person)
        await store.set_connection(self.engine, person, healthhub_account_id=self.accounts[person],
                                   healthhub_subject=subject)
    async def cleanup(self) -> None:
        for name in self.registered:
            routines.unregister_handler(name)
        webhooks.reset_rate_limits()
        async with self.engine.begin() as connection:
            keys = [self.person, self.other]
            for sql, params in [
                ("DELETE FROM jobs WHERE owner = ANY(CAST(:keys AS text[]))", {"keys": keys}),
                ("DELETE FROM turns WHERE id > :m", {"m": self.turns}),
                ("DELETE FROM prompt_overrides WHERE key IN ('health.routine.evening', 'health.routine.dinner')", {}),
                ("DELETE FROM settings WHERE key = :key", {"key": webhooks.SETTINGS_KEY}),
                ("DELETE FROM settings_revisions WHERE section = :section", {"section": webhooks.SETTINGS_SECTION}),
                ("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))", {"keys": keys}),
                ("DELETE FROM health_principles WHERE kind = 'builtin' AND id = ANY(CAST(:ids AS text[])) "
                 "AND id <> ALL(CAST(:kept AS text[]))", {"ids": list(BUILTIN_IDS), "kept": self.had_builtins}),
            ]:
                await connection.execute(text(sql), params)
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id = 'mediterranean'"))
        hive_prompts.invalidate()
    def state(self, model: Model | None = None, hub_transport=None):
        model = model or Model()
        client = httpx.AsyncClient(transport=httpx.MockTransport(model)); self.addAsyncCleanup(client.aclose); self.model = model
        return SimpleNamespace(db=self.engine, settings=Settings(api_key=SecretStr("fixture"), primary=Backend(
                url=AnyHttpUrl("http://model.test/v1"), model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32), secret_box=self.box,
            configured_tools=[], model_overrides=None, model_role_endpoints={},
            health_transport=hub_transport or httpx.MockTransport(self.fake.handler), health_bee=dict(BEE))
    async def scalar(self, statement, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)
    async def row(self, statement, **params):
        async with self.engine.connect() as connection:
            return (await connection.execute(text(statement), params)).mappings().one()
    def calls(self, method: str, path: str) -> list[dict]:
        return [c for c in self.fake.calls if (c["method"], c["path"]) == (method, path)]
    async def only_routines(self, *names: str) -> None:
        for row in await store.list_routines(self.engine, self.person):
            if row.routine not in names and row.enabled:
                await store.update_routine(self.engine, self.person, row.routine,
                                           models.RoutineUpdate(version=row.version, enabled=False))
    async def evening_slots(self) -> list[tuple[str, str]]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("SELECT u.slot, u.status FROM health_routine_runs u "
                "JOIN health_routines r ON r.id=u.routine_id WHERE r.person_key=:p AND r.routine='evening' "
                "ORDER BY u.slot"), {"p": self.person})
            return [(row[0], row[1]) for row in rows]
    async def test_evening_recompute_before_run_saves_report_and_dm(self):
        state = self.state(Model(["  ## Numbers\nAll good tonight.  "]))
        result = await routines.run_now(self.person, "evening", {"slot": "2026-12-21"}, state=state,
                                        now=datetime(2026, 12, 21, 19, 30, tzinfo=UTC))  # 20:30 Copenhagen
        assert result["status"] == "ok" and result["trace_id"] is not None
        assert result["message_md"] == "## Numbers\nAll good tonight."
        recompute = self.calls("POST", "/days/2026-12-21/recompute")
        assert len(recompute) == 1 and recompute[0]["idempotency_key"]
        assert recompute[0]["query"] == {"person": self.person} and recompute[0]["body"] == {}
        contexts, reports = self.calls("GET", "/context"), self.calls("POST", "/reports")
        assert len(contexts) == 1 and len(reports) == 1
        paths = [(c["method"], c["path"]) for c in self.fake.calls]
        assert paths.index(("POST", "/days/2026-12-21/recompute")) < paths.index(
            ("GET", "/context")) < paths.index(("POST", "/reports"))
        assert reports[0]["body"] == {"date": "2026-12-21", "kind": "evening",
                                      "body_md": "## Numbers\nAll good tonight."}
        assert reports[0]["query"] == {"person": self.person} and reports[0]["idempotency_key"]
        request = self.model.requests[0]
        assert health_prompt.HEALTH_ROUTINE_EVENING in request["messages"][0]["content"]
        user = request["messages"][1]["content"]
        assert "THE DAY IS NOT OVER:" in user and "PROJECTED END OF DAY:" in user
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert {"health.thought", "health.workout_plan_set", "health.meal_plan_set",
                "health.day_log"} <= names <= set(routines.EVENING_TOOLS)
        run = await self.row("SELECT u.status, u.message_md, u.trace_id, u.job_id FROM health_routine_runs u "
            "JOIN health_routines r ON r.id=u.routine_id WHERE r.person_key=:p AND r.routine='evening' "
            "AND u.slot='2026-12-21'", p=self.person)
        assert run["status"] == "ok" and run["message_md"] == result["message_md"]
        assert run["trace_id"] is not None and run["job_id"] is not None
        job_msg = await self.scalar("SELECT message FROM jobs WHERE id=:id", id=run["job_id"])
        assert job_msg.startswith(result["message_md"]) and job_msg.endswith("full text on the Health page")
    async def test_evening_context_has_the_persons_calendar(self):
        home = "https://cloud.example/remote.php/dav/calendars/me/personal"
        async with self.engine.begin() as connection:
            await connection.execute(text("INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                "VALUES (:p, 'caldav', 'Cal', CAST(:cfg AS jsonb), :sec)"),
                {"p": self.person, "cfg": json.dumps({"url": home, "username": "me"}),
                 "sec": self.box.encrypt("calendar-fixture-password")})
        state = self.state(Model(["## Numbers\nReview"]))
        state.caldav_transport = httpx.MockTransport(lambda request: httpx.Response(207, text=multistatus(
            ("/a.ics", icalendar(uid="a", summary="Dentist", start="20261222T090000Z", end="20261222T100000Z")))))
        moment = datetime(2026, 12, 21, 19, 30, tzinfo=UTC)
        await routines.run_now(self.person, "evening", state=state, now=moment, dry_run=True)
        user = self.model.requests[0]["messages"][1]["content"]
        assert "CALENDAR (next 7 days):" in user and "Tue 2026-12-22 10:00-11:00: Dentist" in user
        # Without a calendar account the week is unknown, not free.
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM person_accounts WHERE person_key=:p AND kind='caldav'"),
                                     {"p": self.person})
        result = await routines.run_now(self.person, "evening", state=state, now=moment, dry_run=True)
        assert result["status"] == "ok"
        assert "CALENDAR (next 7 days): not checked." in self.model.requests[-1]["messages"][1]["content"]
    async def test_evening_primary_failure_retries_2145_then_success_skips_retry(self):
        from biflok.health import worker
        await self.only_routines("evening"); state = self.state(Model(["## Numbers\nRetry review"]))
        with mock.patch("biflok.hive.runner.run_instruction", mock.AsyncMock(return_value=EVENING_FAILED)):
            await asyncio.wait_for(worker.tick(state, now=datetime(2026, 12, 21, 19, 30, tzinfo=UTC)), 10)
        assert await self.evening_slots() == [("2026-12-21", "failed")]
        assert len(self.calls("POST", "/days/2026-12-21/recompute")) == 1 and not self.calls("POST", "/reports")
        await asyncio.wait_for(worker.tick(state, now=datetime(2026, 12, 21, 20, 44, tzinfo=UTC)), 10)
        assert await self.evening_slots() == [("2026-12-21", "failed")]
        await asyncio.wait_for(worker.tick(state, now=datetime(2026, 12, 21, 20, 45, tzinfo=UTC)), 10)
        assert await self.evening_slots() == [("2026-12-21", "failed"), ("2026-12-21@retry", "ok")]
        assert len(self.calls("POST", "/days/2026-12-21/recompute")) == 2
        reports = self.calls("POST", "/reports")
        assert len(reports) == 1 and reports[0]["body"]["body_md"] == "## Numbers\nRetry review"
        assert len(self.model.requests) == 1
        await asyncio.wait_for(worker.tick(state, now=datetime(2026, 12, 21, 20, 46, tzinfo=UTC)), 10)
        assert await self.evening_slots() == [("2026-12-21", "failed"), ("2026-12-21@retry", "ok")]
        assert len(self.calls("POST", "/days/2026-12-21/recompute")) == 2 and len(self.model.requests) == 1
    async def test_evening_primary_success_skips_2145_retry(self):
        from biflok.health import worker
        await self.only_routines("evening"); state = self.state(Model(["## Numbers\nPrimary review"]))
        first = await routines.run_now(self.person, "evening", {"slot": "2026-12-21"}, state=state,
                                       now=datetime(2026, 12, 21, 19, 30, tzinfo=UTC))
        assert first["status"] == "ok"
        before = (len(self.calls("POST", "/days/2026-12-21/recompute")), len(self.model.requests))
        await asyncio.wait_for(worker.tick(state, now=datetime(2026, 12, 21, 20, 45, tzinfo=UTC)), 10)
        assert (len(self.calls("POST", "/days/2026-12-21/recompute")), len(self.model.requests)) == before
        assert await self.evening_slots() == [("2026-12-21", "ok")]
    async def test_dinner_proposal_validated_posted_and_never_calls_dinner_set(self):
        state = self.state(Model([json.dumps(VALID_PROPOSAL)]))
        result = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21"}, state=state,
                                        now=datetime(2026, 12, 21, 19, 35, tzinfo=UTC))
        assert result["status"] == "ok" and result["trace_id"] is not None and result["message_md"] == LINE
        state_calls = self.calls("GET", "/dinners")
        assert len(state_calls) == 1 and state_calls[0]["query"] == {
            "person": self.person, "from": "2026-12-22", "days": "1"}
        open_calls = self.calls("GET", "/dinners/proposals")
        assert len(open_calls) == 1 and open_calls[0]["query"] == {"person": self.person, "open": "true"}
        posts = self.calls("POST", "/dinners/proposals")
        assert len(posts) == 1 and posts[0]["query"] == {"person": self.person} and posts[0]["idempotency_key"]
        assert posts[0]["body"] == {
            "date": "2026-12-22", "meal": "dinner", "name": "Torsk med kartofler",
            "notes": VALID_PROPOSAL["notes"], "effort_min": 25,
            "ingredients": [{"name": "torsk", "g": 400.0}, {"name": "olive oil", "g": 15.0}],
            "macros": {"@a:test": {"kcal": 420.0, "protein_g": 38.0, "carbs_g": 30.0, "fat_g": 18.0, "fiber_g": 4.0},
                       "@b:test": {"kcal": 310.0, "protein_g": 28.0}}}
        assert not any(c["method"] == "PUT" and c["path"].startswith("/dinners/") for c in self.fake.calls)
        assert not any(c["path"] == "/dinners/2026-12-22" for c in self.fake.calls)
        request = self.model.requests[0]
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert names == set(routines.DINNER_TOOLS) and "health.dinner_set" not in names
        assert health_prompt.HEALTH_ROUTINE_DINNER in request["messages"][0]["content"]
        assert "2026-12-22" in request["messages"][0]["content"]
        stored = self.fake.rows("proposals")[-1]
        assert stored["name"] == "Torsk med kartofler" and stored["meal"] == "dinner" and stored["date"] == "2026-12-22"
        run = await self.row("SELECT u.status, u.job_id FROM health_routine_runs u JOIN health_routines r "
            "ON r.id=u.routine_id WHERE r.person_key=:p AND r.routine='dinner' AND u.slot='2026-12-21'", p=self.person)
        assert run["status"] == "ok" and run["job_id"] is not None
        assert await self.scalar("SELECT message FROM jobs WHERE id=:id", id=run["job_id"]) == LINE + delivery.FULL_TEXT_NOTE
    async def test_dinner_invalid_proposal_is_safe_and_not_posted(self):
        bad_responses = [json.dumps({**VALID_PROPOSAL, "ingredients": [{"name": "torsk"}]}),
                         json.dumps({**VALID_PROPOSAL, "ingredients": []})]
        for index, response in enumerate(bad_responses):
            state = self.state(Model([response]))
            result = await routines.run_now(self.person, "dinner", {"slot": f"2026-12-21@bad{index}"},
                                            state=state, now=datetime(2026, 12, 22, 19, 35, tzinfo=UTC))
            assert result["status"] == "failed" and result["reason"] == routines.DINNER_INVALID_PROPOSAL
            assert result["trace_id"] is not None and result["message_md"] is None
        assert not self.calls("POST", "/dinners/proposals") and not self.calls("POST", "/reports")
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 0
        assert await self.scalar("SELECT count(*) FROM health_routine_runs u JOIN health_routines r "
            "ON r.id=u.routine_id WHERE r.person_key=:p AND r.routine='dinner' AND u.status='failed'", p=self.person) == 2
    async def test_dinner_slot_skips_when_tomorrow_dinner_is_planned(self):
        self.fake.collections["dinners"] = {"2026-12-22": {"date": "2026-12-22", "recipe_name": "Stew", "set_by": "Alice"}}
        state = self.state(Model([json.dumps(VALID_PROPOSAL)]))
        result = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21"}, state=state,
                                        now=datetime(2026, 12, 21, 19, 35, tzinfo=UTC))
        assert result["status"] == "skipped" and result["reason"] == routines.DINNER_PLANNED
        assert self.model.requests == [] and not self.calls("POST", "/dinners/proposals")
    async def test_second_persons_dinner_slot_skips_when_proposal_is_open(self):
        await self.connect(self.other, self.other_subject)
        state = self.state(Model([json.dumps(VALID_PROPOSAL)])); now = datetime(2026, 12, 21, 19, 35, tzinfo=UTC)
        first = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21"}, state=state, now=now)
        assert first["status"] == "ok" and len(self.calls("POST", "/dinners/proposals")) == 1
        second = await routines.run_now(self.other, "dinner", {"slot": "2026-12-21"}, state=state, now=now)
        assert second["status"] == "skipped" and second["reason"] == routines.DINNER_PROPOSAL_OPEN
        assert len(self.calls("POST", "/dinners/proposals")) == 1 and len(self.model.requests) == 1
        assert len(self.calls("GET", "/context")) == 1
        stored = self.fake.rows("proposals"); assert len(stored) == 1 and stored[0]["status"] == "open"
    async def test_evening_dinner_sequence_appends_line_to_one_dm(self):
        from biflok.health import worker
        await self.only_routines("evening", "dinner")
        state = self.state(Model(["## Numbers\nEvening review", json.dumps(VALID_PROPOSAL)]))
        now = datetime(2026, 12, 21, 19, 30, tzinfo=UTC)
        await asyncio.wait_for(worker.tick(state, now=now), 10)
        entries, _ = await store.list_activity(self.engine, self.person, limit=20)
        evening = next(e.run for e in entries if e.routine == "evening" and e.run.slot == "2026-12-21")
        dinner = next(e.run for e in entries if e.routine == "dinner" and e.run.slot == "2026-12-21")
        assert evening.status == "ok" and dinner.status == "ok"
        assert evening.job_id is not None and dinner.job_id == evening.job_id
        assert evening.message_md == "## Numbers\nEvening review\n\n" + LINE
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 1
        assert await self.scalar("SELECT message FROM jobs WHERE id=:id", id=evening.job_id) == evening.message_md + delivery.FULL_TEXT_NOTE
        await asyncio.wait_for(worker.tick(state, now=now + timedelta(minutes=1)), 10)
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 1
    async def test_dinner_line_appends_to_queued_evening_and_falls_back_when_sent(self):
        state = self.state(Model(["## Numbers\nEvening review", json.dumps(VALID_PROPOSAL)]))
        now = datetime(2026, 12, 21, 19, 30, tzinfo=UTC)
        await routines.run_now(self.person, "evening", {"slot": "2026-12-21"}, state=state, now=now)
        run = await self.row("SELECT u.id, u.job_id FROM health_routine_runs u JOIN health_routines r "
            "ON r.id=u.routine_id WHERE r.person_key=:p AND r.routine='evening' AND u.slot='2026-12-21'", p=self.person)
        dinner = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21@append"}, state=state,
                                       now=now + timedelta(minutes=1))
        assert dinner["status"] == "ok" and dinner["message_md"] == LINE
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 1
        assert await self.scalar("SELECT message FROM jobs WHERE id=:id", id=run["job_id"]) == (
            "## Numbers\nEvening review\n\n" + LINE + delivery.FULL_TEXT_NOTE)
        assert await self.scalar("SELECT message_md FROM health_routine_runs WHERE id=:id", id=run["id"]) == (
            "## Numbers\nEvening review\n\n" + LINE)
        async with self.engine.begin() as connection:
            await connection.execute(text("UPDATE jobs SET status='delivered', delivered_at=now(), "
                "notify_status='sent', notified_at=now() WHERE id=:id"), {"id": run["job_id"]})
        lunch_slot, lunch_now = "2026-12-21@reshuffle:abc", now + timedelta(minutes=2)
        lunch = await routines.run_now(self.person, "dinner", {"slot": lunch_slot, "date": "2026-12-21",
            "meal": "lunch"}, state=state, now=lunch_now)
        assert lunch["status"] == "ok"
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 2
        drow = await self.row("SELECT r.id, u.job_id FROM health_routine_runs u JOIN health_routines r "
            "ON r.id=u.routine_id WHERE r.person_key=:p AND r.routine='dinner' AND u.slot=:s", p=self.person, s=lunch_slot)
        assert drow["job_id"] != run["job_id"]
        assert await self.scalar("SELECT message FROM jobs WHERE id=:id", id=drow["job_id"]) == lunch["message_md"] + delivery.FULL_TEXT_NOTE
        again = await delivery.deliver_dinner_line(self.engine, self.person, drow["id"], lunch_slot,
                                                   lunch["message_md"], day="2026-12-21", now=lunch_now)
        assert again == drow["job_id"]
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 2
    async def test_reshuffle_webhook_real_dinner_handler_proposes_lunch(self):
        assert routines.handler_for("dinner") is routines.dinner
        model = Model([json.dumps(VALID_PROPOSAL)]); state = self.state(model); app = create_app()
        for key, value in vars(state).items():
            setattr(app.state, key, value)
        app.dependency_overrides[auth.session_user] = lambda: {"username": "hb27-admin", "role": "admin"}
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")
        self.addAsyncCleanup(api.aclose)
        try:
            rotated = await api.post("/admin/api/health/webhooks/reshuffle/rotate")
            assert rotated.status_code == 200, rotated.text
            body = {"person": self.subject, "date": "2026-12-21", "meal": "lunch", "feedback": "too heavy",
                    "text": "pasta", "planned": "pasta", "agreed": True}
            accepted = await api.post("/hooks/health/reshuffle", json=body,
                                      headers={"Authorization": f"Bearer {rotated.json()['token']}"})
            assert accepted.status_code == 202, accepted.text
            slot = accepted.json()["slot"]; assert slot.startswith("2026-12-21@reshuffle:")
            for _ in range(100):
                if not getattr(app.state, "health_webhook_tasks", set()):
                    break
                await asyncio.sleep(0.02)
            assert not getattr(app.state, "health_webhook_tasks", set())
            posts = self.calls("POST", "/dinners/proposals")
            assert len(posts) == 1 and posts[0]["query"] == {"person": self.person}
            assert posts[0]["body"]["date"] == "2026-12-21" and posts[0]["body"]["meal"] == "lunch"
            assert posts[0]["body"]["name"] == VALID_PROPOSAL["name"]
            assert posts[0]["body"]["ingredients"] == [{"name": "torsk", "g": 400.0}, {"name": "olive oil", "g": 15.0}]
            assert not self.calls("GET", "/dinners")
            assert not any(c["method"] == "PUT" and c["path"].startswith("/dinners/") for c in self.fake.calls)
            request = model.requests[0]; names = {tool["function"]["name"] for tool in request["tools"]}
            assert names == set(routines.DINNER_TOOLS) and "health.dinner_set" not in names
            assert health_prompt.HEALTH_ROUTINE_DINNER in request["messages"][0]["content"]
            assert "Re-propose the lunch for Monday 2026-12-21." in request["messages"][0]["content"]
            assert "too heavy" in request["messages"][1]["content"]
            assert (await self.row("SELECT status FROM health_routine_runs WHERE slot=:s", s=slot))["status"] == "ok"
        finally:
            tasks = list(getattr(app.state, "health_webhook_tasks", ()))
            for task in tasks:
                task.cancel(); await asyncio.gather(task, return_exceptions=True)
    async def test_dry_run_evening_and_dinner_write_nothing(self):
        state = self.state(Model(["## Numbers\nPreview review", json.dumps(VALID_PROPOSAL)]))
        evening = await routines.run_now(self.person, "evening", {"slot": "2026-12-21"}, state=state,
                                         now=datetime(2026, 12, 21, 19, 30, tzinfo=UTC), dry_run=True)
        assert evening["status"] == "ok" and evening["preview_md"] == "## Numbers\nPreview review"
        assert evening["run_id"] is None and not self.calls("POST", "/days/2026-12-21/recompute")
        assert not self.calls("POST", "/reports") and all(c["method"] == "GET" for c in self.fake.calls)
        names = {t["function"]["name"] for t in self.model.requests[0]["tools"]}
        assert names <= set(routines.EVENING_TOOLS) - {"health.thought", "health.meal_plan_set", "health.workout_plan_set"}
        assert await self.scalar("SELECT count(*) FROM health_routine_runs WHERE slot='2026-12-21'") == 0
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        self.fake.calls.clear(); self.model.requests.clear()
        dinner = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21"}, state=state,
                                        now=datetime(2026, 12, 21, 19, 35, tzinfo=UTC), dry_run=True)
        assert dinner["status"] == "ok" and LINE in dinner["preview_md"] and dinner["run_id"] is None
        assert not self.calls("POST", "/dinners/proposals") and all(c["method"] == "GET" for c in self.fake.calls)
        names = {t["function"]["name"] for t in self.model.requests[0]["tools"]}
        assert "health.dinner_proposal" not in names and names <= set(routines.DINNER_TOOLS)
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
    async def test_evening_and_dinner_failures_are_safe(self):
        def fail(path: str, method: str):
            def handler(request: httpx.Request) -> httpx.Response:
                if request.method == method and request.url.path.endswith(path):
                    return httpx.Response(503, json={"error": {"code": "unavailable", "message": "down"}})
                return self.fake.handler(request)
            return httpx.MockTransport(handler)
        now = datetime(2026, 12, 21, 19, 35, tzinfo=UTC)
        state = self.state(Model(["unused"]), hub_transport=fail("/days/2026-12-21/recompute", "POST"))
        result = await routines.run_now(self.person, "evening", {"slot": "2026-12-21"}, state=state, now=now)
        assert result["status"] == "failed" and result["reason"] == routines.EVENING_RECOMPUTE_FAILED
        assert self.model.requests == [] and not self.calls("POST", "/reports")
        state = self.state(Model(["unused"]), hub_transport=fail("/reports", "POST"))
        result = await routines.run_now(self.person, "evening", {"slot": "2026-12-21@r"}, state=state, now=now)
        assert result["status"] == "failed" and result["reason"] == routines.EVENING_REPORT_FAILED
        assert result["message_md"] is None and result["trace_id"] is not None
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'", p=self.person) == 0
        state_model = Model([json.dumps(VALID_PROPOSAL)])
        model_state = self.state(state_model, hub_transport=fail("/dinners/proposals", "GET"))
        result = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21@state"}, state=model_state, now=now)
        assert result["status"] == "failed" and result["reason"] == routines.DINNER_STATE_UNAVAILABLE
        assert state_model.requests == []
        post_state = self.state(Model([json.dumps(VALID_PROPOSAL)]), hub_transport=fail("/dinners/proposals", "POST"))
        result = await routines.run_now(self.person, "dinner", {"slot": "2026-12-21@post"}, state=post_state, now=now)
        assert result["status"] == "failed" and result["reason"] == routines.DINNER_POST_FAILED
        assert result["message_md"] is None and "healthhub-fixture-token" not in (result["reason"] or "")
