"""Integration tests for ``hive.*`` chat tools and the persona automation index.

The database tests create their own disposable PostgreSQL database offered by
``tools/fresh_install_db.py`` (``BIFLOK_FRESH_INSTALL_URL``). Only synthetic data is
used; the model is an httpx MockTransport script, and no live model, Home Assistant,
Matrix, notification channel or live database is touched.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
import uuid
from uuid import uuid4
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn, run_turn
from biflok.hive import actions, prompts
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.identity import Principal
from biflok.settings_store import SecretBox
from biflok.tools.execution import Budget, Executor
from biflok.tools.hive import automation_index_for, hive_tools
from biflok.tools.ledger import MemoryLedger
from biflok.tools.policy import Actor, Approvals, Context
from biflok.tools.registry import Registry

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t42_hive_chat_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)

PATCH = {
    "instruction": (
        "Find new cars for sale in Denmark, including Bilbasen (bilbasen.dk), under "
        "150 000 kr. Only report listings under 150 000 kr."
    ),
    "condition": "change",
}
REASON = "Owner asked to add Bilbasen and a 150k price cap"
REPLY = (
    "Done. Scout will also check Bilbasen and only mention cars under 150 000 kr, "
    "from tomorrow 09:00. Want a test run now?"
)


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    return make_url(value).set(drivername="postgresql+asyncpg")


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=SERVER,
        env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_t42_hive_chat_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    asyncio.run(seed_bees(engine))
    prompts.invalidate()
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


# ---------------------------------------------------------------------------
# Synthetic rows and the scripted model.
# ---------------------------------------------------------------------------


async def insert_person(engine, *, role: str | None = None, username: str | None = None) -> tuple[str, str | None]:
    key = f"up42-{uuid.uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone)
            VALUES (:key, 'UP42 fixture', 'adult', 'Europe/Copenhagen')
        """), {"key": key})
        if role is not None:
            username = username or f"up42-account-{uuid.uuid4().hex[:10]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key, username


async def cleanup_people(engine, keys: list[str], usernames: list[str]) -> None:
    if not keys:
        return
    async with engine.begin() as connection:
        ids = [int(value) for value in await connection.scalars(text("""
            SELECT id FROM automations WHERE person_key = ANY(CAST(:keys AS text[]))
        """), {"keys": keys})]
        if ids:
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE kind = 'automation' AND ref = ANY(CAST(:refs AS text[]))"
            ), {"refs": [str(item) for item in ids]})
            await connection.execute(text(
                "DELETE FROM automations WHERE id = ANY(CAST(:ids AS bigint[]))"
            ), {"ids": ids})
        await connection.execute(text(
            "DELETE FROM schedules WHERE person_key = ANY(CAST(:keys AS text[]))"
        ), {"keys": keys})
        await connection.execute(text(
            "DELETE FROM tool_actions WHERE actor_id = ANY(CAST(:keys AS text[]))"
        ), {"keys": keys})
        await connection.execute(text(
            "DELETE FROM turns WHERE messages::jsonb #>> '{context,principal,person_key}' = ANY(CAST(:keys AS text[]))"
        ), {"keys": keys})
        if usernames:
            await connection.execute(text(
                "DELETE FROM local_users WHERE username = ANY(CAST(:names AS text[]))"
            ), {"names": usernames})
        await connection.execute(text(
            "DELETE FROM people WHERE key = ANY(CAST(:keys AS text[]))"
        ), {"keys": keys})


