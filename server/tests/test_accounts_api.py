"""A person's connected accounts: their settings come back, their secrets never do.

C1 of the personal-assistant plan. An account is one service a person connected (mail,
calendar, Matrix and so on). The console lists it, changes it and checks that it answers,
and no response ever carries the secret or the ciphertext it is stored as.
"""

import asyncio
import json
import os
import smtplib
import ssl
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import accounts, auth
from biflok.accounts import (
    AccountStore,
    NewAccount,
    can_send,
    check_connection,
    check_smtp,
    checked_config,
    smtp_from_address,
    smtp_port,
    smtp_security,
)
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.db import database_url
from biflok.mailsend import ERROR_MESSAGES
from biflok.settings_store import SecretBox, SecretStorageUnavailable
from migration_head import migration_head
from disposable import scratch_database

PEOPLE = "/admin/api/people"
ME = "/admin/api/me"
API_KEY = "accounts-api-fixture-key"
KEY = Fernet.generate_key().decode()
SECRET_WORDS = ("secret", "token", "password", "api_key", "cipher", "credential")
HEAD = migration_head()
BEFORE = "0018_watches"
ACCOUNT_COLUMNS = {
    "id", "person_key", "kind", "label", "config", "secret", "enabled", "verified_at",
    "created_at", "updated_at",
}
CALENDAR = {"url": "https://cloud.example/remote.php/dav/calendars/me/personal", "username": "me"}
MAIL = {"host": "mail.example", "port": 993, "ssl": True, "username": "me"}
HOMESERVER = {"url": "https://matrix.example", "username": "@me:matrix.example"}
MEDIA_SERVER = {"url": "https://media.example/"}
REQUESTS = {"url": "https://requests.example"}
HUB = {"url": "https://syndex.example/mcp"}
INITIALIZED = {"jsonrpc": "2.0", "id": 1, "result": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "serverInfo": {"name": "syndex-hub", "version": "0.4.2"}}}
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


