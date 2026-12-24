"""Bees on Matrix: accounts, hellos, direct chats and the messages they start.

The homeserver is a fake behind ``httpx.MockTransport`` and every model turn is patched, so
nothing here reaches a real Matrix server, Home Assistant or a model.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi import FastAPI
import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text

from biflok import bee_matrix, matrix_bot, notify
from biflok.hive import bee_console, messages as hive_messages, runner
from biflok.settings_store import SecretBox

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database, hive_db, make_bee, make_person, requires_database, run,
)

SERVER = "matrix.test"
BOX = SecretBox(Fernet.generate_key().decode())
LIBRARY = Path(__file__).resolve().parents[2] / "web" / "src" / "ui" / "avatar-library.ts"


class Homeserver:
    """Just enough Synapse for an application service."""

    def __init__(self) -> None:
        self.token = None
        self.users: set[str] = set()
        self.profiles: dict[str, dict] = {}
        self.rooms: dict[str, set[str]] = {}
        self.invited: dict[str, set[str]] = {}
        self.encrypted: set[str] = set()
        self.sent: list[dict] = []
        self.left: list[tuple[str, str]] = []
        self.refuse = False
        self.lose_sends = 0

    def said(self, room=None):
        return [item["body"] for item in self.sent if room in (None, item["room"])]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        me = request.url.params.get("user_id")
        body = {}
        if request.headers.get("content-type", "").startswith("application/json") and request.content:
            body = json.loads(request.content)
        if self.refuse or request.headers["authorization"] != f"Bearer {self.token}":
            return httpx.Response(401, json={"errcode": "M_UNKNOWN_TOKEN"})
        if path.endswith("/whoami"):
            return httpx.Response(200, json={"user_id": f"@biflok-bees:{SERVER}"})
        if path.endswith("/v3/register"):
            user = f"@{body['username']}:{SERVER}"
            assert body["type"] == "m.login.application_service"
            if user in self.users:
                return httpx.Response(400, json={"errcode": "M_USER_IN_USE"})
            self.users.add(user)
            return httpx.Response(200, json={"user_id": user})
        assert me in self.users, f"{me} acts without an account"
        if "/profile/" in path:
            self.profiles.setdefault(me, {}).update(body)
            return httpx.Response(200, json={})
        if path.endswith("/upload"):
            return httpx.Response(200, json={"content_uri": f"mxc://{SERVER}/{request.url.params['filename']}"})
        if path.endswith("/createRoom"):
            room = f"!{uuid4().hex}:{SERVER}"
            self.rooms[room], self.invited[room] = {me}, set(body["invite"])
            return httpx.Response(200, json={"room_id": room})
        room = path.split("/rooms/")[1].split("/")[0]
        members = self.rooms.setdefault(room, set())
        if "/send/m.room.message/" in path:
            if self.lose_sends:
                self.lose_sends -= 1
                raise httpx.ConnectError("gone", request=request)
            if me not in members:
                return httpx.Response(403, json={"errcode": "M_FORBIDDEN"})
            txn = path.rsplit("/", 1)[1]
            old = next((item for item in self.sent if item["txn"] == txn), None)
            if old is None:
                old = {"room": room, "by": me, "body": body["body"], "txn": txn, "event": f"${uuid4().hex}"}
                self.sent.append(old)
            return httpx.Response(200, json={"event_id": old["event"]})
        if path.endswith("/join"):
            members.add(me)
            return httpx.Response(200, json={"room_id": room})
        if path.endswith("/leave"):
            members.discard(me)
            self.left.append((room, me))
            return httpx.Response(200, json={})
        if path.endswith("/joined_members"):
            return httpx.Response(200, json={"joined": {user: {} for user in members}})
        if path.endswith("/state/m.room.encryption"):
            return httpx.Response(200 if room in self.encrypted else 404, json={})
        if "/receipt/" in path or "/typing/" in path:
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected request {request.method} {path}")


class World:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.server = Homeserver()
        self.app = FastAPI()
        self.app.state.db, self.app.state.secret_box = engine, BOX
        self.transport = httpx.MockTransport(self.server)
        self.bees = self.app.state.bee_matrix = bee_matrix.BeeMatrix(self.app, transport=self.transport)
        self.app.include_router(bee_matrix.router)
        self.hs_token = None

    async def setup(self, *, greet=(), enabled=True):
        async with self.engine.begin() as connection:
            for table in ("bee_matrix_messages", "bee_matrix_rooms", "bee_matrix_accounts", "board_messages",
                          "board_conversation_members", "board_conversations"):
                await connection.execute(text(f"DELETE FROM {table}"))
            await connection.execute(text("DELETE FROM person_identities WHERE kind IN ('matrix', 'console_user')"))
            await connection.execute(text("DELETE FROM settings WHERE key IN ('matrix_bot', 'matrix_bees')"))
            await connection.execute(text("UPDATE bees SET enabled = false"))
        await matrix_bot.save_matrix_bot(
            self.engine, "admin", url="https://matrix.test", token=SecretStr("bot"), enabled=False, box=BOX,
            username=f"@bot:{SERVER}", user_id=f"@bot:{SERVER}",
        )
        made = json.loads(await bee_matrix.create_registration(
            self.engine, BOX, "admin", push_url="http://biflok.test:5992/"))
        self.server.token, self.hs_token = made["as_token"], made["hs_token"]
        if enabled:
            await bee_matrix.update(self.engine, BOX, "admin", enabled=True, greet=list(greet),
                                    transport=self.transport)
        return made

    async def person(self, *, admin=True, kind="adult"):
        key = await make_person(self.engine, kind=kind)
        mxid = f"@{key}:{SERVER}"
        async with self.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'matrix', :mxid, 'verified'), (:key, 'console_user', :key, 'verified')
            """), {"key": key, "mxid": mxid})
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role) VALUES (:key, 'x', :role)
            """), {"key": key, "role": "admin" if admin else "viewer"})
        return key, mxid

    async def step(self):
        """One loop pass, with every answer it started finished."""
        await self.bees.run_once()
        await asyncio.gather(*self.bees.answering.values())

    async def push(self, *events, token=None, txn=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://b") as client:
            return await client.put(
                f"/_matrix/app/v1/transactions/{txn or uuid4().hex}", json={"events": list(events)},
                headers={"Authorization": f"Bearer {token or self.hs_token}"})

    async def chat(self, bee, mxid, *, encrypted=False):
        """The person starts a direct chat with a bee."""
        room = f"!{uuid4().hex}:{SERVER}"
        self.server.rooms[room] = {mxid}
        if encrypted:
            self.server.encrypted.add(room)
        assert (await self.push(member(room, mxid, f"@bee_{bee}:{SERVER}", "invite"))).status_code == 200
        return room


def member(room, sender, target, membership):
    return {"type": "m.room.member", "room_id": room, "sender": sender, "state_key": target,
            "content": {"membership": membership}}


def message(room, sender, body, **extra):
    return {"type": "m.room.message", "room_id": room, "sender": sender, "event_id": f"${uuid4().hex}",
            "content": {"msgtype": "m.text", "body": body}, **extra}


def answering(reply="Hello yourself.", seen=None):
    async def turn(state, bee, turn, history, progress, *, note):
        if seen is not None:
            seen.append((bee["id"], turn, history, note))
        return reply, None
    return patch.object(bee_console, "chat_turn", turn)


@pytest.fixture
def world(hive_db):  # noqa: F811
    return World(hive_db)


def test_portraits_match_the_console():
    source = LIBRARY.read_text()
    ids = re.findall(r'\{ id: "(s\d-\d+)"', source)
    assert ids == sorted(ids), "the hashed pick relies on the library being in name order"
    pictures = sorted(path.stem for path in (LIBRARY.parents[2] / "public/avatars/bees").glob("*.webp"))
    assert pictures == ids
    defaults = source.split("DEFAULT_AVATARS", 1)[1].split("};", 1)[0]
    assert dict(re.findall(r'(\w+): "(s\d-\d+)"', defaults)) == bee_matrix.DEFAULT_AVATARS
    assert bee_matrix.avatar_for("coordinator", "s3-04", ids) == "s3-04"
    assert bee_matrix.avatar_for("coordinator", None, ids) == "s1-05"
    assert bee_matrix.avatar_for("technews", None, ids) in ids
    assert bee_matrix.avatar_for("technews", None, []) is None


@requires_database
def test_registration_reserves_only_bee_names(world):
    made = run(world.setup(enabled=False))
    names = made["namespaces"]["users"]
    assert [item["exclusive"] for item in names] == [True]
    assert re.fullmatch(names[0]["regex"], "@bee_home-assistant:matrix.test")
    assert not re.fullmatch(names[0]["regex"], "@ice:matrix.test")
    assert not re.fullmatch(names[0]["regex"], "@bee_x:matrixxtest")
    assert made["url"] == "http://biflok.test:5992"
    shown = json.dumps(run(bee_matrix.public(world.engine)), default=str)
    assert made["as_token"] not in shown and made["hs_token"] not in shown


@requires_database
def test_enabling_needs_a_homeserver_that_knows_the_file(world):
    run(world.setup(enabled=False))
    world.server.refuse = True
    with pytest.raises(bee_matrix.BridgeProblem, match="does not know the registration"):
        run(bee_matrix.update(world.engine, BOX, "admin", enabled=True, greet=[], transport=world.transport))
    assert run(bee_matrix.read(world.engine, BOX)).enabled is False


@requires_database
def test_a_new_bee_gets_an_account_and_says_hello_once(world):
    async def scenario():
        hugo, mxid = await world.person()
        other, _ = await world.person()
        await world.setup(greet=[hugo])
        async with world.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:a, 'matrix', :am, 'verified'), (:b, 'matrix', :bm, 'verified'),
                    (:a, 'console_user', :a, 'verified'), (:b, 'console_user', :b, 'verified')
            """), {"a": hugo, "am": mxid, "b": other, "bm": f"@{other}:{SERVER}"})
        bee = await make_bee(world.engine, tool_grants=[])
        off = await make_bee(world.engine, tool_grants=[], enabled=False)
        world.server.lose_sends = 1
        await world.step()
        assert len(world.server.rooms) == 1 and world.server.sent == []
        await world.step()
        assert len(world.server.rooms) == 1, "a hello that got lost uses the room it already opened"
        assert {f"@bee_{bee}:{SERVER}", f"@bee_{off}:{SERVER}"} <= world.server.users
        assert world.server.profiles[f"@bee_{bee}:{SERVER}"]["displayname"] == f"Bee {bee}"
        assert len(world.server.sent) == 1 and world.server.sent[0]["by"] == f"@bee_{bee}:{SERVER}"
        assert f"I'm Bee {bee}." in world.server.said()[0]
        assert list(world.server.invited.values()) == [{mxid}]
        await world.step()
        assert len(world.server.sent) == 1

        async with world.engine.begin() as connection:
            await connection.execute(text("UPDATE bees SET name = 'Renamed' WHERE id = :id"), {"id": bee})
        await world.step()
        assert world.server.profiles[f"@bee_{bee}:{SERVER}"]["displayname"] == "Renamed"

        owned = await make_bee(world.engine, tool_grants=[], owner_person=other)
        await world.step()
        assert {f"@{other}:{SERVER}"} in world.server.invited.values()
        shown = {item["id"]: item for item in (await bee_matrix.public(world.engine))["agents"]}
        assert shown[owned]["user_id"] == f"@bee_{owned}:{SERVER}" and shown[bee]["rooms"] == 1
    run(scenario())


