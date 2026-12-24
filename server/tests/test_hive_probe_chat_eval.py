"""W2-14 probe chat eval: DA and EN release-watch creation with a scripted model.

The model is an ``httpx.MockTransport`` script and no live model, network, Home Assistant,
Matrix, notification or registry request is made. The database part uses the disposable
PostgreSQL server offered by ``tools/fresh_install_db.py``.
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
from biflok.hive import prompts
from biflok.hive.bees import seed_bees
from biflok.hive.seeds import seed_agents
from biflok.identity import Principal
from biflok.settings_store import SecretBox
from biflok.tools.policy import Approvals

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent
CASES_FILE = ROOT / "eval" / "probe_chat_cases.json"
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w214_eval_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def load_cases() -> list[dict]:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def test_eval_cases_file_has_da_and_en_release_watch_shape():
    cases = load_cases()
    assert {item["id"] for item in cases} == {"probe-chat-da", "probe-chat-en"}
    by_id = {item["id"]: item for item in cases}
    assert by_id["probe-chat-da"]["language"] == "da"
    assert by_id["probe-chat-da"]["utterance"] == (
        "sig til når Home Assistant 2027.1 er udkommet"
    )
    assert by_id["probe-chat-en"]["language"] == "en"
    assert by_id["probe-chat-en"]["utterance"] == (
        "let me know when Home Assistant 2027.1 is out"
    )
    for item in cases:
        call = item["expected_tool_call"]
        assert call["tool"] == "hive.automation.create"
        arguments = call["arguments"]
        assert arguments["match_hint"] == "2027.1"
        assert arguments["probe"] == {
            "kind": "github_release", "repo": "home-assistant/core",
        }
        assert arguments["bee_id"] == "sentinel"
        assert arguments["condition"] == "always"
        assert arguments["tools"] == ["notify.decide"]
        assert arguments["reason"]
        assert arguments["instruction"]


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
    assert result.returncode == 0, result.stderr or result.stdout


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w214_eval_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def clean(database):
    async def reset():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM probe_state"))
            await connection.execute(text("DELETE FROM run_steps"))
            await connection.execute(text("DELETE FROM automation_runs"))
            await connection.execute(text("DELETE FROM automations"))
            await connection.execute(text("DELETE FROM schedules"))
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM bees"))
            await connection.execute(text("DELETE FROM turns"))
            await connection.execute(text("DELETE FROM local_users"))
            await connection.execute(text("DELETE FROM people"))

    run(reset())
    prompts.invalidate()
    yield database
    run(reset())
    prompts.invalidate()


async def make_console_admin(engine) -> str:
    person = f"eval-{uuid4().hex[:10]}"
    username = f"eval-admin-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone)
            VALUES (:person, 'Eval fixture', 'adult', 'Europe/Copenhagen')
        """), {"person": person})
        await connection.execute(text(
            "INSERT INTO local_users (username, password_hash, role) VALUES (:u, 'x', 'admin')"
        ), {"u": username})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:p, 'console_user', :u, 'verified')
        """), {"p": person, "u": username})
    return person


def chat_turn(person: str, text: str) -> Turn:
    turn = Turn(text=text, assistant_id="biflok")
    turn._principal = Principal(person, "verified", "console_user", (), "adult")
    return turn


def tool_call_response(name: str, arguments: dict, call_id: str) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class ProbeChatModel:
    """Call hive.automation.create with the case's expected arguments, then reply."""

    def __init__(self, arguments: dict, reply: str) -> None:
        self.arguments = arguments
        self.reply = reply
        self.requests: list[dict] = []
        self.tool_calls: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "model.test"
        body = json.loads(request.content)
        self.requests.append(body)
        tool_messages = [item for item in body["messages"] if item.get("role") == "tool"]
        if not tool_messages:
            self.tool_calls.append({
                "tool": "hive.automation.create", "arguments": self.arguments,
            })
            return httpx.Response(200, json=tool_call_response(
                "hive.automation.create", self.arguments, "call-1",
            ))
        return httpx.Response(200, json=text_response(self.reply))


def make_app(engine, model) -> tuple[object, httpx.AsyncClient]:
    app = create_app()
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://model.test/v1",
    )
    app.state.db = engine
    app.state.client = client
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True,
        tool_selection="all",
        tool_rounds=6,
    )
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.configured_tools = []
    app.state.tool_confirmations = {}
    return app, client


@requires_database
@pytest.mark.parametrize("case_id", ["probe-chat-da", "probe-chat-en"])
def test_chat_creates_release_watch_with_probe_and_match_hint(clean, case_id):
    async def scenario():
        engine = clean
        case = next(item for item in load_cases() if item["id"] == case_id)
        await seed_bees(engine)
        await seed_agents(engine)
        owner = await make_console_admin(engine)
        reply_text = "I will tell you when Home Assistant 2027.1 is released."
        model = ProbeChatModel(case["expected_tool_call"]["arguments"], reply_text)
        app, client = make_app(engine, model)
        try:
            with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)):
                reply, trace_id = await run_turn(
                    chat_turn(owner, case["utterance"]),
                    SimpleNamespace(app=app), "console",
                )
        finally:
            await client.aclose()

        assert trace_id
        assert reply.text == reply_text
        assert model.tool_calls == [case["expected_tool_call"]]
        assert model.requests
        offered = {
            tool["function"]["name"] for tool in model.requests[0].get("tools", [])
        }
        assert "hive.automation.create" in offered

        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT slug, title, bee_id, instruction, tools, condition, match_hint,
                       probe, rev
                FROM automations
                WHERE person_key = :person AND slug = :slug
            """), {
                "person": owner,
                "slug": case["expected_tool_call"]["arguments"]["slug"],
            })).mappings().one()
        assert row["bee_id"] == "sentinel"
        assert row["condition"] == "always"
        assert list(row["tools"]) == ["notify.decide"]
        assert row["match_hint"] == "2027.1"
        probe = row["probe"]
        assert isinstance(probe, dict)
        assert probe["kind"] == "github_release"
        assert probe["repo"] == "home-assistant/core"
        assert row["rev"] == 1

    run(scenario())
