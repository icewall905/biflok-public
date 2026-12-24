"""HG-09 meal-week routine and meal-autogen webhook (05 §5.1, 06 §6.5, n8n jZcrcjDDVwyArGY6)."""
from __future__ import annotations
import asyncio, json, os, subprocess, sys, unittest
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
from biflok.health import models, pii, prompt as health_prompt, routines, store, webhooks
from biflok.hive import prompts as hive_prompts
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from fixtures.fake_healthhub import FakeHealthHub
requires_database = unittest.skipUnless(
    os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
BEE = {"id": "", "prompt": "BEE PROMPT", "pack": None, "model_role": "primary", "budget": None,
       "tool_grants": ["health.*", "pantry.*", "web_search", "web.fetch", "weather",
                       "recipes.scale", "calendar.*"]}
WEEK = [f"2026-12-{d}" for d in (28, 29, 30, 31)] + [f"2027-01-0{d}" for d in (1, 2, 3)]
SUNDAY_1600 = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)  # 16:00 Copenhagen


def item(day: str, name: str) -> dict:
    return {"date": day, "name": name, "notes": f"Cook {name}. 300 g for A, 220 g for B.",
            "ingredients": [{"name": "base", "g": 400}], "effort_min": 25,
            "macros": {"@a:test": {"kcal": 600, "protein_g": 40}}}


def plan(*items: dict) -> str:
    return json.dumps({"week_start": WEEK[0], "week_end": WEEK[-1], "proposals": list(items)})


class Model:
    def __init__(self, texts: list[str]) -> None:
        self.requests: list[dict] = []; self.texts = list(texts)
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        content = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


class MealWeekUnits(unittest.TestCase):
    def test_registered_off_by_default_and_plans_without_write_tools(self):
        code = ("from biflok.health import routines; "
                "assert routines.handler_for('meal_week') is routines.meal_week")
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=60)
        default = models.ROUTINE_DEFAULTS["meal_week"]
        assert default.enabled is False and default.weekday == 6 and default.at_time.hour == 16
        assert "meal_week" not in routines.UNSUPPORTED_CONTEXT_RUNS
        assert "health.dinner_proposal" not in routines.MEAL_WEEK_PLAN_TOOLS
        assert set(routines.MEAL_WEEK_PLAN_TOOLS) < set(routines.MEAL_WEEK_TOOLS)
        assert not {"health.dinner_set", "health.meal_plan_set", "health.plan_week"} & set(
            routines.MEAL_WEEK_PLAN_TOOLS)
        routines.validate_tool_ids(routines.MEAL_WEEK_PLAN_TOOLS, routine="meal_week")

    def test_parse_validates_items_and_fences(self):
        raw = "<think>x</think>```json\n" + plan(item(WEEK[0], "Soup"), {"date": WEEK[1], "name": "No grams"},
                                                   {**item(WEEK[2], "Bad"), "date": "2026-13-01"}) + "\n```"
        items, invalid = routines.parse_meal_week(raw)
        assert [i.name for i in items] == ["Soup"] and items[0].date == date(2026, 12, 28) and invalid == 2
        for bad in ("no json", '{"proposals": "x"}', '{"proposals": [NaN]}', None):
            with self.assertRaises(ValueError):
                routines.parse_meal_week(bad)

    def test_week_start_and_selection_drop_repeats_in_code(self):
        ctx = SimpleNamespace(extra={}, now_local=datetime(2026, 12, 27, 16, 0))
        assert routines.meal_week_start(ctx) == date(2026, 12, 28)  # Sunday -> tomorrow
        ctx.now_local = datetime(2026, 12, 28, 9, 0)
        assert routines.meal_week_start(ctx) == date(2027, 1, 4)  # Monday -> next Monday
        for bad in ("2026-12-29", "2027-01-25"):  # not a Monday; more than 24 days ahead
            ctx.extra = {"week_start": bad}
            with self.assertRaises(ValueError):
                routines.meal_week_start(ctx)
        ctx.extra = {"week_start": "2027-01-18"}  # +21 days: the week ends inside the 30-day list
        assert routines.meal_week_start(ctx) == date(2027, 1, 18)
        assert routines.MEAL_WEEK_MAX_AHEAD == 24
        days = [date.fromisoformat(d) for d in WEEK]
        history = [(date(2026, 12, 22), "torsk med kartofler"), (date(2026, 12, 10), "old pasta")]
        items, _ = routines.parse_meal_week(plan(
            item(WEEK[0], "Torsk  med Kartofler!"), item(WEEK[1], "Old pasta"),
            item(WEEK[2], "Chili"), item(WEEK[3], "chili"), item(WEEK[3], "Curry"),
            item("2027-01-05", "Outside")))
        chosen, dropped = routines.select_meal_week(items, days, history)
        assert [(i.date.isoformat(), i.name) for i in chosen] == [
            (WEEK[1], "Old pasta"), (WEEK[2], "Chili"), (WEEK[3], "Curry")]
        assert len(dropped) == 3 and any("Torsk" in d and "10 days" in d for d in dropped)
        assert any("chili" in d for d in dropped) and any("Outside" in d for d in dropped)
        assert (date(2026, 12, 30), "chili") in history