async def _pair(world, **person):
    """A set-up bridge, one bee with an account and one linked person."""
    await world.setup()
    key, mxid = await world.person(**person)
    bee = await make_bee(world.engine, tool_grants=[])
    await world.step()
    return key, mxid, bee


@requires_database
def test_a_direct_message_is_answered_by_the_bee_itself(world):
    async def scenario():
        key, mxid, bee = await _pair(world)
        room = await world.chat(bee, mxid)
        assert f"@bee_{bee}:{SERVER}" in world.server.rooms[room]
        seen = []
        asked = message(room, mxid, "Who are you?")
        with answering("I'm a bee.", seen):
            await world.push(asked)
            await world.push(asked)  # The homeserver repeats what it thinks got lost.
            await world.step()
            await world.push(message(room, mxid, "And now?"))
            await world.step()
        assert world.server.said(room) == ["I'm a bee.", "I'm a bee."]
        assert {item["by"] for item in world.server.sent} == {f"@bee_{bee}:{SERVER}"}
        assert [item[0] for item in seen] == [bee, bee]
        _, turn, history, note = seen[1]
        assert turn._principal.person_key == key and turn._bee_console and turn._chat_channel
        assert [(item.role, item.content) for item in history] == [
            ("user", "Who are you?"), ("assistant", "I'm a bee.")]
        assert note == bee_matrix.MATRIX_NOTE
    run(scenario())