class Console:
    """The console over the disposable database, with two linked people and a stray name."""

    def __init__(self):
        self.engine = create_async_engine(database_url())
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key=API_KEY, secret_key=KEY,
            primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        # The lifespan builds the box; a test builds the same one by hand.
        self.app.state.secret_box = SecretBox(KEY)
        self.people = [f"accounts-person-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"accounts-user-{uuid4().hex[:8]}" for _ in range(3)]

    @property
    def own(self):
        return self.people[0]

    @property
    def other(self):
        return self.people[1]

    @property
    def stray(self):
        return self.usernames[2]

    async def __aenter__(self):
        async with self.engine.begin() as connection:
            for key, username in zip(self.people, self.usernames):
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Accounts fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'console_user', :username, 'verified')
                """), {"key": key, "username": username})
        return self

    async def __aexit__(self, *_):
        async with self.engine.begin() as connection:
            # The accounts of these people go with them.
            await connection.execute(text(
                "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"), {"keys": self.people})
        await self.engine.dispose()

    @asynccontextmanager
    async def signed_in(self, username=None, role="viewer"):
        """The console as one account; the default is the linked viewer."""
        self.app.dependency_overrides[auth.session_user] = lambda: {
            "username": self.usernames[0] if username is None else username, "role": role,
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://console.test") as api:
            yield api

    async def secret_of(self, account_id):
        """The stored ciphertext, which no response ever carries."""
        async with self.engine.connect() as connection:
            return await connection.scalar(text(
                "SELECT secret FROM person_accounts WHERE id = :id"), {"id": account_id})

    async def add_account(self, person_key, **overrides):
        """An account made the way the store makes one, for a person who is not the caller."""
        return await AccountStore(self.engine, SecretBox(KEY)).create(NewAccount(**{
            "person_key": person_key, "kind": "plex", "label": f"Fixture {uuid4().hex[:6]}",
            **overrides,
        }))

    async def account_row(self, account_id):
        async with self.engine.connect() as connection:
            return (await connection.execute(text("""
                SELECT id, person_key, kind, label, enabled FROM person_accounts WHERE id = :id
            """), {"id": account_id})).mappings().one()


@requires_database
def test_a_person_adds_lists_changes_and_removes_a_connected_account():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "caldav", "label": "Nextcloud calendar", "config": CALENDAR,
                    "secret": "calendar-app-password",
                })
                assert created.status_code == 201, created.text
                account = created.json()
                assert set(account) == {
                    "id", "person_key", "kind", "label", "config", "configured", "enabled",
                    "verified_at", "created_at", "updated_at",
                }
                assert (account["person_key"], account["kind"], account["label"]) == (
                    console.own, "caldav", "Nextcloud calendar")
                assert (account["configured"], account["enabled"], account["verified_at"]) == (
                    True, True, None)
                assert account["config"] == CALENDAR

                assert [row["id"] for row in (await api.get(root)).json()] == [account["id"]]

                edited = await api.put(f"{root}/{account['id']}", json={
                    "label": "Home calendar", "enabled": False,
                })
                assert edited.status_code == 200, edited.text
                assert (edited.json()["label"], edited.json()["enabled"]) == ("Home calendar", False)
                assert edited.json()["config"] == CALENDAR
                assert edited.json()["configured"] is True

                changed = await api.put(f"{root}/{account['id']}", json={
                    "config": {**CALENDAR, "folder": "personal"},
                })
                assert changed.status_code == 200, changed.text
                assert changed.json()["config"]["folder"] == "personal"

                # An account of the same kind needs its own label.
                assert (await api.post(root, json={"kind": "plex", "label": "Living room"})).status_code == 201
                assert (await api.post(root, json={"kind": "plex", "label": "Living room"})).status_code == 409
                # Nothing to change is refused rather than answered with a silent no-op,
                # and so is a field emptied out from under the account.
                assert (await api.put(f"{root}/{account['id']}", json={})).status_code == 422
                assert (await api.put(f"{root}/{account['id']}", json={"label": None})).status_code == 422
                assert (await api.put(f"{root}/{account['id']}", json={"config": None})).status_code == 422
                assert (await api.put(f"{root}/{account['id']}", json={"enabled": None})).status_code == 422

                assert (await api.delete(f"{root}/{account['id']}")).status_code == 204
                assert [row["label"] for row in (await api.get(root)).json()] == ["Living room"]
                assert (await api.delete(f"{root}/{account['id']}")).status_code == 404
                assert (await api.put(f"{root}/{account['id']}", json={"label": "Gone"})).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_only_plain_settings_are_kept():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                refused = {
                    "a calendar without a URL": {"kind": "caldav", "label": "Calendar"},
                    "a mail server without a host": {
                        "kind": "imap", "label": "Mail", "config": {"url": "https://mail.example"}},
                    "a URL that is not a URL": {
                        "kind": "matrix", "label": "Matrix", "config": {"url": "matrix.example"}},
                    "a URL that carries a password": {
                        "kind": "matrix", "label": "Matrix",
                        "config": {"url": "https://me:hunter2@matrix.example"}},
                    "a password in the settings": {
                        "kind": "matrix", "label": "Matrix",
                        "config": {"url": "https://matrix.example", "password": "hunter2"}},
                    "a token in the settings": {
                        "kind": "plex", "label": "Plex", "config": {"token": "hunter2"}},
                    "an api key in the settings": {
                        "kind": "plex", "label": "Plex", "config": {"api_key": "hunter2"}},
                    "a port out of range": {
                        "kind": "plex", "label": "Plex", "config": {"port": 70000}},
                    "a port that is not a number": {
                        "kind": "plex", "label": "Plex", "config": {"port": "993"}},
                    "a mail account without TLS on port 993": {
                        "kind": "imap", "label": "Mail", "config": {**MAIL, "ssl": False}},
                    "a mail account without TLS on the default port": {
                        "kind": "imap", "label": "Mail", "config": {"host": "mail.example", "ssl": False}},
                    "a setting nobody knows": {
                        "kind": "plex", "label": "Plex", "config": {"colour": "blue"}},
                    "a kind nobody knows": {"kind": "ftp", "label": "Files"},
                    "a label that is too long": {"kind": "plex", "label": "x" * 81},
                    "a label that is blank": {"kind": "plex", "label": "   "},
                }
                for case, payload in refused.items():
                    response = await api.post(root, json=payload)
                    assert response.status_code == 422, case
                    assert "hunter2" not in response.text, case
                assert (await api.get(root)).json() == []

                # A setting that looks secret is named in the answer.
                named = await api.post(root, json={
                    "kind": "caldav", "label": "Calendar",
                    "config": {**CALENDAR, "api_token": "hunter2"},
                })
                assert named.status_code == 422
                assert "api_token" in named.json()["detail"]
                assert "hunter2" not in named.text

                # An account with no settings at all is fine when its kind needs none,
                # but it cannot become a kind whose settings it does not have.
                bare = await api.post(root, json={"kind": "plex", "label": "Living room"})
                assert bare.status_code == 201, bare.text
                assert bare.json()["config"] == {}
                retyped = await api.put(f"{root}/{bare.json()['id']}", json={"kind": "caldav"})
                assert retyped.status_code == 422, retyped.text
                kept = await api.put(f"{root}/{bare.json()['id']}", json={"kind": "custom"})
                assert kept.status_code == 200, kept.text
                assert kept.json()["kind"] == "custom"
    asyncio.run(exercise())


@requires_database
def test_no_secret_or_ciphertext_ever_comes_back():
    async def exercise():
        async with Console() as console:
            secret = "matrix-access-token-1234567890"
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "matrix", "label": "Matrix", "config": HOMESERVER, "secret": secret,
                })
                assert created.status_code == 201, created.text
                account_id = created.json()["id"]
                ciphertext = await console.secret_of(account_id)
                assert ciphertext and ciphertext != secret

                console.app.state.account_transport = httpx.MockTransport(
                    lambda request: httpx.Response(200, json={"user_id": "@me:matrix.example"}))
                responses = [
                    created,
                    await api.get(root),
                    await api.put(f"{root}/{account_id}", json={"label": "Home Matrix"}),
                    await api.post(f"{root}/{account_id}/test"),
                ]
                assert responses[-1].status_code == 200, responses[-1].text
            async with console.signed_in(console.stray, role="admin") as api:
                responses.append(await api.get(f"{PEOPLE}/{console.own}/accounts"))
                responses.append(await api.get(f"{ME}/accounts", params={"person": console.own}))
            assert created.status_code == 201
            for response in responses:
                assert response.status_code in (200, 201), response.text
                assert secret not in response.text
                assert ciphertext not in response.text
                assert "authorization" not in response.text.lower()
            for key in keys_in(responses[0].json()):
                assert not any(word in key.lower() for word in SECRET_WORDS), key
    asyncio.run(exercise())


@requires_database
def test_a_stored_secret_is_encrypted_and_comes_back_through_the_box():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "imap", "label": "Mail", "config": MAIL, "secret": "mail-app-password",
                })
                assert created.status_code == 201, created.text
                stored = await console.secret_of(created.json()["id"])
                assert stored != "mail-app-password"
                assert SecretBox(KEY).decrypt(stored) == "mail-app-password"
                with pytest.raises(SecretStorageUnavailable):
                    SecretBox(Fernet.generate_key().decode()).decrypt(stored)
    asyncio.run(exercise())


@requires_database
def test_a_mail_account_is_locked_to_its_owner_even_for_an_admin():
    async def exercise():
        async with Console() as console:
            root = f"{PEOPLE}/{console.own}/accounts"
            draft = {"kind": "imap", "label": "Mail", "config": MAIL, "secret": "mail-app-password"}
            async with console.signed_in() as api:
                mail_id = (await api.post(root, json=draft)).json()["id"]
                other_id = (await api.post(root, json={
                    "kind": "caldav", "label": "Calendar", "config": CALENDAR, "secret": "x-secret",
                })).json()["id"]
            async with console.signed_in(console.stray, role="admin") as api:
                # The admin still manages the other kinds, and never sees or touches the mailbox.
                assert [row["id"] for row in (await api.get(root)).json()] == [other_id]
                through_me = await api.get(f"{ME}/accounts", params={"person": console.own})
                assert [row["id"] for row in through_me.json()] == [other_id]
                assert (await api.post(root, json={**draft, "label": "Second"})).status_code == 403
                assert (await api.put(f"{root}/{mail_id}", json={"label": "Taken"})).status_code == 404
                assert (await api.post(f"{root}/{mail_id}/test")).status_code == 404
                assert (await api.delete(f"{root}/{mail_id}")).status_code == 404
                assert (await api.put(f"{root}/{other_id}", json={"label": "Home"})).status_code == 200
            async with console.signed_in() as api:
                kept = {row["id"]: row["label"] for row in (await api.get(root)).json()}
                assert kept == {mail_id: "Mail", other_id: "Home"}
    asyncio.run(exercise())


@requires_database
def test_a_blank_secret_leaves_the_stored_one_alone():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "caldav", "label": "Calendar", "config": CALENDAR, "secret": "first-secret",
                })
                assert created.status_code == 201, created.text
                account_id = created.json()["id"]
                before = await console.secret_of(account_id)
                for blank in ("", "   "):
                    kept = await api.put(f"{root}/{account_id}", json={"secret": blank})
                    assert kept.status_code == 200, kept.text
                    assert kept.json()["configured"] is True
                assert await console.secret_of(account_id) == before
                assert (await api.put(f"{root}/{account_id}", json={"label": "Home"})).status_code == 200
                assert await console.secret_of(account_id) == before

                replaced = await api.put(f"{root}/{account_id}", json={"secret": "second-secret"})
                assert replaced.status_code == 200, replaced.text
                after = await console.secret_of(account_id)
                assert after != before
                assert SecretBox(KEY).decrypt(after) == "second-secret"
    asyncio.run(exercise())


@requires_database
def test_a_viewer_reaches_only_their_own_accounts_and_an_admin_any_ones():
    async def exercise():
        async with Console() as console:
            theirs = await console.add_account(console.other)
            async with console.signed_in() as api:
                assert (await api.get(f"{PEOPLE}/{console.other}/accounts")).status_code == 403
                assert (await api.post(f"{PEOPLE}/{console.other}/accounts",
                                       json={"kind": "plex", "label": "Plex"})).status_code == 403
                assert (await api.get(f"{ME}/accounts", params={"person": console.other})).status_code == 403

                mine = await api.post(f"{ME}/accounts", json={"kind": "plex", "label": "Living room"})
                assert mine.status_code == 201, mine.text
                assert mine.json()["person_key"] == console.own
                assert [row["id"] for row in (await api.get(f"{ME}/accounts")).json()] == [mine.json()["id"]]
                assert [row["id"] for row in (await api.get(f"{PEOPLE}/{console.own}/accounts")).json()] \
                    == [mine.json()["id"]]

                # Another person's account is not theirs even under their own key.
                for call in (
                    api.put(f"{ME}/accounts/{theirs.id}", json={"label": "Mine now"}),
                    api.delete(f"{ME}/accounts/{theirs.id}"),
                    api.post(f"{ME}/accounts/{theirs.id}/test"),
                    api.put(f"{PEOPLE}/{console.own}/accounts/{theirs.id}", json={"label": "Mine now"}),
                    api.delete(f"{PEOPLE}/{console.own}/accounts/{theirs.id}"),
                    api.post(f"{PEOPLE}/{console.own}/accounts/{theirs.id}/test"),
                ):
                    assert (await call).status_code == 404
                assert (await console.account_row(theirs.id))["label"] == theirs.label

            async with console.signed_in(console.stray, role="admin") as api:
                # An unlinked administrator needs to name the person they act for.
                assert (await api.get(f"{ME}/accounts")).status_code == 404
                listed = await api.get(f"{ME}/accounts", params={"person": console.other})
                assert listed.status_code == 200, listed.text
                assert [row["id"] for row in listed.json()] == [theirs.id]
                added = await api.post(f"{ME}/accounts", params={"person": console.other},
                                       json={"kind": "plex", "label": "Office"})
                assert added.status_code == 201, added.text
                assert added.json()["person_key"] == console.other
                assert {row["id"] for row in (await api.get(f"{PEOPLE}/{console.other}/accounts")).json()} \
                    == {theirs.id, added.json()["id"]}
                assert (await api.delete(f"{PEOPLE}/{console.other}/accounts/{added.json()['id']}")).status_code == 204
                assert (await api.get(f"{ME}/accounts", params={"person": "nobody-here"})).status_code == 404
    asyncio.run(exercise())


@requires_database
def test_a_calendar_connection_is_checked_with_basic_auth():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "caldav", "label": "Calendar", "config": CALENDAR,
                    "secret": "calendar-app-password",
                })
                assert created.status_code == 201, created.text
                seen = []

                def answer(request):
                    seen.append(request)
                    return httpx.Response(207, text=(
                        '<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
                        'xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>/</d:href>'
                        '<d:propstat><d:prop><d:resourcetype><d:collection/><c:calendar/>'
                        '</d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status>'
                        '</d:propstat></d:response></d:multistatus>'))

                console.app.state.account_transport = httpx.MockTransport(answer)
                tested = await api.post(f"{root}/{created.json()['id']}/test")
                assert tested.status_code == 200, tested.text
                body = tested.json()
                assert body["ok"] is True
                assert body["account"]["verified_at"] is not None
                assert body["account"]["configured"] is True
                assert "calendar-app-password" not in tested.text
                (request,) = seen
                assert request.method == "PROPFIND"
                assert str(request.url) == CALENDAR["url"]
                assert request.headers["depth"] == "0"
                assert request.headers["authorization"].startswith("Basic ")
                assert request.headers["authorization"] != "Basic calendar-app-password"
                # The verified moment is kept, and the list shows it.
                stored = (await api.get(root)).json()[0]
                assert stored["verified_at"] == body["account"]["verified_at"]
    asyncio.run(exercise())


@requires_database
def test_a_matrix_connection_is_checked_with_the_stored_token():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "matrix", "label": "Matrix", "config": HOMESERVER,
                    "secret": "matrix-access-token",
                })
                assert created.status_code == 201, created.text
                seen = []

                def answer(request):
                    seen.append(request)
                    return httpx.Response(200, json={"user_id": "@me:matrix.example"})

                console.app.state.account_transport = httpx.MockTransport(answer)
                tested = await api.post(f"{root}/{created.json()['id']}/test")
                assert tested.status_code == 200, tested.text
                assert tested.json()["account"]["verified_at"] is not None
                assert "matrix-access-token" not in tested.text
                (request,) = seen
                assert request.method == "GET"
                assert str(request.url) == "https://matrix.example/_matrix/client/v3/account/whoami"
                assert request.headers["authorization"] == "Bearer matrix-access-token"
    asyncio.run(exercise())


@requires_database
def test_a_mail_server_login_is_checked_through_imaplib():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "imap", "label": "Mail", "config": MAIL, "secret": "mail-app-password",
                })
                assert created.status_code == 201, created.text
                calls = []
                with mock.patch("biflok.accounts.imaplib", fake_imaplib(calls)):
                    tested = await api.post(f"{root}/{created.json()['id']}/test")
                assert tested.status_code == 200, tested.text
                assert calls == [("connect", "mail.example", 993), ("login", "me", "mail-app-password"),
                                 ("logout",)]
                assert "mail-app-password" not in tested.text
                assert tested.json()["account"]["verified_at"] is not None
    asyncio.run(exercise())


def test_a_mail_server_check_dials_the_default_port_when_none_is_saved():
    """The console tells people to leave the port empty for the default, so a check must too."""
    calls = []
    with mock.patch("biflok.accounts.imaplib", fake_imaplib(calls)):
        result = asyncio.run(check_connection(
            "imap", {"host": "mail.example", "ssl": True, "username": "me"}, "mail-app-password"))
    assert result == {"ok": True, "message": "Signed in to the mail server."}
    assert calls == [("connect", "mail.example", 993), ("login", "me", "mail-app-password"),
                     ("logout",)]


@requires_database
def test_a_dav_root_fails_the_calendar_check_and_lists_the_calendars():
    async def exercise():
        from test_calendar import nextcloud

        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "caldav", "label": "Calendar", "secret": "calendar-app-password",
                    "config": {"url": "https://cloud.example/remote.php/dav", "username": "me"},
                })
                assert created.status_code == 201, created.text
                console.app.state.account_transport = httpx.MockTransport(nextcloud)
                refused = await api.post(f"{root}/{created.json()['id']}/test")
                assert refused.status_code == 502, refused.text
                detail = refused.json()["detail"]
                assert "not a calendar" in detail
                assert "Family: https://cloud.example/remote.php/dav/calendars/me/family/" in detail
                assert "calendar-app-password" not in refused.text
                assert (await api.get(root)).json()[0]["verified_at"] is None
    asyncio.run(exercise())


@requires_database
def test_a_failed_check_leaves_the_account_unverified():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                calendar = await api.post(root, json={
                    "kind": "caldav", "label": "Calendar", "config": CALENDAR,
                    "secret": "calendar-app-password",
                })
                matrix = await api.post(root, json={
                    "kind": "matrix", "label": "Matrix", "config": HOMESERVER,
                    "secret": "matrix-access-token",
                })
                mail = await api.post(root, json={
                    "kind": "imap", "label": "Mail", "config": MAIL, "secret": "mail-app-password",
                })
                for response in (calendar, matrix, mail):
                    assert response.status_code == 201, response.text

                console.app.state.account_transport = httpx.MockTransport(
                    lambda request: httpx.Response(401))
                for account, secret in ((calendar, "calendar-app-password"),
                                        (matrix, "matrix-access-token")):
                    refused = await api.post(f"{root}/{account.json()['id']}/test")
                    assert refused.status_code == 502, refused.text
                    assert secret not in refused.text
                    assert "rejected" in refused.json()["detail"].lower()

                # A mail server that refuses the login is reported, not guessed at.
                with mock.patch("biflok.accounts.imaplib", fake_imaplib([], refuse="login")):
                    refused = await api.post(f"{root}/{mail.json()['id']}/test")
                assert refused.status_code == 502, refused.text
                assert "mail-app-password" not in refused.text
                assert "rejected" in refused.json()["detail"].lower()

                # An unreachable mail server is its own answer, without the upstream text.
                with mock.patch("biflok.accounts.imaplib", fake_imaplib([], refuse="connect")):
                    refused = await api.post(f"{root}/{mail.json()['id']}/test")
                assert refused.status_code == 502, refused.text
                assert "could not reach" in refused.json()["detail"].lower()
                assert "fixture refusal" not in refused.text

                for row in (await api.get(root)).json():
                    assert row["verified_at"] is None, row["label"]
    asyncio.run(exercise())


@requires_database
def test_a_kind_without_a_connection_check_says_so():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                for kind, config in (("plex", {}), ("custom", {}),
                                     ("nextcloud", {"url": "https://cloud.example"}),
                                     ("carddav", {"url": "https://cloud.example/dav"})):
                    created = await api.post(root, json={
                        "kind": kind, "label": f"{kind} account", "config": config,
                    })
                    assert created.status_code == 201, created.text
                    refused = await api.post(f"{root}/{created.json()['id']}/test")
                    assert refused.status_code == 422, refused.text
                    assert refused.json()["detail"] == "cannot test this kind yet"
                assert [row["verified_at"] for row in (await api.get(root)).json()] == [None] * 4
    asyncio.run(exercise())


@requires_database
def test_a_secret_cannot_be_stored_or_read_without_a_key():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                console.app.state.secret_box = SecretBox(None)
                refused = await api.post(root, json={
                    "kind": "caldav", "label": "Calendar", "config": CALENDAR,
                    "secret": "calendar-app-password",
                })
                assert refused.status_code == 503, refused.text
                assert "BIFLOK_SECRET_KEY" in refused.json()["detail"]
                assert "calendar-app-password" not in refused.text
                assert (await api.get(root)).json() == []

                without = await api.post(root, json={"kind": "plex", "label": "Living room"})
                assert without.status_code == 201, without.text
                assert without.json()["configured"] is False
                written = await api.put(f"{root}/{without.json()['id']}", json={"secret": "plex-token"})
                assert written.status_code == 503, written.text
                assert "plex-token" not in written.text

                # A stored secret cannot be read back either, so a check cannot run.
                console.app.state.secret_box = SecretBox(KEY)
                mail = await api.post(root, json={
                    "kind": "imap", "label": "Mail", "config": MAIL, "secret": "mail-app-password",
                })
                assert mail.status_code == 201, mail.text
                console.app.state.secret_box = SecretBox(None)
                unreadable = await api.post(f"{root}/{mail.json()['id']}/test")
                assert unreadable.status_code == 503, unreadable.text
                assert "BIFLOK_SECRET_KEY" in unreadable.json()["detail"]
                assert "mail-app-password" not in unreadable.text
                assert "mail-app-password" not in (await api.get(root)).text
    asyncio.run(exercise())


def fake_imaplib(calls, *, refuse=None):
    """A stand-in for imaplib that records what a connection check does with it."""

    class Error(Exception):
        pass

    class Connection:
        error = Error

        def __init__(self, host, port=None, timeout=None):
            calls.append(("connect", host, port))
            if refuse == "connect":
                raise OSError("fixture refusal")

        def login(self, username, secret):
            calls.append(("login", username, secret))
            if refuse == "login":
                raise Error("fixture refusal")

        def logout(self):
            calls.append(("logout",))

    return SimpleNamespace(IMAP4_SSL=Connection, IMAP4=Connection, error=Error)


def alembic_call(*arguments: str) -> str:
    result = subprocess.run(
        ["alembic", *arguments], cwd=os.getcwd(), capture_output=True, text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def schema() -> dict:
    async def read():
        engine = create_async_engine(database_url())
        try:
            async with engine.connect() as connection:
                head = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables = {row[0] for row in await connection.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
                columns = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'person_accounts'"))}
                indexes = {row[0] for row in await connection.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename = 'person_accounts'"))}
                schedules = {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'schedules'"))}
            return {"head": head, "tables": tables, "columns": columns, "indexes": indexes,
                    "schedules": schedules}
        finally:
            await engine.dispose()
    return asyncio.run(read())


@requires_database
def test_the_accounts_migration_upgrades_downgrades_and_upgrades_again():
    with scratch_database():
        upgraded = schema()
        assert upgraded["head"] == HEAD
        assert upgraded["columns"] == ACCOUNT_COLUMNS
        assert "external_uid" in upgraded["schedules"]
        assert "person_accounts_person_kind_idx" in upgraded["indexes"]

        alembic_call("downgrade", BEFORE)
        downgraded = schema()
        assert downgraded["head"] == BEFORE
        assert "person_accounts" not in downgraded["tables"]
        assert "external_uid" not in downgraded["schedules"]

        alembic_call("upgrade", "head")
        restored = schema()
        assert restored["head"] == HEAD
        assert restored["columns"] == ACCOUNT_COLUMNS
        assert "external_uid" in restored["schedules"]
        assert "person_accounts_person_kind_idx" in restored["indexes"]


@requires_database
def test_a_matrix_password_is_swapped_for_an_access_token_and_the_id_is_kept():
    async def exercise():
        async with Console() as console:
            password = "matrix-password-not-a-token"
            seen = []

            def homeserver(request: httpx.Request) -> httpx.Response:
                seen.append((request.method, request.url.path))
                if request.url.path.endswith("/account/whoami"):
                    return httpx.Response(401, json={"errcode": "M_UNKNOWN_TOKEN"})
                body = json.loads(request.content)
                assert body["identifier"] == {"type": "m.id.user", "user": "@me:matrix.example"}
                assert body["password"] == password
                return httpx.Response(200, json={"user_id": "@me:matrix.example",
                                                 "access_token": "fresh-access-token"})

            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "matrix", "label": "Matrix", "config": HOMESERVER, "secret": password,
                })
                assert created.status_code == 201, created.text
                account_id = created.json()["id"]
                console.app.state.account_transport = httpx.MockTransport(homeserver)
                tested = await api.post(f"{root}/{account_id}/test")
                assert tested.status_code == 200, tested.text
                assert "@me:matrix.example" in tested.json()["message"]
                assert password not in tested.text and "fresh-access-token" not in tested.text
                assert tested.json()["account"]["config"]["username"] == "@me:matrix.example"
            assert seen == [("GET", "/_matrix/client/v3/account/whoami"), ("POST", "/_matrix/client/v3/login")]
            stored = AccountStore(console.engine, SecretBox(KEY))
            assert await stored.secret(account_id) == "fresh-access-token"
    asyncio.run(exercise())


@requires_database
def test_a_matrix_token_test_fills_in_the_matrix_id():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "matrix", "label": "Matrix", "config": {"url": "https://matrix.example"},
                    "secret": "a-real-access-token",
                })
                account_id = created.json()["id"]
                console.app.state.account_transport = httpx.MockTransport(
                    lambda request: httpx.Response(200, json={"user_id": "@bot:matrix.example"}))
                tested = await api.post(f"{root}/{account_id}/test")
                assert tested.status_code == 200, tested.text
                assert tested.json()["account"]["config"]["username"] == "@bot:matrix.example"
            stored = AccountStore(console.engine, SecretBox(KEY))
            assert await stored.secret(account_id) == "a-real-access-token"
    asyncio.run(exercise())



def test_a_jellyfin_connection_is_checked_with_the_media_browser_header():
    seen = []

    def server(request):
        seen.append(request)
        return httpx.Response(200, json={"ServerName": "media.example", "Version": "10.10.7"})

    result = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                          transport=httpx.MockTransport(server)))
    assert result == {"ok": True,
                      "message": "Reached the Jellyfin server media.example (version 10.10.7)."}
    (request,) = seen
    assert request.method == "GET"
    assert str(request.url) == "https://media.example/System/Info"
    assert request.headers["authorization"] == 'MediaBrowser Token="jellyfin-api-key"'


def test_a_jellyfin_check_reads_a_body_that_names_only_the_server():
    def server(request):
        return httpx.Response(200, json={"ServerName": "media.example"})

    result = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                          transport=httpx.MockTransport(server)))
    assert result == {"ok": True, "message": "Reached the Jellyfin server media.example."}


def test_a_jellyfin_check_says_so_when_the_body_names_nothing():
    def server(request):
        return httpx.Response(200, text="<html>a login page, not the API</html>")

    result = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                          transport=httpx.MockTransport(server)))
    assert result == {"ok": True, "message": "Reached the Jellyfin server."}

    def version_only(request):
        return httpx.Response(200, json={"Version": "10.10.7"})

    named_version = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                                 transport=httpx.MockTransport(version_only)))
    assert named_version == {"ok": True,
                             "message": "Reached the Jellyfin server (version 10.10.7)."}


def test_a_refused_or_odd_jellyfin_answer_names_no_key():
    def refusing(request):
        return httpx.Response(401, json={"message": "jellyfin-api-key is not known here"})

    refused = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                           transport=httpx.MockTransport(refusing)))
    assert refused["ok"] is False
    assert refused["message"] == "The Jellyfin server rejected that API key."
    assert "jellyfin-api-key" not in json.dumps(refused)

    def forbidden(request):
        return httpx.Response(403, json={"message": "jellyfin-api-key may not read this"})

    forbidden_result = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                                    transport=httpx.MockTransport(forbidden)))
    assert forbidden_result == {"ok": False,
                                "message": "The Jellyfin server rejected that API key."}

    def broken(request):
        return httpx.Response(500, text="jellyfin-api-key broke the server")

    answered = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                            transport=httpx.MockTransport(broken)))
    assert answered == {"ok": False, "message": "The Jellyfin server answered 500."}
    assert "jellyfin-api-key" not in json.dumps(answered)


def test_a_jellyfin_check_that_cannot_connect_says_so():
    def unreachable(request):
        raise httpx.ConnectError("fixture refusal", request=request)

    result = asyncio.run(check_connection("jellyfin", MEDIA_SERVER, "jellyfin-api-key",
                                          transport=httpx.MockTransport(unreachable)))
    assert result == {"ok": False, "message": "Could not reach the Jellyfin server."}
    assert "fixture refusal" not in result["message"]


def test_a_jellyseerr_connection_is_checked_with_the_api_key_header():
    seen = []

    def server(request):
        seen.append(request)
        # The account this deployment signs in with has a Jellyfin name and no user name.
        return httpx.Response(200, json={"id": 3, "username": None, "email": None,
                                         "jellyfinUsername": "ice", "plexUsername": None})

    result = asyncio.run(check_connection("jellyseerr", REQUESTS, "jellyseerr-api-key",
                                          transport=httpx.MockTransport(server)))
    assert result == {"ok": True, "message": "Signed in to Jellyseerr as ice."}
    (request,) = seen
    assert request.method == "GET"
    assert str(request.url) == "https://requests.example/api/v1/auth/me"
    assert request.headers["x-api-key"] == "jellyseerr-api-key"


def test_a_jellyseerr_check_takes_the_first_name_the_body_gives():
    def server(request):
        return httpx.Response(200, json={"username": "  ", "plexUsername": "me",
                                         "email": "me@example.org"})

    result = asyncio.run(check_connection("jellyseerr", REQUESTS, "jellyseerr-api-key",
                                          transport=httpx.MockTransport(server)))
    assert result == {"ok": True, "message": "Signed in to Jellyseerr as me."}


def test_a_jellyseerr_check_without_a_name_still_signs_in():
    def server(request):
        return httpx.Response(200, json={"id": 3})

    result = asyncio.run(check_connection("jellyseerr", REQUESTS, "jellyseerr-api-key",
                                          transport=httpx.MockTransport(server)))
    assert result == {"ok": True, "message": "Signed in to Jellyseerr."}


def test_a_refused_or_odd_jellyseerr_answer_names_no_key():
    def refusing(request):
        return httpx.Response(401, json={"message": "jellyseerr-api-key is not known here"})

    refused = asyncio.run(check_connection("jellyseerr", REQUESTS, "jellyseerr-api-key",
                                           transport=httpx.MockTransport(refusing)))
    assert refused["ok"] is False
    assert refused["message"] == "Jellyseerr rejected that API key."
    assert "jellyseerr-api-key" not in json.dumps(refused)

    def missing(request):
        return httpx.Response(404, text="jellyseerr-api-key found no page here")

    answered = asyncio.run(check_connection("jellyseerr", REQUESTS, "jellyseerr-api-key",
                                            transport=httpx.MockTransport(missing)))
    assert answered == {"ok": False, "message": "Jellyseerr answered 404."}
    assert "jellyseerr-api-key" not in json.dumps(answered)


def test_a_jellyseerr_check_that_times_out_says_so():
    def slow(request):
        raise httpx.ReadTimeout("fixture timeout", request=request)

    result = asyncio.run(check_connection("jellyseerr", REQUESTS, "jellyseerr-api-key",
                                          transport=httpx.MockTransport(slow)))
    assert result == {"ok": False, "message": "Jellyseerr did not answer in time."}


def test_a_syndex_hub_is_reached_with_an_initialize_on_the_saved_endpoint():
    seen = []

    def hub(request):
        seen.append(request)
        return httpx.Response(200, json=INITIALIZED)

    result = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                          transport=httpx.MockTransport(hub)))
    assert result == {"ok": True, "message": "Reached the Syndex hub syndex-hub (version 0.4.2)."}
    (request,) = seen
    assert request.method == "POST"
    # The saved URL is the endpoint itself: nothing is appended to it.
    assert str(request.url) == "https://syndex.example/mcp"
    assert request.headers["authorization"] == "Bearer syndex-api-key"
    assert request.headers["content-type"].startswith("application/json")
    assert request.headers["accept"] == "application/json, text/event-stream"
    assert json.loads(request.content) == {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "Biflok", "version": "1"}},
    }


def test_a_syndex_hub_that_answers_as_an_event_stream_is_read_too():
    seen = []

    def hub(request):
        seen.append(request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              text=f"event: message\ndata: {json.dumps(INITIALIZED)}\n\n")

    result = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                          transport=httpx.MockTransport(hub)))
    assert result == {"ok": True, "message": "Reached the Syndex hub syndex-hub (version 0.4.2)."}
    (request,) = seen
    assert str(request.url) == "https://syndex.example/mcp"
    assert request.headers["accept"] == "application/json, text/event-stream"


def test_a_syndex_answer_without_a_server_name_is_not_a_hub():
    def page(request):
        return httpx.Response(200, json={"hello": "world"})

    result = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                          transport=httpx.MockTransport(page)))
    assert result == {"ok": False,
                      "message": "The Syndex hub answered, but not as a hub; check the URL "
                                 "points at its /mcp endpoint."}

    def stream_of_nothing(request):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              text="event: message\ndata: not json\n\n")

    also_not_a_hub = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                                  transport=httpx.MockTransport(stream_of_nothing)))
    assert also_not_a_hub == result


def test_a_refused_or_odd_syndex_answer_names_no_key():
    def refusing(request):
        return httpx.Response(401, json={"error": "syndex-api-key is not known here"})

    refused = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                           transport=httpx.MockTransport(refusing)))
    assert refused["ok"] is False
    assert refused["message"] == "The Syndex hub rejected that API key."
    assert "syndex-api-key" not in json.dumps(refused)

    def broken(request):
        return httpx.Response(502, text="syndex-api-key could not be relayed")

    answered = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                            transport=httpx.MockTransport(broken)))
    assert answered == {"ok": False, "message": "The Syndex hub answered 502."}
    assert "syndex-api-key" not in json.dumps(answered)


def test_a_syndex_check_that_cannot_connect_says_so():
    def unreachable(request):
        raise httpx.ConnectError("fixture refusal", request=request)

    result = asyncio.run(check_connection("syndex", HUB, "syndex-api-key",
                                          transport=httpx.MockTransport(unreachable)))
    assert result == {"ok": False, "message": "Could not reach the Syndex hub."}


def test_a_media_or_hub_account_without_its_url_says_what_to_set():
    for kind, told in (("jellyfin", "Set the Jellyfin server URL before testing this account."),
                       ("jellyseerr", "Set the Jellyseerr URL before testing this account."),
                       ("syndex", "Set the Syndex hub URL before testing this account.")):
        result = asyncio.run(check_connection(kind, {}, "an-api-key",
                                              transport=httpx.MockTransport(
                                                  lambda request: httpx.Response(200))))
        assert result == {"ok": False, "message": told}


@requires_database
def test_the_media_and_hub_kinds_are_stored_and_a_stranger_kind_is_refused():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                for kind, url in (("jellyfin", "https://media.example"),
                                  ("jellyseerr", "https://requests.example"),
                                  ("syndex", "https://syndex.example/mcp")):
                    created = await api.post(root, json={
                        "kind": kind, "label": f"{kind} account", "config": {"url": url},
                        "secret": f"{kind}-api-key",
                    })
                    assert created.status_code == 201, created.text
                    assert created.json()["kind"] == kind
                    assert created.json()["config"] == {"url": url}
                    assert created.json()["configured"] is True
                    assert f"{kind}-api-key" not in created.text

                # The URL is the one setting each of the three cannot do without.
                for kind in ("jellyfin", "jellyseerr", "syndex"):
                    missing = await api.post(root, json={"kind": kind, "label": "New one"})
                    assert missing.status_code == 422, missing.text
                    assert "url" in missing.json()["detail"]

                stranger = await api.post(root, json={"kind": "sonarr", "label": "Television"})
                assert stranger.status_code == 422, stranger.text
    asyncio.run(exercise())


@requires_database
def test_a_jellyfin_account_is_tested_through_the_console():
    async def exercise():
        async with Console() as console:
            async with console.signed_in() as api:
                root = f"{PEOPLE}/{console.own}/accounts"
                created = await api.post(root, json={
                    "kind": "jellyfin", "label": "Media",
                    "config": {"url": "https://media.example"}, "secret": "jellyfin-api-key",
                })
                assert created.status_code == 201, created.text
                seen = []

                def server(request):
                    seen.append(request)
                    return httpx.Response(200, json={"ServerName": "media.example",
                                                     "Version": "10.10.7"})

                console.app.state.account_transport = httpx.MockTransport(server)
                tested = await api.post(f"{root}/{created.json()['id']}/test")
                assert tested.status_code == 200, tested.text
                assert tested.json()["message"] == (
                    "Reached the Jellyfin server media.example (version 10.10.7).")
                assert tested.json()["account"]["verified_at"] is not None
                assert "jellyfin-api-key" not in tested.text
                (request,) = seen
                assert str(request.url) == "https://media.example/System/Info"
                assert request.headers["authorization"] == 'MediaBrowser Token="jellyfin-api-key"'
    asyncio.run(exercise())


def fake_smtplib(calls, *, refuse=None, contexts=None):
    """A stand-in for smtplib that records the command sequence a check issues.

    The exception classes are the real ones, so the check's own error mapping is what is
    exercised. Any sending command (MAIL FROM, RCPT, DATA) would be recorded too, so a
    test can assert that an account test never issues one. When ``contexts`` is a list,
    the SSL context handed to the connection (SMTP_SSL) and to ``starttls()`` is kept
    there, so a test can prove the TLS is verified.
    """

    class Connection:
        def __init__(self, host, port=None, timeout=None, context=None):
            calls.append(("connect", host, port, timeout))
            if contexts is not None:
                contexts.append(("connect", context))
            if refuse == "connect":
                raise OSError("fixture refusal")
            if refuse == "timeout":
                raise TimeoutError("fixture timeout")

        def ehlo(self):
            calls.append(("ehlo",))
            if refuse == "ehlo":
                raise smtplib.SMTPHeloError(500, b"fixture refusal")

        def starttls(self, *, context=None):
            calls.append(("starttls", context is not None))
            if contexts is not None:
                contexts.append(("starttls", context))
            if refuse == "starttls":
                raise ssl.SSLError("fixture refusal")

        def login(self, username, secret):
            calls.append(("login", username, secret))
            if refuse == "login":
                # The server's own text, echoing the secret back: it must never leak out.
                raise smtplib.SMTPAuthenticationError(535, b"fixture refusal app-password")

        def quit(self):
            calls.append(("quit",))

        def mail(self, *args):
            calls.append(("mail", *args))

        def rcpt(self, *args):
            calls.append(("rcpt", *args))

        def data(self, *args):
            calls.append(("data", *args))

    return SimpleNamespace(
        SMTP=Connection, SMTP_SSL=Connection,
        SMTPException=smtplib.SMTPException,
        SMTPAuthenticationError=smtplib.SMTPAuthenticationError,
        SMTPConnectError=smtplib.SMTPConnectError,
        SMTPHeloError=smtplib.SMTPHeloError,
        SMTPNotSupportedError=smtplib.SMTPNotSupportedError,
        SMTPResponseException=smtplib.SMTPResponseException,
        SMTPServerDisconnected=smtplib.SMTPServerDisconnected,
    )


def test_outgoing_settings_refuse_each_bad_value():
    """Every 02 §2.2 validation rule refuses its bad value with a Biflok-written message."""
    base = {"host": "mail.example", "username": "me"}
    refused = {
        "a host with a space": ({"smtp_host": "smtp example"}, "without spaces"),
        "a blank host": ({"smtp_host": "  "}, "without spaces"),
        "a host that is a URL": ({"smtp_host": "https://smtp.example"}, "hostname"),
        "a host that is an address": ({"smtp_host": "me@smtp.example"}, "hostname"),
        "a host that is too long": ({"smtp_host": "x" * 256}, "255"),
        "a port of 0": ({"smtp_port": 0}, "65535"),
        "a port of 65536": ({"smtp_port": 65536}, "65535"),
        "a port that is not a whole number": ({"smtp_port": "465"}, "65535"),
        "a port that is a bool": ({"smtp_port": True}, "65535"),
        "a security that is neither ssl nor starttls": (
            {"smtp_security": "tls"}, "ssl or starttls"),
        "a security that is not text": ({"smtp_security": 465}, "ssl or starttls"),
        "a from address with a display name": (
            {"from_address": "Me <me@example.com>"}, "one plain address"),
        "a from address with two addresses": (
            {"from_address": "me@example.com, you@example.com"}, "one plain address"),
        "a from address with a line break": (
            {"from_address": "me@example.com\r\nBcc: boss@example.com"}, "line breaks"),
        "a blank from address": ({"from_address": " "}, "not blank"),
        "a from name with a line break": (
            {"from_name": "Me\r\nBcc: boss@example.com"}, "line breaks"),
        "a sent folder with a line break": (
            {"sent_folder": "Sent\r\nDELETE INBOX"}, "line breaks"),
        "a sent folder that is too long": ({"sent_folder": "x" * 256}, "255"),
    }
    for case, (extra, match) in refused.items():
        with pytest.raises(ValueError, match=match) as error:
            checked_config("imap", {**base, **extra})
        assert str(error.value), case
    # A header-injection attempt is refused in Biflok's own words: the refused value,
    # with its injected header, is never echoed back into the message.
    with pytest.raises(ValueError, match="line breaks") as error:
        checked_config("imap", {**base, "from_address": "me@example.com\r\nBcc: boss@example.com"})
    assert "Bcc" not in str(error.value)
    assert "boss@example.com" not in str(error.value)


def test_a_mail_account_on_the_tls_port_needs_tls():
    for config in ({"ssl": False}, {"ssl": False, "port": 993}):  # no port means 993
        with pytest.raises(ValueError, match="needs TLS"):
            accounts.require_imap_tls("imap", config)
    for kind, config in (("imap", {}), ("imap", {"port": 993}), ("imap", {"ssl": True, "port": 993}),
                         ("imap", {"ssl": False, "port": 143}), ("caldav", {"ssl": False})):
        accounts.require_imap_tls(kind, config)


def test_outgoing_settings_are_kept_and_normalised():
    config = checked_config("imap", {
        "host": "mail.example", "username": "me@example.com",
        "smtp_host": "  smtp.example  ", "smtp_port": 587, "smtp_security": "starttls",
        "from_address": "me@example.com", "from_name": "  Me  ", "sent_folder": "",
    })
    assert config["smtp_host"] == "smtp.example"
    assert config["smtp_port"] == 587
    assert config["smtp_security"] == "starttls"
    assert config["from_address"] == "me@example.com"
    assert config["from_name"] == "Me"
    # An empty sent_folder is kept: it means "discover the Sent folder" (02 §2.2, 03 §3.5).
    assert config["sent_folder"] == ""
    assert "sent_folder" not in checked_config("imap", {"host": "mail.example"})
    # The new keys are known now; a key nobody knows is still refused.
    with pytest.raises(ValueError, match="not one of"):
        checked_config("imap", {"host": "mail.example", "smtp_centre": "smtp.example"})


def test_outgoing_defaults_are_read_when_the_settings_keep_none():
    """02 §2.2 defaults: port 465, security ssl, from_address = username when an address."""
    assert smtp_port({}) == 465
    assert smtp_port({"smtp_port": 587}) == 587
    assert smtp_port({"smtp_port": 0}) == 465  # an unusable saved value falls back
    assert smtp_security({}) == "ssl"
    assert smtp_security({"smtp_security": "starttls"}) == "starttls"
    assert smtp_security({"smtp_security": "tls"}) == "ssl"
    # from_address defaults to the username when the username is an address...
    assert smtp_from_address({"username": "me@example.com"}) == "me@example.com"
    # ...and stays unset when the username is not an address
    assert smtp_from_address({"username": "me"}) is None
    assert smtp_from_address({}) is None
    # a saved from_address wins over the username
    assert smtp_from_address({
        "username": "me@example.com", "from_address": "alias@example.com",
    }) == "alias@example.com"


def test_can_send_needs_an_outgoing_host_and_a_secret():
    """02 §2.2: an account can send exactly when smtp_host is set and the secret exists."""
    with_host = {"smtp_host": "smtp.example"}
    assert can_send(with_host, "app-password") is True
    assert can_send(with_host, None) is False
    assert can_send({}, "app-password") is False
    assert can_send({}, None) is False
    # Blank values count as unset, the way a blank secret is treated everywhere else.
    assert can_send({"smtp_host": " "}, "app-password") is False
    assert can_send(with_host, "  ") is False


def test_an_outgoing_login_is_checked_and_never_sends_a_message():
    calls = []
    with mock.patch("biflok.accounts.smtplib", fake_smtplib(calls)):
        result = asyncio.run(check_smtp(
            {"smtp_host": "smtp.example", "username": "me"}, "app-password"))
    assert result == {"ok": True, "message": "Signed in to the outgoing mail server."}
    # connect, EHLO, LOGIN, QUIT — with the 30 s deadline of 03 §3.3 and the 465 default
    assert calls == [("connect", "smtp.example", 465, 30), ("ehlo",),
                     ("login", "me", "app-password"), ("quit",)]
    # the check stops after LOGIN: no MAIL FROM, RCPT or DATA is ever issued (02 §2.2)
    assert not any(call[0] in ("mail", "rcpt", "data") for call in calls)


def assert_verified(context):
    """The TLS checks the server's certificate and hostname (03 §3.3)."""
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_an_outgoing_ssl_login_verifies_the_servers_certificate():
    """SMTP_SSL without context= would fall back to an unverified context: LOGIN with the
    secret must only ever go over TLS that checks the certificate and the hostname."""
    calls, contexts = [], []
    with mock.patch("biflok.accounts.smtplib", fake_smtplib(calls, contexts=contexts)):
        result = asyncio.run(check_smtp(
            {"smtp_host": "smtp.example", "smtp_security": "ssl", "username": "me"},
            "app-password"))
    assert result["ok"] is True
    ((stage, context),) = contexts
    assert stage == "connect"
    assert_verified(context)


