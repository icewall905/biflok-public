"""UP-44 MCP server: protocol, token scopes, conflicts, audit and the action registry.

The unit tests use the deployment's static agent token (read-only) and need no
database. Database tests create a disposable PostgreSQL database offered by
``tools/fresh_install_db.py`` (``BIFLOK_FRESH_INSTALL_URL``), never the live one,
and call only synthetic Hive actions with the model stubbed out.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import api_tokens
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions as hive_actions

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t44_mcp_[0-9a-f]{12}")
STATIC_TOKEN = "deployment-agent-token-for-mcp-tests-0123456789"
INSTRUCTIONS = "Read `hive.overview` first; always `get` before `update`; pass `base_rev` and a `reason`."
SECRET_TOKEN = "rtn_syntheticSecretValue1234567890abcdef"
HEADER_SECRET = "Bearer synthetic-header-secret-abcdefghijklmnop"

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


# ---------------------------------------------------------------------------
# Helpers for HTTP, disposable PostgreSQL and synthetic rows.
# ---------------------------------------------------------------------------


def make_app(engine=None, *, agent_token: str | None = STATIC_TOKEN):
    app = create_app()
    app.state.settings = Settings(
        api_key="service-key",
        agent_token=agent_token,
        trace_retain_messages=True,
        primary=Backend(url="http://model.test/v1", model="fixture"),
    )
    if engine is not None:
        app.state.db = engine
    return app


def headers(token: str | None = STATIC_TOKEN, extra: dict | None = None) -> dict[str, str]:
    values = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        values["Authorization"] = f"Bearer {token}"
    if extra:
        values.update(extra)
    return values


async def post_rpc(
    client: httpx.AsyncClient,
    method: str,
    params: dict | None = None,
    *,
    token: str | None = STATIC_TOKEN,
    req_id: int = 1,
    include_id: bool = True,
    extra_headers: dict | None = None,
):
    body: dict = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        body["params"] = params
    if include_id:
        body["id"] = req_id
    return await client.post("/mcp", json=body, headers=headers(token, extra_headers))


async def call_tool(
    client: httpx.AsyncClient, name: str, arguments: dict | None = None, *,
    token: str | None = STATIC_TOKEN, req_id: int = 1,
):
    return await post_rpc(
        client, "tools/call", {"name": name, "arguments": arguments or {}},
        token=token, req_id=req_id,
    )


def tool_result(response: httpx.Response) -> dict:
    body = response.json()
    assert "error" not in body, body
    assert "result" in body, body
    return body["result"]


def tool_json(response: httpx.Response) -> dict:
    result = tool_result(response)
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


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
    name = f"bf_t44_mcp_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)

    async def prepare():
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES ('mcp-admin-fixture', 'admin', 'not-a-real-hash')
                ON CONFLICT (username) DO UPDATE SET role = 'admin'
            """))

    asyncio.run(prepare())
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


async def make_person(engine, *, username: str | None = None) -> str:
    key = f"mcp-person-{uuid.uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES (:key, 'MCP fixture person', 'adult')
        """), {"key": key})
        if username is not None:
            await connection.execute(text("""
                INSERT INTO local_users (username, role, password_hash)
                VALUES (:username, 'viewer', 'not-a-real-hash')
                ON CONFLICT (username) DO NOTHING
            """), {"username": username})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key


async def make_token(
    engine, *, scope: str = "full", can_write: bool = False,
    person_key: str | None = None, creator: str = "mcp-admin-fixture",
) -> dict:
    return await api_tokens.create(
        engine, name=f"MCP fixture {uuid.uuid4().hex[:8]}", scope=scope,
        person_key=person_key, created_by=creator, can_write=can_write,
    )


async def make_limited_token(engine) -> tuple[dict, str]:
    username = f"mcp-basic-{uuid.uuid4().hex[:8]}"
    person = await make_person(engine, username=username)
    token = await make_token(
        engine, scope="limited", person_key=person, creator=username, can_write=False,
    )
    return token, person


async def insert_automation(
    engine, *, person_key: str, slug: str, title: str = "MCP fixture automation",
) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, delivery, status, rev
            ) VALUES (
                :slug, :person_key, :title, 'custom', 'scout', 'Check the fixture.',
                ARRAY[]::text[], '{"type": "manual"}'::jsonb, 'change',
                CAST('{"mode": "notify", "channels": null, "quiet_hours": true}' AS jsonb),
                'active', 1
            ) RETURNING id
        """), {"slug": slug, "person_key": person_key, "title": title}))