@requires_database
def test_strangers_and_people_without_access_reach_nobody(world):
    async def scenario():
        _, child, bee = await _pair(world, admin=False, kind="child")
        for sender in (f"@stranger:{SERVER}", child):
            room = await world.chat(bee, sender)
            assert (room, f"@bee_{bee}:{SERVER}") in world.server.left
            with answering():
                await world.push(message(room, sender, "Let me in"))
                await world.step()
        assert world.server.sent == []
        assert (await world.push(message("!x:y", child, "hi"), token="wrong")).status_code == 403
    run(scenario())


@requires_database
def test_a_link_removed_after_the_message_came_is_respected(world):
    async def scenario():
        _, mxid, bee = await _pair(world)
        room = await world.chat(bee, mxid)
        await world.push(message(room, mxid, "What is on my calendar?"))
        async with world.engine.begin() as connection:
            await connection.execute(text("DELETE FROM person_identities WHERE value = :mxid"), {"mxid": mxid})
        with answering():
            await world.step()
        assert world.server.sent == []
    run(scenario())


@requires_database
def test_a_bee_keeps_quiet_once_somebody_else_is_in_the_room(world):
    async def scenario():
        _, mxid, bee = await _pair(world)
        room = await world.chat(bee, mxid)
        world.server.rooms[room].add(f"@guest:{SERVER}")
        with answering():
            await world.push(message(room, mxid, "What is on my calendar?"))
            await world.step()
        assert world.server.sent == []
    run(scenario())


