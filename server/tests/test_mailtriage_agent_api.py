"""MT-22: the agent API mail-triage routes and the mailtriage.* Hive actions (05 §5.2, §5.3).

The two GET routes sit behind the agent token like every `/agent/api` route: the deployment
token reads every person and receives `body_excerpt`, a stored limited token reads only its
own person and never receives an excerpt (06 §6.5). The four actions are exercised through
the Hive registry directly and through the MCP `tools/list` / `tools/call` pattern of
`test_mcp_server.py`. Every IMAP call is `test_mail.py`'s FakeMailbox through `fake_imap`
and every model call an `httpx.MockTransport`, so no test reaches a real mailbox, channel or
endpoint (06 §6.7). The checks skip unless POSTGRES_DB=biflok_tool_test.
"""

from __future__ import annotations

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from test_mail import fake_imap
from test_mailtriage_processor import (
    IMPORTANT,
    UID,
    UIDVALIDITY,
    Model,
    mailbox_of,
    writes,
)
from test_mcp_server import call_tool, post_rpc, tool_json

from biflok import api_tokens, llm, usage
from biflok.accounts import AccountStore, NewAccount
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.hive import actions as hive_actions
from biflok.hive.context import CallContext
from biflok.mailtriage import store
from biflok.mailtriage.models import ProfileCreate
from biflok.settings_store import SecretBox

TOKEN = "agent-mailtriage-fixture-token-0123456789"
AGENT = "/agent/api/mail-triage"
PASSWORD = "fixture-mail-app-password"
PRIMARY_URL = "http://primary.test/v1"
EXCERPT_OWN = "Own body words no token may read."
EXCERPT_OTHER = "Another person's body words."
ACTION_NAMES = {"mailtriage.overview", "mailtriage.items", "mailtriage.correct", "mailtriage.rerun"}
OVERVIEW_KEYS = {"range", "profiles", "totals", "by_category", "timeline", "top_senders", "attention"}
SECRET_WORDS = ("secret", "password", "credential", "private_key", "token")
DATABASE = os.getenv("POSTGRES_DB") == "biflok_tool_test"


@pytest.fixture(autouse=True)
def clean_llm():
    """A backend that refused in one test must not be passed over in the next."""
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()
    yield
    llm.resting.clear()
    usage._calls.clear()
    usage._requests.clear()