async def audit_rows(engine, token_id: int | None) -> list[dict]:
    async with engine.connect() as connection:
        if token_id is None:
            result = await connection.execute(text("""
                SELECT id, token_id, action, args, ok, result_summary, at
                FROM api_token_audit WHERE token_id IS NULL ORDER BY id
            """))
        else:
            result = await connection.execute(text("""
                SELECT id, token_id, action, args, ok, result_summary, at
                FROM api_token_audit WHERE token_id = :token_id ORDER BY id
            """), {"token_id": token_id})
        rows = []
        for row in result.mappings():
            item = dict(row)
            if isinstance(item["args"], str):
                item["args"] = json.loads(item["args"])
            rows.append(item)
        return rows


def automation_definition(person_key: str) -> dict:
    return {
        "slug": f"mcp-auto-{uuid.uuid4().hex[:8]}",
        "person_key": person_key,
        "title": "Daily auto-search",
        "kind": "watch",
        "bee_id": "scout",
        "instruction": "Search for a new car under 150 000 kr.",
        "tools": ["web_search", "web.fetch"],
        "trigger": {
            "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
            "timezone": "Europe/Copenhagen",
        },
        "condition": "change",
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
    }


# ---------------------------------------------------------------------------
# Protocol and read-only deployment token (no database needed).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["2025-06-18", "2025-03-26", "2024-11-05"])
def test_initialize_negotiates_supported_protocol_versions(version):
    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            response = await post_rpc(client, "initialize", {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1"},
            })
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("application/json")
            body = response.json()
            assert body["jsonrpc"] == "2.0" and body["id"] == 1
            result = body["result"]
            assert result["protocolVersion"] == version
            assert result["capabilities"] == {"tools": {"listChanged": False}}
            assert result["serverInfo"]["name"] == "biflok"
            assert result["serverInfo"]["version"]
            assert result["instructions"] == INSTRUCTIONS

    asyncio.run(scenario())


def test_initialize_falls_back_to_latest_supported_protocol_version():
    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            response = await post_rpc(
                client, "initialize", {"protocolVersion": "1999-01-01"},
            )
            assert response.status_code == 200
            assert response.json()["result"]["protocolVersion"] == "2025-06-18"

    asyncio.run(scenario())


def test_notifications_and_ping_follow_json_rpc():
    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            notified = await post_rpc(
                client, "notifications/initialized", {}, include_id=False,
            )
            assert notified.status_code == 202
            assert notified.content == b""

            pong = await post_rpc(client, "ping", {}, req_id=7)
            assert pong.status_code == 200
            assert pong.json() == {"jsonrpc": "2.0", "id": 7, "result": {}}

    asyncio.run(scenario())


def test_jsonrpc_errors_are_json_with_http_200():
    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            parse = await client.post(
                "/mcp", content="{", headers=headers(STATIC_TOKEN),
            )
            assert parse.status_code == 200
            assert parse.headers["content-type"].startswith("application/json")
            parse_body = parse.json()
            assert parse_body["id"] is None and parse_body["error"]["code"] == -32700

            invalid = await client.post(
                "/mcp", json={"method": "ping", "id": 5}, headers=headers(STATIC_TOKEN),
            )
            assert invalid.status_code == 200
            assert invalid.json()["error"]["code"] == -32600

            empty_batch = await client.post(
                "/mcp", json=[], headers=headers(STATIC_TOKEN),
            )
            assert empty_batch.status_code == 200
            assert empty_batch.json()["error"]["code"] == -32600

            missing_method = await post_rpc(client, "prompts/list", {}, req_id=2)
            assert missing_method.status_code == 200
            assert missing_method.json()["error"]["code"] == -32601

            missing_name = await post_rpc(
                client, "tools/call", {"arguments": {}}, req_id=3,
            )
            assert missing_name.status_code == 200
            assert missing_name.json()["error"]["code"] == -32602

            bad_arguments = await post_rpc(
                client, "tools/call",
                {"name": "hive.overview", "arguments": []}, req_id=4,
            )
            assert bad_arguments.status_code == 200
            assert bad_arguments.json()["error"]["code"] == -32602

            unknown_tool = await call_tool(
                client, "hive.not_a_real_verb", {}, req_id=5,
            )
            assert unknown_tool.status_code == 200
            assert unknown_tool.json()["error"]["code"] == -32602
            assert "hive.not_a_real_verb" in unknown_tool.json()["error"]["message"]

    asyncio.run(scenario())