@requires_database
def test_an_encrypted_chat_moves_to_a_plain_room(world):
    async def scenario():
        _, mxid, bee = await _pair(world)
        room = await world.chat(bee, mxid, encrypted=True)
        assert world.server.said(room) == [bee_matrix.ENCRYPTED]
        plain = world.server.sent[-1]["room"]
        assert plain != room and world.server.said(plain) == [bee_matrix.PLAIN_ROOM]
        world.server.rooms[plain].add(mxid)
        with answering("Here."):
            await world.push({"type": "m.room.encrypted", "room_id": room, "sender": mxid, "content": {}})
            await world.push(message(plain, mxid, "Better?"))
            await world.step()
        assert world.server.said(room) == [bee_matrix.ENCRYPTED]
        assert world.server.said(plain)[-1] == "Here."
    run(scenario())


@requires_database
def test_a_failed_turn_apologises_and_a_restart_picks_up_the_rest(world):
    async def scenario():
        _, mxid, bee = await _pair(world)
        room = await world.chat(bee, mxid)

        async def broken(*_args, **_kwargs):
            raise RuntimeError("no model")
        with patch.object(bee_console, "chat_turn", broken):
            await world.push(message(room, mxid, "Hello?"))
            await world.step()
        assert world.server.said(room) == [matrix_bot.APOLOGY]

        await world.push(message(room, mxid, "Still there?"))
        async with world.engine.begin() as connection:
            await connection.execute(text(
                "UPDATE bee_matrix_messages SET state = 'working', attempts = 1 WHERE state = 'pending'"))
        world.bees = world.app.state.bee_matrix = bee_matrix.BeeMatrix(world.app, transport=world.transport)
        with answering("Yes."):
            await world.step()
        assert world.server.said(room)[-1] == "Yes."
    run(scenario())


