"""S-04: the phone's `/admin/api/desktop/remote` socket and `GET /admin/api/desktop/live`.

A real application with the desktop router, Starlette's `TestClient`, and the disposable
database for the session cookie, the person link, the desktop token and the settings row
(the same pattern as `test_desktop_ws.py`).
"""

import asyncio
import json
import os
import secrets
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from biflok import api_tokens, auth, db
from biflok.desktop import api as desktop_api
from biflok.desktop import sessions
from biflok.desktop import settings as desktop_settings

PHONE = "/admin/api/desktop/remote"
SCREEN = {"width": 1920, "height": 1080, "letterbox": {"x": 0, "y": 0, "w": 1280, "h": 720}}


def engine() -> AsyncEngine:
    return create_async_engine(db.database_url(), poolclass=NullPool, hide_parameters=True)


def desktop_hello(remote: bool = True) -> dict:
    caps = ["click", "type", "remote"] if remote else ["click"]
    return {"type": "hello", "client": "biflok-desktop-bee", "version": "0.1.0", "protocol": 1,
            "platform": "kde-wayland", "screen": SCREEN, "capabilities": caps}


PHONE_HELLO = {"type": "hello", "client": "biflok-android", "version": "0.1.0", "protocol": 1}


@unittest.skipUnless(os.getenv("POSTGRES_DB") == "biflok_tool_test",
                     "requires the disposable test database")
class PhoneSocketTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid4().hex[:8]
        self.person = f"phone-{suffix}"
        self.other = f"phone-other-{suffix}"
        self.username = f"phone-{suffix}"
        self.admin = f"phone-admin-{suffix}"
        self.unlinked = f"phone-unlinked-{suffix}"
        self.engine = engine()
        self.tokens: list[int] = []
        self.cookies: dict[str, str] = {}
        self.saved_settings = None
        self.addCleanup(self.run_db, self.drop_fixtures())
        handlers = sessions.HANDLERS
        installed = (handlers.turn, handlers.observe, handlers.summarize)
        self.addCleanup(lambda: setattr(handlers, "turn", installed[0]) or setattr(
            handlers, "observe", installed[1]) or setattr(handlers, "summarize", installed[2]))
        handlers.turn = handlers.observe = handlers.summarize = None
        self.run_db(self.create_fixtures())
        self.app = FastAPI()
        self.app.state.db = engine()
        # session_user renews a cookie near its end, which reads `secure_cookie`.
        self.app.state.settings = SimpleNamespace(secure_cookie=False)
        self.app.include_router(desktop_api.router)
        self.client = self.enterContext(TestClient(self.app))

    def run_db(self, coroutine):
        return asyncio.run(coroutine)

    async def create_fixtures(self):
        async with self.engine.begin() as connection:
            self.saved_settings = await connection.scalar(
                text("SELECT value FROM settings WHERE key = 'desktop'"))
            for key in (self.person, self.other):
                await connection.execute(text(
                    "INSERT INTO people (key, display_name, kind) VALUES (:key, 'Phone person', 'adult')"
                ), {"key": key})
            for username, role, person in ((self.username, "viewer", self.person),
                                           (self.admin, "admin", self.other),
                                           (self.unlinked, "viewer", None)):
                await connection.execute(text("""
                    INSERT INTO local_users (username, role, password_hash)
                    VALUES (:username, :role, 'not-a-real-hash')
                """), {"username": username, "role": role})
                if person:
                    await connection.execute(text("""
                        INSERT INTO person_identities (person_key, kind, value, trust)
                        VALUES (:person, 'console_user', :username, 'verified')
                    """), {"person": person, "username": username})
                token = secrets.token_urlsafe(32)
                await connection.execute(text("""
                    INSERT INTO admin_sessions (token_hash, username, expires_at)
                    VALUES (:hash, :username, now() + interval '1 hour')
                """), {"hash": auth.digest(token), "username": username})
                self.cookies[username] = token
        await self.set_settings(remote_enabled=True)
        # A limited token lives while its creator is linked to the same person.
        for name, person, creator in (("token", self.person, self.username),
                                      ("other_token", self.other, self.admin)):
            created = await api_tokens.create(self.engine, name=f"Phone {name}",
                                              created_by=creator, scope="limited",
                                              person_key=person, can_desktop=True)
            self.tokens.append(created["id"])
            setattr(self, name, created["token"])

    async def set_settings(self, **values):
        current = desktop_settings.from_value(self.saved_settings).model_dump()
        current.update(values)
        await desktop_settings.save(self.engine, "phone-test",
                                    desktop_settings.DesktopSettings.model_validate(current))

    async def drop_fixtures(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM desktop_sessions WHERE token_id = ANY(:ids)"),
                                     {"ids": self.tokens})
            await connection.execute(text("DELETE FROM api_token_audit WHERE token_id = ANY(:ids)"),
                                     {"ids": self.tokens})
            await connection.execute(text("DELETE FROM api_tokens WHERE id = ANY(:ids)"),
                                     {"ids": self.tokens})
            users = [self.username, self.admin, self.unlinked]
            await connection.execute(text("DELETE FROM admin_sessions WHERE username = ANY(:u)"),
                                     {"u": users})
            await connection.execute(text("DELETE FROM person_identities WHERE value = ANY(:u)"),
                                     {"u": users})
            await connection.execute(text("DELETE FROM local_users WHERE username = ANY(:u)"),
                                     {"u": users})
            await connection.execute(text("DELETE FROM people WHERE key = ANY(:k)"),
                                     {"k": [self.person, self.other]})
            if self.saved_settings is None:
                await connection.execute(text("DELETE FROM settings WHERE key = 'desktop'"))
            else:
                await connection.execute(text(
                    "UPDATE settings SET value = CAST(:v AS jsonb) WHERE key = 'desktop'"),
                    {"v": json.dumps(self.saved_settings)})
        await self.engine.dispose()

    # -- Helpers ---------------------------------------------------------------------------

    def phone(self, username=None):
        username = username or self.username
        self.client.cookies.set(auth.COOKIE, self.cookies[username], path="/admin/api")
        socket = self.client.websocket_connect(PHONE)
        self.client.cookies.clear()
        return socket

    def open_phone(self, stack_socket):
        stack_socket.send_json(PHONE_HELLO)
        welcome = stack_socket.receive_json()
        sessions_message = stack_socket.receive_json()
        return welcome, sessions_message

    def desktop(self, token=None, remote=True, allowed=True):
        socket = self.client.websocket_connect(
            "/v1/desktop", headers={"Authorization": f"Bearer {token or self.token}"})
        return socket, remote, allowed

    def start_desktop(self, socket, remote=True, allowed=True):
        socket.send_json(desktop_hello(remote))
        welcome = socket.receive_json()
        assert welcome["type"] == "welcome", welcome
        if allowed is not None:
            socket.send_json({"type": "remote.state", "allowed": allowed, "mode": "idle"})
        return welcome["session"]

    def receive_until(self, socket, kind, limit=20):
        for _ in range(limit):
            message = socket.receive_json()
            if message["type"] == kind:
                return message
        raise AssertionError(f"no {kind}")

    def closed_with(self, socket_context) -> int:
        with self.assertRaises(WebSocketDisconnect) as raised, socket_context as socket:
                socket.send_json(PHONE_HELLO)
                socket.receive_json()
                socket.receive_json()
        return raised.exception.code

    # -- Tests -----------------------------------------------------------------------------

    def test_no_cookie_closes_4401(self):
        with (self.assertRaises(WebSocketDisconnect) as raised,
              self.client.websocket_connect(PHONE) as socket):
                socket.receive_json()
        self.assertEqual(raised.exception.code, 4401)

    def test_an_account_without_a_person_closes_4403(self):
        self.assertEqual(self.closed_with(self.phone(self.unlinked)), 4403)

    def test_disabled_closes_4423(self):
        self.run_db(self.set_settings(remote_enabled=False))
        with self.assertRaises(WebSocketDisconnect) as raised, self.phone() as socket:
                self.assertEqual(socket.receive_json()["code"], "disabled")
                socket.receive_json()
        self.assertEqual(raised.exception.code, 4423)

    def test_a_fourth_phone_socket_closes_1013(self):
        with self.phone() as one, self.phone() as two, self.phone() as three:
            for socket in (one, two, three):
                self.open_phone(socket)
            self.assertEqual(self.closed_with(self.phone()), 1013)

    def test_hello_gets_welcome_and_the_live_sessions(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            with self.phone() as phone:
                welcome, listing = self.open_phone(phone)
                self.assertEqual(welcome, {"type": "welcome", "person": self.person,
                                           "role": "viewer", "remote_enabled": True})
                self.assertEqual(listing["type"], "sessions")
                mine = [item for item in listing["items"] if item["id"] == session]
                self.assertTrue(mine and mine[0]["controllable"])

    def test_attach_to_another_persons_session_is_not_controllable_even_for_an_admin(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            with self.phone(self.admin) as phone:
                _, listing = self.open_phone(phone)
                item = next(i for i in listing["items"] if i["id"] == session)
                self.assertFalse(item["controllable"])
                self.assertIsNone(item["active_app"])
                phone.send_json({"type": "attach", "session": session})
                self.assertEqual(self.receive_until(phone, "error")["code"], "not_controllable")

    def test_a_phone_turn_reaches_the_pc_as_remote_turn_and_a_second_is_busy(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            with self.phone() as phone:
                self.open_phone(phone)
                phone.send_json({"type": "attach", "session": session})
                attached = self.receive_until(phone, "attached")
                self.assertEqual(attached["session"], session)
                self.assertEqual(self.receive_until(pc, "remote.attached")["phones"], 1)
                phone.send_json({"type": "turn", "id": "p1", "text": "What is two plus two?"})
                turn = self.receive_until(pc, "remote.turn")
                self.assertEqual((turn["id"], turn["allow_actions"]), ("p1", False))
                phone.send_json({"type": "turn", "id": "p2", "text": "And three?"})
                self.assertEqual(self.receive_until(phone, "error")["code"], "busy")
                phone.send_json({"type": "cancel", "re": "p1"})
                self.assertEqual(self.receive_until(pc, "remote.cancel")["re"], "p1")
        rows = self.run_db(self.audits())
        self.assertIn("desktop.remote.turn", [row["action"] for row in rows])
        self.assertNotIn("two plus two", json.dumps([dict(row["args"]) for row in rows]))

    def test_a_pc_that_does_not_allow_its_phone_refuses_turns(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc, allowed=False)
            with self.phone() as phone:
                self.open_phone(phone)
                phone.send_json({"type": "attach", "session": session})
                self.receive_until(phone, "attached")
                phone.send_json({"type": "turn", "id": "p1", "text": "hi"})
                self.assertEqual(self.receive_until(phone, "error")["code"], "not_controllable")

    def test_turn_before_attach_is_not_attached_and_bad_json_is_bad_request(self):
        with self.phone() as phone:
            self.open_phone(phone)
            phone.send_json({"type": "turn", "id": "p1", "text": "hi"})
            self.assertEqual(self.receive_until(phone, "error")["code"], "not_attached")
            phone.send_json({"type": "turn", "id": "p1"})
            self.assertEqual(self.receive_until(phone, "error")["code"], "bad_request")
            phone.send_json({"type": "ping"})
            self.assertEqual(self.receive_until(phone, "pong")["type"], "pong")

    def test_snapshots_are_rate_limited_and_the_answer_reaches_the_phone(self):
        fixture = Path(__file__).resolve().parents[2] / "desktop" / "protocol-fixtures" / "valid"
        frame = json.loads((fixture / "turn.start.json").read_text(encoding="utf-8"))["frame"]
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            with self.phone() as phone:
                self.open_phone(phone)
                phone.send_json({"type": "attach", "session": session})
                self.receive_until(phone, "attached")
                phone.send_json({"type": "snapshot", "id": "s1"})
                self.assertEqual(self.receive_until(pc, "remote.snapshot")["id"], "s1")
                phone.send_json({"type": "snapshot", "id": "s2"})
                limited = self.receive_until(phone, "error")
                self.assertEqual(limited["code"], "rate_limited")
                self.assertGreater(limited["retry_after"], 0)
                pc.send_json({"type": "snapshot.result", "re": "s1", "frame": frame})
                got = self.receive_until(phone, "frame")
                self.assertEqual((got["re"], got["data"]), ("s1", frame))

    def test_the_live_list_is_visible_per_person(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            for username, expected in ((self.username, True), (self.admin, False)):
                self.client.cookies.set(auth.COOKIE, self.cookies[username], path="/admin/api")
                response = self.client.get("/admin/api/desktop/live")
                self.client.cookies.clear()
                self.assertEqual(response.status_code, 200)
                item = next(i for i in response.json()["items"] if i["id"] == session)
                self.assertIs(item["controllable"], expected)
            response = self.client.get("/admin/api/desktop/live")
            self.assertEqual(response.status_code, 401)

    async def audits(self):
        async with self.engine.connect() as connection:
            return (await connection.execute(text(
                "SELECT action, args FROM api_token_audit WHERE token_id = ANY(:ids)"),
                {"ids": self.tokens})).mappings().all()

    def test_cancel_still_reaches_the_pc_after_it_opted_out(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            with self.phone() as phone:
                self.open_phone(phone)
                phone.send_json({"type": "attach", "session": session})
                self.receive_until(phone, "attached")
                phone.send_json({"type": "turn", "id": "p1", "text": "What is two plus two?"})
                self.receive_until(pc, "remote.turn")
                pc.send_json({"type": "remote.state", "allowed": False, "mode": "asking"})
                self.receive_until(phone, "session.state")
                phone.send_json({"type": "cancel", "re": "p1"})
                self.assertEqual(self.receive_until(pc, "remote.cancel")["re"], "p1")

    def test_attach_is_refused_once_the_kill_switch_is_off(self):
        desktop, _, _ = self.desktop()
        with desktop as pc:
            session = self.start_desktop(pc)
            with self.phone() as phone:
                self.open_phone(phone)
                self.run_db(self.set_settings(remote_enabled=False))
                phone.send_json({"type": "attach", "session": session})
                self.assertEqual(self.receive_until(phone, "error")["code"], "disabled")

    def test_a_signed_out_phone_is_closed_at_its_next_check(self):
        from biflok.desktop import remote as desktop_remote

        original = desktop_remote.RECHECK_SECONDS
        desktop_remote.RECHECK_SECONDS = 0
        self.addCleanup(setattr, desktop_remote, "RECHECK_SECONDS", original)
        with self.assertRaises(WebSocketDisconnect) as raised, self.phone() as phone:
            self.open_phone(phone)
            self.run_db(self.sign_out())
            phone.send_json({"type": "ping"})
            for _ in range(5):
                phone.receive_json()
        self.assertEqual(raised.exception.code, 4401)

    async def sign_out(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("DELETE FROM admin_sessions WHERE username = :u"),
                                     {"u": self.username})