async def seed_automation(engine, owner: str, *, slug: str = "daily-auto-search") -> int:
    context = CallContext.for_person(owner, is_admin=True, via="console", engine=engine)
    definition = {
        "slug": slug,
        "person_key": owner,
        "title": "Daily auto-search",
        "kind": "watch",
        "bee_id": "scout",
        "instruction": "Find new cars for sale in Denmark.",
        "tools": ["web_search", "web.fetch"],
        "trigger": {
            "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
            "timezone": "Europe/Copenhagen",
        },
        "condition": "match",
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
    }
    created = await actions.call("hive.automation.create", {
        "definition": definition, "reason": "Seed fixture automation",
    }, context)
    automation_id = int(created["id"])
    rev = int(created["rev"])
    for instruction in (
        "Find new cars for sale in Denmark under 150 000 kr.",
        "Find new cars for sale in Denmark under 150 000 kr. Report only new listings.",
        "Find new cars for sale in Denmark under 150 000 kr. Report only new listings and skip duplicates.",
    ):
        updated = await actions.call("hive.automation.update", {
            "id": automation_id, "base_rev": rev,
            "patch": {"instruction": instruction}, "reason": "Seed fixture revision",
        }, context)
        rev = int(updated["rev"])
    assert rev == 4
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE automations SET last_result = '2 new' WHERE id = :id
        """), {"id": automation_id})
    return automation_id


def tool_call(name: str, arguments: dict, number: int = 1) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": f"call-{number}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_reply(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class WorkedExampleModel:
    """The worked example: get the slug, dry-run the patch, update base_rev 4, then reply."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.calls: list[str] = []
        self.automation_id: int | None = None
        self.base_rev: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        tool_messages = [message for message in body["messages"] if message.get("role") == "tool"]
        if len(tool_messages) == 0:
            self.calls.append("hive.automation.get")
            return httpx.Response(200, json=tool_call(
                "hive.automation.get", {"slug": "daily-auto-search"}, 1,
            ))
        if len(tool_messages) == 1:
            fetched = json.loads(tool_messages[0]["content"])
            data = fetched.get("data") or {}
            self.automation_id = int(data["id"])
            self.base_rev = int(data["rev"])
            assert self.base_rev == 4
            self.calls.append("hive.automation.dry_run")
            return httpx.Response(200, json=tool_call(
                "hive.automation.dry_run", {
                    "id": self.automation_id, "patch": PATCH, "reason": REASON,
                }, 2,
            ))
        if len(tool_messages) == 2:
            preview = json.loads(tool_messages[1]["content"])
            assert preview["data"].get("ok") is True
            self.calls.append("hive.automation.update")
            return httpx.Response(200, json=tool_call(
                "hive.automation.update", {
                    "id": self.automation_id, "base_rev": self.base_rev,
                    "patch": PATCH, "reason": REASON,
                }, 3,
            ))
        return httpx.Response(200, json=text_reply(REPLY))


class PlainModel:
    """An ordinary turn with no tool call."""

    def __init__(self, reply: str = "It looks mild today.") -> None:
        self.reply = reply
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return httpx.Response(200, json=text_reply(self.reply))


def make_app(engine, model) -> tuple[object, httpx.AsyncClient]:
    app = create_app()
    client = httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://model.test/v1")
    app.state.db = engine
    app.state.client = client
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True,
        tool_selection="keywords",
        tool_rounds=6,
    )
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.configured_tools = []
    app.state.tool_confirmations = {}
    return app, client


def chat_turn(person: str, text: str) -> Turn:
    turn = Turn(text=text, assistant_id="biflok")
    turn._principal = Principal(person, "verified", "console_user", (), "adult")
    return turn


def tool_error(decision) -> dict:
    return decision.data or {}


# ---------------------------------------------------------------------------
# Worked example: chat tool loop ends at rev 5 with Biflok attribution.
# ---------------------------------------------------------------------------


