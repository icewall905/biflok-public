"""Verify account access boundaries and invitation lifecycle."""

import asyncio
from contextlib import asynccontextmanager
import os
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings

ACCOUNTS = "/admin/api/accounts"


class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_admins_can_manage_accounts(self):
        app = create_app()
        invite = {"username": "guest", "role": "admin"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as api:
            for status in (401, 403):
                if status == 403:
                    app.dependency_overrides[auth.session_user] = lambda: {"username": "guest", "role": "viewer"}
                self.assertEqual((await api.get(ACCOUNTS)).status_code, status)
                self.assertEqual((await api.post(f"{ACCOUNTS}/invites", json=invite)).status_code, status)
                self.assertEqual((await api.put(f"{ACCOUNTS}/guest", json={"role": "viewer"})).status_code, status)

    @unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
    async def test_invite_replacement_expiry_and_concurrent_redemption(self):
        app = create_app()
        engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(engine.dispose)
        app.state.db = engine
        app.state.settings = Settings(api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"))
        app.state.password_slots = asyncio.Semaphore(2)
        app.state.dummy_password_hash = await asyncio.to_thread(auth.passwords.hash, "fixture only")
        usernames = {role: f"{role}-{uuid4().hex}" for role in ("viewer", "admin")}

        async def cleanup():
            async with engine.begin() as connection:
                for username in usernames.values():
                    key = await connection.scalar(text("""
                        SELECT person_key FROM person_identities WHERE kind = 'console_user' AND value = :username
                    """), {"username": username})
                    if key:
                        await connection.execute(text("DELETE FROM memory_events WHERE person = :key"), {"key": key})
                        await connection.execute(text("DELETE FROM memories WHERE person = :key"), {"key": key})
                        await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": key})
                    await connection.execute(text("DELETE FROM local_users WHERE username = :username"),
                                             {"username": username})

        self.addAsyncCleanup(cleanup)
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="https://biflok.test") as manager,
            httpx.AsyncClient(transport=transport, base_url="https://biflok.test") as recipient,
        ):
            app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture", "role": "admin"}
            password = "a local test password"

            async def invite(role):
                response = await manager.post(f"{ACCOUNTS}/invites", json={"username": usernames[role], "role": role})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.headers["cache-control"], "no-store")
                return response.json()["token"]

            async def accept(token):
                return await recipient.post(f"{ACCOUNTS}/accept", json={"token": token, "password": password})

            first = await invite("viewer")
            second = await invite("viewer")
            self.assertEqual((await accept(first)).status_code, 410)
            async with engine.begin() as connection:
                await connection.execute(text("""
                    UPDATE local_users SET invite_expires_at = now() - interval '1 minute'
                    WHERE username = :username
                """), {"username": usernames["viewer"]})
            self.assertEqual((await accept(second)).status_code, 410)

            for role, username in usernames.items():
                token = await invite(role)
                entries = (await manager.get(ACCOUNTS)).json()["accounts"]
                pending = next(entry for entry in entries if entry["username"] == username)
                self.assertEqual(set(pending), {"username", "role", "status", "invite_expires_at",
                                                "person_key", "person_name"})
                self.assertEqual(pending["status"], "pending")
                responses = await asyncio.gather(accept(token), accept(token))
                self.assertEqual(sorted(response.status_code for response in responses), [200, 410])
                login = await recipient.post("/admin/api/login", json={"username": username, "password": password})
                self.assertEqual(login.json(), {"username": username, "role": role})
                self.assertEqual((await recipient.get("/admin/api/session")).json(), login.json())
                duplicate = await manager.post(f"{ACCOUNTS}/invites", json={"username": username, "role": role})
                self.assertEqual(duplicate.status_code, 409)
                if role == "viewer":
                    del app.dependency_overrides[auth.require_admin]
                    try:
                        await self.check_personal_access(recipient, engine)
                    finally:
                        app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture", "role": "admin"}

    async def check_personal_access(self, client, engine):
        root = "/admin/api"
        person = (await client.get(f"{root}/me")).json()["person_key"]
        self.assertTrue(person.startswith("account-"))
        other = f"other-{uuid4().hex}"
        mine = f"{root}/people/{person}"
        theirs = f"{root}/people/{other}"
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO people (key, display_name, kind) VALUES (:key, 'Other', 'adult')"),
                                     {"key": other})
            other_id, other_revision = (await connection.execute(text("""
                INSERT INTO memories (person, category, content) VALUES (:key, 'fact', 'Other private record')
                RETURNING id, updated_at
            """), {"key": other})).one()

        try:
            added = await client.post(f"{mine}/memories", json={"category": "fact", "content": "My fact"})
            self.assertEqual(added.status_code, 201)
            memories = (await client.get(f"{mine}/memories")).json()
            self.assertEqual([row["content"] for row in memories], ["My fact"])
            self.assertEqual(memories[0]["sensitivity"], "private")
            row = memories[0]
            update = {"memory_id": row["id"], "updated_at": row["updated_at"], "category": "fact",
                      "content": "Edited fact", "sensitivity": "private"}
            self.assertEqual((await client.put(f"{mine}/memories", json=update)).status_code, 200)
            wrong_record = {**update, "memory_id": other_id, "updated_at": other_revision.isoformat()}
            self.assertEqual((await client.put(f"{mine}/memories", json=wrong_record)).status_code, 409)
            self.assertEqual((await client.put(f"{theirs}/memories", json=wrong_record)).status_code, 403)
            self.assertEqual((await client.post(f"{mine}/memories/forget", json=wrong_record)).status_code, 409)

            prefs = (await client.get(f"{mine}/preferences")).json()
            edited = await client.put(f"{mine}/preferences", json={
                "updated_at": prefs["updated_at"], "values": {"units": "metric"},
            })
            self.assertEqual(edited.status_code, 200)
            self.assertEqual((await client.get(f"{mine}/preferences")).json()["preferences"][0]["value"], "metric")
            self.assertEqual((await client.put(f"{theirs}/preferences", json={
                "updated_at": prefs["updated_at"], "values": {"units": "imperial"},
            })).status_code, 403)
            self.assertEqual((await client.put(f"{mine}/preferences", json={
                "updated_at": edited.json()["updated_at"], "values": {"morning_brief": {"enabled": True}},
            })).status_code, 403)
            self.assertEqual((await client.get(f"{mine}/jobs")).status_code, 200)

            self.assertEqual((await client.get(f"{mine}/channels")).status_code, 200)
            self.assertEqual((await client.get(f"{mine}/activity")).status_code, 200)
            for path in (f"{theirs}/memories", f"{theirs}/preferences", f"{theirs}/jobs", f"{theirs}/channels",
                         f"{theirs}/activity", f"{root}/people/household/memories", f"{mine}/permissions",
                         f"{root}/people", f"{root}/traces", f"{root}/workbench/traces.csv", f"{root}/revisions"):
                with self.subTest(path=path):
                    self.assertEqual((await client.get(path)).status_code, 403)
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM memories WHERE person = :key"), {"key": other})
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": other})


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class AccountChangeTests(unittest.IsolatedAsyncioTestCase):
    """An administrator changes an existing account's access and person link."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixtures)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture", "role": "admin"}
        self.people = [f"change-person-{uuid4().hex[:8]}" for _ in range(2)]
        self.username = f"change-account-{uuid4().hex[:8]}"
        self.spare = f"change-admin-{uuid4().hex[:8]}"
        async with self.engine.begin() as connection:
            for key in self.people:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Change fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})
            for username, role in ((self.username, "viewer"), (self.spare, "admin")):
                await connection.execute(text("""
                    INSERT INTO local_users (username, password_hash, role)
                    VALUES (:username, 'fixture only', :role)
                """), {"username": username, "role": role})

    async def remove_fixtures(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                DELETE FROM person_identities WHERE kind = 'console_user' AND value = :username
            """), {"username": self.username})
            await connection.execute(text("""
                DELETE FROM local_users WHERE username = ANY(CAST(:names AS text[]))
            """), {"names": [self.username, self.spare]})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": self.people})

    async def test_access_and_person_change_together(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="https://biflok.test") as api:
            path = f"{ACCOUNTS}/{self.username}"
            changed = await api.put(path, json={"role": "admin", "person_key": self.people[0]})
            self.assertEqual(changed.status_code, 200)
            body = changed.json()
            self.assertEqual((body["role"], body["person_key"], body["person_name"], body["status"]),
                             ("admin", self.people[0], "Change fixture", "active"))
            listed = (await api.get(ACCOUNTS)).json()["accounts"]
            entry = next(row for row in listed if row["username"] == self.username)
            self.assertEqual(entry["person_key"], self.people[0])

            moved = await api.put(path, json={"role": "admin", "person_key": self.people[1]})
            self.assertEqual(moved.json()["person_key"], self.people[1])
            async with self.engine.connect() as connection:
                self.assertIsNone(await connection.scalar(text("""
                    SELECT 1 FROM person_identities WHERE kind = 'console_user'
                        AND person_key = :key AND value = :username
                """), {"key": self.people[0], "username": self.username}))

            unlinked = await api.put(path, json={"role": "admin", "person_key": None})
            self.assertEqual((unlinked.json()["person_key"], unlinked.json()["person_name"]), (None, None))
            async with self.engine.connect() as connection:
                self.assertIsNone(await connection.scalar(text("""
                    SELECT person_key FROM person_identities
                    WHERE kind = 'console_user' AND value = :username
                """), {"username": self.username}))

            self.assertEqual((await api.put(path, json={
                "role": "viewer", "person_key": "missing-person",
            })).status_code, 404)
            # A refused change leaves the account and its link as they were.
            async with self.engine.connect() as connection:
                self.assertEqual(await connection.scalar(text("""
                    SELECT role FROM local_users WHERE username = :username
                """), {"username": self.username}), "admin")
            self.assertEqual((await api.put(f"{ACCOUNTS}/missing-account", json={
                "role": "viewer", "person_key": None,
            })).status_code, 404)
            self.assertEqual((await api.put(path, json={"role": "owner"})).status_code, 422)

            # Another full access account exists, so this one may step down and link.
            demoted = await api.put(path, json={"role": "viewer", "person_key": self.people[0]})
            self.assertEqual((demoted.status_code, demoted.json()["role"]), (200, "viewer"))
            self.assertEqual(demoted.json()["person_key"], self.people[0])


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class PersonInviteTests(unittest.IsolatedAsyncioTestCase):
    """An invite sent from a person links the sign-in name before it is ever used."""

    async def asyncSetUp(self):
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.addAsyncCleanup(self.remove_fixtures)
        self.app = create_app()
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="fixture", primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.app.state.password_slots = asyncio.Semaphore(2)
        self.app.state.dummy_password_hash = await asyncio.to_thread(auth.passwords.hash, "fixture only")
        self.app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture", "role": "admin"}
        self.people = [f"invite-person-{uuid4().hex[:8]}" for _ in range(2)]
        self.usernames = [f"invitee-{uuid4().hex[:10]}" for _ in range(3)]
        async with self.engine.begin() as connection:
            for key in self.people:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:key, 'Invite fixture', 'adult', 'Europe/Copenhagen')
                """), {"key": key})

    async def remove_fixtures(self):
        async with self.engine.begin() as connection:
            for username in self.usernames:
                await connection.execute(text("DELETE FROM local_users WHERE username = :username"),
                                         {"username": username})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"),
                                     {"keys": self.people})

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                 base_url="https://biflok.test")

    async def invite(self, person_key, **body):
        async with self.client() as api:
            return await api.post(f"/admin/api/people/{person_key}/invite", json=body)

    async def accept(self, token, password="a local test password"):
        async with self.client() as api:
            return await api.post(f"{ACCOUNTS}/accept", json={"token": token, "password": password})

    async def link_of(self, username):
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT person_key FROM person_identities WHERE kind = 'console_user' AND value = :username
            """), {"username": username})

    async def guest_count(self, username):
        async with self.engine.connect() as connection:
            return await connection.scalar(text("""
                SELECT count(*) FROM people WHERE key LIKE 'account-%' AND display_name = :username
            """), {"username": username})

    @asynccontextmanager
    async def as_account(self, username, password="a local test password"):
        """Sign in as an ordinary account, so the console serves them as themselves."""
        self.app.dependency_overrides.pop(auth.require_admin, None)
        try:
            async with self.client() as api:
                await api.post("/admin/api/login", json={"username": username, "password": password})
                yield api
        finally:
            self.app.dependency_overrides[auth.require_admin] = lambda: {"username": "fixture",
                                                                         "role": "admin"}

    async def test_invite_from_a_person_resolves_to_that_person(self):
        first, second = self.people
        invited = await self.invite(first)
        self.assertEqual(invited.status_code, 201)
        body = invited.json()
        self.assertEqual(set(body), {"token", "invite_expires_at", "username", "person_key"})
        self.assertEqual((body["username"], body["person_key"]), (first, first))
        self.assertEqual(await self.link_of(first), first)

        username = self.usernames[0]
        named = await self.invite(first, username=username)
        self.assertEqual(named.status_code, 201)
        self.assertEqual(named.json()["username"], username)
        self.assertEqual(await self.link_of(username), first)
        self.assertEqual((await self.accept(named.json()["token"])).status_code, 200)
        async with self.as_account(username) as api:
            self.assertEqual((await api.get("/admin/api/me")).json(), {"person_key": first})
        # No account-xxxx guest is made for a person who was linked before accepting.
        self.assertEqual(await self.guest_count(username), 0)

        # An invite replaced for another person moves that same link.
        moved = self.usernames[1]
        self.assertEqual((await self.invite(first, username=moved)).status_code, 201)
        self.assertEqual(await self.link_of(moved), first)
        swap = await self.invite(second, username=moved)
        self.assertEqual(swap.status_code, 201)
        self.assertEqual(await self.link_of(moved), second)
        self.assertEqual((await self.accept(swap.json()["token"])).status_code, 200)
        async with self.as_account(moved) as api:
            self.assertEqual((await api.get("/admin/api/me")).json(), {"person_key": second})
        self.assertEqual(await self.guest_count(moved), 0)

    async def test_a_refused_invite_leaves_the_link_alone(self):
        first, second = self.people
        username = self.usernames[2]
        invited = await self.invite(first, username=username)
        self.assertEqual(invited.status_code, 201)
        self.assertEqual((await self.accept(invited.json()["token"])).status_code, 200)
        self.assertEqual(await self.link_of(username), first)
        refused = await self.invite(second, username=username)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(await self.link_of(username), first)
        self.assertEqual((await self.invite("missing-person")).status_code, 404)
        self.assertEqual((await self.invite(first, username="not a name")).status_code, 422)
        self.assertEqual((await self.invite(first, role="operator")).status_code, 422)

    async def test_accounts_invite_accepts_a_person_key(self):
        first, _ = self.people
        username = f"invitee-{uuid4().hex[:10]}"
        self.usernames.append(username)
        async with self.client() as api:
            invited = await api.post(f"{ACCOUNTS}/invites", json={
                "username": username, "role": "viewer", "person_key": first,
            })
            self.assertEqual(invited.status_code, 201)
            self.assertEqual(invited.json()["person_key"], first)
            self.assertEqual(await self.link_of(username), first)
            missing = await api.post(f"{ACCOUNTS}/invites", json={
                "username": self.usernames[0], "role": "viewer", "person_key": "missing-person",
            })
            self.assertEqual(missing.status_code, 404)

    async def test_a_used_session_is_kept_open(self):
        """A session lasts a month, is stretched back out when used, and still ends when left."""
        first, _ = self.people
        username = self.usernames[0]
        invited = await self.invite(first, username=username)
        self.assertEqual((await self.accept(invited.json()["token"])).status_code, 200)

        async def session_left():
            async with self.engine.connect() as connection:
                return float(await connection.scalar(text("""
                    SELECT extract(epoch FROM expires_at - now()) FROM admin_sessions
                    WHERE username = :username
                """), {"username": username}))

        async def expire_in(seconds):
            async with self.engine.begin() as connection:
                await connection.execute(text("""
                    UPDATE admin_sessions SET expires_at = now() + make_interval(secs => :seconds)
                    WHERE username = :username
                """), {"username": username, "seconds": seconds})

        async with self.client() as api:
            signed_in = await api.post("/admin/api/login", json={
                "username": username, "password": "a local test password",
            })
            self.assertEqual(signed_in.status_code, 200)
            self.assertIn(f"Max-Age={auth.SESSION_SECONDS}", signed_in.headers["set-cookie"])
            self.assertGreater(await session_left(), auth.SESSION_SECONDS - 60)

            # A session with most of its life left is not rewritten on every request.
            steady = await api.get("/admin/api/session")
            self.assertEqual(steady.json(), {"username": username, "role": "viewer"})
            self.assertNotIn("set-cookie", steady.headers)

            # One inside its last two weeks is stretched back out to the full month.
            await expire_in(auth.RENEW_SECONDS // 2)
            renewed = await api.get("/admin/api/session")
            self.assertEqual(renewed.json(), {"username": username, "role": "viewer"})
            self.assertIn(f"Max-Age={auth.SESSION_SECONDS}", renewed.headers["set-cookie"])
            self.assertGreater(await session_left(), auth.SESSION_SECONDS - 60)

            # A session left long enough to run out is refused, not quietly restored.
            await expire_in(-60)
            self.assertEqual((await api.get("/admin/api/session")).status_code, 401)