def test_tools_list_for_read_token_hides_every_write_tool():
    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            response = await post_rpc(client, "tools/list", {}, req_id=1)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("application/json")
            tools = response.json()["result"]["tools"]
            by_name = {tool["name"]: tool for tool in tools}
            expected_read = {
                name for name, action in hive_actions.ACTIONS.items()
                if action.access == "read"
            }
            expected_write = {
                name for name, action in hive_actions.ACTIONS.items()
                if action.access == "write"
            }
            assert set(by_name) == expected_read
            assert not (expected_write & set(by_name))
            assert "hive.automation.update" not in by_name
            for tool in tools:
                assert tool["description"]
                assert tool["inputSchema"]["type"] == "object"
                assert tool["annotations"] == {"readOnlyHint": True}

    asyncio.run(scenario())


def test_static_token_reads_work_and_write_calls_are_denied_as_tool_results():
    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            read_response = await call_tool(client, "hive.overview", {})
            result = tool_result(read_response)
            assert result["isError"] is False
            payload = json.loads(result["content"][0]["text"])
            assert set(payload) >= {"counts", "attention", "paused"}

            denied = await call_tool(client, "hive.automation.update", {
                "ref": "fixture", "base_rev": 1, "patch": {},
                "reason": "Static token must not write",
            })
            assert denied.status_code == 200
            denied_result = tool_result(denied)
            assert denied_result["isError"] is True
            assert "forbidden" in denied_result["content"][0]["text"].lower()

    asyncio.run(scenario())


def test_large_tool_result_is_truncated_to_forty_thousand_chars(monkeypatch):
    async def large_handler(arguments, context):
        return {"data": "x" * 60_000, "items": list(range(100))}

    original = hive_actions.ACTIONS["hive.overview"]
    replacement = hive_actions.Action(
        name="hive.overview",
        access="read",
        args_model=original.args_model,
        description=original.description,
        handler=large_handler,
    )
    monkeypatch.setitem(hive_actions.ACTIONS, "hive.overview", replacement)

    async def scenario():
        app = make_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            response = await call_tool(client, "hive.overview", {})
            result = tool_result(response)
            assert result["isError"] is False
            content_text = result["content"][0]["text"]
            assert len(content_text) <= 40_000
            parsed = json.loads(content_text)
            assert parsed["truncated"] is True
            assert parsed["total_chars"] > 40_000
            assert parsed["preview"].startswith("{\"data\": \"xxx")

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Database-backed protocol, scope, conflict and audit tests.
# ---------------------------------------------------------------------------


@requires_database
def test_tokens_scope_tools_and_audit_read_and_denied_write(database):
    async def scenario():
        engine = database
        app = make_app(engine)
        limited, limited_person = await make_limited_token(engine)
        other_person = await make_person(engine)
        own_slug = f"mcp-own-{uuid.uuid4().hex[:8]}"
        other_slug = f"mcp-other-{uuid.uuid4().hex[:8]}"
        await insert_automation(engine, person_key=limited_person, slug=own_slug, title="Own")
        await insert_automation(engine, person_key=other_person, slug=other_slug, title="Other")
        full_read = await make_token(engine, scope="full", can_write=False)
        writer = await make_token(engine, scope="full", can_write=True)

        with pytest.raises(ValueError):
            await make_token(
                engine, scope="limited", person_key=limited_person,
                creator=limited["created_by"], can_write=True,
            )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            read_tools = (await post_rpc(
                client, "tools/list", {}, token=full_read["token"],
            )).json()["result"]["tools"]
            read_names = {tool["name"] for tool in read_tools}
            write_names = {
                name for name, action in hive_actions.ACTIONS.items()
                if action.access == "write"
            }
            assert not (write_names & read_names)
            assert "hive.overview" in read_names

            write_tools = (await post_rpc(
                client, "tools/list", {}, token=writer["token"],
            )).json()["result"]["tools"]
            write_by_name = {tool["name"]: tool for tool in write_tools}
            assert write_names <= set(write_by_name)
            assert write_by_name["hive.automation.update"]["annotations"] == {"readOnlyHint": False}
            assert write_by_name["hive.overview"]["annotations"] == {"readOnlyHint": True}
            assert all(tool["inputSchema"]["type"] == "object" for tool in write_tools)

            limited_tools = (await post_rpc(
                client, "tools/list", {}, token=limited["token"],
            )).json()["result"]["tools"]
            assert not (write_names & {tool["name"] for tool in limited_tools})

            listed_full = tool_json(await call_tool(
                client, "hive.automation.list", {"limit": 500}, token=full_read["token"],
            ))
            full_slugs = {item["slug"] for item in listed_full["automations"]}
            assert {own_slug, other_slug} <= full_slugs

            listed_limited = tool_json(await call_tool(
                client, "hive.automation.list", {"limit": 500}, token=limited["token"],
            ))
            limited_slugs = {item["slug"] for item in listed_limited["automations"]}
            assert own_slug in limited_slugs
            assert other_slug not in limited_slugs

            denied = await call_tool(client, "hive.automation.update", {
                "ref": own_slug, "base_rev": 1, "patch": {"title": "Nope"},
                "reason": "Read token must not write",
            }, token=limited["token"])
            denied_result = tool_result(denied)
            assert denied_result["isError"] is True
            assert "forbidden" in denied_result["content"][0]["text"].lower()

            writer_read = await call_tool(
                client, "hive.overview", {}, token=writer["token"],
            )
            assert tool_result(writer_read)["isError"] is False

        full_read_audit = await audit_rows(engine, full_read["id"])
        assert [(row["action"], row["ok"]) for row in full_read_audit] == [
            ("hive.automation.list", True),
        ]
        assert full_read_audit[0]["args"]["limit"] == 500

        limited_audit = await audit_rows(engine, limited["id"])
        assert [(row["action"], row["ok"]) for row in limited_audit] == [
            ("hive.automation.list", True),
            ("hive.automation.update", False),
        ]
        assert limited_audit[1]["args"]["ref"] == own_slug
        assert "forbidden" in (limited_audit[1]["result_summary"] or "").lower()

        writer_audit = await audit_rows(engine, writer["id"])
        assert [(row["action"], row["ok"]) for row in writer_audit] == [
            ("hive.overview", True),
        ]

    asyncio.run(scenario())


