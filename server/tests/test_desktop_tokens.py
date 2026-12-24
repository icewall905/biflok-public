"""DB-03: the ``can_desktop`` flag on an API token and the audit actions a session records.

A limited token may carry the flag — it is the person the token is bound to that a desktop
session acts as — and the console listing, the token itself and ``resolve`` all report it.
The audit rows a session writes carry the session id and nothing that was on screen.
"""

import json
import os
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import api_tokens, auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings

TOKENS = "/admin/api/tokens"


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class DesktopTokenTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.user = {"username": "desktop-fixture", "role": "admin"}
        self.app.dependency_overrides[auth.session_user] = lambda: self.user
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.person = f"desktop-token-{uuid4().hex[:8]}"
        self.tokens = []
        self.audits = []
        self.addAsyncCleanup(self.remove_rows)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind) VALUES (:person, 'Desktop fixture', 'adult')
            """), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person, 'console_user', 'desktop-fixture', 'verified')
                ON CONFLICT (kind, value) DO UPDATE SET person_key = excluded.person_key,
                    trust = excluded.trust
            """), {"person": self.person})

    async def remove_rows(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"),
                                     {"ids": self.tokens})
            await connection.execute(text("DELETE FROM api_token_audit WHERE id = ANY(:ids)"),
                                     {"ids": self.audits})
            await connection.execute(text(
                "DELETE FROM person_identities WHERE kind = 'console_user' AND value = 'desktop-fixture'"
            ))
            await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                     {"person": self.person})

    async def create(self, body: dict):
        response = await self.api.post(TOKENS, json=body)
        if response.status_code == 201:
            self.tokens.append(response.json()["id"])
        return response

    async def test_a_limited_token_can_be_created_with_the_desktop_flag(self):
        created = await self.create({"name": "Desktop app", "scope": "limited", "can_desktop": True})
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["scope"], "limited")
        self.assertEqual(body["person_key"], self.person)
        self.assertTrue(body["can_desktop"])
        self.assertFalse(body["can_write"])
        self.assertTrue(body["token"].startswith("rtn_"))

        # The console listing and the resolver both report the flag. The listing is filtered to
        # this test's own token: the disposable database is shared with any other run against it.
        listing = (await self.api.get(TOKENS)).json()["tokens"]
        mine = [(token["id"], token["can_desktop"]) for token in listing
                if token["id"] == body["id"]]
        self.assertEqual(mine, [(body["id"], True)])
        resolved = await api_tokens.resolve(self.engine, body["token"])
        self.assertIsNotNone(resolved)
        self.assertTrue(resolved["can_desktop"])
        self.assertEqual(resolved["person_key"], self.person)

    async def test_the_flag_is_off_unless_it_is_asked_for(self):
        created = await self.create({"name": "Plain app", "scope": "limited"})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertFalse(created.json()["can_desktop"])
        resolved = await api_tokens.resolve(self.engine, created.json()["token"])
        self.assertIsNotNone(resolved)
        self.assertFalse(resolved["can_desktop"])

        direct = await api_tokens.create(
            self.engine, name="Direct app", scope="limited", person_key=self.person,
            created_by="desktop-fixture",
        )
        self.tokens.append(direct["id"])
        self.assertFalse(direct["can_desktop"])

    async def test_the_flag_is_independent_of_the_write_flag_and_of_the_scope(self):
        # A limited token may still not write, whatever else it carries.
        refused = await self.create(
            {"name": "Writer", "scope": "limited", "can_desktop": True, "can_write": True})
        self.assertEqual(refused.status_code, 422, refused.text)

        # A full token may carry the flag too; the desktop route itself refuses a token that
        # has no person to act as (DB-07), so the column only ever records the request.
        full = await self.create({"name": "Full", "scope": "full", "can_desktop": True})
        self.assertEqual(full.status_code, 201, full.text)
        self.assertEqual((full.json()["scope"], full.json()["can_desktop"]), ("full", True))
        self.assertIsNone(full.json()["person_key"])

    async def test_a_direct_create_stores_the_flag(self):
        created = await api_tokens.create(
            self.engine, name="Direct desktop", scope="limited", person_key=self.person,
            created_by="desktop-fixture", can_desktop=True,
        )
        self.tokens.append(created["id"])
        self.assertTrue(created["can_desktop"])
        listed = await api_tokens.listing(self.engine, username="desktop-fixture", is_admin=True)
        self.assertEqual([token["can_desktop"] for token in listed if token["id"] == created["id"]], [True])

    async def test_an_unreadable_flag_is_refused_rather_than_ignored(self):
        for value in ("maybe", None, {"on": True}):
            with self.subTest(value=value):
                refused = await self.create(
                    {"name": "Odd flag", "scope": "limited", "can_desktop": value})
                self.assertEqual(refused.status_code, 422, refused.text)

    async def test_the_session_audit_actions_are_recorded_with_no_content(self):
        token = await self.create({"name": "Desktop app", "scope": "limited", "can_desktop": True})
        token_id = token.json()["id"]
        session_id = uuid4()

        started = await api_tokens.record_desktop_session(
            self.engine, token_id, api_tokens.DESKTOP_SESSION_START, session_id)
        ended = await api_tokens.record_desktop_session(
            self.engine, token_id, api_tokens.DESKTOP_SESSION_END, session_id, ok=False)
        self.audits.extend([started, ended])

        async with self.engine.connect() as connection:
            rows = [dict(row) for row in (await connection.execute(text("""
                SELECT action, args, ok, result_summary FROM api_token_audit
                WHERE id = ANY(:ids) ORDER BY id
            """), {"ids": [started, ended]})).mappings()]
        self.assertEqual([row["action"] for row in rows],
                         ["desktop.session.start", "desktop.session.end"])
        self.assertEqual([row["ok"] for row in rows], [True, False])
        for row in rows:
            # The session id, and nothing else: no frame, no note, no typed text.
            self.assertEqual(row["args"], {"session": str(session_id)})
            self.assertIsNone(row["result_summary"])
        self.assertNotIn("desktop.session.start", json.dumps(rows[0]["args"]))

    async def test_the_plain_audit_helper_records_the_same_actions(self):
        token = await self.create({"name": "Desktop app", "scope": "limited", "can_desktop": True})
        audit_id = await api_tokens.record_audit(
            self.engine, token.json()["id"], "desktop.session.start")
        self.audits.append(audit_id)
        async with self.engine.connect() as connection:
            action = await connection.scalar(
                text("SELECT action FROM api_token_audit WHERE id = :id"), {"id": audit_id})
        self.assertEqual(action, "desktop.session.start")
