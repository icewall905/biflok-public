"""DB-11: `GET /admin/api/desktop/sessions` and `GET /agent/api/desktop/sessions`.

03 §3.7 gives two callers the same table: the console's signed-in administrator and the
read-only agent API's bearer token. Each route stands behind its own boundary — the console's
session cookie and `require_admin` for one, `agent_api.agent_token` for the other — so a caller
holding the other kind of credential is refused, and a limited agent token reads only its own
person's sessions.

Neither listing can give anything away: the columns are the table's own, and the table carries
a session's metadata and four counters — no frame, no note text and no typed text at all
(06 §6.5). The test asserts the row's columns by name, so a column that started carrying screen
content would fail here rather than in a deployment.
"""

import os
import secrets
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from biflok import api_tokens, auth, db
from biflok.api import create_app
from biflok.config import Backend, Settings

ADMIN_ROUTE = "/admin/api/desktop/sessions"
AGENT_ROUTE = "/agent/api/desktop/sessions"
AGENT_TOKEN = "agent-fixture-token-for-the-desktop-listing-0123456789"
PASSWORD_HASH = "not-a-real-hash"
#: Exactly the columns 03 §3.7 lists; nothing about the screen can hide in a set this small.
COLUMNS = {"id", "started_at", "ended_at", "client_version", "platform", "turns", "actions",
           "observations", "declined", "end_reason", "person_key", "token_name"}


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test", "requires the disposable test database")
class DesktopSessionListingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        suffix = uuid4().hex[:8]
        self.person = f"desktop-listing-{suffix}"
        self.username = f"desktop-listing-{suffix}"
        self.other_person = f"desktop-listing-other-{suffix}"
        self.other_username = f"desktop-listing-other-{suffix}"
        self.app = create_app()
        self.engine = create_async_engine(db.database_url())
        self.addAsyncCleanup(self.engine.dispose)
        self.app.state.db = self.engine
        self.app.state.settings = Settings(
            api_key="service-key", agent_token=AGENT_TOKEN,
            primary=Backend(url="http://model.test/v1", model="fixture"),
        )
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://biflok.test",
        ))
        self.session_ids: list = []
        self.token_ids: list[int] = []
        self.addAsyncCleanup(self.remove_rows)
        await self.create_fixtures()

    # -- Fixtures ---------------------------------------------------------------------------

    async def create_fixtures(self) -> None:
        """Two people, two tokens and three sessions: the middle one whose token is gone."""
        async with self.engine.begin() as connection:
            for key, username, role in ((self.person, self.username, "admin"),
                                        (self.other_person, self.other_username, "viewer")):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Desktop listing', 'adult')"
                ), {"key": key})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:key, 'console_user', :username, 'verified')
                """), {"key": key, "username": username})
                await connection.execute(text("""
                    INSERT INTO local_users (username, role, password_hash) VALUES (:username, :role, :hash)
                """), {"username": username, "role": role, "hash": PASSWORD_HASH})
        self.full = await api_tokens.create(
            self.engine, name="Desktop listing", scope="full", person_key=None,
            created_by=self.username, can_desktop=True,
        )
        self.limited = await api_tokens.create(
            self.engine, name="Desktop other", scope="limited", person_key=self.other_person,
            created_by=self.other_username, can_desktop=True,
        )
        self.token_ids.extend((self.full["id"], self.limited["id"]))
        self.old, self.open, self.newest = await self.add_sessions()

    async def add_sessions(self) -> tuple:
        """Three rows, newest first as the listing reads them; the middle one has no token."""
        now = datetime.now(UTC)
        wanted = (
            {"token_id": self.full["id"], "person_key": self.person,
             "started_at": now - timedelta(hours=3), "ended_at": now - timedelta(hours=2),
             "client_version": "0.1.0", "platform": "kde-wayland", "turns": 4, "actions": 6,
             "observations": 9, "declined": 1, "end_reason": "normal"},
            {"token_id": None, "person_key": self.person,
             "started_at": now - timedelta(hours=2), "ended_at": None,
             "client_version": "0.1.0", "platform": "kde-wayland", "turns": 1, "actions": 0,
             "observations": 2, "declined": 0, "end_reason": None},
            {"token_id": self.limited["id"], "person_key": self.other_person,
             "started_at": now - timedelta(hours=1), "ended_at": now - timedelta(minutes=30),
             "client_version": "0.2.0", "platform": "kde-x11", "turns": 2, "actions": 3,
             "observations": 4, "declined": 0, "end_reason": "socket_lost"},
        )
        made = []
        async with self.engine.begin() as connection:
            for row in wanted:
                session_id = uuid4()
                await connection.execute(text("""
                    INSERT INTO desktop_sessions (id, token_id, person_key, started_at, ended_at,
                        client_version, platform, turns, actions, observations, declined, end_reason)
                    VALUES (:id, :token_id, :person_key, :started_at, :ended_at, :client_version,
                            :platform, :turns, :actions, :observations, :declined, :end_reason)
                """), {"id": session_id, **row})
                self.session_ids.append(session_id)
                made.append(session_id)
        return tuple(made)

    async def remove_rows(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM desktop_sessions WHERE id = ANY(:ids)"),
                                     {"ids": self.session_ids})
            await connection.execute(text("DELETE FROM api_token_audit WHERE token_id = ANY(:ids)"),
                                     {"ids": self.token_ids})
            await connection.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"),
                                     {"ids": self.token_ids})
            for key, username in ((self.person, self.username), (self.other_person, self.other_username)):
                await connection.execute(text("DELETE FROM person_identities WHERE person_key = :key"),
                                         {"key": key})
                await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": key})
                await connection.execute(text("DELETE FROM local_users WHERE username = :username"),
                                         {"username": username})

    # -- Signing in -------------------------------------------------------------------------

    async def sign_in(self, username: str) -> None:
        """Present the console's own cookie, at the path the console sets it on."""
        token = secrets.token_urlsafe(32)
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO admin_sessions (token_hash, username, expires_at)
                VALUES (:hash, :username, now() + interval '1 hour')
            """), {"hash": auth.digest(token), "username": username})
        self.api.cookies.clear()
        self.api.cookies.set(auth.COOKIE, token, domain="biflok.test", path="/admin/api")

    def bearer(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    # -- The console's listing --------------------------------------------------------------

    async def test_the_admin_listing_is_newest_first_with_the_tokens_they_used(self):
        await self.sign_in(self.username)
        response = await self.api.get(ADMIN_ROUTE)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["limit"], 50)
        rows = body["sessions"]
        self.assertEqual([row["id"] for row in rows],
                         [str(self.newest), str(self.open), str(self.old)])
        self.assertEqual([row["token_name"] for row in rows],
                         ["Desktop other", None, "Desktop listing"])
        newest = rows[0]
        self.assertEqual((newest["client_version"], newest["platform"]), ("0.2.0", "kde-x11"))
        self.assertEqual((newest["turns"], newest["actions"], newest["observations"],
                          newest["declined"]), (2, 3, 4, 0))
        self.assertEqual(newest["end_reason"], "socket_lost")
        self.assertEqual(newest["person_key"], self.other_person)
        self.assertIsNotNone(newest["ended_at"])
        # The session that is still open says so by being null, not by a date.
        self.assertIsNone(rows[1]["ended_at"])
        self.assertIsNone(rows[1]["end_reason"])

    async def test_the_admin_listing_never_carries_a_frame_a_note_or_typed_text(self):
        await self.sign_in(self.username)
        response = await self.api.get(ADMIN_ROUTE)

        self.assertEqual(response.status_code, 200, response.text)
        for row in response.json()["sessions"]:
            with self.subTest(row=row["id"]):
                self.assertEqual(set(row), COLUMNS)
        self.assertNotIn("data:image", response.text)
        self.assertNotIn("base64", response.text)

    async def test_the_admin_listing_is_for_administrators_only(self):
        unsigned = await self.api.get(ADMIN_ROUTE)
        self.assertEqual(unsigned.status_code, 401, unsigned.text)

        self.api.cookies.clear()
        await self.sign_in(self.other_username)          # the viewer account
        refused = await self.api.get(ADMIN_ROUTE)
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertNotIn("sessions", refused.text)

    async def test_the_admin_listing_refuses_an_agent_token(self):
        """A desktop or agent token is not a console session, however live it is."""
        self.api.cookies.clear()
        refused = await self.api.get(ADMIN_ROUTE, headers=self.bearer(AGENT_TOKEN))
        self.assertEqual(refused.status_code, 401, refused.text)

        refused = await self.api.get(ADMIN_ROUTE, headers=self.bearer(self.full["token"]))
        self.assertEqual(refused.status_code, 401, refused.text)
        self.assertNotIn("sessions", refused.text)

    # -- The agent's listing ----------------------------------------------------------------

    async def test_a_full_agent_token_reads_every_session(self):
        response = await self.api.get(AGENT_ROUTE, headers=self.bearer(AGENT_TOKEN))

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["access"], {"scope": "full", "person": None})
        self.assertEqual([row["id"] for row in body["sessions"]],
                         [str(self.newest), str(self.open), str(self.old)])
        for row in body["sessions"]:
            with self.subTest(row=row["id"]):
                self.assertEqual(set(row), COLUMNS)
        self.assertNotIn("data:image", response.text)

    async def test_a_limited_agent_token_reads_only_its_own_person(self):
        response = await self.api.get(AGENT_ROUTE, headers=self.bearer(self.limited["token"]))

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["access"], {"scope": "limited", "person": self.other_person})
        self.assertEqual([row["id"] for row in body["sessions"]], [str(self.newest)])
        self.assertEqual({row["person_key"] for row in body["sessions"]}, {self.other_person})

    async def test_the_agent_listing_needs_a_bearer_token(self):
        refused = await self.api.get(AGENT_ROUTE)
        self.assertEqual(refused.status_code, 401, refused.text)
        self.assertEqual(refused.headers.get("www-authenticate"), "Bearer")

        # A console session is the other kind of credential, and is refused here as well.
        await self.sign_in(self.username)
        refused = await self.api.get(AGENT_ROUTE)
        self.assertEqual(refused.status_code, 401, refused.text)
        self.assertNotIn("sessions", refused.text)

    # -- The page both listings read --------------------------------------------------------

    async def test_a_page_is_bounded_in_both_listings(self):
        await self.sign_in(self.username)
        one = await self.api.get(ADMIN_ROUTE, params={"limit": 1})
        self.assertEqual([row["id"] for row in one.json()["sessions"]], [str(self.newest)])

        agent_one = await self.api.get(AGENT_ROUTE, params={"limit": 1},
                                       headers=self.bearer(AGENT_TOKEN))
        self.assertEqual([row["id"] for row in agent_one.json()["sessions"]], [str(self.newest)])

        self.assertEqual((await self.api.get(ADMIN_ROUTE, params={"limit": 0})).status_code, 422)
        self.assertEqual((await self.api.get(ADMIN_ROUTE, params={"limit": 201})).status_code, 422)


if __name__ == "__main__":
    unittest.main()