def test_an_outgoing_starttls_login_upgrades_the_connection_before_logging_in():
    calls, contexts = [], []
    with mock.patch("biflok.accounts.smtplib", fake_smtplib(calls, contexts=contexts)):
        result = asyncio.run(check_smtp(
            {"smtp_host": "smtp.example", "smtp_port": 587, "smtp_security": "starttls",
             "username": "me"}, "app-password"))
    assert result["ok"] is True
    # connect, EHLO, STARTTLS with an SSL context, LOGIN, QUIT — never MAIL FROM
    assert calls == [("connect", "smtp.example", 587, 30), ("ehlo",), ("starttls", True),
                     ("login", "me", "app-password"), ("quit",)]
    assert not any(call[0] in ("mail", "rcpt", "data") for call in calls)
    # the plain connection carries no context; the STARTTLS upgrade is verified
    assert contexts[0] == ("connect", None)
    (stage, context) = contexts[1]
    assert stage == "starttls"
    assert_verified(context)


def test_a_refused_outgoing_login_says_so_in_bifloks_own_words(caplog):
    calls = []
    with mock.patch("biflok.accounts.smtplib", fake_smtplib(calls, refuse="login")):
        result = asyncio.run(check_smtp(
            {"smtp_host": "smtp.example", "username": "me"}, "app-password"))
    assert result == {"ok": False, "code": "smtp_auth_failed",
                      "message": "The mail server refused the login."}
    assert calls[-1] == ("quit",)
    # The server's own text — which echoes the secret back — reaches neither the result
    # nor the logs (03 §3.3: never log or return the server's text or the secret).
    assert "fixture refusal" not in json.dumps(result)
    assert "app-password" not in json.dumps(result)
    assert "fixture refusal" not in caplog.text
    assert "app-password" not in caplog.text


