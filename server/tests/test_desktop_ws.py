"""DB-07: the `/v1/desktop` WebSocket — auth, handshake, limits and the session row.

The socket is driven the way `tests/test_bridge.py` drives the bridge: a real application with
the Desktop router mounted and Starlette's `TestClient` on top. What the route reads and
writes — the token, the settings, the session row and its audits — lives in the disposable
database, so every test makes its own person, console account and tokens and removes them.

The test's own database work runs in `asyncio.run` loops over an engine on `NullPool`: the
application runs in the `TestClient`'s portal thread, and an asyncpg connection belongs to
the loop that made it, so nothing may be pooled between the two.
"""

import asyncio
import json
import os
import time
import unittest
from contextlib import ExitStack
from uuid import UUID, uuid4

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from biflok import api_tokens, db
from biflok.desktop import api as desktop_api
from biflok.desktop import protocol, sessions
from biflok.desktop import settings as desktop_settings

ROUTE = "/v1/desktop"
#: A 2×2 PNG, so an `action.result` carries a frame the protocol accepts.
FRAME = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAC0lE"
         "QVR4nGNgQAYAAA4AAamRc7EAAAAASUVORK5CYII=")


def engine() -> AsyncEngine:
    """A database engine that keeps nothing open between loops (see the module docstring)."""
    return create_async_engine(db.database_url(), poolclass=NullPool, hide_parameters=True)


def hello(**overrides) -> dict:
    """The `hello` 02-protocol.md shows, with any field overridden."""
    message = {
        "type": "hello",
        "client": "biflok-desktop-bee",
        "version": "0.1.0",
        "protocol": 1,
        "platform": "kde-wayland",
        "screen": {"width": 2560, "height": 1440,
                   "letterbox": {"x": 0, "y": 0, "w": 1280, "h": 720}},
        "capabilities": ["click", "type", "key", "scroll", "drag"],
    }
    message.update(overrides)
    return message


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test",
                     "requires the disposable test database")
class DesktopSocketTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid4().hex[:8]
        self.person = f"desktop-ws-{suffix}"
        self.username = f"desktop-ws-{suffix}"
        self.engine = engine()
        self.app_engine = engine()
        self.tokens: list[int] = []
        self.bee_created = False
        self.addCleanup(self.remove_rows)
        # The handlers are process-wide: an earlier test in this run may have built the real
        # application, which installs the turn loop and the observer. A socket test starts
        # from the bare seam that DB-07 shipped, and puts back whatever it found.
        self.handlers = sessions.HANDLERS
        self.installed = (sessions.HANDLERS.turn, sessions.HANDLERS.observe,
                          sessions.HANDLERS.summarize)
        self.addCleanup(self.restore_handlers)
        sessions.HANDLERS.turn = None
        sessions.HANDLERS.observe = None
        sessions.HANDLERS.summarize = None
        self.run_db(self.create_fixtures())
        self.app = FastAPI()
        self.app.state.db = self.app_engine
        self.app.include_router(desktop_api.router)
        self.client = self.enterContext(TestClient(self.app))

    # -- Fixtures --------------------------------------------------------------------------

    def restore_handlers(self) -> None:
        """Put the handlers this test found back."""
        (self.handlers.turn, self.handlers.observe,
         self.handlers.summarize) = self.installed

    def run_db(self, coroutine):
        """Run one piece of the test's own database work in its own loop."""
        return asyncio.run(coroutine)

    async def create_fixtures(self):
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO people (key, display_name, kind) VALUES (:person, 'Desktop socket', 'adult')"
            ), {"person": self.person})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person, 'console_user', :username, 'verified')
            """), {"person": self.person, "username": self.username})
            # A full token is only live while its creator is an administrator, which is how
            # the route meets a `full` token that has nobody to act as.
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES (:username, 'admin', 'not-a-real-hash')
            """), {"username": self.username})
        wanted = {
            "token": {"scope": "limited", "person_key": self.person, "can_desktop": True},
            "plain": {"scope": "limited", "person_key": self.person},
            "revoked": {"scope": "limited", "person_key": self.person, "can_desktop": True},
            "full": {"scope": "full", "person_key": None, "can_desktop": True},
        }
        for name, options in wanted.items():
            created = await api_tokens.create(self.engine, name=f"Desktop {name}",
                                              created_by=self.username, **options)
            self.tokens.append(created["id"])
            setattr(self, name, created["token"])
            setattr(self, f"{name}_id", created["id"])
        await api_tokens.revoke(self.engine, self.revoked_id, username=self.username, is_admin=True)

    async def drop_fixtures(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM desktop_sessions WHERE token_id = ANY(:ids)"),
                                     {"ids": self.tokens})
            await connection.execute(text("DELETE FROM api_token_audit WHERE token_id = ANY(:ids)"),
                                     {"ids": self.tokens})
            await connection.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"),
                                     {"ids": self.tokens})
            await connection.execute(
                text("DELETE FROM person_identities WHERE person_key = :person"),
                {"person": self.person})
            await connection.execute(text("DELETE FROM people WHERE key = :person"),
                                     {"person": self.person})
            await connection.execute(text("DELETE FROM local_users WHERE username = :username"),
                                     {"username": self.username})
            if self.bee_created:
                # Only the row this test made; DB-06's seeded bee has a `seeded_from` and stays.
                await connection.execute(text(
                    "DELETE FROM bees WHERE id = 'desktop' AND seeded_from IS NULL"))

    def remove_rows(self):
        self.run_db(self.drop_fixtures())

    # -- Driving a socket ------------------------------------------------------------------

    def headers(self, token: str | None) -> dict[str, str]:
        return {"authorization": f"Bearer {token}"} if token else {}

    def connect(self, token: str | None = None, client: TestClient | None = None):
        """One connected socket, closed with the test; the caller sends its own `hello`."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        return stack.enter_context(
            (client or self.client).websocket_connect(ROUTE, headers=self.headers(token or self.token)))

    def greeted(self, token: str | None = None, client: TestClient | None = None) -> tuple:
        """A socket whose `hello` was answered, and the `welcome` it got."""
        socket = self.connect(token, client)
        socket.send_json(hello())
        welcome = socket.receive_json()
        self.assertEqual(welcome["type"], "welcome", welcome)
        return socket, welcome

    def client_with(self, **limits) -> TestClient:
        """A second application whose limits a test sets; the registry is what carries them."""
        app = FastAPI()
        app.state.db = self.app_engine
        app.state.desktop_sockets = desktop_api.DesktopSockets(**limits)
        app.include_router(desktop_api.router)
        return self.enterContext(TestClient(app))

    def close_code(self, headers: dict[str, str]) -> int:
        """The code the server closes an ungreeted socket with."""
        with self.assertRaises(WebSocketDisconnect) as closed:
            with self.client.websocket_connect(ROUTE, headers=headers):
                pass
        return closed.exception.code

    # -- Reading what the route wrote ------------------------------------------------------

    async def _rows(self) -> list[dict]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text("""
                SELECT id, token_id, person_key, started_at, ended_at, client_version, platform,
                       turns, actions, observations, declined, end_reason
                FROM desktop_sessions WHERE token_id = ANY(:ids) ORDER BY started_at, id
            """), {"ids": self.tokens})
            return [dict(row) for row in result.mappings()]

    def rows(self) -> list[dict]:
        return self.run_db(self._rows())

    def closed_row(self, session_id: str, timeout: float = 15.0) -> dict:
        """The session's row once it has been closed, or a failure saying it never was.

        The application writes the end of a session in its own loop as the socket goes, so a
        test that has just closed a socket waits for that write instead of assuming it.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for row in self.rows():
                if str(row["id"]) == session_id and row["ended_at"] is not None:
                    return row
            time.sleep(0.05)
        self.fail(f"the session {session_id} was not closed within {timeout} s")

    async def _audits(self) -> list[dict]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text("""
                SELECT action, args, ok, result_summary FROM api_token_audit
                WHERE token_id = ANY(:ids) ORDER BY id
            """), {"ids": self.tokens})
            return [dict(row) for row in result.mappings()]

    def audits(self) -> list[dict]:
        return self.run_db(self._audits())

    def wait_for_slots(self, expected: int, timeout: float = 15.0) -> None:
        """Wait until the token holds `expected` sockets, as the server counts them."""
        registry = getattr(self.app.state, "desktop_sockets", None)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            held = registry.count(self.token_id) if registry is not None else 0
            if held == expected:
                return
            time.sleep(0.05)
        self.fail(f"the token did not go back to {expected} open socket(s)")

    # -- Authentication (02: the token, `can_desktop`, and a person) -----------------------

    def test_every_way_a_token_can_be_refused_closes_with_1008(self):
        cases = {
            "no Authorization header": {},
            "not a bearer scheme": {"authorization": f"Basic {self.token}"},
            "an unknown token": {"authorization": f"Bearer rtn_{'n' * 32}"},
            "a revoked token": self.headers(self.revoked),
            "a token without can_desktop": self.headers(self.plain),
            "a full token with nobody to act as": self.headers(self.full),
        }
        for label, headers in cases.items():
            with self.subTest(label):
                self.assertEqual(self.close_code(headers), 1008)
        # A refused socket leaves nothing behind: no session row and no audit row.
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.audits(), [])

    def test_a_closed_socket_gives_its_slot_back(self):
        socket, _welcome = self.greeted()
        self.wait_for_slots(1)
        # A refused socket never held one, so a token that cannot connect is capped at none.
        self.assertEqual(self.close_code(self.headers(self.plain)), 1008)
        self.wait_for_slots(1)
        socket.close(1000)
        self.wait_for_slots(0)

    # -- The handshake (02: `hello`, `welcome`, versioning) --------------------------------

    def test_an_unknown_protocol_major_is_refused_with_the_protocol_error(self):
        for version in (2, 0):
            with self.subTest(protocol=version):
                socket = self.connect()
                socket.send_json(hello(protocol=version))
                message = socket.receive_json()
                self.assertEqual((message["type"], message["code"]), ("error", "protocol"))
                with self.assertRaises(WebSocketDisconnect) as closed:
                    socket.receive_json()
                self.assertEqual(closed.exception.code, 1002)
        self.assertEqual(self.rows(), [])

    def test_hello_is_required_before_any_other_message(self):
        for first in ({"type": "ping"}, "this is not json"):
            with self.subTest(first=first):
                socket = self.connect()
                socket.send_text(first if isinstance(first, str) else json.dumps(first))
                message = socket.receive_json()
                self.assertEqual((message["type"], message["code"]), ("error", "protocol"))
                with self.assertRaises(WebSocketDisconnect) as closed:
                    socket.receive_json()
                self.assertEqual(closed.exception.code, 1002)
        with self.subTest("a binary frame"):
            socket = self.connect()
            socket.send_bytes(json.dumps(hello()).encode())
            self.assertEqual(socket.receive_json()["code"], "protocol")
            with self.assertRaises(WebSocketDisconnect) as closed:
                socket.receive_json()
            self.assertEqual(closed.exception.code, 1002)

    def test_a_second_hello_is_a_protocol_error(self):
        socket, welcome = self.greeted()
        socket.send_json(hello())
        self.assertEqual(socket.receive_json()["code"], "protocol")
        with self.assertRaises(WebSocketDisconnect) as closed:
            socket.receive_json()
        self.assertEqual(closed.exception.code, 1002)
        self.assertEqual(self.closed_row(welcome["session"])["end_reason"],
                         sessions.END_PROTOCOL_ERROR)

    def test_the_welcome_carries_the_session_the_settings_and_the_bee(self):
        socket, welcome = self.greeted()
        UUID(welcome["session"])
        stored = self.run_db(desktop_settings.read(self.engine))
        self.assertEqual(welcome["settings"], {
            "max_steps": stored.max_steps,
            "observe_min_seconds": stored.observe_min_seconds,
            "confirm_tools": stored.confirm_tools,
        })
        self.assertEqual(welcome["bee"]["id"], "desktop")
        self.assertIn("name", welcome["bee"])

    # -- Dispatch (02: ping, the size cap, the frame errors) -------------------------------

    def test_ping_is_answered_with_pong(self):
        socket, _welcome = self.greeted()
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})

    def test_a_message_over_two_mebibytes_closes_with_1009(self):
        socket, welcome = self.greeted()
        socket.send_text("x" * (protocol.MESSAGE_MAX_BYTES + 1))
        with self.assertRaises(WebSocketDisconnect) as closed:
            socket.receive_json()
        self.assertEqual(closed.exception.code, 1009)
        row = self.closed_row(welcome["session"])
        self.assertEqual(row["end_reason"], sessions.END_MESSAGE_TOO_BIG)

    def test_a_message_that_does_not_validate_is_answered_and_the_socket_stays(self):
        socket, _welcome = self.greeted()
        socket.send_json({"type": "turn.start", "id": "turn-1"})
        self.assertEqual(socket.receive_json()["code"], desktop_api.ERROR_MALFORMED)
        # A frame that is not an image is 02's own `bad_frame`, not a closed socket.
        socket.send_json({"type": "turn.start", "id": "turn-2", "text": "hi", "allow_actions": False,
                          "frame": "data:image/png;base64,bm90IGFuIGltYWdl"})
        self.assertEqual(socket.receive_json()["code"], protocol.ERROR_BAD_FRAME)
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})

    def test_two_sockets_per_token_and_a_third_is_refused(self):
        first = self.connect()
        first.send_json(hello())
        self.assertEqual(first.receive_json()["type"], "welcome")
        self.wait_for_slots(1)
        second = self.connect()
        second.send_json(hello())
        self.assertEqual(second.receive_json()["type"], "welcome")
        self.wait_for_slots(2)
        self.assertEqual(self.close_code(self.headers(self.token)), 1013)

    def test_a_silent_socket_is_closed_after_the_idle_timeout(self):
        client = self.client_with(idle_timeout=0.5)
        socket, welcome = self.greeted(client=client)
        with self.assertRaises(WebSocketDisconnect) as closed:
            socket.receive_json()
        self.assertEqual(closed.exception.code, 1000)
        row = self.closed_row(welcome["session"])
        self.assertEqual(row["end_reason"], sessions.END_CLIENT_TIMEOUT)

    # -- The session row and its audits ----------------------------------------------------

    def test_the_row_opens_with_the_client_and_closes_with_where_it_ended(self):
        socket, welcome = self.greeted()
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})
        opened = self.rows()
        self.assertEqual(len(opened), 1)
        row = opened[0]
        self.assertEqual(str(row["id"]), welcome["session"])
        self.assertEqual((row["token_id"], row["person_key"]), (self.token_id, self.person))
        self.assertEqual((row["client_version"], row["platform"]), ("0.1.0", "kde-wayland"))
        self.assertIsNone(row["ended_at"])
        socket.close(1000)
        closed = self.closed_row(welcome["session"])
        self.assertEqual(closed["end_reason"], sessions.END_NORMAL)
        self.assertIsNotNone(closed["started_at"])
        for counter in ("turns", "actions", "observations", "declined"):
            self.assertEqual(closed[counter], 0, counter)
        # The audits say the session opened and closed, and carry its id and nothing else.
        audits = self.audits()
        self.assertEqual([audit["action"] for audit in audits],
                         ["desktop.session.start", "desktop.session.end"])
        self.assertEqual([audit["ok"] for audit in audits], [True, True])
        for audit in audits:
            self.assertEqual(audit["args"], {"session": welcome["session"]})
            self.assertIsNone(audit["result_summary"])

    def test_a_socket_that_drops_closes_its_row_as_lost(self):
        socket, welcome = self.greeted()
        socket.close(1006)
        self.assertEqual(self.closed_row(welcome["session"])["end_reason"],
                         sessions.END_SOCKET_LOST)

    def test_a_plain_request_and_a_refused_token_never_echo_the_token(self):
        # Only the upgrade is a session: an ordinary request finds no route at all.
        for method in (self.client.get, self.client.post):
            response = method(ROUTE, headers=self.headers(self.token))
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(self.token, response.text)
        for token in (self.plain, f"rtn_{'n' * 32}"):
            with self.subTest(token=token[:12]):
                with self.assertLogs("biflok.desktop", level="WARNING") as logged:
                    self.assertEqual(self.close_code(self.headers(token)), 1008)
                self.assertTrue(logged.output)
                self.assertNotIn(token, "\n".join(logged.output))

    # -- The seams DB-08 fills -------------------------------------------------------------

    def test_a_turn_starts_through_the_installed_loop_and_its_counters_are_recorded(self):
        seen = []

        async def turn(session, message):
            seen.append(message.id)
            seen.append(await session.request_action(
                turn_id=message.id, action_id="action-1", tool="desktop.click",
                args={"x": 10, "y": 20}, why="Open the folder",
                needs_confirmation=True))

        sessions.HANDLERS.turn = turn
        self.addCleanup(setattr, sessions.HANDLERS, "turn", None)
        socket, welcome = self.greeted()

        socket.send_json({"type": "turn.start", "id": "turn-1", "text": "open Downloads",
                          "allow_actions": True})
        request = socket.receive_json()
        self.assertEqual((request["type"], request["id"], request["re"]),
                         ("action.request", "action-1", "turn-1"))
        self.assertEqual(request["tool"], "desktop.click")
        self.assertTrue(request["needs_confirmation"])
        self.assertEqual(request["why"], "Open the folder")

        # One turn in flight per session, even while it waits for the client.
        socket.send_json({"type": "turn.start", "id": "turn-2", "text": "again",
                          "allow_actions": False})
        self.assertEqual(socket.receive_json()["code"], protocol.ERROR_BUSY)

        socket.send_json({"type": "action.result", "re": "action-1", "ok": False,
                          "error": None, "frame": FRAME, "note": "user declined"})
        # The result reaches the waiting action, and the turn ends by itself.
        for _ in range(200):
            if len(seen) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(seen[0], "turn-1")
        self.assertEqual((seen[1].ok, seen[1].note), (False, "user declined"))

        socket.close(1000)
        row = self.closed_row(welcome["session"])
        self.assertEqual((row["turns"], row["actions"], row["declined"]), (1, 1, 1))
        self.assertEqual(row["end_reason"], sessions.END_NORMAL)

    def test_a_message_needing_a_handler_says_so_when_none_is_installed(self):
        socket, welcome = self.greeted()
        socket.send_json({"type": "turn.start", "id": "turn-1", "text": "hello",
                          "allow_actions": False})
        answer = socket.receive_json()
        self.assertEqual((answer["code"], answer["re"]),
                         (desktop_api.ERROR_UNSUPPORTED, "turn-1"))
        socket.send_json({"type": "observe", "id": "observe-1", "frame": FRAME})
        self.assertEqual(socket.receive_json()["code"], desktop_api.ERROR_UNSUPPORTED)
        socket.send_json({"type": "summarize", "id": "summarize-1", "notes": []})
        self.assertEqual(socket.receive_json()["code"], desktop_api.ERROR_UNSUPPORTED)
        # Nothing was started, so the session is still usable and counted as it began.
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})
        socket.close(1000)
        row = self.closed_row(welcome["session"])
        self.assertEqual((row["turns"], row["observations"]), (0, 0))

    def test_a_turn_cancel_flags_the_turn_in_flight(self):
        cancelled = asyncio.Event()
        flags = []

        async def turn(session, message):
            flags.append(session.cancelled(message.id))
            while not session.cancelled(message.id):
                await asyncio.sleep(0.01)
            flags.append(session.cancelled(message.id))
            flags.append(session.cancelled("some-other-turn"))
            cancelled.set()

        sessions.HANDLERS.turn = turn
        self.addCleanup(setattr, sessions.HANDLERS, "turn", None)
        socket, welcome = self.greeted()
        socket.send_json({"type": "turn.start", "id": "turn-1", "text": "stop me",
                          "allow_actions": False})
        socket.send_json({"type": "turn.cancel", "re": "turn-1"})
        socket.send_json({"type": "ping"})
        self.assertEqual(socket.receive_json(), {"type": "pong"})
        for _ in range(200):
            if len(flags) == 3:
                break
            time.sleep(0.01)
        self.assertEqual(flags, [False, True, False])
        socket.close(1000)
        self.closed_row(welcome["session"])

    # -- The bee the welcome names ---------------------------------------------------------

    def test_the_welcome_takes_the_bee_from_its_hive_row(self):
        created = self.ensure_bee_row()
        row = self.bee_row()
        _socket, welcome = self.greeted()
        self.assertEqual(welcome["bee"]["id"], "desktop")
        self.assertEqual(welcome["bee"]["name"], row["name"])
        self.assertEqual(welcome["bee"]["avatar_url"],
                         f"/avatars/bees/{row['avatar']}.webp" if row["avatar"] else None)
        if created:
            self.assertEqual(welcome["bee"], {"id": "desktop", "name": "Desktop",
                                              "avatar_url": "/avatars/bees/worker.webp"})

    def test_a_session_without_a_seeded_bee_still_names_one(self):
        # The fallback DB-06's seed makes unnecessary, and a fresh deployment needs.
        self.assertEqual(desktop_api.bee_info(None),
                         protocol.BeeInfo(id="desktop", name="Desktop", avatar_url=None))
        self.assertEqual(desktop_api.bee_info({"name": "", "avatar": None}),
                         protocol.BeeInfo(id="desktop", name="Desktop", avatar_url=None))

    def test_an_avatar_slug_becomes_the_console_portrait_path(self):
        self.assertEqual(desktop_api.bee_info({"name": "Desk Bee", "avatar": "worker"}),
                         protocol.BeeInfo(id="desktop", name="Desk Bee",
                                          avatar_url="/avatars/bees/worker.webp"))
        self.assertEqual(desktop_api._avatar_url("worker"), "/avatars/bees/worker.webp")
        self.assertIsNone(desktop_api._avatar_url(None))
        self.assertIsNone(desktop_api._avatar_url(""))

    async def _bee_row(self) -> dict | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(
                text("SELECT id, name, avatar FROM bees WHERE id = 'desktop'"))).mappings().first()
            return dict(row) if row else None

    def bee_row(self) -> dict | None:
        return self.run_db(self._bee_row())

    async def _ensure_bee_row(self) -> bool:
        """Seed a bee row only if DB-06's seed has not run here yet; True when it made one."""
        async with self.engine.begin() as connection:
            inserted = await connection.scalar(text("""
                INSERT INTO bees (id, name, role, description, avatar)
                VALUES ('desktop', 'Desktop', 'worker', 'The Desktop bee', 'worker')
                ON CONFLICT (id) DO NOTHING RETURNING id
            """))
        self.bee_created = inserted is not None
        return self.bee_created

    def ensure_bee_row(self) -> bool:
        return self.run_db(self._ensure_bee_row())

    # -- The kill switch (03 §3.1) ---------------------------------------------------------

    def test_the_kill_switch_refuses_a_session_and_keeps_the_stored_section(self):
        self.remove_section_afterwards()
        self.set_enabled(False)
        socket = self.connect()
        socket.send_json(hello())
        self.assertEqual(socket.receive_json()["code"], desktop_api.ERROR_DISABLED)
        with self.assertRaises(WebSocketDisconnect) as closed:
            socket.receive_json()
        self.assertEqual(closed.exception.code, 1008)
        self.assertEqual(self.rows(), [])

    def remove_section_afterwards(self) -> None:
        """Restore whatever the `desktop` settings row held before the test changed it."""
        previous = self.stored_section()

        def restore() -> None:
            self.put_section(previous)

        self.addCleanup(restore)

    async def _stored_section(self):
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT value, updated_by FROM settings WHERE key = 'desktop'"))).mappings().first()
            return dict(row) if row else None

    def stored_section(self) -> dict | None:
        return self.run_db(self._stored_section())

    async def _put_section(self, section: dict | None) -> None:
        async with self.engine.begin() as connection:
            if section is None:
                await connection.execute(text("DELETE FROM settings WHERE key = 'desktop'"))
            else:
                await connection.execute(text("""
                    UPDATE settings SET value = CAST(:value AS jsonb), updated_by = :author
                    WHERE key = 'desktop'
                """), {"value": json.dumps(section["value"]), "author": section["updated_by"]})

    def put_section(self, value) -> None:
        self.run_db(self._put_section(value))

    async def _set_enabled(self, enabled: bool) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO settings (key, value, updated_by)
                VALUES ('desktop', CAST(:value AS jsonb), 'desktop-ws')
                ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by
            """), {"value": json.dumps({"enabled": enabled})})

    def set_enabled(self, enabled: bool) -> None:
        self.run_db(self._set_enabled(enabled))


if __name__ == "__main__":  # pragma: no cover - a single file is run through pytest
    unittest.main()