@requires_database
def test_conflict_is_returned_as_a_tool_result_and_retry_succeeds(database):
    async def scenario():
        engine = database
        app = make_app(engine)
        owner = await make_person(engine)
        writer = await make_token(engine, scope="full", can_write=True)
        definition = automation_definition(owner)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            created_response = await call_tool(client, "hive.automation.create", {
                "definition": definition,
                "reason": "Create the MCP conflict fixture",
            }, token=writer["token"])
            created = tool_json(created_response)
            assert created["rev"] == 1
            automation_id = created["id"]

            first = tool_json(await call_tool(client, "hive.automation.update", {
                "id": automation_id, "base_rev": 1,
                "patch": {"title": "First edit"},
                "reason": "First MCP edit",
            }, token=writer["token"]))
            assert first["rev"] == 2

            stale_response = await call_tool(client, "hive.automation.update", {
                "id": automation_id, "base_rev": 1,
                "patch": {"title": "Stale edit"},
                "reason": "Stale MCP edit",
            }, token=writer["token"])
            assert stale_response.status_code == 200
            stale_body = stale_response.json()
            assert "error" not in stale_body and "result" in stale_body
            stale_result = stale_body["result"]
            assert stale_result["isError"] is True
            conflict = json.loads(stale_result["content"][0]["text"])
            assert conflict["conflict"] is True
            assert conflict["id"] == automation_id
            assert conflict["rev"] == 2
            assert conflict["updated_by"]["author_kind"] == "token"
            assert conflict["updated_by"]["author_ref"] == f"token:{writer['id']}"
            assert conflict["updated_by"]["via"] == "mcp"

            retried = tool_json(await call_tool(client, "hive.automation.update", {
                "id": automation_id, "base_rev": 2,
                "patch": {"title": "Retried edit"},
                "reason": "Retry with the current base_rev",
            }, token=writer["token"]))
            assert retried["rev"] == 3

        async with engine.connect() as connection:
            revisions = (await connection.execute(text("""
                SELECT rev, op, author_kind, author_ref, via, reason
                FROM definition_revisions
                WHERE kind = 'automation' AND ref = :ref
                ORDER BY rev
            """), {"ref": str(automation_id)})).mappings().all()
        assert [row["rev"] for row in revisions] == [1, 2, 3]
        assert revisions[1]["author_kind"] == "token"
        assert revisions[1]["author_ref"] == f"token:{writer['id']}"
        assert revisions[1]["via"] == "mcp"
        assert revisions[1]["reason"] == "First MCP edit"
        assert revisions[2]["reason"] == "Retry with the current base_rev"

        writer_audit = await audit_rows(engine, writer["id"])
        assert [row["action"] for row in writer_audit] == [
            "hive.automation.create",
            "hive.automation.update",
            "hive.automation.update",
            "hive.automation.update",
        ]
        assert all(row["ok"] for row in writer_audit)
        assert "conflict" in (writer_audit[2]["result_summary"] or "")

    asyncio.run(scenario())