def test_outgoing_failures_map_to_the_fixed_codes():
    for refuse, code in (("connect", "smtp_unreachable"), ("timeout", "smtp_timeout"),
                         ("ehlo", "smtp_rejected"), ("starttls", "smtp_tls_failed"),
                         ("login", "smtp_auth_failed")):
        with mock.patch("biflok.accounts.smtplib", fake_smtplib([], refuse=refuse)):
            result = asyncio.run(check_smtp(
                {"smtp_host": "smtp.example", "smtp_security": "starttls", "username": "me"},
                "app-password"))
        assert result["ok"] is False, refuse
        assert result["code"] == code, refuse
        assert result["message"] == ERROR_MESSAGES[code], refuse
        assert "fixture refusal" not in json.dumps(result), refuse
        assert "fixture timeout" not in json.dumps(result), refuse
        assert "app-password" not in json.dumps(result), refuse


def test_a_mail_account_with_an_outgoing_server_is_checked_on_both():
    imap_calls, smtp_calls = [], []
    with (mock.patch("biflok.accounts.imaplib", fake_imaplib(imap_calls)),
          mock.patch("biflok.accounts.smtplib", fake_smtplib(smtp_calls))):
        result = asyncio.run(check_connection(
            "imap", {"host": "mail.example", "username": "me", "smtp_host": "smtp.example"},
            "app-password"))
    assert result == {"ok": True,
                      "message": "Signed in to the mail server and the outgoing mail server."}
    assert imap_calls == [("connect", "mail.example", 993), ("login", "me", "app-password"),
                          ("logout",)]
    assert smtp_calls == [("connect", "smtp.example", 465, 30), ("ehlo",),
                          ("login", "me", "app-password"), ("quit",)]
    assert not any(call[0] in ("mail", "rcpt", "data") for call in smtp_calls)