@requires_database
class MealWeekTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # Names of people an earlier run left behind would be masked in the prompts too.
        names = mock.patch.object(pii, "household_names", mock.AsyncMock(return_value=("Mona",)))
        names.start(); self.addCleanup(names.stop)
        webhooks.reset_rate_limits()
        self.engine = create_async_engine(database_url()); self.addAsyncCleanup(self.engine.dispose)
        self.person, self.subject = f"hg09-{uuid4().hex[:8]}", f"@hg09:{uuid4().hex[:8]}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        self.fake.today = date(2026, 12, 27)  # HealthHub's open-proposal window starts today
        self.extra_people: list[str] = []
        self.registered = routines.handler_for("meal_week") is None
        if self.registered:
            routines.register_handler("meal_week", routines.meal_week)
        async with self.engine.begin() as connection:
            # A killed run leaves its person behind, and the webhook would count them.
            await connection.execute(text("DELETE FROM jobs WHERE owner LIKE 'hg09-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'hg09-%'"))
            await connection.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Mona', 'adult', 'Europe/Copenhagen')"), {"k": self.person})
            account = int(await connection.scalar(
                text("INSERT INTO person_accounts (person_key, kind, label, config, secret) "
                     "VALUES (:p, 'healthhub', 'HH', CAST(:cfg AS jsonb), :sec) RETURNING id"),
                {"p": self.person, "cfg": json.dumps({"url": "https://health.example"}),
                 "sec": self.box.encrypt("healthhub-fixture-token")}))
            self.turns = await connection.scalar(text("SELECT coalesce(max(id),0) FROM turns"))
        self.addAsyncCleanup(self.cleanup)
        await store.ensure_profile(self.engine, self.person)
        await store.set_connection(self.engine, self.person, healthhub_account_id=account,
                                   healthhub_subject=self.subject)

    async def cleanup(self) -> None:
        if self.registered:
            routines.unregister_handler("meal_week")
        webhooks.reset_rate_limits()
        async with self.engine.begin() as connection:
            for sql, params in [
                ("DELETE FROM jobs WHERE owner = ANY(CAST(:k AS text[]))",
                 {"k": [self.person, *self.extra_people]}),
                ("DELETE FROM people WHERE key = ANY(CAST(:k AS text[]))", {"k": self.extra_people}),
                ("DELETE FROM turns WHERE id > :m", {"m": self.turns}),
                ("DELETE FROM settings WHERE key = :key", {"key": webhooks.SETTINGS_KEY}),
                ("DELETE FROM settings_revisions WHERE section = :s", {"s": webhooks.SETTINGS_SECTION}),
                ("DELETE FROM people WHERE key = :p", {"p": self.person}),
            ]:
                await connection.execute(text(sql), params)
        hive_prompts.invalidate()

    def state(self, model: Model) -> SimpleNamespace:
        client = httpx.AsyncClient(transport=httpx.MockTransport(model)); self.addAsyncCleanup(client.aclose)
        self.model = model
        return SimpleNamespace(db=self.engine, settings=Settings(api_key=SecretStr("fixture"), primary=Backend(
                url=AnyHttpUrl("http://model.test/v1"), model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32), secret_box=self.box,
            configured_tools=[], model_overrides=None, model_role_endpoints={},
            health_transport=httpx.MockTransport(self.fake.handler), health_bee=dict(BEE))

    async def enable(self, person: str) -> None:
        row = next(r for r in await store.list_routines(self.engine, person) if r.routine == "meal_week")
        await store.update_routine(self.engine, person, "meal_week",
                                   models.RoutineUpdate(version=row.version, enabled=True))

    def calls(self, method: str, path: str) -> list[dict]:
        return [c for c in self.fake.calls if (c["method"], c["path"]) == (method, path)]

    def no_dinner_set(self) -> None:
        assert not any(c["method"] in ("PUT", "DELETE") and c["path"].startswith("/dinners/")
                       for c in self.fake.calls)
        assert not any(c["path"] in ("/meal-plan", "/plan-week") and c["method"] != "GET"
                       for c in self.fake.calls)

    async def test_seven_proposals_repeats_dropped_in_code_then_refilled(self):
        self.fake.collections["dinners"] = {
            "2026-12-22": {"date": "2026-12-22", "recipe_name": "Torsk med kartofler"},
            "2026-12-10": {"date": "2026-12-10", "recipe_name": "Old pasta"}}
        first = plan(item(WEEK[0], "Torsk med kartofler"), item(WEEK[1], "Chili"),
                     item(WEEK[2], "chili"), item(WEEK[3], "Curry"), item(WEEK[4], "Soup"),
                     item(WEEK[5], "Old pasta"))
        second = plan(item(WEEK[0], "Curry"), item(WEEK[0], "Salmon bake"),
                      item(WEEK[2], "Lentil stew"), item(WEEK[6], "Roast chicken"))
        state = self.state(Model([first, second]))
        result = await routines.run_now(self.person, "meal_week", {"slot": "2026-12-27"},
                                        state=state, now=SUNDAY_1600)
        assert result["status"] == "ok", result
        posts = self.calls("POST", "/dinners/proposals")
        assert [(p["body"]["date"], p["body"]["name"]) for p in posts] == [
            (WEEK[0], "Salmon bake"), (WEEK[1], "Chili"), (WEEK[2], "Lentil stew"),
            (WEEK[3], "Curry"), (WEEK[4], "Soup"), (WEEK[5], "Old pasta"), (WEEK[6], "Roast chicken")]
        assert all(p["body"]["meal"] == "dinner" and p["query"] == {"person": self.person}
                   and p["body"]["ingredients"] == [{"name": "base", "g": 400.0}] for p in posts)
        keys = {p["idempotency_key"] for p in posts}
        assert len(keys) == 7 and None not in keys
        self.no_dinner_set()
        assert len(self.model.requests) == 2
        for request in self.model.requests:
            names = {tool["function"]["name"] for tool in request["tools"]}
            assert names <= set(routines.MEAL_WEEK_PLAN_TOOLS)
            assert not {"health.dinner_proposal", "health.dinner_set"} & names
        system = self.model.requests[0]["messages"][0]["content"]
        assert health_prompt.HEALTH_ROUTINE_MEAL_WEEK in system and "do not call health.dinner_proposal" in system
        assert "torsk med kartofler" in self.model.requests[0]["messages"][1]["content"]
        retry = self.model.requests[1]["messages"][0]["content"]
        assert f"{WEEK[0]}, {WEEK[2]}, {WEEK[6]}." in retry
        assert "Proposed 7 of 7" in result["message_md"] and "Dropped:" in result["message_md"]
        gets = self.calls("GET", "/dinners")
        assert gets[0]["query"] == {"person": self.person, "from": "2026-12-18", "days": "17"}
        assert self.calls("GET", "/dinners/proposals")[0]["query"] == {
            "person": self.person, "open": "true", "days": "7"}
        # A second run sees the open proposals and proposes nothing more.
        again = await routines.run_now(self.person, "meal_week", {"slot": "2026-12-27@again"},
                                       state=self.state(Model([first])), now=SUNDAY_1600)
        assert again["status"] == "skipped" and again["reason"] == routines.MEAL_WEEK_WEEK_PLANNED
        assert len(self.calls("POST", "/dinners/proposals")) == 7

    async def test_planned_day_and_open_proposal_are_skipped_and_dry_run_writes_nothing(self):
        self.fake.collections["dinners"] = {
            WEEK[1]: {"date": WEEK[1], "recipe_name": "Agreed tacos"}}
        self.fake.collections["proposals"] = {
            "9": {"id": 9, "date": WEEK[2], "meal": "dinner", "name": "Open idea", "status": "open"}}
        reply = plan(*(item(day, f"Dish {n}") for n, day in enumerate(WEEK)))
        state = self.state(Model([reply]))
        dry = await routines.run_now(self.person, "meal_week", {"slot": "2026-12-27@dry"},
                                     state=state, now=SUNDAY_1600, dry_run=True)
        assert dry["status"] == "ok" and dry["run_id"] is None
        assert "Proposed 5 of 5" in dry["preview_md"] and "Dish 1" not in dry["preview_md"].split("Dropped")[0]
        assert all(c["method"] == "GET" for c in self.fake.calls)
        names = {t["function"]["name"] for t in self.model.requests[0]["tools"]}
        assert not {"health.dinner_proposal", "health.dinner_set"} & names
        async with self.engine.connect() as connection:
            assert await connection.scalar(text(
                "SELECT count(*) FROM health_routine_runs WHERE slot='2026-12-27@dry'")) == 0
        live = await routines.run_now(self.person, "meal_week", {"slot": "2026-12-27"},
                                      state=self.state(Model([reply])), now=SUNDAY_1600)
        posted = [p["body"]["date"] for p in self.calls("POST", "/dinners/proposals")]
        assert live["status"] == "ok" and posted == [WEEK[0]] + WEEK[3:]
        self.no_dinner_set()

    async def test_open_proposal_eleven_days_out_is_seen_and_far_weeks_refused(self):
        later = ["2027-01-0" + str(d) for d in range(4, 10)] + ["2027-01-10"]
        self.fake.collections["proposals"] = {
            "5": {"id": 5, "date": "2027-01-07", "meal": "dinner", "name": "Human reshuffle",
                  "status": "open"}}  # +11 days: outside HealthHub's default 10-day list
        reply = plan(*(item(day, f"Later {n}") for n, day in enumerate(later)))
        result = await routines.run_now(
            self.person, "meal_week", {"slot": "2026-12-27@later", "week_start": later[0]},
            state=self.state(Model([reply])), now=SUNDAY_1600)
        assert result["status"] == "ok", result
        assert self.calls("GET", "/dinners/proposals")[0]["query"] == {
            "person": self.person, "open": "true", "days": "14"}
        posted = [p["body"]["date"] for p in self.calls("POST", "/dinners/proposals")]
        assert posted == [d for d in later if d != "2027-01-07"]
        far = await routines.run_now(
            self.person, "meal_week", {"slot": "2026-12-27@far", "week_start": "2027-01-25"},
            state=self.state(Model([reply])), now=SUNDAY_1600)
        assert far["status"] == "failed" and far["reason"] == routines.MEAL_WEEK_INVALID_WEEK

    async def test_invalid_plan_fails_safely(self):
        state = self.state(Model(["I planned the week for you."]))
        result = await routines.run_now(self.person, "meal_week", {"slot": "2026-12-27"},
                                        state=state, now=SUNDAY_1600)
        assert result["status"] == "failed" and result["reason"] == routines.MEAL_WEEK_INVALID_PLAN
        assert not self.calls("POST", "/dinners/proposals")

    async def test_meal_autogen_webhook_token_enabled_person_week_and_dedupe(self):
        today = datetime.now(ZoneInfo("Europe/Copenhagen")).date()
        self.fake.today = today
        week = routines.next_monday(today)
        dates = [(week + timedelta(days=n)).isoformat() for n in range(7)]
        model = Model([plan(*(item(day, f"Dish {n}") for n, day in enumerate(dates)))])
        state = self.state(model); app = create_app()
        for key, value in vars(state).items():
            setattr(app.state, key, value)
        app.dependency_overrides[auth.session_user] = lambda: {"username": "hg09-admin", "role": "admin"}
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")
        self.addAsyncCleanup(api.aclose)
        hook = "/hooks/health/meal-autogen"

        async def settle() -> None:
            for _ in range(200):
                if not getattr(app.state, "health_webhook_tasks", set()):
                    return
                await asyncio.sleep(0.02)
            raise AssertionError("meal-autogen task did not finish")
        try:
            rotated = await api.post("/admin/api/health/webhooks/meal-autogen/rotate")
            assert rotated.status_code == 200, rotated.text
            token = rotated.json()["token"]; ok = {"Authorization": f"Bearer {token}"}
            named = {"person": self.subject}
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Bearer {token}x"}):
                refused = await api.post(hook, json=named, headers=headers)
                assert refused.status_code == 401 and token not in refused.text
            off = await api.post(hook, json=named, headers=ok)
            assert off.status_code == 409 and "turned off" in off.json()["detail"]
            assert (await api.post(hook, json={"person": "@nobody:test"}, headers=ok)).status_code == 404
            none_on = await api.post(hook, json={}, headers=ok)
            assert none_on.status_code == 409 and "No connected person" in none_on.json()["detail"]
            await self.enable(self.person)
            webhooks.reset_rate_limits()
            not_monday = (week + timedelta(days=1)).isoformat()
            assert (await api.post(hook, json={"week_start": not_monday}, headers=ok)).status_code == 422
            too_far = (week + timedelta(days=28)).isoformat()
            if (week + timedelta(days=28) - today).days > routines.MEAL_WEEK_MAX_AHEAD:
                assert (await api.post(hook, json={"week_start": too_far}, headers=ok)).status_code == 422
            accepted = await api.post(hook, json={}, headers=ok)  # the one enabled person
            assert accepted.status_code == 202, accepted.text
            first = accepted.json()
            assert first["status"] == "generating" and first["week_start"] == week.isoformat()
            assert first["slot"].startswith(f"{week.isoformat()}@meal-autogen:")
            in_flight = await api.post(hook, json=named, headers=ok)  # double click while running
            assert in_flight.status_code == 202 and in_flight.json()["duplicate"] is True
            assert in_flight.json()["slot"] == first["slot"]
            await settle()
            posts = self.calls("POST", "/dinners/proposals")
            assert [p["body"]["date"] for p in posts] == dates and len(model.requests) == 1
            self.no_dinner_set()
            webhooks.reset_rate_limits()
            done = await api.post(hook, json=named, headers=ok)  # within ten minutes of the run
            assert done.status_code == 202 and done.json()["duplicate"] is True
            assert done.json()["slot"] == first["slot"] and done.json()["run_status"] == "ok"
            await settle()
            assert len(model.requests) == 1 and len(self.calls("POST", "/dinners/proposals")) == 7
            async with self.engine.connect() as connection:
                assert await connection.scalar(text(
                    "SELECT count(*) FROM health_routine_runs u JOIN health_routines r ON r.id=u.routine_id "
                    "WHERE r.person_key=:p AND r.routine='meal_week'"), {"p": self.person}) == 1
            # Five concurrent calls for a new week with a slow database start exactly one run.
            webhooks.reset_rate_limits()
            started: list[str] = []
            real_recent, real_run = webhooks._recent_meal_week_run, webhooks._run_logged
            async def slow_recent(*args, **kwargs):
                await asyncio.sleep(0.2)
                return None
            async def fake_run(person, name, extra, state):
                started.append(extra["slot"])
            webhooks._recent_meal_week_run, webhooks._run_logged = slow_recent, fake_run
            try:
                later = {**named, "week_start": (week + timedelta(days=7)).isoformat()}
                burst = await asyncio.gather(*(api.post(hook, json=later, headers=ok) for _ in range(5)))
            finally:
                webhooks._recent_meal_week_run, webhooks._run_logged = real_recent, real_run
            await settle()
            assert [r.status_code for r in burst] == [202] * 5
            assert sum(not r.json().get("duplicate") for r in burst) == 1 and len(started) == 1
            webhooks.reset_rate_limits()
            other, other_subject = f"hg09-{uuid4().hex[:8]}", f"@hg09:{uuid4().hex[:8]}"
            self.extra_people.append(other)
            async with self.engine.begin() as connection:
                await connection.execute(text("INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:k, 'Other', 'adult', 'Europe/Copenhagen')"), {"k": other})
            await store.ensure_profile(self.engine, other)
            await store.set_connection(self.engine, other, healthhub_subject=other_subject)
            await self.enable(other)
            two = await api.post(hook, json={}, headers=ok)
            assert two.status_code == 409 and "name the person" in two.json()["detail"]
            for _ in range(5):  # 6/min per hook+IP: two counted since the reset after the burst
                await api.post(hook, json={"person": "@nobody:test"}, headers=ok)
            assert (await api.post(hook, json=named, headers=ok)).status_code == 429
            routines.unregister_handler("meal_week")
            try:
                webhooks.reset_rate_limits()
                assert (await api.post(hook, json=named, headers=ok)).status_code == 503
            finally:
                routines.register_handler("meal_week", routines.meal_week)
        finally:
            for task in list(getattr(app.state, "health_webhook_tasks", ())):
                task.cancel(); await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