@requires_database
def test_chat_worked_example_get_dry_run_update_daily_auto_search(database):
    async def scenario():
        engine = database
        owner, username = await insert_person(engine, role="admin")
        try:
            automation_id = await seed_automation(engine, owner)
            model = WorkedExampleModel()
            app, client = make_app(engine, model)
            try:
                with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)):
                    reply, trace_id = await run_turn(
                        chat_turn(owner, "add Bilbasen to my daily auto-search"),
                        SimpleNamespace(app=app), "console",
                    )
            finally:
                await client.aclose()

            assert trace_id
            assert reply.text == REPLY
            assert model.calls == [
                "hive.automation.get", "hive.automation.dry_run", "hive.automation.update",
            ]

            # The model saw the three calls in order, and its final request carried the index.
            first = model.requests[0]
            offered = {tool["function"]["name"] for tool in first.get("tools", [])}
            assert {"hive.automation.get", "hive.automation.dry_run", "hive.automation.update"} <= offered
            system = first["messages"][0]
            assert system["role"] == "system"
            assert "Your automations:" in system["content"]
            index = system["content"][system["content"].index("Your automations:"):]
            lines = index.splitlines()
            assert len(lines) <= 20
            assert any(
                "daily-auto-search" in line and "Daily auto-search" in line
                and "Scout" in line and "every day 09:00" in line and "last: 2 new" in line
                for line in lines
            ), lines

            final = model.requests[-1]["messages"]
            called = [
                call["function"]["name"]
                for message in final if message.get("role") == "assistant"
                for call in (message.get("tool_calls") or [])
            ]
            assert called == [
                "hive.automation.get", "hive.automation.dry_run", "hive.automation.update",
            ]
            tool_results = [
                json.loads(message["content"])
                for message in final if message.get("role") == "tool"
            ]
            assert tool_results[0]["data"]["rev"] == 4
            assert tool_results[0]["data"]["tools"] == ["web_search", "web.fetch"]
            assert tool_results[1]["data"]["ok"] is True
            assert "bilbasen.dk" in tool_results[1]["data"]["prompt"]
            assert tool_results[2]["data"]["rev"] == 5

            # The stored row is rev 5, with the new instruction and condition.
            async with engine.connect() as connection:
                row = (await connection.execute(text("""
                    SELECT rev, instruction, condition FROM automations WHERE id = :id
                """), {"id": automation_id})).mappings().one()
                revisions = (await connection.execute(text("""
                    SELECT rev, author_kind, author_ref, via, reason, turn_id
                    FROM definition_revisions
                    WHERE kind = 'automation' AND ref = :ref
                    ORDER BY rev
                """), {"ref": str(automation_id)})).mappings().all()
            assert row["rev"] == 5
            assert "bilbasen.dk" in row["instruction"]
            assert "150 000 kr" in row["instruction"]
            assert row["condition"] == "change"
            latest = revisions[-1]
            assert latest["rev"] == 5
            assert latest["author_kind"] == "bee"
            assert latest["author_ref"] == "biflok"
            assert latest["via"] == "chat"
            assert latest["reason"] == REASON
            # The chat trace row is written after the model finishes; the Hive layer links
            # the revision to that trace once it exists.
            assert latest["turn_id"] is not None
            async with engine.connect() as connection:
                linked = await connection.scalar(text(
                    "SELECT 1 FROM turns WHERE id = :id"
                ), {"id": latest["turn_id"]})
            assert linked == 1

            # History from the action layer shows the instruction diff for rev 5.
            history = await actions.call(
                "hive.automation.history", {"ref": "daily-auto-search"},
                CallContext.for_person(owner, is_admin=True, via="console", engine=engine),
            )
            rev5 = next(item for item in history["revisions"] if item["rev"] == 5)
            assert "instruction" in rev5["diff"]["changed_fields"]
            assert "bilbasen.dk" in rev5["diff"]["text"]
            assert rev5["diff"]["fields"]["condition"] == {"from": "match", "to": "change"}
        finally:
            await cleanup_people(engine, [owner], [username] if username else [])
            await cleanup_turns(engine)

    asyncio.run(scenario())