def test_a_mail_account_whose_outgoing_login_is_refused_fails_the_check(caplog):
    with (mock.patch("biflok.accounts.imaplib", fake_imaplib([])),
          mock.patch("biflok.accounts.smtplib", fake_smtplib([], refuse="login"))):
        result = asyncio.run(check_connection(
            "imap", {"host": "mail.example", "username": "me", "smtp_host": "smtp.example"},
            "app-password"))
    assert result == {"ok": False, "code": "smtp_auth_failed",
                      "message": "The mail server refused the login."}
    assert "fixture refusal" not in json.dumps(result)
    assert "fixture refusal" not in caplog.text
    assert "app-password" not in caplog.text


def test_a_failed_imap_login_is_reported_before_any_outgoing_attempt():
    """The account test checks IMAP first; a failed IMAP login is reported as before."""
    smtp_calls = []
    with (mock.patch("biflok.accounts.imaplib", fake_imaplib([], refuse="login")),
          mock.patch("biflok.accounts.smtplib", fake_smtplib(smtp_calls))):
        result = asyncio.run(check_connection(
            "imap", {"host": "mail.example", "username": "me", "smtp_host": "smtp.example"},
            "app-password"))
    assert result == {"ok": False, "message": "The mail server rejected those credentials."}
    assert smtp_calls == []


