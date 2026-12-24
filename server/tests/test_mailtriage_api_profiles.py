"""The mail-triage profile routes (MT-18, 05 §5.1) against the disposable database.

Every route is exercised through the real FastAPI app with the console's ``session_user``
dependency overridden, the way ``test_me_api.py`` signs a person in. The IMAP side is faked:
the mail client's ``search_page`` and ``perform`` are replaced, so ``folders`` and ``recent``
never reach a network. No model and no notifier are called by these routes.

The checks that touch the database skip unless ``POSTGRES_DB=biflok_tool_test``.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, mail
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailtriage.api import visible_person
from biflok.mailtriage.models import DEFAULT_CRITERIA, DEFAULT_IMPORTANT_RULES
from biflok.settings_store import SecretBox

BASE = "/admin/api/mail-triage"
SECRET = "app-password-should-never-leak"
SECRET_WORDS = ("secret", "password", "encrypted", "credential", "private_key", "token")
requires_database = pytest.mark.skipif(
    os.getenv("POSTGRES_DB") != "biflok_tool_test", reason="requires the disposable test database",
)


def keys_in(payload):
    """Every key in a JSON payload, however deeply it is nested."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield key
            yield from keys_in(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from keys_in(item)


class Profiles:
    """The console over the disposable database, with two people and an IMAP account each."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="profiles-fixture-key", primary=Backend(url="http://model.test/v1", model="fixture"))
        self.app.state.secret_box = SecretBox(Fernet.generate_key().decode())
        self.people = [f"mailtriage-api-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"mailtriage-user-{uuid4().hex[:8]}" for _ in range(3)]

    @property
    def own(self):
        return self.people[0]

    @property
    def other(self):
        return self.people[1]

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key, username in zip(self.people, self.usernames):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind, timezone) "
                    "VALUES (:key, 'Triage fixture', 'adult', 'Europe/Copenhagen')"), {"key": key})
                await connection.execute(text(
                    "INSERT INTO person_identities (person_key, kind, value, trust) "
                    "VALUES (:key, 'console_user', :username, 'verified')"),
                    {"key": key, "username": username})
            # The admin is linked too: person_for asks for a person even when one is not named.
            await connection.execute(text(
                "INSERT INTO person_identities (person_key, kind, value, trust) "
                "VALUES (:key, 'console_user', :username, 'verified')"),
                {"key": self.own, "username": self.usernames[2]})
            self.accounts = {}
            for key in self.people:
                self.accounts[key] = await connection.scalar(text("""
                    INSERT INTO person_accounts (person_key, kind, label, enabled, config, secret)
                    VALUES (:person, 'imap', 'Fixture mail', true, CAST(:config AS jsonb), :secret)
                    RETURNING id
                """), {"person": key, "secret": self.app.state.secret_box.encrypt(SECRET),
                       "config": '{"host": "imap.example", "username": "me@example"}'})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"), {"keys": self.people})
        await self.engine.dispose()

    @asynccontextmanager
    async def signed_in(self, username=None, role="viewer"):
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[0] if username is None else username, "role": role,
        }
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                         base_url="http://console.test") as api:
                yield api
        finally:
            self.app.dependency_overrides.clear()

    def create(self, username, role="viewer"):
        return self.signed_in(username, role)


def profile_body(console, name="Personal mail"):
    return {"account_id": console.accounts[console.own], "name": name}


def assert_no_secret(payload):
    assert SECRET not in str(payload)
    for key in keys_in(payload):
        assert not any(word in str(key).lower() for word in SECRET_WORDS), key


@requires_database
def test_create_uses_defaults_and_answers_a_profile():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            created = await api.post(f"{BASE}/profiles", json=profile_body(console))
            assert created.status_code == 201, created.text
            profile = created.json()
            assert profile["dry_run"] is True
            assert profile["folder"] == "INBOX"
            assert profile["status"] == "dry_run"
            assert profile["important_rules"] == DEFAULT_IMPORTANT_RULES
            assert profile["cursor"] == {"uidvalidity": None, "last_seen_uid": None}
            assert profile["account"] == {"id": console.accounts[console.own],
                                          "label": "Fixture mail", "username": "me@example",
                                          "host": "imap.example"}
            assert profile["version"] == 1
            assert_no_secret(profile)
    asyncio.run(exercise())


@requires_database
def test_request_bodies_forbid_unknown_fields():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            refused = await api.post(f"{BASE}/profiles", json={
                **profile_body(console), "unexpected": True})
            assert refused.status_code == 422, refused.text
            assert "detail" in refused.json()
    asyncio.run(exercise())


@requires_database
def test_an_account_of_another_person_is_refused():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            refused = await api.post(f"{BASE}/profiles", json={
                "account_id": console.accounts[console.other], "name": "Theirs"})
            assert refused.status_code in (400, 422), refused.text
            assert "detail" in refused.json()
    asyncio.run(exercise())


@requires_database
def test_a_non_admin_cannot_see_another_persons_profile():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            created = await api.post(f"{BASE}/profiles", json=profile_body(console))
            assert created.status_code == 201, created.text
            own_id = created.json()["id"]

            # The other person, signed in as a viewer, cannot read, edit or delete it.
            async with console.create(console.usernames[1]) as theirs:
                assert (await theirs.get(f"{BASE}/profiles/{own_id}")).status_code == 404
                assert (await theirs.delete(f"{BASE}/profiles/{own_id}")).status_code == 404
                assert (await theirs.post(f"{BASE}/profiles/{own_id}/pause")).status_code == 404
                # And their list holds none of it.
                listed = await theirs.get(f"{BASE}/profiles")
                assert listed.status_code == 200
                assert listed.json() == []
                # Asking for the other person by name is refused, as person_for says.
                assert (await theirs.get(f"{BASE}/profiles", params={"person": console.own})
                        ).status_code == 403
    asyncio.run(exercise())


@requires_database
def test_an_admin_sees_and_changes_only_their_own_profiles():
    async def exercise():
        async with Profiles() as console:
            both = {}
            for username, person in zip(console.usernames[:2], console.people):
                async with console.signed_in(username) as api:
                    made = await api.post(f"{BASE}/profiles", json={
                        "account_id": console.accounts[person], "name": "Personal mail"})
                    assert made.status_code == 201, made.text
                    both[person] = made.json()["id"]

            async with console.signed_in(console.usernames[2], role="admin") as admin:
                listed = (await admin.get(f"{BASE}/profiles")).json()
                assert [row["id"] for row in listed] == [both[console.own]]
                narrowed = (await admin.get(f"{BASE}/profiles", params={"person": console.own})).json()
                assert [row["id"] for row in narrowed] == [both[console.own]]
                # Mail is private: the admin role opens, pauses and deletes nobody else's profile.
                foreign = f"{BASE}/profiles/{both[console.other]}"
                assert (await admin.get(foreign)).status_code == 404
                assert (await admin.put(foreign, json={"version": 1, "name": "Mine"})).status_code == 404
                assert (await admin.post(f"{foreign}/pause")).status_code == 404
                assert (await admin.delete(foreign)).status_code == 404
                for person in (console.other, "nobody"):
                    assert (await admin.get(f"{BASE}/profiles", params={"person": person})
                            ).status_code == 403
            async with console.signed_in(console.usernames[1]) as theirs:
                kept = (await theirs.get(f"{BASE}/profiles")).json()
                assert [(row["id"], row["name"]) for row in kept] == [
                    (both[console.other], "Personal mail")]
    asyncio.run(exercise())


@requires_database
def test_a_stale_version_is_a_conflict():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            created = await api.post(f"{BASE}/profiles", json=profile_body(console))
            profile = created.json()
            saved = await api.put(f"{BASE}/profiles/{profile['id']}",
                                  json={"version": profile["version"], "name": "Renamed"})
            assert saved.status_code == 200, saved.text
            assert saved.json()["version"] == profile["version"] + 1

            stale = await api.put(f"{BASE}/profiles/{profile['id']}",
                                  json={"version": profile["version"], "name": "Again"})
            assert stale.status_code == 409, stale.text
            assert "detail" in stale.json()
    asyncio.run(exercise())


@requires_database
def test_an_invalid_rule_is_refused_with_its_position():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            body = profile_body(console)
            body["rules"] = [
                {"match": {"from": "*@bank.example"}, "then": "important"},
                {"match": {"subject_regex": "(a+)+$"}, "then": "not_important"},
            ]
            refused = await api.post(f"{BASE}/profiles", json=body)
            assert refused.status_code == 422, refused.text
            detail = refused.json()["detail"]
            assert "rule 1" in detail

            created = await api.post(f"{BASE}/profiles", json=profile_body(console))
            profile = created.json()
            bad_update = await api.put(f"{BASE}/profiles/{profile['id']}", json={
                "version": profile["version"],
                "rules": [{"match": {"subject_regex": "^(x|xx)+y$"}, "then": "important"}],
            })
            assert bad_update.status_code == 422, bad_update.text
            assert "rule 0" in bad_update.json()["detail"]
    asyncio.run(exercise())


@requires_database
def test_pause_resume_delete_and_keep_history():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            created = (await api.post(f"{BASE}/profiles", json=profile_body(console))).json()
            profile_id = created["id"]

            paused = await api.post(f"{BASE}/profiles/{profile_id}/pause")
            assert paused.status_code == 200, paused.text
            assert paused.json()["enabled"] is False
            assert paused.json()["status"] == "paused"
            resumed = await api.post(f"{BASE}/profiles/{profile_id}/resume")
            assert resumed.json()["enabled"] is True

            # keep_history pauses and unlinks the account instead of deleting the row.
            kept = await api.delete(f"{BASE}/profiles/{profile_id}", params={"keep_history": "true"})
            assert kept.status_code == 204, kept.text
            after = (await api.get(f"{BASE}/profiles/{profile_id}")).json()
            assert after["enabled"] is False
            assert after["account_id"] is None
            assert after["account"] is None
            assert after["status"] == "paused"

            removed = await api.delete(f"{BASE}/profiles/{profile_id}")
            assert removed.status_code == 204, removed.text
            assert (await api.get(f"{BASE}/profiles/{profile_id}")).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_status_reports_an_error_while_last_error_is_set():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            created = (await api.post(f"{BASE}/profiles", json=profile_body(console))).json()
            async with console.engine.begin() as connection:
                await connection.execute(text(
                    "UPDATE mail_triage_profiles SET last_error = 'Could not reach the server' "
                    "WHERE id = :id"), {"id": created["id"]})
            shown = (await api.get(f"{BASE}/profiles/{created['id']}")).json()
            assert shown["status"] == "error"
            assert shown["last_error"] == "Could not reach the server"
    asyncio.run(exercise())


@requires_database
def test_poll_asks_for_a_poll_now():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            profile_id = (await api.post(f"{BASE}/profiles", json=profile_body(console))).json()["id"]
            async with console.engine.begin() as connection:
                await connection.execute(text(
                    "UPDATE mail_triage_profiles SET next_poll_at = now() + interval '1 hour' "
                    "WHERE id = :id"), {"id": profile_id})
            asked = await api.post(f"{BASE}/profiles/{profile_id}/poll")
            assert asked.status_code == 202, asked.text
            assert asked.json() == {"queued": True}
            async with console.engine.connect() as connection:
                due = await connection.scalar(text(
                    "SELECT next_poll_at <= now() FROM mail_triage_profiles WHERE id = :id"),
                    {"id": profile_id})
            assert due is True
    asyncio.run(exercise())


@requires_database
def test_folders_lists_the_mailbox_read_only(monkeypatch):
    async def exercise():
        calls = []

        class FakeIMAP:
            def list(self):
                return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                              b'(\\HasNoChildren \\Sent) "/" "Sent &AOY-"']

        async def fake_perform(self, work, failure, folder=None, *, readonly=True):
            calls.append((folder, readonly))
            return work(FakeIMAP())

        monkeypatch.setattr(mail.MailClient, "perform", fake_perform)
        async with Profiles() as console, console.signed_in() as api:
            profile_id = (await api.post(f"{BASE}/profiles", json=profile_body(console))).json()["id"]
            listed = await api.get(f"{BASE}/profiles/{profile_id}/folders")
            assert listed.status_code == 200, listed.text
            assert listed.json() == ["INBOX", "Sent \u00e6"]
            assert calls and calls[0][1] is True, "the folder listing must read the mailbox read-only"
    asyncio.run(exercise())


@requires_database
def test_recent_reads_the_profiles_folder(monkeypatch):
    async def exercise():
        seen = {}

        async def fake_search_page(self, **arguments):
            seen.update(arguments)
            return {"total": 2, "messages": [
                {"uid": 9, "date": "Sat, 19 Dec 2026 10:00:00 +0000", "from": "shop@example.com",
                 "subject": "Newsletter", "unread": False},
                {"uid": 8, "date": "Sat, 19 Dec 2026 09:00:00 +0000", "from": "me@example.com",
                 "subject": "Hello", "unread": True},
            ]}

        monkeypatch.setattr(mail.MailClient, "search_page", fake_search_page)
        async with Profiles() as console, console.signed_in() as api:
            profile_id = (await api.post(f"{BASE}/profiles", json=profile_body(console))).json()["id"]
            recent = await api.get(f"{BASE}/profiles/{profile_id}/recent", params={"limit": 5})
            assert recent.status_code == 200, recent.text
            assert seen["limit"] == 5
            assert seen["folder"] == "INBOX"
            assert recent.json() == [
                {"uid": 9, "date": "Sat, 19 Dec 2026 10:00:00 +0000",
                 "from": "shop@example.com", "subject": "Newsletter", "unread": False},
                {"uid": 8, "date": "Sat, 19 Dec 2026 09:00:00 +0000",
                 "from": "me@example.com", "subject": "Hello", "unread": True},
            ]
            assert (await api.get(f"{BASE}/profiles/{profile_id}/recent",
                                  params={"limit": 0})).status_code == 422
    asyncio.run(exercise())


@requires_database
def test_defaults_are_the_criteria_and_behaviour_defaults():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            defaults = await api.get(f"{BASE}/defaults")
            assert defaults.status_code == 200, defaults.text
            body = defaults.json()
            assert body["criteria"] == DEFAULT_CRITERIA
            assert body["settings"]["dry_run"] is True
            assert body["settings"]["folder"] == "INBOX"
            assert body["settings"]["poll_seconds"] == 60
            assert body["settings"]["uncertain_threshold"] == 0.8
            assert_no_secret(body)
    asyncio.run(exercise())


@requires_database
def test_no_route_returns_a_secret():
    async def exercise():
        async with Profiles() as console, console.signed_in() as api:
            created = await api.post(f"{BASE}/profiles", json=profile_body(console))
            profile = created.json()
            for response in (
                created,
                await api.get(f"{BASE}/profiles"),
                await api.get(f"{BASE}/profiles/{profile['id']}"),
                await api.put(f"{BASE}/profiles/{profile['id']}",
                              json={"version": profile["version"], "fetch_images": True}),
                await api.post(f"{BASE}/profiles/{profile['id']}/pause"),
                await api.post(f"{BASE}/profiles/{profile['id']}/resume"),
            ):
                assert response.status_code in (200, 201), response.text
                assert_no_secret(response.json())
    asyncio.run(exercise())


def test_the_scope_helper_is_person_for():
    """``visible_person`` delegates to person_for, so scoping has one implementation."""
    from biflok.me_api import person_for

    assert visible_person is not person_for
    assert "person_for" in visible_person.__code__.co_names
