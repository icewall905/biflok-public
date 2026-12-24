"""HB-28 tab insights, reminders and cycle routines (05 §5.5-§5.7, 02 §2.5)."""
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
from biflok.health import delivery, models, prompt as health_prompt, routines, store, webhooks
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
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
CYCLE_OK = {"phase": "Luteal", "advice": "Steady evening.", "hormonal_summary": "Luteal phase."}


class Model:
    def __init__(self, texts: list[str] | None = None) -> None:
        self.requests: list[dict] = []
        self.texts = list(texts or ["Tab note."])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        content = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": content}}]})


class MiscUnits(unittest.TestCase):
    def test_registration_allowlists_due_and_cleaners(self):
        code = ("from biflok.health import routines; "
                "assert routines.handler_for('insights').__name__ == 'insights'; "
                "assert routines.handler_for('reminders').__name__ == 'reminders'; "
                "assert routines.handler_for('cycle').__name__ == 'cycle'; "
                "assert set(routines.INSIGHT_TABS) == {'progress','nutrition','vitamins',"
                "'recovery','training','activity','health','planning'}; "
                "assert routines.ROUTINE_SPECS['cycle'].allowlist == ('health.cycle',); "
                "routines.validate_allowlists()")
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=60)
        row = models.HealthRoutine(id=1, person_key="p", routine="insights")
        assert routines.ROUTINE_SPECS["insights"].due(NOW.astimezone(TZ).replace(
            hour=0, minute=29), row) is None
        assert routines.ROUTINE_SPECS["insights"].due(NOW.astimezone(TZ).replace(
            hour=0, minute=30), row) == "2026-12-21"
        assert routines._clean_insight("   progress: Good week.  ") == "Good week."
        assert routines._clean_insight("<" "think>hidden</" "think>\n## Note.") == "## Note."
        assert routines._clean_insight('{"note":"Envelope note."}') == "Envelope note."
        assert routines._clean_insight('{"foo":1}') == ""
        assert routines._clean_insight("```json\n{\"foo\":1}\n```") == ""
        assert routines._clean_reminder("```json\n[1, 2]\n```") != "json\n[1, 2]"
        assert routines._clean_insight("```markdown\nFenced note.\n```") == "Fenced note."
        long = routines._clean_insight("word " * 300)
        assert len(long) <= routines.INSIGHT_NOTE_MAX and long.endswith("…")
        assert routines._clean_reminder("<" "think>hidden</" "think>\nReminder body.") == "Reminder body."
        assert routines._clean_reminder(
            "<|channel|>analysis hidden<|channel|>\nReminder body.") == "Reminder body."
        assert routines._clean_reminder('[{"agent":"generalist"}]') == ""
        assert routines._clean_reminder('{"message":"Wrapped."}') == "Wrapped."
        assert routines._clean_reminder("Plain reminder.") == "Plain reminder."
        for raw in (CYCLE_OK, {**CYCLE_OK, "phase": "luteal"}):
            parsed = routines.parse_cycle_advice(json.dumps(raw))
            assert parsed.phase == "Luteal" and parsed.advice == "Steady evening."
        for bad in ({**CYCLE_OK, "phase": "Menstruation"},
                    {**CYCLE_OK, "phase": "Power Phase"}, {**CYCLE_OK, "advice": " "},
                    {**CYCLE_OK, "extra": 1}, {}, None, "not json"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                routines.parse_cycle_advice(json.dumps(bad) if isinstance(bad, dict) else bad)

    def test_activity_shape_matches_ins_expand(self):
        day = datetime(2026, 12, 20, tzinfo=TZ).timestamp()
        special = {10: 300, 18: 500}
        points = [{"t": day + h * 3600, "steps": special.get(h, 10 if 7 <= h <= 9 else 200)}
                  for h in range(24)]
        points.append({"t": datetime(2026, 12, 21, 10, tzinfo=TZ).timestamp(), "steps": 999})
        shape = routines._activity_shape({"people": [{"matrix_user_id": "@a:test",
                 "points": points}]}, "@a:test", "2026-12-21", "Europe/Copenhagen")
        assert shape["days_averaged"] == 1 and shape["hours"][8] == 10  # today excluded
        assert shape["hours"][10] == 300 and shape["quiet_stretch"] == {"from_hour": 7, "to_hour": 9}
        assert shape["busiest_hours"][:2] == [18, 10] and shape["recent_days"][0]["steps"] == 4630
        assert routines._activity_shape({"error": "down"}, "@a:test", "2026-12-21", "UTC") is None


@requires_database
class MiscRoutineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        webhooks.reset_rate_limits()
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.person, self.subject = f"hb28-{uuid4().hex[:8]}", f"@hb28:{uuid4().hex[:8]}"
        self.fake, self.box = FakeHealthHub(), SecretBox(Fernet.generate_key().decode())
        self.registered = []
        for name, function in (("insights", routines.insights),
                               ("reminders", routines.reminders), ("cycle", routines.cycle)):
            if routines.handler_for(name) is None:
                routines.register_handler(name, function)
                self.registered.append(name)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind, timezone) "
                "VALUES (:k, 'Misc', 'adult', 'Europe/Copenhagen')"), {"k": self.person})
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
                                   healthhub_subject=self.subject)

    async def cleanup(self) -> None:
        for name in self.registered:
            routines.unregister_handler(name)
        webhooks.reset_rate_limits()
        async with self.engine.begin() as connection:
            for sql, params in [
                ("DELETE FROM jobs WHERE owner=:p", {"p": self.person}),
                ("DELETE FROM turns WHERE id > :m", {"m": self.turns}),
                ("DELETE FROM settings WHERE key=:k", {"k": webhooks.SETTINGS_KEY}),
                ("DELETE FROM settings_revisions WHERE section=:s", {"s": webhooks.SETTINGS_SECTION}),
                ("DELETE FROM people WHERE key=:p", {"p": self.person}),
                ("DELETE FROM health_principles WHERE kind='builtin' AND id = ANY(CAST(:ids AS text[])) "
                 "AND id <> ALL(CAST(:kept AS text[]))",
                 {"ids": list(BUILTIN_IDS), "kept": self.had_builtins}),
            ]:
                await connection.execute(text(sql), params)
            if not self.had_stub:
                await connection.execute(text("DELETE FROM health_principles WHERE id='mediterranean'"))
        hive_prompts.invalidate()

    def state(self, model: Model | None = None, hub_transport=None):
        self.model = model or Model()
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.model))
        self.addAsyncCleanup(client.aclose)
        state = SimpleNamespace(
            db=self.engine, settings=Settings(api_key=SecretStr("fixture"), primary=Backend(
                url=AnyHttpUrl("http://model.test/v1"), model="fixture")), client=client,
            bridge=bridge.BridgeCache(), approvals=Approvals(b"\x00" * 32), secret_box=self.box,
            configured_tools=[], model_overrides=None, model_role_endpoints={},
            health_transport=hub_transport or httpx.MockTransport(self.fake.handler),
            health_bee=dict(BEE))
        state.model = self.model
        return state

    async def scalar(self, statement: str, **params):
        async with self.engine.connect() as connection:
            return await connection.scalar(text(statement), params)

    async def row(self, statement: str, **params):
        async with self.engine.connect() as connection:
            return (await connection.execute(text(statement), params)).mappings().one()

    def calls(self, method: str, path: str | None = None, *, prefix: str | None = None) -> list[dict]:
        return [c for c in self.fake.calls if c["method"] == method and (
            path is None if prefix is not None else c["path"] == path) and (
            c["path"].startswith(prefix) if prefix is not None else True)]

    def seed_reminder(self, rid: int, body: str, due: datetime) -> None:
        self.fake.collections.setdefault("reminders", {})[str(rid)] = {
            "id": rid, "body": body, "next_due": due.isoformat(),
            "matrix_user_id": self.subject, "display_name": "Misc", "recurrence": "once"}

    async def test_insights_puts_eight_tabs_per_person_with_stable_keys(self):
        state = self.state(Model(["  progress: Strong week.  "]))
        result = await routines.run_now(self.person, "insights", {"slot": "2026-12-21"},
                                        state=state, now=NOW)
        assert result["status"] == "ok" and result["message_md"].count("## ") == 8
        puts = self.calls("PUT", prefix="/insights/")
        assert [c["path"] for c in puts] == [
            f"/insights/{tab}/2026-12-21" for tab in routines.INSIGHT_TABS]
        assert all(c["body"] == {"body_md": "Strong week."} and
                   c["query"] == {"person": self.person} and c["idempotency_key"] for c in puts)
        assert len({c["idempotency_key"] for c in puts}) == 8
        assert len(self.model.requests) == 8
        for tab, request in zip(routines.INSIGHT_TABS, self.model.requests):
            system, user = (m["content"] for m in request["messages"])
            names = {tool["function"]["name"] for tool in request["tools"]}
            assert health_prompt.HEALTH_ROUTINE_INSIGHTS in system
            assert f"TAB: {tab}" in user and names and names <= set(routines.INSIGHTS_TOOLS)
        hourly, oxygen = self.calls("GET", "/activity/hourly"), self.calls("GET", "/oxygen")
        assert len(hourly) == 1 and hourly[0]["query"] == {"person": self.person, "days": "14"}
        assert len(oxygen) == 1 and oxygen[0]["query"] == {"person": self.person}
        assert not self.calls("POST", "/reports")
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == 0
        again = await routines.run_now(self.person, "insights", {"slot": "2026-12-21@second"},
                                       state=self.state(Model(["Second run."])),
                                       now=NOW + timedelta(hours=1))
        second_puts = self.calls("PUT", prefix="/insights/")[8:]
        assert again["status"] == "ok" and len(second_puts) == 8
        # A rerun in a new slot (Run now the same day) must update the notes, so its keys differ;
        # a retry of the same slot keeps them and HealthHub replays the stored response.
        assert not {c["idempotency_key"] for c in second_puts} & {c["idempotency_key"] for c in puts}

    async def test_insights_partial_failure_and_dry_run_are_safe(self):
        def fail(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT" and "/insights/vitamins/" in request.url.path:
                return httpx.Response(503, json={"error": {"code": "unavailable",
                                                           "message": "down"}})
            return self.fake.handler(request)
        state = self.state(Model(["Good note."]))
        state.health_transport = httpx.MockTransport(fail)
        result = await routines.run_now(self.person, "insights", {"slot": "2026-12-21@p"},
                                        state=state, now=NOW)
        assert result["status"] == "failed" and "vitamins" in result["reason"]
        puts = self.calls("PUT", prefix="/insights/")
        assert len(puts) == 7 and not any("/vitamins/" in c["path"] for c in puts)
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        self.fake.calls.clear()
        state = self.state(Model(["Dry note."]))
        dry = await routines.run_now(self.person, "insights", {"slot": "2026-12-21@dry"},
                                     state=state, now=NOW, dry_run=True)
        assert dry["run_id"] is None and dry["status"] == "ok"
        assert dry["preview_md"].count("## ") == 8 and "Dry note." in dry["preview_md"]
        assert all(c["method"] == "GET" for c in self.fake.calls)
        assert len(self.model.requests) == 8

    async def test_reminders_claim_message_sent_and_no_due_skips(self):
        due = datetime.now(UTC) - timedelta(seconds=30)
        self.seed_reminder(1, "Drink water", due)
        self.seed_reminder(2, "Take a walk", due)
        state = self.state(Model(["First nudge.", "Second nudge."]))
        result = await routines.run_now(self.person, "reminders", {"slot": "2026-12-21T12:00"},
                                        state=state, now=NOW)
        assert result["status"] == "ok" and result["message_md"] is None
        claims = self.calls("POST", "/reminders/claim")
        assert len(claims) == 1 and claims[0]["body"] == {"grace_min": 2}
        assert claims[0]["query"] == {"person": self.person}
        assert len(self.model.requests) == 2
        for body, request in zip(("Drink water", "Take a walk"), self.model.requests):
            names = {tool["function"]["name"] for tool in request["tools"]}
            assert health_prompt.HEALTH_ROUTINE_REMINDERS in request["messages"][0]["content"]
            assert body in request["messages"][1]["content"]
            assert names <= set(routines.REMINDERS_TOOLS)
        jobs = await self.fake_rows("SELECT id, message FROM jobs WHERE owner=:p ORDER BY id", p=self.person)
        assert [j["message"] for j in jobs] == [
            delivery.job_message("First nudge."), delivery.job_message("Second nudge.")]
        sents = [c for c in self.calls("POST", prefix="/reminders/") if c["path"].endswith("/sent")]
        assert [c["path"] for c in sents] == ["/reminders/1/sent", "/reminders/2/sent"]
        assert all(c["body"] == {"status": "sent"} for c in sents)
        assert [r["status"] for r in self.fake.rows("dispatches")] == ["sent", "sent"]
        third_state = self.state(Model(["unused"]))
        again = await routines.run_now(self.person, "reminders", {"slot": "2026-12-21T12:02"},
                                       state=third_state, now=NOW + timedelta(minutes=2))
        assert again["status"] == "skipped" and again["reason"] == routines.REMINDER_NO_DUE
        assert third_state.model.requests == [] and len(self.fake.rows("dispatches")) == 2
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 2

    async def test_reminders_queue_failure_retries_three_times_then_marks_failed(self):
        due = datetime.now(UTC) - timedelta(seconds=30)
        self.seed_reminder(1, "Queue me", due)
        attempts: list[int] = []

        async def broken(*_args, **_kwargs):
            attempts.append(1)
            raise RuntimeError("queue down")

        state = self.state(Model(["Reminder nudge."]))
        with mock.patch.object(routines.JobQueue, "create", broken):
            result = await routines.run_now(self.person, "reminders",
                                            {"slot": "2026-12-21T12:00"}, state=state, now=NOW)
        assert len(attempts) == 3 and result["status"] == "failed" and "queue" in result["reason"]
        assert await self.scalar(
            "SELECT count(*) FROM jobs WHERE owner=:p AND kind='health_message'",
            p=self.person) == 0
        sent = self.calls("POST", "/reminders/1/sent")
        assert len(sent) == 1 and sent[0]["body"]["status"] == "failed"
        assert sent[0]["body"]["error"].startswith("reminder_queue_failed:RuntimeError")
        assert "healthhub-fixture-token" not in sent[0]["body"]["error"]
        assert self.fake.rows("dispatches")[0]["status"] == "failed"

    async def test_reminders_queue_succeeds_after_two_failures(self):
        due = datetime.now(UTC) - timedelta(seconds=30)
        self.seed_reminder(1, "Retry me", due)
        attempts: list[int] = []
        original = routines.JobQueue.create

        async def flaky(instance, owner, data, *, connection=None):
            if connection is not None:
                return await original(instance, owner, data, connection=connection)
            attempts.append(1)
            if len(attempts) < 3:
                raise RuntimeError("transient")
            return await original(instance, owner, data)

        state = self.state(Model(["Eventually queued."]))
        with mock.patch.object(routines.JobQueue, "create", flaky):
            result = await routines.run_now(self.person, "reminders",
                                            {"slot": "2026-12-21T12:00"}, state=state, now=NOW)
        assert len(attempts) == 3 and result["status"] == "ok"
        jobs = await self.fake_rows("SELECT message FROM jobs WHERE owner=:p", p=self.person)
        assert [j["message"] for j in jobs] == [delivery.job_message("Eventually queued.")]
        assert self.calls("POST", "/reminders/1/sent")[0]["body"] == {"status": "sent"}

    async def test_cycle_auto_log_only_active_and_none_today(self):
        self.fake.cycle_settings = {"period_tracking_active": True}
        state = self.state(Model([json.dumps(CYCLE_OK)]))
        result = await routines.run_now(self.person, "cycle", {"slot": "2026-12-21@07:12"},
                                        state=state, now=NOW)
        assert result["status"] == "ok" and result["message_md"] == CYCLE_OK["advice"]
        assert len(self.calls("GET", "/cycle/settings")) == 1
        assert len(self.calls("GET", "/cycle")) == 1
        autolog = self.calls("POST", "/cycle/auto-log")
        assert len(autolog) == 1 and autolog[0]["body"] == {"date": "2026-12-21"}
        assert autolog[0]["query"] == {"person": self.person} and autolog[0]["idempotency_key"]
        puts = self.calls("PUT", "/cycle/advice/2026-12-21")
        assert len(puts) == 1 and puts[0]["body"] == CYCLE_OK
        assert puts[0]["query"] == {"person": self.person} and puts[0]["idempotency_key"]
        first_key = puts[0]["idempotency_key"]
        names = {t["function"]["name"] for t in self.model.requests[0]["tools"]}
        assert health_prompt.HEALTH_ROUTINE_CYCLE in self.model.requests[0]["messages"][0]["content"]
        assert names == {"health.cycle"} and not self.calls("POST", "/reports")
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "DELETE FROM health_routine_runs WHERE slot='2026-12-21@07:12' AND routine_id IN "
                "(SELECT id FROM health_routines WHERE person_key=:p AND routine='cycle')"),
                {"p": self.person})
        retry_state = self.state(Model([json.dumps(CYCLE_OK)]))
        retried = await routines.run_now(self.person, "cycle", {"slot": "2026-12-21@07:12"},
                                         state=retry_state, now=NOW)
        assert retried["status"] == "ok"
        retry_puts = self.calls("PUT", "/cycle/advice/2026-12-21")
        assert len(retry_puts) == 2 and retry_puts[1]["idempotency_key"] == first_key
        state = self.state(Model([json.dumps(CYCLE_OK)]))
        second = await routines.run_now(self.person, "cycle", {"slot": "2026-12-21@19:12"},
                                        state=state, now=NOW + timedelta(hours=7))
        assert second["status"] == "ok" and len(self.calls("POST", "/cycle/auto-log")) == 1
        puts = self.calls("PUT", "/cycle/advice/2026-12-21")
        assert len(puts) == 3 and puts[2]["idempotency_key"] != first_key
        assert len({p["idempotency_key"] for p in puts}) == 2
        self.fake.cycle_settings = {"period_tracking_active": False}
        state = self.state(Model([json.dumps(CYCLE_OK)]))
        inactive = await routines.run_now(self.person, "cycle", {"slot": "2026-12-22@07:12"},
                                          state=state, now=NOW + timedelta(days=1))
        # No period running: the advice is still written, but no day is logged.
        assert inactive["status"] == "ok" and len(state.model.requests) == 1
        assert len(self.calls("PUT", "/cycle/advice/2026-12-22")) == 1
        assert len(self.calls("POST", "/cycle/auto-log")) == 1
        row = await self.row("SELECT version FROM health_routines WHERE person_key=:p AND routine='cycle'",
                             p=self.person)
        await store.update_routine(self.engine, self.person, "cycle", models.RoutineUpdate(
            version=row["version"], config={"auto_log": False}))
        self.fake.cycle_settings = {"period_tracking_active": True}
        no_auto = await routines.run_now(self.person, "cycle", {"slot": "2026-12-22@19:12"},
                                         state=self.state(Model([json.dumps(CYCLE_OK)])),
                                         now=NOW + timedelta(days=1))
        assert no_auto["status"] == "ok" and len(self.calls("POST", "/cycle/auto-log")) == 1
        assert len(self.calls("PUT", "/cycle/advice/2026-12-22")) == 2

    async def test_cycle_is_skipped_for_a_person_without_a_cycle_tracker(self):
        def refuse(request):
            return httpx.Response(403, json={"error": {"code": self.refusal, "message": "no"}})

        for self.refusal, slot, status, reason in (
                ("not_applicable", "2026-12-21@07:12", "skipped", "cycle_tracking_inactive"),
                ("missing_scope", "2026-12-21@19:12", "failed", routines.CYCLE_STATE_UNAVAILABLE)):
            state = self.state(Model([json.dumps(CYCLE_OK)]))
            state.health_transport = httpx.MockTransport(refuse)
            result = await routines.run_now(self.person, "cycle", {"slot": slot}, state=state, now=NOW)
            assert (result["status"], result["reason"]) == (status, reason)
            assert state.model.requests == []

    async def test_cycle_auto_log_keys_follow_slot(self):
        self.fake.cycle_settings = {"period_tracking_active": True}
        keys = []
        for slot in ("2026-12-21@07:12", "2026-12-21@19:12"):
            self.fake.collections["cycle"] = {}
            state = self.state(Model([json.dumps(CYCLE_OK)]))
            result = await routines.run_now(self.person, "cycle", {"slot": slot}, state=state, now=NOW)
            assert result["status"] == "ok"
            keys.append(self.calls("POST", "/cycle/auto-log")[-1]["idempotency_key"])
        assert len(set(keys)) == 2 and all(keys)

    async def test_cycle_invalid_advice_and_dry_run_write_nothing(self):
        self.fake.cycle_settings = {"period_tracking_active": True}
        self.fake.collections["cycle"] = {"1": {"id": 1, "date": "2026-12-21",
            "flow": "Medium", "symptoms": [], "mood": "Neutral", "notes": "logged"}}
        state = self.state(Model([json.dumps({**CYCLE_OK, "phase": "Menstruation"})]))
        result = await routines.run_now(self.person, "cycle", {"slot": "2026-12-21@07:12"},
                                        state=state, now=NOW)
        assert result["status"] == "failed" and result["reason"] == routines.CYCLE_INVALID_ADVICE
        assert not self.calls("PUT", prefix="/cycle/advice/")
        assert not self.calls("POST", "/cycle/auto-log")
        assert await self.scalar("SELECT count(*) FROM jobs WHERE owner=:p", p=self.person) == 0
        next_now = NOW + timedelta(days=1)
        state = self.state(Model([json.dumps(CYCLE_OK)]))
        dry = await routines.run_now(self.person, "cycle", {"slot": "2026-12-22@07:12"},
                                     state=state, now=next_now, dry_run=True)
        assert dry["run_id"] is None and dry["status"] == "ok"
        assert dry["preview_md"] == CYCLE_OK["advice"]
        assert not self.calls("POST", "/cycle/auto-log")
        assert not self.calls("PUT", "/cycle/advice/2026-12-22")
        assert len(state.model.requests) == 1

    async def test_cycle_refresh_webhook_runs_real_cycle_handler(self):
        self.fake.cycle_settings = {"period_tracking_active": True}
        refreshed = {**CYCLE_OK, "advice": "Evening refresh."}
        state = self.state(Model([json.dumps(CYCLE_OK), json.dumps(refreshed)]))
        app = create_app()
        for key, value in vars(state).items():
            setattr(app.state, key, value)
        app.dependency_overrides[auth.session_user] = lambda: {"username": "hb28-admin",
                                                               "role": "admin"}
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")
        self.addAsyncCleanup(api.aclose)
        try:
            rotated = await api.post("/admin/api/health/webhooks/cycle-refresh/rotate")
            assert rotated.status_code == 200, rotated.text
            token = rotated.json()["token"]
            today = datetime.now(TZ).date().isoformat()
            response = await api.post("/hooks/health/cycle-refresh",
                json={"trigger": "manual_refresh", "person": self.subject},
                headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200 and response.json() == {"ok": True}
            assert self.calls("GET", "/cycle/settings") and self.calls("POST", "/cycle/auto-log")
            puts = self.calls("PUT", f"/cycle/advice/{today}")
            assert len(puts) == 1 and puts[0]["body"] == CYCLE_OK
            assert health_prompt.HEALTH_ROUTINE_CYCLE in self.model.requests[0]["messages"][0]["content"]
            assert token not in response.text and "healthhub-fixture-token" not in response.text
            again = await api.post("/hooks/health/cycle-refresh",
                json={"trigger": "manual_refresh", "person": self.subject},
                headers={"Authorization": f"Bearer {token}"})
            assert again.status_code == 200 and again.json() == {"ok": True}
            puts = self.calls("PUT", f"/cycle/advice/{today}")
            assert len(puts) == 2 and puts[1]["body"] == refreshed
            assert puts[0]["idempotency_key"] != puts[1]["idempotency_key"]
            assert len(self.calls("POST", "/cycle/auto-log")) == 1
            assert await self.scalar(
                "SELECT count(*) FROM health_routine_runs u JOIN health_routines r ON r.id=u.routine_id "
                "WHERE r.person_key=:p AND r.routine='cycle' AND u.status='ok'", p=self.person) == 2
        finally:
            tasks = list(getattr(app.state, "health_webhook_tasks", ()))
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def fake_rows(self, statement: str, **params):
        async with self.engine.connect() as connection:
            return [dict(r) for r in (await connection.execute(text(statement), params)).mappings()]


if __name__ == "__main__":
    unittest.main()