@requires_database
def test_a_private_board_message_reaches_the_person_and_keeps_its_context(world):
    async def scenario():
        key, mxid, bee = await _pair(world)

        async def write(body):
            async with world.engine.begin() as connection:
                conversation = await hive_messages.create_conversation(
                    connection, subject="Backups", author=("bee", bee), members=[("person", key)])
                await hive_messages.insert_message(
                    connection, conversation_id=conversation, author=("bee", bee), body=body)

        await write("Last night's backup failed.")

        async def asleep():
            return True
        with patch.object(world.bees, "quiet", asleep):
            await world.step()
        assert world.server.sent == []
        await world.step()
        await world.step()
        assert world.server.said() == ["Backups\n\nLast night's backup failed."]
        room = world.server.sent[0]["room"]
        world.server.rooms[room].add(mxid)
        seen = []
        with answering("Host three.", seen):
            await world.push(message(room, mxid, "Which one?"))
            await world.step()
        assert seen[0][2][0].content == "Backups\n\nLast night's backup failed."

        await world.push(member(room, mxid, mxid, "leave"))
        assert (room, f"@bee_{bee}:{SERVER}") in world.server.left
        await write("It failed again.")
        count = len(world.server.sent)
        await world.step()
        assert len(world.server.sent) == count, "a person who left is not written to again"
        assert len(world.server.invited) == 1
    run(scenario())


@requires_database
def test_a_notification_comes_from_the_bee_and_falls_back_to_the_bot(world):
    async def scenario():
        key, mxid, bee = await _pair(world)
        async with world.engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_channels (person_key, kind, target, priority, enabled)
                VALUES (:key, 'matrix', :mxid, 1, true)
            """), {"key": key, "mxid": mxid})
            await connection.execute(text("DELETE FROM jobs"))
        await notify.save_notifications(world.engine, "admin", notify.NotificationSettings(enabled=True))
        bot = []

        async def by_bot(_engine, _box, target, job_id, body, **_options):
            bot.append(body)
            return "sent", None

        async def tell(body, run_id):
            automation = SimpleNamespace(id=1, person_key=key, bee_id=bee)
            with patch.object(runner, "notification_message", lambda *_: body):
                async with world.engine.begin() as connection:
                    assert await runner.notify_person(
                        SimpleNamespace(db=world.engine), automation, {}, SimpleNamespace(id=run_id),
                        connection=connection)
                    await connection.execute(text(
                        "UPDATE jobs SET status = 'delivered', delivered_at = now() WHERE status = 'queued'"))
            with patch.object(notify, "send_matrix_dm", by_bot):
                await notify.notify_pending(world.engine, lambda: None, box=BOX, transport=world.transport)

        await tell("The parcel arrived.", 1)
        assert [item["by"] for item in world.server.sent] == [f"@bee_{bee}:{SERVER}"]
        assert "The parcel arrived." in world.server.said()[0] and bot == []
        await bee_matrix.update(world.engine, BOX, "admin", enabled=False, greet=[])
        await tell("Another one.", 2)
        assert len(world.server.sent) == 1 and len(bot) == 1
    run(scenario())