def test_a_mail_account_without_an_outgoing_server_tests_exactly_as_before():
    """Regression: without smtp_host no SMTP connection is attempted and the answer is
    exactly what the IMAP-only check gave before the outgoing settings existed."""
    config = {"host": "mail.example", "ssl": True, "username": "me"}
    imap_calls, smtp_calls = [], []
    with (mock.patch("biflok.accounts.imaplib", fake_imaplib(imap_calls)),
          mock.patch("biflok.accounts.smtplib", fake_smtplib(smtp_calls))):
        result = asyncio.run(check_connection("imap", config, "app-password"))
    assert result == {"ok": True, "message": "Signed in to the mail server."}
    assert imap_calls == [("connect", "mail.example", 993), ("login", "me", "app-password"),
                          ("logout",)]
    assert smtp_calls == []

    # A refused IMAP login is still reported the same way, with no SMTP attempt either.
    imap_calls, smtp_calls = [], []
    with (mock.patch("biflok.accounts.imaplib", fake_imaplib(imap_calls, refuse="login")),
          mock.patch("biflok.accounts.smtplib", fake_smtplib(smtp_calls))):
        refused = asyncio.run(check_connection("imap", config, "app-password"))
    assert refused == {"ok": False, "message": "The mail server rejected those credentials."}
    assert smtp_calls == []


