"""W2-03 agent builder backend: dry-run preview, try, reset, console routes and migration."""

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

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.hive import actions, prompts
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.hive.seeds import AGENT_SEEDS, seed_agents
from biflok.settings_store import SecretBox
from biflok.tools.hive import hive_tools
from biflok.tools.policy import Approvals
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w203_builder_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def run(coro):
    return asyncio.run(coro)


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


def _alembic(url: URL, database: str, *command: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command], cwd=SERVER,
        env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w203_builder_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name, "upgrade", "head")
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def hive_db(database):
    yield database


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
            await connection.execute(text("DELETE FROM tool_packs"))
            await connection.execute(text("DELETE FROM turns"))
            await connection.execute(text("DELETE FROM local_users"))
            await connection.execute(text("DELETE FROM people"))

    run(reset())
    prompts.invalidate()
    yield
    run(reset())


# ---------------------------------------------------------------------------
# Fixtures and synthetic tools.
# ---------------------------------------------------------------------------


class ReadArguments(ToolArguments):
    query: str


class WriteArguments(ToolArguments):
    value: str


def fixture_tools(write_calls: list[dict] | None = None) -> list[Tool]:
    async def read_handler(arguments):
        return ToolOutput({"answer": arguments.query})

    async def write_handler(arguments):
        if write_calls is not None:
            write_calls.append(arguments.model_dump(mode="json"))
        raise AssertionError("A write tool handler must never run in try mode")

    return [
        Tool("fixture.read", "Read a synthetic fixture", ReadArguments, read_handler, "read"),
        Tool(
            "fixture.write", "Write a synthetic fixture", WriteArguments, write_handler,
            "write", target_field="value",
        ),
    ]


async def make_person(engine, *, kind: str = "adult", rules: dict | None = None) -> str:
    key = f"person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES (:key, 'Builder fixture', :kind)
        """), {"key": key, "kind": kind})
        if rules is not None:
            await connection.execute(text("""
                INSERT INTO person_permissions (person_key, rules)
                VALUES (:key, CAST(:rules AS jsonb))
            """), {"key": key, "rules": json.dumps(rules)})
    return key


async def make_console_admin(engine) -> tuple[str, str]:
    person = await make_person(engine)
    username = f"builder-admin-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text(
            "INSERT INTO local_users (username, password_hash, role) VALUES (:u, 'x', 'admin')"
        ), {"u": username})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:p, 'console_user', :u, 'verified')
        """), {"p": person, "u": username})
    return username, person


def admin_context(engine, person_key: str, *, tool_registry=None) -> CallContext:
    return CallContext.for_person(
        person_key, is_admin=True, via="console", engine=engine,
        tool_registry=tool_registry,
    )


def person_context(engine, person_key: str, *, tool_registry=None) -> CallContext:
    return CallContext.for_person(
        person_key, is_admin=False, via="console", engine=engine,
        tool_registry=tool_registry,
    )


def token_context(engine, person_key: str, *, tool_registry=None) -> CallContext:
    return CallContext.for_person(
        person_key, is_admin=True, via="mcp", author_kind="token",
        author_ref="token:1", token_name="fixture-token", engine=engine,
        tool_registry=tool_registry,
    )


