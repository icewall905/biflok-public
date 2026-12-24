"""The read-only agent log API against the disposable PostgreSQL database."""

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import agent_api, api_tokens, db
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions as hive_actions
from biflok.hive.context import CallContext
from biflok.watches import NewWatch, WatchStore

TOKEN = "agent-fixture-token-for-the-log-api-0123456789"
AGENT = "/agent/api"
PERSON = "agent-log-fixture"


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class AgentLogApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", agent_token=TOKEN, trace_retain_messages=True,
            primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.turn_ids = []
        self.job_ids = []
        self.action_ids = []
        self.watch_ids = []
        self.event_ids = []
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind) VALUES (:key, 'Agent fixture', 'adult')
                ON CONFLICT (key) DO NOTHING
            """), {"key": PERSON})
        # A per-run marker keeps leftovers from an interrupted run out of the searches below.
        self.marker = f"Agent API fixture {uuid4().hex[:8]}"
        self.ok = await self.insert_turn(
            f"{self.marker}: turn the office lights on", f"{self.marker} reply", source="console",
            outcome="ok", messages=True, person=PERSON,
        )
        self.failed = await self.insert_turn(f"{self.marker}: what time is it?", None, source="stream",
                                             outcome="model_error", messages=False)
        # Turn 567: the turn ended "ok", but the light command it spoke of never confirmed.
        self.unconfirmed = await self.insert_turn(
            f"{self.marker}: turn on the bathroom light", "I can't confirm it.", source="stream", outcome="ok",
            messages=True, extra_spans=[{"stage": "route.home_control", "offset_ms": 1, "duration_ms": 5155,
                                         "outcome": "timeout"}],
        )
        self.old = await self.insert_turn(f"{self.marker}: older turn", "Older reply", source="api",
                                          outcome="ok", messages=True, age_hours=72)
        self.job = await self.insert_job()
        self.action = await self.insert_action()
        self.watch = await self.insert_watch_run()
        self.event = await self.insert_memory_event()

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM memory_events WHERE id = ANY(:ids)"), {"ids": self.event_ids})
            await connection.execute(text("DELETE FROM watch_runs WHERE watch_id = ANY(:ids)"), {"ids": self.watch_ids})
            await connection.execute(text(
                "DELETE FROM automations WHERE legacy_watch_id = ANY(:ids)"), {"ids": self.watch_ids})
            await connection.execute(text("DELETE FROM watches WHERE id = ANY(:ids)"), {"ids": self.watch_ids})
            await connection.execute(text("DELETE FROM tool_actions WHERE id = ANY(:ids)"), {"ids": self.action_ids})
            await connection.execute(text("DELETE FROM jobs WHERE id = ANY(:ids)"), {"ids": self.job_ids})
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:ids)"), {"ids": self.turn_ids})
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": PERSON})

    async def insert_turn(self, prompt, reply, *, source, outcome, messages, person=None, age_hours=0,
                          silent=None, route_reason=None, extra_spans=()):
        turn_id = uuid4()
        payload = json.dumps({
            "input": prompt, "output": reply, "progress": ["Checking the office."],
            "context": {"assistant_id": "mycroft", "device_id": "office", "principal": {"person_key": person}},
            **({"silent": silent} if silent is not None else {}),
            **({"diagnostics": [{"stage": "route.conversation", "reason": route_reason,
                                 "lane": "silent" if silent else "tier1"}]} if route_reason else {}),
        }) if messages else None
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages, created_at)
                VALUES (:turn_id, :source, :outcome, 120.5, (SELECT min(id) FROM config_revisions),
                    CAST(:spans AS jsonb), CAST(:messages AS json), now() - make_interval(hours => :age))
                RETURNING id
            """), {"turn_id": turn_id, "source": source, "outcome": outcome, "messages": payload, "age": age_hours,
                   "spans": json.dumps([*extra_spans, {"stage": "turn", "offset_ms": 0, "duration_ms": 120.5,
                                                       "outcome": outcome}])})
        self.turn_ids.append(turn_id)
        return ident

    async def insert_job(self):
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, status,
                    delivered_at, notify_status, notified_at, notify_attempts, notify_error)
                VALUES ('agent-fixture', :key, '\\x00'::bytea, 'reminder', 'Agent API fixture reminder',
                    now() - interval '5 minutes', 'delivered', now(), 'failed', NULL, 2,
                    'Agent API fixture: the channel refused')
                RETURNING id
            """), {"key": uuid4()})
        self.job_ids.append(ident)
        return ident

    async def insert_action(self):
        ident = uuid4().hex * 2
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO tool_actions (id, turn_id, actor_id, tool_id, target, status, created_at, finished_at)
                VALUES (:id, :turn_id, 'agent-fixture', 'ha.light_on', 'light.office_fixture', 'uncertain',
                    now() - interval '3 minutes', now() - interval '3 minutes')
            """), {"id": ident, "turn_id": uuid4()})
        self.action_ids.append(ident)
        return ident

    async def insert_watch_run(self):
        async with self.engine.begin() as connection:
            watch = await connection.scalar(text("""
                INSERT INTO watches (person_key, title, instruction, status)
                VALUES (:person, 'Agent API fixture watch', 'Check the parcel', 'active') RETURNING id
            """), {"person": PERSON})
            await connection.execute(text("""
                INSERT INTO watch_runs (watch_id, started_at, duration_ms, outcome, summary)
                VALUES (:watch, now() - interval '10 minutes', 900, 'failed', 'Agent API fixture run failed')
            """), {"watch": watch})
            automation = await connection.scalar(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, trigger, status,
                    legacy_watch_id
                ) VALUES (
                    :slug, :person, 'Agent API fixture watch', 'watch', 'worker', 'Check the parcel',
                    '{"type": "manual"}'::jsonb, 'active', :watch
                ) RETURNING id
            """), {"slug": f"agent-fixture-watch-{uuid4().hex[:8]}", "person": PERSON,
                   "watch": watch})
            await connection.execute(text("""
                INSERT INTO automation_runs (
                    automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
                    finished_at, duration_ms, outcome, summary
                ) VALUES (
                    :automation, 1, 'worker', 1, 'schedule', now() - interval '10 minutes',
                    now() - interval '10 minutes' + interval '900 milliseconds',
                    900, 'failed', 'Agent API fixture run failed'
                )
            """), {"automation": automation})
        self.watch_ids.append(watch)
        return watch

    async def insert_memory_event(self):
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO memory_events (person, kind, detail, created_at)
                VALUES (:person, 'remember', '{"action": "add"}'::jsonb, now() - interval '15 minutes')
                RETURNING id
            """), {"person": PERSON})
        self.event_ids.append(ident)
        return ident

    def auth(self, token=TOKEN):
        return {"Authorization": f"Bearer {token}"}

    async def test_rejects_missing_wrong_and_service_credentials(self):
        unauthenticated = await self.api.get(f"{AGENT}/turns")
        self.assertEqual(unauthenticated.status_code, 401, unauthenticated.text)
        self.assertIn("WWW-Authenticate", unauthenticated.headers)

        wrong = await self.api.get(f"{AGENT}/turns", headers=self.auth("agent-fixture-token-wrong-0123456789"))
        self.assertEqual(wrong.status_code, 401, wrong.text)

        service_key = await self.api.get(f"{AGENT}/turns", headers=self.auth("service-key"))
        self.assertEqual(service_key.status_code, 401, service_key.text)

        cookie_only = await self.api.get(f"{AGENT}/turns", headers={"Cookie": f"biflok_session={'a' * 43}"})
        self.assertEqual(cookie_only.status_code, 401, cookie_only.text)

        self.app.state.settings = self.app.state.settings.model_copy(update={"agent_token": None})
        disabled = await self.api.get(f"{AGENT}/turns", headers=self.auth())
        self.assertEqual(disabled.status_code, 401, disabled.text)
        self.assertNotIn("BIFLOK_AGENT_TOKEN", disabled.text)

    async def test_reads_only(self):
        posted = await self.api.post(f"{AGENT}/turns", headers=self.auth(), json={"text": "hello"})
        self.assertEqual(posted.status_code, 405, posted.text)

    async def test_index_lists_the_routes_and_is_not_cached(self):
        response = await self.api.get(AGENT, headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("/agent/api/turns", {route["path"] for route in response.json()["routes"]})

    async def test_overview_reports_health_and_the_last_day(self):
        response = await self.api.get(f"{AGENT}/overview", headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["service"], "biflok")
        self.assertEqual(body["database"], "ok")
        self.assertTrue(body["messages_retained"])
        self.assertIn("turns_24h", body)
        self.assertIn("failures_24h", body)
        # A refused delivery never sets notified_at, so the counter has to date it by due_at.
        self.assertEqual(body["failures_24h"]["failed_notifications"], 1)

        summary = await self.api.get(f"{AGENT}/overview?format=text", headers=self.auth())
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertTrue(summary.text.startswith("biflok "), summary.text)
        self.assertIn("turns 24h:", summary.text)
        self.assertFalse(body["recall"]["encoder"])
        self.assertIn("recall by meaning: off, no encoder", summary.text)

    async def test_overview_names_the_degraded_notification_channels(self):
        refused = datetime.now(UTC) - timedelta(minutes=5)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('notification_channels', CAST(:value AS jsonb), 'worker')
            """), {"value": json.dumps({"channels": {"matrix:!fixture:matrix.test": {
                "refusals": 3, "since": refused.isoformat(), "last_refusal": refused.isoformat(),
                "degraded_until": (refused + timedelta(hours=1)).isoformat(),
                "error": "The Matrix homeserver refused the message (HTTP 403).",
            }}})})

        async def remove_channels():
            async with self.engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM settings WHERE key = 'notification_channels'"))

        self.addAsyncCleanup(remove_channels)
        response = await self.api.get(f"{AGENT}/overview", headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual([item["channel"] for item in body["channels"]["degraded"]],
                         ["matrix:!fixture:matrix.test"])
        self.assertEqual(body["channels"]["degraded"][0]["refusals"], 3)
        self.assertEqual(body["channels"]["refusing"], [])

        summary = await self.api.get(f"{AGENT}/overview?format=text", headers=self.auth())
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertIn("notification channels: 1 degraded, 0 refusing", summary.text)
        self.assertIn("matrix:!fixture:matrix.test", summary.text)

    async def test_turns_carry_input_reply_person_and_assistant(self):
        response = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={"search": self.marker})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn(self.ok, [turn["id"] for turn in body["turns"]])
        self.assertTrue(body["messages_retained"])
        found = next(turn for turn in body["turns"] if turn["id"] == self.ok)
        self.assertEqual(found["input"], f"{self.marker}: turn the office lights on")
        self.assertEqual(found["output"], f"{self.marker} reply")
        self.assertEqual(found["person"], PERSON)
        self.assertEqual(found["assistant_id"], "mycroft")
        self.assertEqual(found["source"], "console")

    async def test_turn_search_scope_and_time_window(self):
        by_input = await self.api.get(f"{AGENT}/turns", headers=self.auth(),
                                      params={"search": self.marker, "limit": 200})
        self.assertIn(self.old, [turn["id"] for turn in by_input.json()["turns"]])

        by_output = await self.api.get(f"{AGENT}/turns", headers=self.auth(),
                                       params={"search": f"{self.marker} reply", "scope": "output"})
        self.assertEqual([turn["id"] for turn in by_output.json()["turns"]], [self.ok])

        recent = await self.api.get(f"{AGENT}/turns", headers=self.auth(),
                                    params={"search": self.marker, "since_hours": 1, "limit": 200})
        recent_ids = [turn["id"] for turn in recent.json()["turns"]]
        self.assertIn(self.ok, recent_ids)
        self.assertNotIn(self.old, recent_ids)

    async def test_a_full_token_never_reads_the_words_of_a_turn_that_used_mail(self):
        secret = f"mailwords{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text("INSERT INTO local_users (username, role, password_hash) "
                                          "VALUES (:name, 'viewer', 'not-a-real-hash')"), {"name": secret})
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :name, 'verified')"), {"key": PERSON, "name": secret})

        async def remove_account():
            async with self.engine.begin() as connection:
                await connection.execute(text("DELETE FROM api_tokens WHERE created_by = :name"), {"name": secret})
                await connection.execute(text("DELETE FROM local_users WHERE username = :name"), {"name": secret})

        self.addAsyncCleanup(remove_account)
        limited = (await api_tokens.create(
            self.engine, name=f"Agent mail {secret}", scope="limited", person_key=PERSON,
            created_by=secret))["token"]
        idents = []
        for stage, outcome in (("tool.mail.read", "ok"), ("context.mail", "model_error")):
            idents.append(await self.insert_turn(
                f"{self.marker} ask {secret}", f"{self.marker} answer {secret}", source="console",
                outcome=outcome, messages=True, person=PERSON, route_reason="fixture",
                extra_spans=[{"stage": stage, "offset_ms": 1, "duration_ms": 5, "outcome": "ok"}]))
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO turn_followups (turn_id, comment, created_by) VALUES (:id, 'look', 'fixture')"),
                {"id": idents[0]})
            await connection.execute(text("""
                UPDATE automation_runs SET trace_turn_id = :turn, summary = :words WHERE automation_id =
                    (SELECT id FROM automations WHERE legacy_watch_id = :watch)
            """), {"turn": idents[0], "words": f"Run {secret}", "watch": self.watch})
            run_id = await connection.scalar(text(
                "SELECT id FROM automation_runs WHERE trace_turn_id = :turn"), {"turn": idents[0]})
        paths = ["turns", f"turns/{idents[0]}", f"turns/{idents[1]}", "turns?format=text",
                 f"turns/{idents[0]}?format=text", "followups", "followups?format=text", "errors",
                 "errors?format=text", "watches", "hive/runs"]
        for path in paths:
            response = await self.api.get(f"/agent/api/{path}", headers=self.auth())
            self.assertEqual(response.status_code, 200, f"{path}: {response.text}")
            self.assertNotIn(secret, response.text, path)
            self.assertNotIn("used_mail", response.text, path)
        # The turn is still there to debug, and searching for its words does not give them away.
        shown = (await self.api.get(f"/agent/api/turns/{idents[0]}", headers=self.auth())).json()
        self.assertEqual(shown["outcome"], "ok")
        self.assertIn("tool.mail.read", [span["stage"] for span in shown["spans"]])
        self.assertTrue(shown["input"].startswith("[hidden"))
        for scope in ("input", "output"):
            found = await self.api.get("/agent/api/turns", headers=self.auth(),
                                       params={"search": secret, "scope": scope})
            self.assertEqual(found.json()["turns"], [])
        # Its owner's own token reads it in full.
        for path in ("turns", f"turns/{idents[0]}", "watches", "hive/runs"):
            own = await self.api.get(f"/agent/api/{path}", headers=self.auth(limited))
            self.assertIn(secret, own.text, path)
        # The same over MCP and chat: only the person the run was for reads what it wrote.
        for person, sees in ((None, False), ("someone-else", False), (PERSON, True)):
            run = await hive_actions.call("hive.run.get", {"id": run_id}, CallContext(
                person_key=person, is_admin=True, via="mcp", author_kind="token", engine=self.engine))
            self.assertEqual(secret in str(run), sees, person)

    async def test_turn_paging_and_outcome_filter(self):
        first = await self.api.get(f"{AGENT}/turns", headers=self.auth(),
                                   params={"search": self.marker, "limit": 1})
        body = first.json()
        self.assertEqual(len(body["turns"]), 1)
        self.assertEqual(body["next_before"], body["turns"][0]["id"])

        failures = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={
            "outcome": "model_error", "limit": 200, "since_hours": 720,
        })
        self.assertIn(self.failed, [turn["id"] for turn in failures.json()["turns"]])

    async def test_turns_filter_by_silence_and_route_reason(self):
        quiet = await self.insert_turn(
            f"{self.marker}: the TV said something", None, source="stream", outcome="ok",
            messages=True, silent=True, route_reason="noise",
        )
        answered = await self.insert_turn(
            f"{self.marker}: what time is it", "Half past nine.", source="stream", outcome="ok",
            messages=True, silent=False, route_reason="classifier_ignore",
        )
        silent_ones = await self.api.get(f"{AGENT}/turns", headers=self.auth(),
                                         params={"silent": "true", "limit": 200, "since_hours": 720})
        self.assertEqual(silent_ones.status_code, 200, silent_ones.text)
        by_silence = [turn["id"] for turn in silent_ones.json()["turns"]]
        self.assertIn(quiet, by_silence)
        self.assertNotIn(answered, by_silence)
        found = next(turn for turn in silent_ones.json()["turns"] if turn["id"] == quiet)
        self.assertIs(found["silent"], True)
        self.assertEqual(found["route_reason"], "noise")

        answered_ones = await self.api.get(f"{AGENT}/turns", headers=self.auth(),
                                           params={"silent": "false", "limit": 200,
                                                   "since_hours": 720})
        by_answer = [turn["id"] for turn in answered_ones.json()["turns"]]
        self.assertIn(answered, by_answer)
        self.assertNotIn(quiet, by_answer)

        by_reason = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={
            "route_reason": "noise", "limit": 200, "since_hours": 720})
        self.assertEqual([turn["id"] for turn in by_reason.json()["turns"]], [quiet])
        both = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={
            "silent": "true", "route_reason": "noise", "limit": 200, "since_hours": 720})
        self.assertEqual([turn["id"] for turn in both.json()["turns"]], [quiet])

        unknown = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={
            "route_reason": "rescued", "limit": 200, "since_hours": 720})
        self.assertEqual(unknown.json()["turns"], [])

        report = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={
            "silent": "true", "format": "text", "limit": 200, "since_hours": 720})
        self.assertEqual(report.status_code, 200, report.text)
        self.assertIn("route=noise", report.text)
        self.assertIn("[silent]", report.text)

        # The export names routes and turns, never the token that asked for them.
        self.assertNotIn(TOKEN, silent_ones.text)
        self.assertFalse([key for key in found if "token" in key], found)

    async def test_the_silence_filters_are_bound_and_validated(self):
        for query in ("silent=maybe", "route_reason=Not Valid!", "route_reason=" + "a" * 65):
            response = await self.api.get(f"{AGENT}/turns?{query}", headers=self.auth())
            self.assertEqual(response.status_code, 422, f"{query}: {response.text}")

    async def test_turn_detail_by_id_and_uuid(self):
        by_id = await self.api.get(f"{AGENT}/turns/{self.ok}", headers=self.auth())
        self.assertEqual(by_id.status_code, 200, by_id.text)
        body = by_id.json()
        self.assertEqual(body["turn_id"], str(self.turn_ids[0]))
        self.assertEqual(body["spans"][0]["stage"], "turn")
        self.assertEqual(body["messages"]["context"]["device_id"], "office")
        self.assertIsNone(body["followup"])

        by_uuid = await self.api.get(f"{AGENT}/turns/{self.turn_ids[0]}", headers=self.auth())
        self.assertEqual(by_uuid.status_code, 200, by_uuid.text)
        self.assertEqual(by_uuid.json()["id"], self.ok)

        missing = await self.api.get(f"{AGENT}/turns/999999999999999999", headers=self.auth())
        self.assertEqual(missing.status_code, 404, missing.text)

        malformed = await self.api.get(f"{AGENT}/turns/{'z' * 36}", headers=self.auth())
        self.assertEqual(malformed.status_code, 422, malformed.text)

    async def test_turn_text_says_when_messages_were_not_retained(self):
        response = await self.api.get(f"{AGENT}/turns/{self.failed}?format=text", headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("messages: not retained", response.text)
        self.assertIn("source=stream", response.text)

    async def test_errors_names_every_failed_kind(self):
        response = await self.api.get(f"{AGENT}/errors", headers=self.auth(), params={"since_hours": 24})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn(self.failed, [turn["id"] for turn in body["turns"]])
        device = {turn["id"]: turn["device_outcome"] for turn in body["device_commands"]}
        self.assertEqual(device.get(self.unconfirmed), "timeout")
        self.assertNotIn(self.ok, device)
        self.assertIn(self.action, [action["id"] for action in body["tool_actions"]])
        self.assertIn(self.job, [job["id"] for job in body["notifications"]])
        self.assertEqual([run["watch_id"] for run in body["watch_runs"]], [self.watch])

        text_report = await self.api.get(f"{AGENT}/errors?format=text", headers=self.auth())
        self.assertEqual(text_report.status_code, 200, text_report.text)
        self.assertIn("failed notifications: 1", text_report.text)
        self.assertIn(f"turn {self.unconfirmed} ", text_report.text)

    async def test_a_new_store_watch_appears_in_errors_and_overview(self):
        title = f"Agent API store watch {uuid4().hex[:8]}"
        store = WatchStore(self.engine)
        watch = await store.create(NewWatch(
            person_key=PERSON, title=title, instruction="Check the parcel",
        ))
        run = await store.record_run(
            watch.id, outcome="failed", summary="Agent API store run failed", duration_ms=50,
        )
        async with self.engine.connect() as connection:
            self.assertEqual(await connection.scalar(text(
                "SELECT count(*) FROM watches WHERE person_key = :person AND title = :title"
            ), {"person": PERSON, "title": title}), 0)

        errors = (await self.api.get(
            f"{AGENT}/errors", headers=self.auth(), params={"since_hours": 24})).json()
        found = next(item for item in errors["watch_runs"] if item["id"] == run.id)
        self.assertEqual(found["watch_id"], watch.id)
        self.assertEqual(found["title"], title)
        self.assertEqual((found["outcome"], found["summary"]), ("failed", "Agent API store run failed"))

        overview = (await self.api.get(
            f"{AGENT}/overview", headers=self.auth())).json()
        self.assertEqual(overview["failures_24h"]["failed_watch_runs"], 2)
        text_report = await self.api.get(f"{AGENT}/errors?format=text", headers=self.auth())
        self.assertEqual(text_report.status_code, 200, text_report.text)
        self.assertIn(title, text_report.text)

    async def test_jobs_actions_watches_and_memory_events(self):
        jobs = await self.api.get(f"{AGENT}/jobs", headers=self.auth(),
                                  params={"owner": "agent-fixture", "since_hours": 24})
        self.assertEqual(jobs.status_code, 200, jobs.text)
        found_job = next(job for job in jobs.json()["jobs"] if job["id"] == self.job)
        self.assertEqual(found_job["notify_status"], "failed")
        self.assertEqual(found_job["notify_attempts"], 2)

        actions = await self.api.get(f"{AGENT}/actions", headers=self.auth(), params={"status": "uncertain"})
        self.assertEqual(actions.status_code, 200, actions.text)
        self.assertIn(self.action, [action["id"] for action in actions.json()["actions"]])

        watches = await self.api.get(f"{AGENT}/watches", headers=self.auth(), params={"outcome": "failed"})
        self.assertEqual(watches.status_code, 200, watches.text)
        run = next(run for run in watches.json()["runs"] if run["watch_id"] == self.watch)
        self.assertEqual(run["title"], "Agent API fixture watch")

        events = await self.api.get(f"{AGENT}/memory-events", headers=self.auth(), params={"kind": "remember"})
        self.assertEqual(events.status_code, 200, events.text)
        self.assertIn(self.event, [event["id"] for event in events.json()["events"]])

    async def test_rejects_unknown_filter_values(self):
        for path in ("turns?outcome=Not Valid!", "turns?limit=0", "actions?status=Bad Status",
                     "errors?since_hours=0"):
            response = await self.api.get(f"{AGENT}/{path}", headers=self.auth())
            self.assertEqual(response.status_code, 422, f"{path}: {response.text}")

    async def test_every_route_is_guarded_and_read_only(self):
        routes = agent_api.router.routes
        self.assertEqual(len(routes), 23)
        self.assertTrue(any(dependency.dependency is agent_api.agent_token
                            for dependency in agent_api.router.dependencies))
        for route in routes:
            self.assertTrue(route.path.startswith(AGENT), route.path)
            # The only write is the documented follow-up clear (DELETE); every other route is GET.
            expected = {"DELETE"} if route.path == "/agent/api/turns/{turn_id}/followup" else {"GET"}
            self.assertEqual(set(route.methods), expected, route.path)

        self.app.state.settings = self.app.state.settings.model_copy(update={"agent_token": None})
        for route in routes:
            import re
            path = re.sub(r"\{[^}]+\}", str(self.ok), route.path)
            request = self.api.delete if "DELETE" in route.methods else self.api.get
            response = await request(path, headers=self.auth())
            self.assertEqual(response.status_code, 401, f"{route.path}: {response.text}")

    async def test_other_methods_schemes_and_trailing_slash(self):
        self.assertEqual((await self.api.head(f"{AGENT}/turns", headers=self.auth())).status_code, 405)
        self.assertEqual((await self.api.request("OPTIONS", f"{AGENT}/turns", headers=self.auth())).status_code, 405)

        lower = await self.api.get(f"{AGENT}/overview", headers={"Authorization": f"bearer {TOKEN}"})
        self.assertEqual(lower.status_code, 200, lower.text)
        basic = await self.api.get(f"{AGENT}/overview", headers={"Authorization": f"Basic {TOKEN}"})
        self.assertEqual(basic.status_code, 401, basic.text)

        redirect = await self.api.get(f"{AGENT}/turns/", follow_redirects=False)
        self.assertEqual(redirect.status_code, 307)
        followed = await self.api.get(f"{AGENT}/turns/", follow_redirects=True)
        self.assertEqual(followed.status_code, 401, followed.text)

    async def test_filters_are_bound_not_interpolated(self):
        for search in ("' OR 1=1--", "%", "'; DROP TABLE turns; --"):
            response = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={"search": search})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["turns"], [], search)
        hostile = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={"source": "ok'--"})
        self.assertEqual(hostile.status_code, 422, hostile.text)

    async def test_tag_scope_reaches_the_jsonb_search_fragment(self):
        response = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={
            "search": "streaming turn", "scope": "tags", "limit": 200, "since_hours": 720,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(self.failed, [turn["id"] for turn in response.json()["turns"]])

    async def test_over_range_parameters_are_refused(self):
        for query in ("limit=201", "since_hours=721", "before=-1", "errors?since_hours=721"):
            path = query if query.startswith("errors") else f"turns?{query}"
            response = await self.api.get(f"{AGENT}/{path}", headers=self.auth())
            self.assertEqual(response.status_code, 422, f"{query}: {response.text}")

    async def test_a_long_turn_is_clipped_in_a_listing(self):
        long_input = f"{self.marker} long: " + "word " * 1200
        ident = await self.insert_turn(long_input, "Long reply", source="console", outcome="ok", messages=True)
        plain = await self.api.get(f"{AGENT}/turns", headers=self.auth(), params={"search": f"{self.marker} long"})
        self.assertEqual(plain.status_code, 200, plain.text)
        listed = next(turn for turn in plain.json()["turns"] if turn["id"] == ident)
        self.assertLessEqual(len(listed["input"]), 1100)
        self.assertTrue(listed["input"].endswith("[truncated]"))

        detail = await self.api.get(f"{AGENT}/turns/{ident}", headers=self.auth())
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["messages"]["input"], long_input)

        report = await self.api.get(f"{AGENT}/turns/{ident}?format=text", headers=self.auth())
        self.assertEqual(report.status_code, 200, report.text)
        self.assertLessEqual(len(report.text), 24000)

    async def test_a_thirty_six_digit_ref_is_not_a_record_id(self):
        response = await self.api.get(f"{AGENT}/turns/{'9' * 36}", headers=self.auth())
        self.assertEqual(response.status_code, 422, response.text)


if __name__ == "__main__":
    unittest.main()