@requires_database
def test_an_imap_account_keeps_its_outgoing_settings():
    async def exercise():
        async with Console() as console, console.signed_in() as api:
            root = f"{PEOPLE}/{console.own}/accounts"
            created = await api.post(root, json={
                "kind": "imap", "label": "Mail", "secret": "mail-app-password",
                "config": {"host": "mail.example", "username": "me@example.com",
                           "smtp_host": "smtp.example", "smtp_port": 587,
                           "smtp_security": "starttls", "from_address": "me@example.com",
                           "from_name": "Me", "sent_folder": "Sent"},
            })
            assert created.status_code == 201, created.text
            config = created.json()["config"]
            assert config["smtp_host"] == "smtp.example"
            assert config["smtp_port"] == 587
            assert config["smtp_security"] == "starttls"
            assert config["from_address"] == "me@example.com"
            assert config["from_name"] == "Me"
            assert config["sent_folder"] == "Sent"
            assert "mail-app-password" not in created.text
            for bad in ({"smtp_host": "smtp example"}, {"smtp_port": 0}, {"smtp_port": 65536},
                        {"smtp_port": "587"}, {"smtp_security": "tls"},
                        {"from_address": "Me <me@example.com>"}):
                refused = await api.post(root, json={
                    "kind": "imap", "label": f"Bad {uuid4().hex[:6]}",
                    "config": {"host": "mail.example", **bad},
                })
                assert refused.status_code == 422, bad
    asyncio.run(exercise())