@requires_database
def test_validation_guardrail_and_action_errors_are_tool_results_audited_and_redacted(database):
    async def scenario():
        engine = database
        app = make_app(engine)
        writer = await make_token(engine, scope="full", can_write=True)
        missing_ref = f"missing-{uuid.uuid4().hex[:8]}"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            invalid = await call_tool(client, "hive.automation.update", {
                "ref": "fixture", "patch": {},
            }, token=writer["token"])
            invalid_result = tool_result(invalid)
            assert invalid_result["isError"] is True
            assert "invalid" in invalid_result["content"][0]["text"].lower()

            not_found = await call_tool(client, "hive.automation.update", {
                "ref": missing_ref, "base_rev": 1, "patch": {},
                "reason": "Valid reason for a missing automation",
            }, token=writer["token"])
            not_found_result = tool_result(not_found)
            assert not_found_result["isError"] is True
            assert "not_found" in not_found_result["content"][0]["text"]

            guardrail = await call_tool(client, "hive.prompt.set", {
                "key": "agent_runs.system", "body": "Changed body.", "base_rev": 0,
            }, token=writer["token"])
            guardrail_result = tool_result(guardrail)
            assert guardrail_result["isError"] is True
            assert "reason" in guardrail_result["content"][0]["text"].lower()

            redacted = await call_tool(client, "hive.automation.update", {
                "ref": "fixture", "base_rev": 1,
                "authorization": HEADER_SECRET,
                "reason": f"use {SECRET_TOKEN}",
            }, token=writer["token"])
            assert tool_result(redacted)["isError"] is True

        writer_audit = await audit_rows(engine, writer["id"])
        assert [(row["action"], row["ok"]) for row in writer_audit] == [
            ("hive.automation.update", False),
            ("hive.automation.update", False),
            ("hive.prompt.set", False),
            ("hive.automation.update", False),
        ]
        assert "not_found" in (writer_audit[1]["result_summary"] or "")
        assert "reason" in (writer_audit[2]["result_summary"] or "").lower()
        raised_args = writer_audit[3]["args"]
        assert raised_args["authorization"] == "[redacted]"
        assert SECRET_TOKEN not in json.dumps(raised_args)
        serialized_audit = json.dumps(writer_audit, default=str)
        assert HEADER_SECRET not in serialized_audit
        assert SECRET_TOKEN not in serialized_audit

    asyncio.run(scenario())


@requires_database
def test_static_deployment_token_is_read_only_and_audited_with_null_token_id(database):
    async def scenario():
        engine = database
        app = make_app(engine)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            read = await call_tool(client, "hive.overview", {}, token=STATIC_TOKEN)
            assert tool_result(read)["isError"] is False
            denied = await call_tool(client, "hive.automation.update", {
                "ref": "fixture", "base_rev": 1, "patch": {},
                "reason": "Static token must not write",
            }, token=STATIC_TOKEN)
            assert tool_result(denied)["isError"] is True

        rows = await audit_rows(engine, None)
        update_rows = [row for row in rows if row["action"] == "hive.automation.update"]
        read_rows = [row for row in rows if row["action"] == "hive.overview"]
        assert update_rows and update_rows[-1]["ok"] is False
        assert "forbidden" in (update_rows[-1]["result_summary"] or "").lower()
        assert read_rows and read_rows[-1]["ok"] is True
        assert all(row["token_id"] is None for row in update_rows + read_rows)

    asyncio.run(scenario())


@requires_database
def test_missing_invalid_and_revoked_tokens_get_401_without_leaking_the_token(database):
    async def scenario():
        engine = database
        app = make_app(engine)
        token = await make_token(engine, scope="full", can_write=True)
        invalid = "rtn_invalid_secret_that_must_not_appear_1234567890"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            missing = await post_rpc(client, "initialize", {}, token=None)
            assert missing.status_code == 401
            assert missing.headers.get("www-authenticate") == "Bearer"

            bad = await post_rpc(client, "initialize", {}, token=invalid)
            assert bad.status_code == 401
            assert invalid not in bad.text
            assert STATIC_TOKEN not in bad.text

            wrong_scheme = await client.post(
                "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers={"Authorization": "Basic fixture-secret"},
            )
            assert wrong_scheme.status_code == 401
            assert "fixture-secret" not in wrong_scheme.text

            revoked = await api_tokens.revoke(
                engine, token["id"], username="mcp-admin-fixture", is_admin=True,
            )
            assert revoked is True
            refused = await post_rpc(client, "tools/list", {}, token=token["token"])
            assert refused.status_code == 401
            assert token["token"] not in refused.text

    asyncio.run(scenario())


def test_mcp_route_is_mounted_and_additive_in_openapi():
    app = create_app()
    assert "/mcp" in app.openapi()["paths"]
    assert "post" in app.openapi()["paths"]["/mcp"]