async def insert_pack(
    engine, pack_id: str, *, grants: list[str], name: str = "Fixture pack",
    description: str = "Synthetic pack.",
) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO tool_packs (id, name, description, grants, seeded_from, rev)
            VALUES (:id, :name, :description, CAST(:grants AS text[]), NULL, 1)
        """), {
            "id": pack_id, "name": name, "description": description,
            "grants": list(grants),
        })


async def fresh_install(engine) -> None:
    await seed_bees(engine)
    await seed_agents(engine)


def model_settings() -> Settings:
    return Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True,
        tool_rounds=6,
    )


def tool_call_response(name: str, arguments: dict, call_id: str) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def text_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class TryModel:
    """Calls the stub read tool, then the stub write tool, then answers."""

    def __init__(self, reply: str = "I would make that change.") -> None:
        self.reply = reply
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        tool_messages = [item for item in body["messages"] if item.get("role") == "tool"]
        if not tool_messages:
            return httpx.Response(200, json=tool_call_response(
                "fixture.read", {"query": "hello"}, "call-1",
            ))
        if len(tool_messages) == 1:
            return httpx.Response(200, json=tool_call_response(
                "fixture.write", {"value": "change"}, "call-2",
            ))
        return httpx.Response(200, json=text_response(self.reply))


def model_state(engine, tools: list[Tool], model) -> tuple[SimpleNamespace, httpx.AsyncClient]:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://model.test/v1",
    )
    state = SimpleNamespace(
        db=engine, client=client, settings=model_settings(),
        approvals=Approvals(b"fixture-key"), bridge=BridgeCache(),
        configured_tools=list(tools), secret_box=SecretBox(None),
    )
    return state, client


async def table_counts(engine) -> dict[str, int]:
    async with engine.connect() as connection:
        return {
            table: int(await connection.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
            for table in (
                "bees", "definition_revisions", "schedules", "automations",
                "automation_runs", "turns",
            )
        }


# ---------------------------------------------------------------------------
# Dry run and preview.
# ---------------------------------------------------------------------------


@requires_database
def test_dry_run_returns_preview_and_writes_nothing(hive_db):
    run(_dry_run_scenario(hive_db))


async def _dry_run_scenario(engine):
    admin = await make_person(engine)
    registry = Registry(fixture_tools())
    ctx = admin_context(engine, admin, tool_registry=registry)
    before = await table_counts(engine)
    result = await actions.call("hive.bee.create", {
        "id": "price-watcher", "name": "Price Watcher", "role": "keeper",
        "tool_grants": ["web_search"], "dry_run": True,
    }, ctx)
    assert set(result) == {"preview", "effective_grants", "rejected", "warnings"}
    bee = result["preview"]["bee"]
    assert bee["id"] == "price-watcher"
    assert bee["name"] == "Price Watcher"
    assert bee["role"] == "keeper"
    assert bee["mascot"] == "keeper"
    assert bee["accent"] == "honey"
    assert bee["prompt"].startswith("You are the Keeper")
    assert bee["description"] == "Keeper agent"
    assert bee["kind"] == "custom" and bee["rev"] == 1
    assert result["effective_grants"] == ["web_search"]
    assert result["rejected"] == []
    assert result["warnings"] == []
    assert await table_counts(engine) == before
    assert await actions.call("hive.bee.get", {"id": "price-watcher"}, ctx) is None
    assert await actions.call("hive.bee.history", {"id": "price-watcher"}, ctx) == {
        "id": "price-watcher", "revisions": [],
    }


@requires_database
def test_preview_rejected_reasons_and_reserved_future_patterns(hive_db):
    run(_rejected_scenario(hive_db))


async def _rejected_scenario(engine):
    admin = await make_person(engine)
    restricted = await make_person(engine, rules={
        "verified": {"memory": False, "schedule": True, "device_writes": False},
        "recognized": {"memory": False, "schedule": True, "device_writes": False},
    })
    registry = Registry(fixture_tools())
    ctx = admin_context(engine, admin, tool_registry=registry)
    token_ctx = token_context(engine, admin, tool_registry=registry)
    draft = {
        "id": "rejected-bee", "name": "Rejected Bee", "role": "custom",
        "description": "Synthetic preview draft.",
    }

    unknown = await actions.call("hive.bee.create", {
        **draft, "tool_grants": ["nope.nope", "nope.*"], "dry_run": True,
    }, ctx)
    assert unknown["rejected"] == [
        {"grant": "nope.nope", "reason": "This tool doesn't exist."},
        {"grant": "nope.*", "reason": "This tool doesn't exist."},
    ]

    future = await actions.call("hive.bee.create", {
        **draft,
        "tool_grants": [
            "probe.*", "board.*", "team.*", "research.*", "notify.decide",
            "fixture.read",
        ],
        "dry_run": True,
    }, ctx)
    assert future["rejected"] == []
    assert "Some granted tools are not available yet and will take effect later." in future["warnings"]

    token_preview = await actions.call("hive.bee.create", {
        **draft, "tool_grants": ["fixture.read"], "dry_run": True,
    }, token_ctx)
    assert token_preview["rejected"] == [{
        "grant": "fixture.read", "reason": "Only an administrator can grant this.",
    }]

    token_unknown = await actions.call("hive.bee.create", {
        **draft, "tool_grants": ["nope.nope"], "dry_run": True,
    }, token_ctx)
    assert token_unknown["rejected"] == [{
        "grant": "nope.nope", "reason": "This tool doesn't exist.",
    }]

    owner_denied = await actions.call("hive.bee.create", {
        **draft, "owner_person": restricted, "tool_grants": ["fixture.write"],
        "dry_run": True,
    }, ctx)
    assert owner_denied["rejected"] == [{
        "grant": "fixture.write",
        "reason": "This agent's owner isn't allowed to use this.",
    }]
    assert "This agent includes tools that can change things." in owner_denied["warnings"]

    owner_future = await actions.call("hive.bee.create", {
        **draft, "owner_person": restricted, "tool_grants": ["probe.*"],
        "dry_run": True,
    }, ctx)
    assert owner_future["rejected"] == []

    no_tools = await actions.call("hive.bee.create", {
        **draft, "dry_run": True,
    }, ctx)
    assert no_tools["warnings"] == ["This agent has no tools."]


@requires_database
def test_non_dry_run_create_persists_catalog_fields_and_keeps_g6_guard(hive_db):
    run(_create_scenario(hive_db))


async def _create_scenario(engine):
    admin = await make_person(engine)
    registry = Registry(fixture_tools())
    ctx = admin_context(engine, admin, tool_registry=registry)
    token_ctx = token_context(engine, admin, tool_registry=registry)
    pack_id = f"fixture_{uuid.uuid4().hex[:8]}"
    await insert_pack(engine, pack_id, grants=["fixture.read", "probe.*"])
    created = await actions.call("hive.bee.create", {
        "id": "catalog-bee", "name": "Catalog Bee", "role": "scout",
        "avatar": "price-watch", "tagline": "Watches the price",
        "tool_pack": pack_id, "tool_grants": ["web_search"],
        "reason": "Create a catalog bee",
    }, ctx)
    assert created["rev"] == 1 and created["op"] == "create"
    assert created["kind"] == "custom" and created["tool_pack"] == pack_id
    assert created["avatar"] == "price-watch" and created["tagline"] == "Watches the price"
    assert created["mascot"] == "scout" and created["prompt"].startswith("You are the Scout")
    assert created["effective_grants"] == ["fixture.read", "probe.*", "web_search"]
    detail = await actions.call("hive.bee.get", {"id": "catalog-bee"}, ctx)
    assert detail["tool_pack"] == pack_id and detail["avatar"] == "price-watch"
    assert detail["effective_grants"] == ["fixture.read", "probe.*", "web_search"]

    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.create", {
            "id": "token-bee", "name": "Token Bee", "role": "custom",
            "description": "Synthetic.", "tool_grants": ["fixture.read"],
            "reason": "Token tries to grant a tool",
        }, token_ctx)
    assert error.value.code == "forbidden"
    assert await actions.call("hive.bee.get", {"id": "token-bee"}, ctx) is None


# ---------------------------------------------------------------------------
# Try.
# ---------------------------------------------------------------------------


@requires_database
def test_bee_try_reads_execute_and_write_tools_never_execute(hive_db):
    run(_try_scenario(hive_db))


async def _try_scenario(engine):
    admin = await make_person(engine)
    owner = await make_person(engine)
    other = await make_person(engine)
    write_calls: list[dict] = []
    tools = fixture_tools(write_calls)
    model = TryModel()
    state, client = model_state(engine, tools, model)
    registry = Registry(tools)
    admin_ctx = admin_context(engine, admin, tool_registry=registry)
    try:
        await actions.call("hive.bee.create", {
            "id": "try-bee", "name": "Try Bee", "role": "custom",
            "description": "Synthetic try bee.", "owner_person": owner,
            "prompt": "You are the try bee.", "tool_grants": ["fixture.read", "fixture.write"],
            "reason": "Create a try bee",
        }, admin_ctx)
        revisions_before = await table_counts(engine)
        owner_ctx = person_context(engine, owner, tool_registry=registry)
        owner_ctx.extra["state"] = state
        result = await actions.call("hive.bee.try", {
            "bee": "try-bee", "message": "Please read and write.",
        }, owner_ctx)
        assert result["reply"] == "I would make that change."
        assert result["calls"] == [
            {"tool": "fixture.read", "arguments": {"query": "hello"}, "executed": True},
            {"tool": "fixture.write", "arguments": {"value": "change"}, "executed": False},
        ]
        assert write_calls == []
        after = await table_counts(engine)
        assert after["automation_runs"] == revisions_before["automation_runs"]
        assert after["definition_revisions"] == revisions_before["definition_revisions"]
        assert after["turns"] == revisions_before["turns"] + 1
        async with engine.connect() as connection:
            rows = (await connection.execute(text(
                "SELECT source, outcome FROM turns ORDER BY id"
            ))).mappings().all()
        assert len(rows) == 1 and rows[0]["source"] == "agent" and rows[0]["outcome"] == "ok"

        # Another person who is neither admin nor owner is refused.
        other_ctx = person_context(engine, other, tool_registry=registry)
        other_ctx.extra["state"] = state
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.try", {"bee": "try-bee", "message": "Hi"}, other_ctx)
        assert error.value.code == "forbidden"

        # An admin may try someone else's bee; the principal is still the bee's owner.
        admin_ctx.extra["state"] = state
        admin_result = await actions.call("hive.bee.try", {
            "bee": "try-bee", "message": "Admin try",
        }, admin_ctx)
        assert admin_result["reply"] == "I would make that change."
    finally:
        await client.aclose()


@requires_database
def test_bee_try_draft_works_without_saving_and_validates_args(hive_db):
    run(_draft_try_scenario(hive_db))


async def _draft_try_scenario(engine):
    admin = await make_person(engine)
    write_calls: list[dict] = []
    tools = fixture_tools(write_calls)
    state, client = model_state(engine, tools, TryModel())
    registry = Registry(tools)
    ctx = admin_context(engine, admin, tool_registry=registry)
    ctx.extra["state"] = state
    try:
        before = await table_counts(engine)
        result = await actions.call("hive.bee.try", {
            "draft": {
                "id": "draft-try", "name": "Draft Try", "role": "custom",
                "description": "Synthetic draft try.",
                "tool_grants": ["fixture.read", "fixture.write", "nope.nope"],
            },
            "message": "Try this draft",
        }, ctx)
        assert result["reply"] == "I would make that change."
        assert [call["tool"] for call in result["calls"]] == ["fixture.read", "fixture.write"]
        assert [call["executed"] for call in result["calls"]] == [True, False]
        assert write_calls == []
        after = await table_counts(engine)
        assert after["bees"] == before["bees"]
        assert after["definition_revisions"] == before["definition_revisions"]
        assert after["automation_runs"] == before["automation_runs"]
        assert after["turns"] == before["turns"] + 1
        assert await actions.call("hive.bee.get", {"id": "draft-try"}, ctx) is None

        for payload in (
            {"message": "Neither"},
            {"bee": "draft-try", "draft": {"id": "x"}, "message": "Both"},
            {"draft": {"id": "x", "name": "X", "role": "custom", "description": "Y"},
             "message": "   "},
        ):
            with pytest.raises(actions.ActionError) as error:
                await actions.call("hive.bee.try", payload, ctx)
            assert error.value.code == "invalid"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.try", {
                "draft": {"id": "bad"}, "message": "Missing fields",
            }, ctx)
        assert error.value.code == "invalid"
    finally:
        await client.aclose()


@requires_database
def test_bee_try_needs_runner_state(hive_db):
    run(_try_unavailable_scenario(hive_db))


async def _try_unavailable_scenario(engine):
    admin = await make_person(engine)
    ctx = admin_context(engine, admin)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.try", {
            "draft": {
                "id": "draft-no-state", "name": "No State", "role": "custom",
                "description": "Synthetic.",
            },
            "message": "Hello",
        }, ctx)
    assert error.value.code == "unavailable"


# ---------------------------------------------------------------------------
# Reset.
# ---------------------------------------------------------------------------


@requires_database
def test_bee_reset_restores_seeded_definition_as_new_revision(hive_db):
    run(_reset_scenario(hive_db))


async def _reset_scenario(engine):
    await fresh_install(engine)
    admin = await make_person(engine)
    other = await make_person(engine)
    ctx = admin_context(engine, admin)
    coordinator_seed = next(item for item in AGENT_SEEDS if item["id"] == "coordinator")
    detail = await actions.call("hive.bee.get", {"id": "coordinator"}, ctx)
    base_rev = int(detail["rev"])
    updated = await actions.call("hive.bee.update", {
        "id": "coordinator", "base_rev": base_rev,
        "patch": {
            "name": "My Coordinator", "tagline": "Mine", "prompt": "Mine prompt",
            "description": "My description", "tool_pack": "home_read",
        },
        "reason": "Customize the coordinator",
    }, ctx)
    assert updated["rev"] == base_rev + 1
    current_rev = int(updated["rev"])

    stale = await actions.call("hive.bee.reset", {
        "id": "coordinator", "base_rev": current_rev - 1, "reason": "Stale reset",
    }, ctx)
    assert stale["conflict"] is True
    assert stale["id"] == "coordinator" and stale["rev"] == current_rev
    assert stale["updated_by"]["rev"] == current_rev

    reset = await actions.call("hive.bee.reset", {
        "id": "coordinator", "base_rev": current_rev, "reason": "Reset the coordinator",
    }, ctx)
    assert reset == {"id": "coordinator", "rev": current_rev + 1, "op": "reset"}
    restored = await actions.call("hive.bee.get", {"id": "coordinator"}, ctx)
    assert restored["name"] == coordinator_seed["name"]
    assert restored["tagline"] == coordinator_seed["tagline"]
    assert restored["prompt"] == coordinator_seed["prompt"]
    assert restored["tool_pack"] == coordinator_seed["pack"]
    assert restored["description"] == "My description"
    assert restored["role"] == detail["role"] and restored["kind"] == "builtin"
    history = await actions.call("hive.bee.history", {"id": "coordinator"}, ctx)
    latest = history["revisions"][0]
    assert latest["rev"] == current_rev + 1 and latest["op"] == "reset"
    assert latest["reason"] == "Reset the coordinator"

    # A non-person author may not change the pack through a reset.
    edited_again = await actions.call("hive.bee.update", {
        "id": "coordinator", "base_rev": restored["rev"],
        "patch": {"tool_pack": "home_read"}, "reason": "Change pack again",
    }, ctx)
    token_ctx = token_context(engine, admin)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.reset", {
            "id": "coordinator", "base_rev": edited_again["rev"],
            "reason": "Token reset changes pack",
        }, token_ctx)
    assert error.value.code == "forbidden"
    assert (await actions.call("hive.bee.get", {"id": "coordinator"}, ctx))["rev"] == edited_again["rev"]

    # Only an admin can reset.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.reset", {
            "id": "coordinator", "base_rev": edited_again["rev"], "reason": "Not admin",
        }, person_context(engine, other))
    assert error.value.code == "forbidden"

    # A role bee (speaker) and a custom bee cannot be reset to the built-in seeds.
    speaker = await actions.call("hive.bee.get", {"id": "speaker"}, ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.reset", {
            "id": "speaker", "base_rev": speaker["rev"], "reason": "Reset a role bee",
        }, ctx)
    assert error.value.code == "invalid"
    created = await actions.call("hive.bee.create", {
        "id": "custom-reset", "name": "Custom Reset", "role": "custom",
        "description": "Synthetic custom.", "reason": "Create custom bee",
    }, ctx)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.reset", {
            "id": "custom-reset", "base_rev": created["rev"], "reason": "Reset custom",
        }, ctx)
    assert error.value.code == "invalid"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("hive.bee.reset", {
            "id": "missing-bee", "base_rev": 1, "reason": "Reset missing",
        }, ctx)
    assert error.value.code == "not_found"


# ---------------------------------------------------------------------------
# Console routes.
# ---------------------------------------------------------------------------


@requires_database
def test_console_wave2_routes_preview_try_reset_and_errors(hive_db):
    run(_console_scenario(hive_db))


async def _console_scenario(engine):
    await fresh_install(engine)
    username, person = await make_console_admin(engine)
    tools = fixture_tools([])
    model = TryModel()
    model_client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://model.test/v1",
    )
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = tools
    app.state.client = model_client
    app.state.settings = model_settings()
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.tool_confirmations = {}

    async def admin():
        return {"username": username, "role": "admin"}

    app.dependency_overrides[auth.require_admin] = admin
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            roles = await client.get("/admin/api/hive/roles")
            assert roles.status_code == 200, roles.text
            assert any(item["id"] == "keeper" for item in roles.json()["roles"])

            packs = await client.get("/admin/api/hive/packs")
            assert packs.status_code == 200, packs.text
            assert any(item["id"] == "orchestrator" for item in packs.json()["packs"])

            preview = await client.post("/admin/api/hive/bees/preview", json={
                "id": "console-preview", "name": "Console Preview", "role": "keeper",
                "tool_grants": ["web_search"],
            })
            assert preview.status_code == 200, preview.text
            body = preview.json()
            assert body["preview"]["bee"]["id"] == "console-preview"
            assert body["preview"]["bee"]["mascot"] == "keeper"
            assert body["effective_grants"] == ["web_search"]
            assert await actions.call(
                "hive.bee.get", {"id": "console-preview"}, admin_context(engine, person),
            ) is None

            tried = await client.post("/admin/api/hive/bees/try", json={
                "draft": {
                    "id": "console-try", "name": "Console Try", "role": "custom",
                    "description": "Synthetic console try.",
                    "tool_grants": ["fixture.read", "fixture.write"],
                },
                "message": "Read and write please",
            })
            assert tried.status_code == 200, tried.text
            tried_body = tried.json()
            assert tried_body["reply"] == "I would make that change."
            assert tried_body["calls"] == [
                {"tool": "fixture.read", "arguments": {"query": "hello"}, "executed": True},
                {"tool": "fixture.write", "arguments": {"value": "change"}, "executed": False},
            ]

            # Invalid draft -> 422 {message, code}.
            invalid = await client.post("/admin/api/hive/bees/preview", json={
                "id": "Bad Id!", "name": "Bad", "role": "custom", "description": "Bad.",
            })
            assert invalid.status_code == 422, invalid.text
            assert invalid.json()["detail"]["code"] == "invalid"

            ctx = admin_context(engine, person)
            coordinator = await actions.call("hive.bee.get", {"id": "coordinator"}, ctx)
            updated = await actions.call("hive.bee.update", {
                "id": "coordinator", "base_rev": coordinator["rev"],
                "patch": {"name": "Edited in console", "tool_pack": "home_read"},
                "reason": "Edit before reset",
            }, ctx)
            stale = await client.post("/admin/api/hive/bees/coordinator/reset", json={
                "base_rev": coordinator["rev"],
            })
            assert stale.status_code == 409, stale.text
            stale_detail = stale.json()["detail"]
            assert stale_detail["code"] == "conflict" and stale_detail["message"]
            assert stale_detail["rev"] == updated["rev"]

            reset = await client.post("/admin/api/hive/bees/coordinator/reset", json={
                "base_rev": updated["rev"],
            })
            assert reset.status_code == 200, reset.text
            assert reset.json()["op"] == "reset"
            assert reset.json()["rev"] == updated["rev"] + 1
            restored = await actions.call("hive.bee.get", {"id": "coordinator"}, ctx)
            assert restored["name"] == "Biflok"
            assert restored["tool_pack"] == "orchestrator"

            missing = await client.post("/admin/api/hive/bees/missing-bee/reset", json={
                "base_rev": 1,
            })
            assert missing.status_code == 404, missing.text
            assert missing.json()["detail"]["code"] == "not_found"
    finally:
        await model_client.aclose()


# ---------------------------------------------------------------------------
# Migration 0051 upgrade / downgrade / upgrade.
# ---------------------------------------------------------------------------


def test_migration_0051_upgrade_downgrade_upgrade():
    url = maintenance_url()
    name = f"bf_w203_reset_{uuid.uuid4().hex[:12]}"
    db_url = url.set(database=name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))

    async def insert_revision(op: str) -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO definition_revisions
                        (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                    VALUES ('bee', :ref, 1, '{}'::jsonb, :op, 'person', 'fixture', 'console',
                        'Migration fixture')
                """), {"ref": uuid.uuid4().hex, "op": op})
        finally:
            await engine.dispose()

    async def ops() -> list[str]:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                return [str(row[0]) for row in await connection.execute(text(
                    "SELECT op FROM definition_revisions ORDER BY id"
                ))]
        finally:
            await engine.dispose()

    try:
        _alembic(url, name, "upgrade", "0050_probes")
        with pytest.raises(SQLAlchemyError):
            run(insert_revision("reset"))
        _alembic(url, name, "upgrade", "head")
        run(insert_revision("reset"))
        assert "reset" in run(ops())
        _alembic(url, name, "downgrade", "0050_probes")
        assert "reset" not in run(ops())
        assert "update" in run(ops())
        with pytest.raises(SQLAlchemyError):
            run(insert_revision("reset"))
        _alembic(url, name, "upgrade", "head")
        run(insert_revision("reset"))
        assert run(ops()).count("reset") == 1
    finally:
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
