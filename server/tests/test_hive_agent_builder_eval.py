"""W2-03 chat eval cases: the coordinator dry-runs an agent draft before creating it."""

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
from biflok.identity import Principal
from biflok.settings_store import SecretBox
from biflok.tools.policy import Approvals

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent
CASES_FILE = ROOT / "eval" / "agent_builder_cases.json"
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w203_eval_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def load_cases() -> list[dict]:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def test_eval_cases_file_has_da_and_en_dry_run_first():
    cases = load_cases()
    assert {item["id"] for item in cases} == {"agent-builder-da", "agent-builder-en"}
    by_id = {item["id"]: item for item in cases}
    assert by_id["agent-builder-da"]["utterance"] == "lav en agent der holder øje med elprisen"
    assert by_id["agent-builder-en"]["utterance"] == (
        "make me an agent that tracks the electricity price"
    )
    for item in cases:
        sequence = item["expected_sequence"]
        assert sequence[0] == {"tool": "hive.bee.create", "dry_run": True}
        assert sequence[1] == {"tool": "hive.bee.create", "dry_run": False}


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


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w203_eval_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(autouse=True)
def clean(database):
    async def reset():
        async with database.begin() as connection:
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
    yield
    run(reset())


async def make_console_admin(engine) -> str:
    person = f"eval-{uuid4().hex[:10]}"
    username = f"eval-admin-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES (:person, 'Eval fixture', 'adult')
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


class BuilderChatModel:
    """Call hive.bee.create with dry_run first, then create the same draft."""

    def __init__(self, bee_id: str) -> None:
        self.bee_id = bee_id
        self.requests: list[dict] = []
        self.sequence: list[dict] = []
        self.preview: dict | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "model.test"
        body = json.loads(request.content)
        self.requests.append(body)
        draft = {
            "id": self.bee_id,
            "name": "Electricity Watcher",
            "role": "custom",
            "description": "Tracks the electricity price.",
            "tagline": "Watches the electricity price",
        }
        tool_messages = [item for item in body["messages"] if item.get("role") == "tool"]
        if not tool_messages:
            self.sequence.append({"tool": "hive.bee.create", "dry_run": True})
            return httpx.Response(200, json=tool_call_response(
                "hive.bee.create", {
                    **draft, "dry_run": True,
                    "reason": "Preview an agent draft before creating it",
                }, "call-1",
            ))
        if len(tool_messages) == 1:
            parsed = json.loads(tool_messages[0]["content"])
            self.preview = parsed.get("data") or {}
            self.sequence.append({"tool": "hive.bee.create", "dry_run": False})
            return httpx.Response(200, json=tool_call_response(
                "hive.bee.create", {
                    **draft, "reason": "Owner asked for an agent to track the electricity price",
                }, "call-2",
            ))
        return httpx.Response(200, json=text_response(
            "I have set up an agent to track the electricity price."
        ))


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
@pytest.mark.parametrize("case_id", ["agent-builder-da", "agent-builder-en"])
def test_coordinator_chat_dry_runs_an_agent_before_creating(database, case_id):
    async def scenario():
        engine = database
        case = next(item for item in load_cases() if item["id"] == case_id)
        owner = await make_console_admin(engine)
        bee_id = f"electricity-{uuid4().hex[:6]}"
        model = BuilderChatModel(bee_id)
        app, client = make_app(engine, model)
        try:
            with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)):
                reply, trace_id = await run_turn(
                    chat_turn(owner, case["utterance"]),
                    SimpleNamespace(app=app), "console",
                )
            assert trace_id
            assert reply.text == "I have set up an agent to track the electricity price."
            assert model.sequence == case["expected_sequence"]
            dry_index = model.sequence.index({"tool": "hive.bee.create", "dry_run": True})
            non_dry = [
                index for index, item in enumerate(model.sequence)
                if item["tool"] == "hive.bee.create" and item["dry_run"] is False
            ]
            assert not non_dry or dry_index < min(non_dry)
            assert model.preview is not None
            assert model.preview["preview"]["bee"]["id"] == bee_id
            assert model.preview["rejected"] == []
            assert model.requests
            assert any(
                "hive.bee.create" in {
                    tool["function"]["name"] for tool in request.get("tools", [])
                }
                for request in model.requests
            )
            async with engine.connect() as connection:
                row = (await connection.execute(text(
                    "SELECT id, rev, name FROM bees WHERE id = :id"
                ), {"id": bee_id})).mappings().one()
                revisions = (await connection.execute(text("""
                    SELECT rev, op FROM definition_revisions
                    WHERE kind = 'bee' AND ref = :ref ORDER BY rev
                """), {"ref": bee_id})).mappings().all()
            assert row["id"] == bee_id and row["rev"] == 1
            assert row["name"] == "Electricity Watcher"
            # The dry run wrote nothing: only the real create's rev 1 exists.
            assert [(item["rev"], item["op"]) for item in revisions] == [(1, "create")]
        finally:
            await client.aclose()

    run(scenario())