def keys_in(payload):
    """Every key in a JSON payload, however deeply it is nested."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield key
            yield from keys_in(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from keys_in(item)


def assert_no_secrets(case, payload, *secrets):
    """No password, token or secret-shaped key anywhere in a response payload."""
    encoded = json.dumps(payload, default=str)
    for value in (PASSWORD, TOKEN, *secrets):
        case.assertNotIn(value, encoded)
    for key in keys_in(payload):
        case.assertFalse(any(word in str(key).lower() for word in SECRET_WORDS), key)


@unittest.skipUnless(DATABASE, "requires the disposable test database")
class MailtriageAgentApiTests(unittest.IsolatedAsyncioTestCase):
    """Two people with a profile and seeded items each, plus full and limited agent tokens."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", agent_token=TOKEN, trace_retain_messages=True,
            primary=Backend(url=PRIMARY_URL, model="fixture"),
        )
        self.box = SecretBox(Fernet.generate_key().decode())
        self.app.state.secret_box = self.box
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test"))
        self.person = f"mailtriage-agent-{uuid4().hex[:8]}"
        self.other = f"mailtriage-agent-{uuid4().hex[:8]}"
        self.admin_name = f"mailtriage-agent-admin-{uuid4().hex[:8]}"
        self.limited_name = f"mailtriage-agent-user-{uuid4().hex[:8]}"
        self.profiles: dict[str, int] = {}
        await self.sweep()
        async with self.engine.begin() as connection:
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:key, 'MT-22 fixture', 'adult', 'Europe/Copenhagen')"), {"key": key})
            await connection.execute(text(
                "INSERT INTO local_users (username, role, password_hash) "
                "VALUES (:name, 'admin', 'not-a-real-hash')"), {"name": self.admin_name})
            await connection.execute(text(
                "INSERT INTO local_users (username, role, password_hash) "
                "VALUES (:name, 'viewer', 'not-a-real-hash')"), {"name": self.limited_name})
            # The limited token's creator stays linked to the same enabled person (api_tokens).
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :name, 'verified')"),
                {"key": self.person, "name": self.limited_name})
        for key, name in ((self.person, "Own mail"), (self.other, "Other mail")):
            account = await AccountStore(self.engine, self.box).create(NewAccount(
                person_key=key, kind="imap", label="Fixture",
                config={"host": "imap.example", "username": f"{key}@example.dk"},
                secret=PASSWORD,
            ))
            profile = await store.create_profile(
                self.engine, key, ProfileCreate(account_id=account.id, name=name),
                created_by="tester")
            self.profiles[key] = profile.id
        self.own_item = await self.item(self.profiles[self.person], uid=UID,
                                        subject="Own recent subject", excerpt=EXCERPT_OWN)
        self.old_item = await self.item(self.profiles[self.person], uid=UID + 1,
                                        subject="Own old subject", excerpt="Old body words.",
                                        age_hours=48)
        self.other_item = await self.item(self.profiles[self.other], uid=UID + 2,
                                          subject="Other recent subject", excerpt=EXCERPT_OTHER)
        self.limited_token = (await api_tokens.create(
            self.engine, name=f"MT-22 limited {uuid4().hex[:8]}", scope="limited",
            person_key=self.person, created_by=self.limited_name))["token"]
        self.full_read_token = (await api_tokens.create(
            self.engine, name=f"MT-22 full-read {uuid4().hex[:8]}", scope="full",
            person_key=None, created_by=self.admin_name, can_write=False))["token"]
        self.writer_token = (await api_tokens.create(
            self.engine, name=f"MT-22 writer {uuid4().hex[:8]}", scope="full",
            person_key=None, created_by=self.admin_name, can_write=True))["token"]
        self.addAsyncCleanup(self.remove_fixture)

    async def sweep(self):
        """Clear leftovers of an interrupted run, in foreign-key order."""
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM api_token_audit WHERE action LIKE 'mailtriage.%'"))
            await connection.execute(
                text("DELETE FROM api_tokens WHERE name LIKE 'MT-22 %'"))
            await connection.execute(
                text("DELETE FROM jobs WHERE owner LIKE 'mailtriage-agent-%'"))
            await connection.execute(
                text("DELETE FROM people WHERE key LIKE 'mailtriage-agent-%'"))
            await connection.execute(
                text("DELETE FROM local_users WHERE username LIKE 'mailtriage-agent-%'"))

    async def remove_fixture(self):
        await self.sweep()

    # --- Fixture helpers -------------------------------------------------------------------

    def auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def context(self, person: str | None, *, admin: bool = False, state=None) -> CallContext:
        """A caller context as chat and MCP build one; `state` rides in extra like MCP does."""
        return CallContext(
            person_key=person, is_admin=admin, via="chat", author_kind="person",
            engine=self.engine, extra={"state": state} if state is not None else {},
        )

    async def state(self, primary: Model | None = None) -> SimpleNamespace:
        """The app state the actions hand to the service (test_mailtriage_service's shape)."""
        settings = Settings(api_key="fixture", primary=Backend(url=PRIMARY_URL, model="primary-model"))
        client = None
        if primary is not None:
            client = httpx.AsyncClient(transport=httpx.MockTransport(primary.answer), trust_env=False)
            self.addAsyncCleanup(client.aclose)
        return SimpleNamespace(
            db=self.engine, client=client, settings=settings, model_overrides=None,
            model_role_endpoints=None, primary=primary, fallback=None, http_client=None,
            secret_box=self.box,
        )

    async def item(self, profile_id: int, *, uid: int, subject: str, excerpt: str,
                   age_hours: int = 0) -> int:
        """One seeded, decided item; a dismissal Postmaster marked read, with an excerpt."""
        item_id = await store.insert_new(self.engine, profile_id, UIDVALIDITY, uid, {
            "subject": subject, "from_addr": f"sender{uid}@example.dk",
            "from_name": "Sender Person", "message_id": f"<mt22-{uid}@example.dk>",
        })
        self.assertIsNotNone(item_id)
        await self.set(item_id, state="done", important=False, upgraded=False,
                       action="marked_read", confidence=0.9, category="marketing",
                       decided_by="model", model_name="fixture", body_excerpt=excerpt,
                       created_at=datetime.now(UTC) - timedelta(hours=age_hours))
        return item_id

    async def set(self, item_id: int, **values) -> None:
        assignments = ", ".join(f"{key} = :{key}" for key in values)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                f"UPDATE mail_triage_items SET {assignments} WHERE id = :id"),
                {"id": item_id, **values})

    async def row(self, item_id: int) -> dict:
        async with self.engine.connect() as connection:
            return dict((await connection.execute(
                text("SELECT * FROM mail_triage_items WHERE id = :id"), {"id": item_id})
            ).mappings().one())

    async def events(self, profile_id: int, kind: str | None = None) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT item_id, kind, detail FROM mail_triage_events
                WHERE profile_id = :profile AND (CAST(:kind AS text) IS NULL OR kind = :kind)
                ORDER BY id
            """), {"profile": profile_id, "kind": kind})
            return [dict(row) for row in rows.mappings()]

    async def decisions(self, item_id: int) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(
                "SELECT id, kind, applied, important FROM mail_triage_decisions "
                "WHERE item_id = :id ORDER BY id"), {"id": item_id})
            return [dict(row) for row in rows.mappings()]

    async def jobs(self, person: str) -> list[dict]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(
                "SELECT id, kind, message, status FROM jobs WHERE owner = :owner ORDER BY id"),
                {"owner": person})
            return [dict(row) for row in rows.mappings()]

    # --- 05 §5.2: the agent API routes ------------------------------------------------------

    async def test_limited_token_gets_no_excerpt_and_only_its_own_items(self):
        response = await self.api.get(f"{AGENT}/items", headers=self.auth(self.limited_token))
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        self.assertTrue(items)
        self.assertEqual({item["profile_id"] for item in items}, {self.profiles[self.person]})
        subjects = {item["subject"] for item in items}
        self.assertIn("Own recent subject", subjects)
        self.assertNotIn("Other recent subject", subjects)
        for item in items:
            self.assertNotIn("body_excerpt", item)
        self.assertNotIn(EXCERPT_OWN, response.text)
        self.assertNotIn(EXCERPT_OTHER, response.text)
        assert_no_secrets(self, response.json(), self.limited_token)
        summary = next(item for item in items if item["subject"] == "Own recent subject")
        self.assertEqual(summary["decision"], "not_important")
        self.assertEqual(summary["state"], "done")
        self.assertFalse(summary["corrected"])

    async def test_a_limited_token_cannot_name_another_person(self):
        for path in ("items", "overview"):
            response = await self.api.get(
                f"{AGENT}/{path}", headers=self.auth(self.limited_token),
                params={"person": self.other})
            self.assertEqual(response.status_code, 403, f"{path}: {response.text}")

    async def test_a_full_token_is_refused_every_mail_route(self):
        # Mail is private to its owner and a full token acts for no one, stored or not.
        for token in (TOKEN, self.full_read_token, self.writer_token):
            for path in ("mail-triage/items", "mail-triage/overview", "mail/sent"):
                for params in ({}, {"person": self.person}):
                    response = await self.api.get(
                        f"/agent/api/{path}", headers=self.auth(token), params=params)
                    self.assertEqual(response.status_code, 403, f"{path}: {response.text}")
                    self.assertNotIn("recent subject", response.text)

    async def test_an_alert_job_shows_a_full_token_its_delivery_but_not_its_words(self):
        words = f"Secret alert words {uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO jobs (owner, person_key, idempotency_key, request_hash, kind, message, due_at,
                    status, delivered_at, notify_status, notify_attempts, notify_error)
                VALUES (:person, :person, :key, '\\x00'::bytea, 'mail_alert', :words, now(),
                    'delivered', now(), 'failed', 2, 'refused')
            """), {"person": self.person, "key": uuid4(), "words": words})
        for path in ("jobs", "errors"):
            full = await self.api.get(f"/agent/api/{path}", headers=self.auth(TOKEN),
                                      params={"limit": 200})
            self.assertEqual(full.status_code, 200, full.text)
            self.assertNotIn(words, full.text)
            rows = full.json()["jobs" if path == "jobs" else "notifications"]
            alert = next(row for row in rows if row["owner"] == self.person)
            self.assertEqual((alert["kind"], alert["notify_status"]), ("mail_alert", "failed"))
            own = await self.api.get(f"/agent/api/{path}", headers=self.auth(self.limited_token))
            self.assertIn(words, own.text)

    async def test_items_since_hours_limit_and_newest_first(self):
        # The default 24-hour window leaves the 48-hour-old item out, like /watches' cutoff.
        response = await self.api.get(f"{AGENT}/items", headers=self.auth(self.limited_token))
        self.assertEqual(response.status_code, 200, response.text)
        subjects = [item["subject"] for item in response.json()["items"]]
        self.assertIn("Own recent subject", subjects)
        self.assertNotIn("Own old subject", subjects)

        response = await self.api.get(
            f"{AGENT}/items", headers=self.auth(self.limited_token), params={"since_hours": 72})
        items = response.json()["items"]
        self.assertEqual(len(items), 2)
        stamps = [datetime.fromisoformat(item["received_at"]) for item in items]
        self.assertEqual(stamps, sorted(stamps, reverse=True))
        self.assertEqual(items[-1]["subject"], "Own old subject")

        capped = await self.api.get(
            f"{AGENT}/items", headers=self.auth(self.limited_token),
            params={"since_hours": 72, "limit": 1})
        self.assertEqual(len(capped.json()["items"]), 1)

        bad = await self.api.get(
            f"{AGENT}/items", headers=self.auth(self.limited_token), params={"since_hours": 0})
        self.assertEqual(bad.status_code, 422, bad.text)

    async def test_overview_route_shape_range_validation_and_scoping(self):
        response = await self.api.get(
            f"{AGENT}/overview", headers=self.auth(self.limited_token), params={"range": "7d"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(set(body), OVERVIEW_KEYS)
        self.assertEqual(body["range"], "7d")
        self.assertEqual({profile["id"] for profile in body["profiles"]},
                         {self.profiles[self.person]})
        self.assertEqual(body["totals"]["handled"], 2)
        assert_no_secrets(self, body)
        # The attention list carries summaries only: no excerpt reaches the overview.
        self.assertNotIn(EXCERPT_OWN, response.text)
        self.assertNotIn(EXCERPT_OTHER, response.text)

        limited = await self.api.get(f"{AGENT}/overview", headers=self.auth(self.limited_token))
        self.assertEqual(limited.status_code, 200, limited.text)
        self.assertEqual({profile["id"] for profile in limited.json()["profiles"]},
                         {self.profiles[self.person]})
        # The default 24h range counts only the recent own item, not the 48-hour-old one.
        self.assertEqual(limited.json()["totals"]["handled"], 1)
        assert_no_secrets(self, limited.json(), self.limited_token)

        for bad in ("90d", "", "24H"):
            refused = await self.api.get(
                f"{AGENT}/overview", headers=self.auth(self.limited_token), params={"range": bad})
            self.assertEqual(refused.status_code, 422, f"range={bad!r}: {refused.text}")

    # --- 05 §5.3: the actions in the MCP tool listing ----------------------------------------

    async def test_the_four_actions_appear_in_the_mcp_tool_listing(self):
        self.assertEqual(
            {name for name in hive_actions.ACTIONS if name.startswith("mailtriage.")},
            ACTION_NAMES)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ) as client:
            # The deployment token is a read-only full token on MCP (test_mcp_server's pattern).
            response = await post_rpc(client, "tools/list", {}, token=TOKEN)
            self.assertEqual(response.status_code, 200, response.text)
            read_names = {tool["name"] for tool in response.json()["result"]["tools"]}
            self.assertIn("mailtriage.overview", read_names)
            self.assertIn("mailtriage.items", read_names)
            self.assertNotIn("mailtriage.correct", read_names)
            self.assertNotIn("mailtriage.rerun", read_names)

            response = await post_rpc(client, "tools/list", {}, token=self.writer_token)
            self.assertEqual(response.status_code, 200, response.text)
            by_name = {tool["name"]: tool for tool in response.json()["result"]["tools"]}
            self.assertTrue(ACTION_NAMES <= set(by_name))
            for name in ACTION_NAMES:
                self.assertTrue(by_name[name]["description"])
                self.assertEqual(by_name[name]["inputSchema"]["type"], "object")
            self.assertEqual(by_name["mailtriage.overview"]["annotations"], {"readOnlyHint": True})
            self.assertEqual(by_name["mailtriage.items"]["annotations"], {"readOnlyHint": True})
            self.assertEqual(by_name["mailtriage.correct"]["annotations"], {"readOnlyHint": False})
            self.assertEqual(by_name["mailtriage.rerun"]["annotations"], {"readOnlyHint": False})
            required = by_name["mailtriage.correct"]["inputSchema"].get("required", [])
            self.assertIn("item_id", required)
            self.assertIn("verdict", required)

            # A stored full token without Allow writes, and a limited token, see reads only.
            for token in (self.full_read_token, self.limited_token):
                response = await post_rpc(client, "tools/list", {}, token=token)
                self.assertEqual(response.status_code, 200, response.text)
                names = {tool["name"] for tool in response.json()["result"]["tools"]}
                self.assertIn("mailtriage.overview", names)
                self.assertIn("mailtriage.items", names)
                self.assertFalse({"mailtriage.correct", "mailtriage.rerun"} & names)

    # --- 05 §5.3: the read actions, called through the registry ------------------------------

    async def test_mailtriage_items_action_scopes_to_the_caller(self):
        own = self.context(self.person)
        result = await hive_actions.call("mailtriage.items", {}, own)
        self.assertEqual({item["profile_id"] for item in result["items"]},
                         {self.profiles[self.person]})
        subjects = {item["subject"] for item in result["items"]}
        self.assertIn("Own recent subject", subjects)
        self.assertNotIn("Other recent subject", subjects)
        for item in result["items"]:
            self.assertNotIn("body_excerpt", item)
        assert_no_secrets(self, result)

        other = self.context(self.other)
        result = await hive_actions.call("mailtriage.items", {}, other)
        self.assertEqual({item["profile_id"] for item in result["items"]},
                         {self.profiles[self.other]})

        # Mail is private: the admin role adds nobody else's, and opens nothing without a person.
        admin = self.context(self.person, admin=True)
        result = await hive_actions.call("mailtriage.items", {}, admin)
        self.assertEqual({item["profile_id"] for item in result["items"]},
                         {self.profiles[self.person]})
        with self.assertRaises(hive_actions.ActionError) as refused:
            await hive_actions.call("mailtriage.items", {}, self.context(None, admin=True))
        self.assertEqual(refused.exception.code, "forbidden")

        filtered = await hive_actions.call(
            "mailtriage.items", {"decision": "not_important", "q": "Own recent"}, own)
        self.assertEqual([item["subject"] for item in filtered["items"]], ["Own recent subject"])
        capped = await hive_actions.call("mailtriage.items", {"limit": 1}, own)
        self.assertEqual(len(capped["items"]), 1)
        with self.assertRaises(ValidationError):
            await hive_actions.call("mailtriage.items", {"limit": 21}, own)

    async def test_mailtriage_overview_action_scopes_to_the_caller(self):
        own = self.context(self.person)
        result = await hive_actions.call("mailtriage.overview", {}, own)
        self.assertEqual(set(result), OVERVIEW_KEYS)
        self.assertEqual(result["range"], "24h")
        self.assertEqual({profile["id"] for profile in result["profiles"]},
                         {self.profiles[self.person]})
        self.assertEqual(result["totals"]["handled"], 1)
        assert_no_secrets(self, result)

        wide = await hive_actions.call("mailtriage.overview", {"range": "7d"}, own)
        self.assertEqual(wide["totals"]["handled"], 2)

        # Mail is private: the admin role adds nobody else's, and opens nothing without a person.
        admin = self.context(self.person, admin=True)
        result = await hive_actions.call("mailtriage.overview", {"range": "7d"}, admin)
        self.assertEqual({profile["id"] for profile in result["profiles"]},
                         {self.profiles[self.person]})
        with self.assertRaises(hive_actions.ActionError) as refused:
            await hive_actions.call("mailtriage.overview", {"range": "7d"}, self.context(None, admin=True))
        self.assertEqual(refused.exception.code, "forbidden")

        with self.assertRaises(ValidationError):
            await hive_actions.call("mailtriage.overview", {"range": "90d"}, own)

    async def test_a_caller_without_a_person_is_refused(self):
        anonymous = self.context(None)
        for name, args in (
            ("mailtriage.overview", {}),
            ("mailtriage.items", {}),
            ("mailtriage.correct", {"item_id": self.own_item, "verdict": "important"}),
            ("mailtriage.rerun", {"item_id": self.own_item}),
        ):
            with self.assertRaises(hive_actions.ActionError) as caught:
                await hive_actions.call(name, args, anonymous)
            self.assertEqual(caught.exception.code, "forbidden", name)

    # --- 05 §5.3: the write actions never touch the mailbox ----------------------------------

    async def test_mailtriage_correct_records_the_verdict_without_any_mailbox_write(self):
        mailbox = mailbox_of()
        state = await self.state()
        context = self.context(self.person, state=state)
        with fake_imap(mailbox):
            result = await hive_actions.call("mailtriage.correct", {
                "item_id": self.own_item, "verdict": "important", "note": "Actually a friend",
            }, context)
        self.assertEqual(result, {"corrected": True, "item_id": self.own_item,
                                  "verdict": "important"})
        # The item is a dismissal Postmaster marked read — the one case a mark_unread could
        # act on — and still not one command reached the mailbox: no -FLAGS, no STORE.
        self.assertEqual(mailbox.calls, [])
        self.assertEqual(writes(mailbox), [])
        self.assertEqual(mailbox.stores, [])
        row = await self.row(self.own_item)
        self.assertEqual(row["user_verdict"], "important")
        self.assertEqual(row["user_note"], "Actually a friend")
        corrected = await self.events(self.profiles[self.person], "corrected")
        # The trail carries the verdict only, never the note (06 §6.1).
        self.assertEqual([event["detail"] for event in corrected], [{"verdict": "important"}])
        self.assertEqual(await self.events(self.profiles[self.person], "marked_unread"), [])

    async def test_mailtriage_rerun_stores_an_unapplied_decision_without_acting(self):
        mailbox = mailbox_of()
        primary = Model([IMPORTANT])
        state = await self.state(primary)
        context = self.context(self.person, state=state)
        with fake_imap(mailbox):
            result = await hive_actions.call("mailtriage.rerun", {"item_id": self.own_item},
                                             context)
        self.assertEqual(result["kind"], "rerun")
        self.assertFalse(result["applied"])
        self.assertTrue(result["important"])
        self.assertEqual(
            [(row["kind"], row["applied"]) for row in await self.decisions(self.own_item)],
            [("rerun", False)])
        row = await self.row(self.own_item)
        self.assertFalse(row["important"])  # the item itself is untouched
        self.assertEqual(row["action"], "marked_read")
        self.assertEqual(row["state"], "done")
        self.assertEqual(writes(mailbox), [])  # no STORE, no EXPUNGE, nothing that writes
        self.assertIn((UID, "(BODY.PEEK[])"), mailbox.fetched)
        self.assertEqual(await self.jobs(self.person), [])  # no alert job queued
        kinds = [event["kind"] for event in await self.events(self.profiles[self.person])]
        self.assertIn("rerun_requested", kinds)
        self.assertEqual(primary.calls, 1)

    async def test_write_actions_refuse_foreign_and_missing_items(self):
        state = await self.state()
        foreign = self.context(self.other, state=state)
        for name, args in (
            ("mailtriage.correct", {"item_id": self.own_item, "verdict": "important"}),
            ("mailtriage.rerun", {"item_id": self.own_item}),
        ):
            with self.assertRaises(hive_actions.ActionError) as caught:
                await hive_actions.call(name, args, foreign)
            self.assertEqual(caught.exception.code, "not_found", name)
        row = await self.row(self.own_item)
        self.assertIsNone(row["user_verdict"])
        self.assertEqual(await self.decisions(self.own_item), [])

        own = self.context(self.person, state=state)
        with self.assertRaises(hive_actions.ActionError) as caught:
            await hive_actions.call("mailtriage.correct",
                                    {"item_id": 2**40, "verdict": "important"}, own)
        self.assertEqual(caught.exception.code, "not_found")
        with self.assertRaises(ValidationError):
            await hive_actions.call("mailtriage.correct",
                                    {"item_id": self.own_item, "verdict": "maybe"}, own)

    # --- The same verbs through MCP tools/call ------------------------------------------------

    async def test_mcp_tools_call_scopes_items_and_refuses_a_writer_without_a_person(self):
        mailbox = mailbox_of()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ) as client:
            with fake_imap(mailbox):
                listed = tool_json(await call_tool(
                    client, "mailtriage.items", {}, token=self.limited_token))
            self.assertTrue(listed["items"])
            self.assertEqual({item["profile_id"] for item in listed["items"]},
                             {self.profiles[self.person]})
            for item in listed["items"]:
                self.assertNotIn("body_excerpt", item)
            assert_no_secrets(self, listed, self.limited_token)

            # A full token acts for no one, and mail is private to its owner: it changes nothing.
            with fake_imap(mailbox):
                refused = await call_tool(client, "mailtriage.correct", {
                    "item_id": self.own_item, "verdict": "important",
                    "note": "A friend, not a newsletter", "reason": "MT-22 fixture correction",
                }, token=self.writer_token)
            self.assertIn("No person is linked to this caller", refused.text)
            self.assertEqual(writes(mailbox), [])
            self.assertEqual(mailbox.stores, [])
        row = await self.row(self.own_item)
        self.assertIsNone(row["user_verdict"])

    # --- 06 §6.4: no secrets in any response ---------------------------------------------------

    async def test_no_response_holds_a_secret(self):
        payloads = []
        for token, status in ((TOKEN, 403), (self.limited_token, 200), (self.full_read_token, 403)):
            for path in ("items", "overview"):
                response = await self.api.get(
                    f"{AGENT}/{path}", headers=self.auth(token), params={"since_hours": 72})
                self.assertEqual(response.status_code, status, response.text)
                self.assertNotIn(PASSWORD, response.text)
                self.assertNotIn(token, response.text)
                payloads.append(response.json())
        own = self.context(self.person)
        payloads.append(await hive_actions.call("mailtriage.items", {}, own))
        payloads.append(await hive_actions.call("mailtriage.overview", {}, own))
        for payload in payloads:
            assert_no_secrets(self, payload, self.limited_token, self.full_read_token,
                              self.writer_token)
        # The excerpt text itself appears in no token's response.
        for token in (self.limited_token, TOKEN):
            answer = await self.api.get(
                f"{AGENT}/items", headers=self.auth(token), params={"since_hours": 72})
            self.assertNotIn(EXCERPT_OWN, answer.text)