@requires_database
def test_a_mail_account_test_reaches_the_outgoing_server_too():
    async def exercise():
        async with Console() as console, console.signed_in() as api:
            root = f"{PEOPLE}/{console.own}/accounts"
            created = await api.post(root, json={
                "kind": "imap", "label": "Mail", "secret": "mail-app-password",
                "config": {"host": "mail.example", "username": "me",
                           "smtp_host": "smtp.example"},
            })
            assert created.status_code == 201, created.text
            account_id = created.json()["id"]
            imap_calls, smtp_calls = [], []
            with (mock.patch("biflok.accounts.imaplib", fake_imaplib(imap_calls)),
                  mock.patch("biflok.accounts.smtplib", fake_smtplib(smtp_calls))):
                tested = await api.post(f"{root}/{account_id}/test")
            assert tested.status_code == 200, tested.text
            assert tested.json()["message"] == (
                "Signed in to the mail server and the outgoing mail server.")
            assert tested.json()["account"]["verified_at"] is not None
            assert smtp_calls == [("connect", "smtp.example", 465, 30), ("ehlo",),
                                  ("login", "me", "mail-app-password"), ("quit",)]
            assert not any(call[0] in ("mail", "rcpt", "data") for call in smtp_calls)
            assert "mail-app-password" not in tested.text
            verified = (await api.get(root)).json()[0]["verified_at"]

            # A refused outgoing login fails the test with Biflok's message, not the
            # server's text, and does not move the verified moment.
            with (mock.patch("biflok.accounts.imaplib", fake_imaplib([])),
                  mock.patch("biflok.accounts.smtplib", fake_smtplib([], refuse="login"))):
                refused = await api.post(f"{root}/{account_id}/test")
            assert refused.status_code == 502, refused.text
            assert refused.json()["detail"] == "The mail server refused the login."
            assert "fixture refusal" not in refused.text
            assert "mail-app-password" not in refused.text
            assert (await api.get(root)).json()[0]["verified_at"] == verified
    asyncio.run(exercise())


@requires_database
def test_a_mail_account_without_an_outgoing_server_tests_as_before_through_the_api():
    """Regression through the console: no smtp_host means no SMTP connection at all."""
    async def exercise():
        async with Console() as console, console.signed_in() as api:
            root = f"{PEOPLE}/{console.own}/accounts"
            created = await api.post(root, json={
                "kind": "imap", "label": "Mail", "config": MAIL, "secret": "mail-app-password",
            })
            assert created.status_code == 201, created.text
            imap_calls, smtp_calls = [], []
            with (mock.patch("biflok.accounts.imaplib", fake_imaplib(imap_calls)),
                  mock.patch("biflok.accounts.smtplib", fake_smtplib(smtp_calls))):
                tested = await api.post(f"{root}/{created.json()['id']}/test")
            assert tested.status_code == 200, tested.text
            assert tested.json()["message"] == "Signed in to the mail server."
            assert imap_calls == [("connect", "mail.example", 993),
                                  ("login", "me", "mail-app-password"), ("logout",)]
            assert smtp_calls == []
    asyncio.run(exercise())
