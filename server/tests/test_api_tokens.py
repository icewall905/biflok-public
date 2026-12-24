"""Stored API tokens: who may create which, and how a limited token is held to its person."""

import json
import os
import unittest
from datetime import datetime
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import api_tokens, auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings

TOKENS = "/admin/api/tokens"
AGENT = "/agent/api"


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class ApiTokenTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", primary=Backend(url="http://model.test/v1", model="fixture"),
            trace_retain_messages=True,
        )
        self.user = {"username": "basic-fixture", "role": "viewer"}
        self.app.dependency_overrides[auth.session_user] = lambda: self.user
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        suffix = uuid4().hex[:8]
        self.owner = f"token-owner-{suffix}"
        self.other = f"token-other-{suffix}"
        self.tokens = []
        self.turns = []
        self.jobs = []
        self.watches = []
        self.events = []
        self.actions = []
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind) VALUES (:owner, 'Token owner', 'adult'),
                    (:other, 'Token other', 'adult')
            """), {"owner": self.owner, "other": self.other})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust) VALUES
                    (:owner, 'console_user', 'basic-fixture', 'verified'),
                    (:other, 'console_user', 'admin', 'verified')
                ON CONFLICT (kind, value) DO UPDATE SET person_key = excluded.person_key,
                    trust = excluded.trust
            """), {"owner": self.owner, "other": self.other})
            # A full token only works while an administrator of its creator's name exists.
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES ('token-admin-fixture', 'admin', 'not-a-real-hash')
                ON CONFLICT (username) DO UPDATE SET role = 'admin'
            """))
        self.mine = await self.insert_turn(self.owner, "ok")
        self.mine_failed = await self.insert_turn(self.owner, "model_error")
        self.theirs = await self.insert_turn(self.other, "ok")
        self.theirs_failed = await self.insert_turn(self.other, "model_error")
        self.my_job = await self.insert_job(self.owner)
        self.their_job = await self.insert_job(self.other)
        self.my_watch = await self.insert_watch(self.owner, "failed")
        self.their_watch = await self.insert_watch(self.other, "failed")
        self.my_event = await self.insert_event(self.owner)
        self.their_event = await self.insert_event(self.other)
        self.my_action = await self.insert_action(self.mine, "uncertain")
        self.their_action = await self.insert_action(self.theirs, "uncertain")

    async def asyncTearDown(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"), {"ids": self.tokens})
            await connection.execute(text("DELETE FROM local_users WHERE username = 'token-admin-fixture'"))
            await connection.execute(text(
                "DELETE FROM person_identities WHERE kind = 'console_user' AND value IN "
                "('basic-fixture', 'admin', 'unlinked-fixture') AND person_key = ANY(:people)"
            ), {"people": [self.owner, self.other]})
            await connection.execute(text("DELETE FROM memory_events WHERE id = ANY(:ids)"), {"ids": self.events})
            await connection.execute(text("DELETE FROM watch_runs WHERE watch_id = ANY(:ids)"), {"ids": self.watches})
            await connection.execute(text(
                "DELETE FROM automations WHERE legacy_watch_id = ANY(:ids)"), {"ids": self.watches})
            await connection.execute(text("DELETE FROM watches WHERE id = ANY(:ids)"), {"ids": self.watches})
            await connection.execute(text("DELETE FROM tool_actions WHERE id = ANY(:ids)"), {"ids": self.actions})
            await connection.execute(text("DELETE FROM jobs WHERE id = ANY(:ids)"), {"ids": self.jobs})
            await connection.execute(text("DELETE FROM turns WHERE turn_id = ANY(:ids)"), {"ids": self.turns})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(:keys)"),
                                     {"keys": [self.owner, self.other]})

    async def insert_turn(self, person, outcome):
        turn_id = uuid4()
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans, messages)
                VALUES (:turn_id, 'console', :outcome, 100, (SELECT min(id) FROM config_revisions),
                    '[]'::jsonb, CAST(:messages AS json)) RETURNING id
            """), {"turn_id": turn_id, "outcome": outcome, "messages": json.dumps({
                "input": f"Token fixture for {person}", "output": "Fixture reply",
                "context": {"principal": {"person_key": person}},
            })})
        self.turns.append(turn_id)
        return ident

    async def insert_job(self, person):
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO jobs (owner, person_key, idempotency_key, request_hash, kind, message, due_at,
                    status, delivered_at, notify_status, notified_at, notify_attempts)
                VALUES (:person, :person, :key, '\\x00'::bytea, 'reminder', 'Token fixture reminder',
                    now() - interval '5 minutes', 'delivered', now(), 'failed', now(), 1)
                RETURNING id
            """), {"person": person, "key": uuid4()})
        self.jobs.append(ident)
        return ident

    async def insert_watch(self, person, outcome):
        async with self.engine.begin() as connection:
            watch = await connection.scalar(text("""
                INSERT INTO watches (person_key, title, instruction, status)
                VALUES (:person, 'Token fixture watch', 'Check the parcel', 'active') RETURNING id
            """), {"person": person})
            await connection.execute(text("""
                INSERT INTO watch_runs (watch_id, started_at, duration_ms, outcome, summary)
                VALUES (:watch, now() - interval '10 minutes', 900, :outcome, 'Token fixture run')
            """), {"watch": watch, "outcome": outcome})
            automation = await connection.scalar(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, trigger, status,
                    legacy_watch_id
                ) VALUES (
                    :slug, :person, 'Token fixture watch', 'watch', 'worker', 'Check the parcel',
                    '{"type": "manual"}'::jsonb, 'active', :watch
                ) RETURNING id
            """), {"slug": f"token-fixture-watch-{uuid4().hex[:8]}", "person": person,
                   "watch": watch})
            await connection.execute(text("""
                INSERT INTO automation_runs (
                    automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
                    finished_at, duration_ms, outcome, summary
                ) VALUES (
                    :automation, 1, 'worker', 1, 'schedule', now() - interval '10 minutes',
                    now() - interval '10 minutes' + interval '900 milliseconds',
                    900, :outcome, 'Token fixture run'
                )
            """), {"automation": automation, "outcome": outcome})
        self.watches.append(watch)
        return watch

    async def insert_event(self, person):
        async with self.engine.begin() as connection:
            ident = await connection.scalar(text("""
                INSERT INTO memory_events (person, kind, detail, created_at)
                VALUES (:person, 'remember', '{"action": "add"}'::jsonb, now() - interval '15 minutes')
                RETURNING id
            """), {"person": person})
        self.events.append(ident)
        return ident

    async def insert_action(self, turn_id, status):
        ident = uuid4().hex * 2
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO tool_actions (id, turn_id, actor_id, tool_id, target, status, created_at, finished_at)
                SELECT :id, turn_id, 'token-fixture', 'ha.light_on', 'light.fixture', :status, now(), now()
                FROM turns WHERE id = :turn_id
            """), {"id": ident, "turn_id": turn_id, "status": status})
        self.actions.append(ident)
        return ident

    async def create_token(self, *, name="Fixture token", scope="limited", role="viewer",
                           username="basic-fixture", can_write=None):
        self.user = {"username": username, "role": role}
        body = {"name": name, "scope": scope}
        if can_write is not None:
            body["can_write"] = can_write
        response = await self.api.post(TOKENS, json=body)
        if response.status_code == 201:
            self.tokens.append(response.json()["id"])
        return response

    async def read(self, path, token):
        return await self.api.get(path, headers={"Authorization": f"Bearer {token}"})

    async def test_a_basic_account_may_only_create_a_limited_token(self):
        refused = await self.create_token(scope="full")
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn("administrator", refused.text)

        created = await self.create_token(name="Agent on my laptop")
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["scope"], "limited")
        self.assertEqual(body["person_key"], self.owner)
        self.assertEqual(body["created_by"], "basic-fixture")
        self.assertTrue(body["token"].startswith("rtn_"))
        self.assertIsNone(body["last_used_at"])
        self.assertFalse(body["can_write"])
        self.assertNotIn("token_hash", body)

    async def test_an_administrator_may_create_either_kind(self):
        full = await self.create_token(scope="full", role="admin", username="admin")
        self.assertEqual(full.status_code, 201, full.text)
        self.assertEqual(full.json()["scope"], "full")
        self.assertIsNone(full.json()["person_key"])

        limited = await self.create_token(scope="limited", role="admin", username="admin")
        self.assertEqual(limited.status_code, 201, limited.text)
        self.assertEqual(limited.json()["person_key"], self.other)

    async def test_a_full_token_can_allow_writes_and_a_limited_one_cannot_get_the_flag(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES ('token-admin-fixture', 'admin', 'not-a-real-hash')
                ON CONFLICT (username) DO UPDATE SET role = 'admin'
            """))
        full = await self.create_token(
            name="Writer", scope="full", role="admin", username="token-admin-fixture", can_write=True)
        self.assertEqual(full.status_code, 201, full.text)
        self.assertEqual(full.json()["scope"], "full")
        self.assertTrue(full.json()["can_write"])
        self.assertTrue((await self.api.get(TOKENS)).json()["tokens"][0]["can_write"])
        resolved = await api_tokens.resolve(self.engine, full.json()["token"])
        self.assertIsNotNone(resolved)
        self.assertTrue(resolved["can_write"])

        default_full = await self.create_token(
            name="Reader full", scope="full", role="admin", username="admin")
        self.assertEqual(default_full.status_code, 201, default_full.text)
        self.assertFalse(default_full.json()["can_write"])

        limited = await self.create_token()
        self.assertEqual(limited.status_code, 201, limited.text)
        self.assertFalse(limited.json()["can_write"])
        limited_resolved = await api_tokens.resolve(self.engine, limited.json()["token"])
        self.assertIsNotNone(limited_resolved)
        self.assertFalse(limited_resolved["can_write"])

        for role, username in (("viewer", "basic-fixture"), ("admin", "admin")):
            refused = await self.create_token(
                name="Bad writer", scope="limited", role=role, username=username, can_write=True)
            self.assertEqual(refused.status_code, 422, refused.text)

        with self.assertRaises(ValueError) as direct:
            await api_tokens.create(
                self.engine, name="Direct bad writer", scope="limited", person_key=self.owner,
                created_by="basic-fixture", can_write=True)
        self.assertIn("full access token", str(direct.exception))

        with self.assertRaises(Exception) as table:
            async with self.engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by, can_write)
                    VALUES ('Bad write row', :hash, 'limited', :person, 'basic-fixture', true)
                """), {"hash": uuid4().hex, "person": self.owner})
        self.assertIn("api_tokens_can_write_check", str(table.exception))

    async def test_a_limited_token_needs_a_linked_person(self):
        self.user = {"username": "unlinked-fixture", "role": "viewer"}
        refused = await self.api.post(TOKENS, json={"name": "No person", "scope": "limited"})
        self.assertEqual(refused.status_code, 409, refused.text)

    async def test_a_limited_token_reads_only_its_own_person(self):
        token = (await self.create_token()).json()["token"]

        index = await self.read(AGENT, token)
        self.assertEqual(index.status_code, 200, index.text)
        self.assertEqual(index.json()["access"], {"scope": "limited", "person": self.owner, "can_write": False})

        turns = (await self.read(f"{AGENT}/turns", token)).json()["turns"]
        ids = {turn["id"] for turn in turns}
        self.assertIn(self.mine, ids)
        self.assertIn(self.mine_failed, ids)
        self.assertNotIn(self.theirs, ids)
        self.assertNotIn(self.theirs_failed, ids)

        self.assertEqual((await self.read(f"{AGENT}/turns/{self.mine}", token)).status_code, 200)
        self.assertEqual((await self.read(f"{AGENT}/turns/{self.theirs}", token)).status_code, 404)
        self.assertEqual((await self.read(f"{AGENT}/turns/{self.turns[2]}", token)).status_code, 404)

        jobs = {job["id"] for job in (await self.read(f"{AGENT}/jobs", token)).json()["jobs"]}
        self.assertIn(self.my_job, jobs)
        self.assertNotIn(self.their_job, jobs)

        runs = {run["watch_id"] for run in (await self.read(f"{AGENT}/watches", token)).json()["runs"]}
        self.assertIn(self.my_watch, runs)
        self.assertNotIn(self.their_watch, runs)

        events = {event["id"] for event in (await self.read(f"{AGENT}/memory-events", token)).json()["events"]}
        self.assertIn(self.my_event, events)
        self.assertNotIn(self.their_event, events)

        actions = {action["id"] for action in (await self.read(f"{AGENT}/actions", token)).json()["actions"]}
        self.assertIn(self.my_action, actions)
        self.assertNotIn(self.their_action, actions)

        errors = (await self.read(f"{AGENT}/errors", token)).json()
        self.assertEqual([turn["id"] for turn in errors["turns"]], [self.mine_failed])
        self.assertEqual([action["id"] for action in errors["tool_actions"]], [self.my_action])
        self.assertEqual([job["id"] for job in errors["notifications"]], [self.my_job])
        self.assertEqual([run["watch_id"] for run in errors["watch_runs"]], [self.my_watch])

        overview = (await self.read(f"{AGENT}/overview", token)).json()
        self.assertEqual(overview["access"], {"scope": "limited", "person": self.owner, "can_write": False})
        self.assertEqual(overview["turns_24h"]["turns"], 2)
        self.assertEqual(overview["turns_24h"]["failed"], 1)
        self.assertEqual(overview["failures_24h"]["failed_turns"], 1)

    async def test_a_full_token_reads_every_person(self):
        token = (await self.create_token(
            scope="full", role="admin", username="token-admin-fixture")).json()["token"]
        index = await self.read(AGENT, token)
        self.assertEqual(index.json()["access"], {"scope": "full", "person": None, "can_write": False})

        ids = {turn["id"] for turn in (await self.read(f"{AGENT}/turns?limit=200", token)).json()["turns"]}
        self.assertTrue({self.mine, self.theirs, self.mine_failed, self.theirs_failed} <= ids)
        self.assertEqual((await self.read(f"{AGENT}/turns/{self.theirs}", token)).status_code, 200)
        overview = (await self.read(f"{AGENT}/overview", token)).json()
        self.assertGreaterEqual(overview["turns_24h"]["turns"], 4)

    async def test_revoking_stops_the_token_and_is_recorded(self):
        created = (await self.create_token()).json()
        self.assertEqual((await self.read(AGENT, created["token"])).status_code, 200)

        listing = (await self.api.get(TOKENS)).json()["tokens"]
        self.assertEqual([token["id"] for token in listing], [created["id"]])

        revoked = await self.api.delete(f"{TOKENS}/{created['id']}")
        self.assertEqual(revoked.status_code, 204, revoked.text)
        self.assertEqual((await self.read(AGENT, created["token"])).status_code, 401)

        again = await self.api.delete(f"{TOKENS}/{created['id']}")
        self.assertEqual(again.status_code, 404, again.text)
        self.assertIsNotNone((await self.api.get(TOKENS)).json()["tokens"][0]["revoked_at"])

    async def test_last_used_is_refreshed(self):
        created = (await self.create_token()).json()
        await self.read(AGENT, created["token"])
        listing = (await self.api.get(TOKENS)).json()["tokens"]
        self.assertIsNotNone(listing[0]["last_used_at"])

    async def test_a_basic_account_sees_only_its_own_tokens(self):
        mine = (await self.create_token(name="Mine")).json()
        theirs = (await self.create_token(scope="full", role="admin", username="admin")).json()

        self.user = {"username": "basic-fixture", "role": "viewer"}
        own = {token["id"] for token in (await self.api.get(TOKENS)).json()["tokens"]}
        self.assertEqual(own, {mine["id"]})
        self.assertNotIn(theirs["id"], own)

        self.user = {"username": "admin", "role": "admin"}
        every = {token["id"] for token in (await self.api.get(TOKENS)).json()["tokens"]}
        self.assertLessEqual({mine["id"], theirs["id"]}, every)

        self.user = {"username": "basic-fixture", "role": "viewer"}
        self.assertEqual((await self.api.delete(f"{TOKENS}/{theirs['id']}")).status_code, 404)

    async def test_the_deployment_token_stays_full_scope(self):
        self.app.state.settings = self.app.state.settings.model_copy(
            update={"agent_token": SecretStr("deployment-agent-token-0123456789")},
        )
        index = await self.read(AGENT, "deployment-agent-token-0123456789")
        self.assertEqual(index.status_code, 200, index.text)
        self.assertEqual(index.json()["access"], {"scope": "full", "person": None, "can_write": False})

        stored = (await self.create_token()).json()["token"]
        self.assertEqual((await self.read(AGENT, stored)).json()["access"]["scope"], "limited")
        self.assertEqual((await self.read(AGENT, "rtn_wrong-token")).status_code, 401)

    async def test_a_name_is_required_and_bounded(self):
        blank = await self.api.post(TOKENS, json={"name": "   ", "scope": "limited"})
        self.assertEqual(blank.status_code, 422, blank.text)
        long = await self.api.post(TOKENS, json={"name": "x" * 65, "scope": "limited"})
        self.assertEqual(long.status_code, 422, long.text)
        extra = await self.api.post(TOKENS, json={"name": "ok", "scope": "limited", "person_key": "someone"})
        self.assertEqual(extra.status_code, 422, extra.text)

    async def test_a_full_token_dies_when_its_creator_is_demoted(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES ('token-admin-fixture', 'admin', 'not-a-real-hash')
                ON CONFLICT (username) DO UPDATE SET role = 'admin'
            """))
        created = (await self.create_token(scope="full", role="admin", username="token-admin-fixture")).json()
        self.assertEqual((await self.read(AGENT, created["token"])).status_code, 200)

        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE local_users SET role = 'viewer' WHERE username = 'token-admin-fixture'"))
        self.assertEqual((await self.read(AGENT, created["token"])).status_code, 401)

        async with self.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE local_users SET role = 'admin' WHERE username = 'token-admin-fixture'"))
        self.assertEqual((await self.read(AGENT, created["token"])).status_code, 200)

    async def test_a_limited_token_dies_when_the_person_link_goes_away(self):
        created = (await self.create_token()).json()["token"]
        self.assertEqual((await self.read(AGENT, created)).status_code, 200)

        async with self.engine.begin() as connection:
            await connection.execute(text("""
                DELETE FROM person_identities
                WHERE kind = 'console_user' AND value = 'basic-fixture' AND person_key = :owner
            """), {"owner": self.owner})
        self.assertEqual((await self.read(AGENT, created)).status_code, 401)

        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:owner, 'console_user', 'basic-fixture', 'verified')
                ON CONFLICT (kind, value) DO UPDATE SET person_key = excluded.person_key,
                    trust = excluded.trust
            """), {"owner": self.owner})
        self.assertEqual((await self.read(AGENT, created)).status_code, 200)

        async with self.engine.begin() as connection:
            await connection.execute(text("UPDATE people SET enabled = false WHERE key = :owner"),
                                     {"owner": self.owner})
        self.assertEqual((await self.read(AGENT, created)).status_code, 401)

        async with self.engine.begin() as connection:
            await connection.execute(text("UPDATE people SET enabled = true WHERE key = :owner"),
                                     {"owner": self.owner})
        self.assertEqual((await self.read(AGENT, created)).status_code, 200)

    async def test_the_table_refuses_a_limited_token_without_a_person(self):
        for scope, person in (("limited", None), ("full", self.owner)):
            with self.assertRaises(Exception) as refused:
                async with self.engine.begin() as connection:
                    await connection.execute(text("""
                        INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by)
                        VALUES ('Bad row', :hash, :scope, :person, 'basic-fixture')
                    """), {"hash": uuid4().hex, "scope": scope, "person": person})
            self.assertIn("api_tokens_check", str(refused.exception))

    async def test_a_limited_token_cannot_be_widened_by_a_query(self):
        token = (await self.create_token()).json()["token"]
        hostile = [
            f"{AGENT}/turns?owner={self.other}&limit=200",
            f"{AGENT}/turns?person={self.other}&limit=200",
            f"{AGENT}/turns?search=Token+fixture&scope=input&limit=200",
            f"{AGENT}/turns?before=99999999999",
            f"{AGENT}/jobs?owner={self.other}&limit=200",
            f"{AGENT}/jobs?status=delivered&limit=200",
            f"{AGENT}/actions?status=uncertain",
        ]
        for path in hostile:
            response = await self.read(path, token)
            self.assertEqual(response.status_code, 200, f"{path}: {response.text}")
            body = response.json()
            for key in ("turns", "jobs", "actions"):
                for row in body.get(key, []):
                    self.assertNotEqual(row.get("id"), self.theirs)
                    self.assertNotEqual(row.get("id"), self.their_job)
                    self.assertNotEqual(row.get("person_key"), self.other)

        text = await self.read(f"{AGENT}/turns?limit=200&format=text", token)
        self.assertEqual(text.status_code, 200, text.text)
        self.assertIn(self.owner, text.text)
        self.assertNotIn(self.other, text.text)

    async def test_the_secret_is_refused_after_revocation_on_a_scoped_route(self):
        created = (await self.create_token()).json()
        self.assertEqual((await self.read(f"{AGENT}/turns", created["token"])).status_code, 200)
        await self.api.delete(f"{TOKENS}/{created['id']}")
        self.assertEqual((await self.read(f"{AGENT}/turns", created["token"])).status_code, 401)
        self.assertEqual((await self.read(f"{AGENT}/overview", created["token"])).status_code, 401)

    async def test_scope_is_case_sensitive_and_defaults_to_limited(self):
        shouted = await self.api.post(TOKENS, json={"name": "Shout", "scope": "FULL"})
        self.assertEqual(shouted.status_code, 422, shouted.text)
        omitted = await self.api.post(TOKENS, json={"name": "Default"})
        self.assertEqual(omitted.status_code, 201, omitted.text)
        self.tokens.append(omitted.json()["id"])
        self.assertEqual(omitted.json()["scope"], "limited")

    async def test_overview_keeps_deployment_state_for_full_tokens_only(self):
        limited = (await self.create_token()).json()["token"]
        mine = (await self.read(f"{AGENT}/overview", limited)).json()
        self.assertNotIn("release", mine)
        self.assertNotIn("assistant", mine)
        self.assertNotIn("settings", mine)
        self.assertIn("messages_retained", mine)

        async with self.engine.connect() as connection:
            newest = await connection.scalar(text(
                "SELECT max(created_at) FROM turns WHERE id = ANY(:ids)"), {"ids": [self.mine, self.mine_failed]})
        self.assertEqual(datetime.fromisoformat(mine["last_turn_at"]), newest)

        full = (await self.create_token(
            scope="full", role="admin", username="token-admin-fixture")).json()["token"]
        every = (await self.read(f"{AGENT}/overview", full)).json()
        self.assertIn("settings", every)
        self.assertIn("assistant", every)

    async def test_the_console_routes_need_a_session(self):
        self.app.dependency_overrides.pop(auth.session_user)
        try:
            self.assertEqual((await self.api.get(TOKENS)).status_code, 401)
            self.assertEqual((await self.api.post(TOKENS, json={"name": "Nope"})).status_code, 401)
            self.assertEqual((await self.api.delete(f"{TOKENS}/1")).status_code, 401)
        finally:
            self.app.dependency_overrides[auth.session_user] = lambda: self.user


if __name__ == "__main__":
    unittest.main()