async def cleanup_turns(engine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            DELETE FROM turns WHERE messages::jsonb #>> '{context,principal,person_key}' LIKE 'up42-%'
        """))


@requires_database
def test_an_ordinary_turn_gets_no_automation_index(database):
    async def scenario():
        engine = database
        owner, username = await insert_person(engine, role="admin")
        try:
            await seed_automation(engine, owner)
            model = PlainModel()
            app, client = make_app(engine, model)
            try:
                with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)):
                    reply, trace_id = await run_turn(
                        chat_turn(owner, "what's the weather"),
                        SimpleNamespace(app=app), "console",
                    )
            finally:
                await client.aclose()
            assert trace_id
            assert reply.text == "It looks mild today."
            assert model.requests
            system = model.requests[0]["messages"][0]["content"]
            assert "Your automations:" not in system
            assert "daily-auto-search" not in system
        finally:
            await cleanup_people(engine, [owner], [username] if username else [])
            await cleanup_turns(engine)

    asyncio.run(scenario())


@requires_database
def test_non_admin_cannot_edit_or_read_another_persons_automation_through_hive_tools(database):
    async def scenario():
        engine = database
        owner, owner_user = await insert_person(engine, role="admin")
        other, other_user = await insert_person(engine, role="viewer")
        try:
            automation_id = await seed_automation(engine, owner)
            turn = chat_turn(other, "change my daily auto-search")
            state = SimpleNamespace(db=engine, configured_tools=[], client=None, settings=None)
            tools = Registry(hive_tools(state, turn, owner=other, channel="chat"))
            executor = Executor(tools, MemoryLedger(), Approvals(b"fixture-key"))
            context = Context(uuid4(), Actor(other, "adult"), allow_writes=True)

            update = await executor.invoke("hive.automation.update", {
                "slug": "daily-auto-search", "base_rev": 4,
                "patch": {"title": "Taken over"}, "reason": "Try another person's automation",
            }, context, Budget())
            data = tool_error(update)
            assert data.get("outcome") == "forbidden"
            assert data.get("error", {}).get("code") == "forbidden"
            assert "own automations" in data.get("message", "")

            fetch = await executor.invoke(
                "hive.automation.get", {"slug": "daily-auto-search"}, context, Budget(),
            )
            assert fetch.status == "read"
            assert fetch.data == {"ok": False, "outcome": "not_found"}

            async with engine.connect() as connection:
                row = (await connection.execute(text(
                    "SELECT rev, title FROM automations WHERE id = :id"
                ), {"id": automation_id})).mappings().one()
            assert (row["rev"], row["title"]) == (4, "Daily auto-search")
        finally:
            await cleanup_people(engine, [owner, other], [u for u in (owner_user, other_user) if u])

    asyncio.run(scenario())


@requires_database
def test_stale_base_rev_returns_conflict_as_tool_result_data(database):
    async def scenario():
        engine = database
        owner, username = await insert_person(engine, role="admin")
        try:
            automation_id = await seed_automation(engine, owner)
            turn = chat_turn(owner, "change my daily auto-search")
            state = SimpleNamespace(db=engine, configured_tools=[], client=None, settings=None)
            tools = Registry(hive_tools(state, turn, owner=owner, channel="chat"))
            executor = Executor(tools, MemoryLedger(), Approvals(b"fixture-key"))
            context = Context(uuid4(), Actor(owner, "adult"), allow_writes=True)

            decision = await executor.invoke("hive.automation.update", {
                "slug": "daily-auto-search", "base_rev": 3,
                "patch": {"title": "Stale edit"}, "reason": "Stale base revision",
            }, context, Budget())
            assert decision.status == "unverified"
            assert decision.data["conflict"] is True
            assert decision.data["rev"] == 4
            assert set(decision.data["updated_by"]) >= {"author_kind", "author_ref", "rev"}
            assert decision.data["updated_by"]["rev"] == 4

            async with engine.connect() as connection:
                row = (await connection.execute(text(
                    "SELECT rev, title FROM automations WHERE id = :id"
                ), {"id": automation_id})).mappings().one()
            assert (row["rev"], row["title"]) == (4, "Daily auto-search")
        finally:
            await cleanup_people(engine, [owner], [username] if username else [])

    asyncio.run(scenario())


@requires_database
def test_automation_index_scope_own_first_and_admin_visibility(database):
    async def scenario():
        engine = database
        owner, owner_user = await insert_person(engine, role="admin")
        other, other_user = await insert_person(engine, role="viewer")
        try:
            await seed_automation(engine, owner, slug="daily-auto-search")
            await seed_automation(engine, other, slug="other-search")
            own_only = await automation_index_for(engine, other, is_admin=False)
            assert "other-search" in own_only
            assert "daily-auto-search" not in own_only
            admin_view = await automation_index_for(engine, owner, is_admin=True)
            lines = admin_view.splitlines()
            assert len(lines) <= 20
            assert "daily-auto-search" in lines[1]
            assert any("other-search" in line for line in lines[2:])
        finally:
            await cleanup_people(engine, [owner, other], [u for u in (owner_user, other_user) if u])

    asyncio.run(scenario())
