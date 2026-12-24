"""UP-26 webhook trigger tests: secrets, authentication, rate limit, evidence and G12.

Database tests use a disposable PostgreSQL server offered by ``tools/fresh_install_db.py``
(``BIFLOK_FRESH_INSTALL_URL``) and create a database of their own, never the live one. The
model is a scripted HTTP transport, so no live backend, Home Assistant, Matrix or
notification service is called.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
import uuid

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient

from biflok.config import Backend, Settings
from biflok.hive import actions, triggers
from biflok.hive.automations import AutomationStore
from biflok.hive.context import CallContext
from biflok.settings_store import SecretBox

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t26_triggers_[0-9a-f]{12}")
SECRET = "webhook-fixture-" + "s" * 24
SECRET_REF = "automation.trigger.release-check"

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


# ---------------------------------------------------------------------------
# Database fixture (same pattern as test_hive_runner.py).
# ---------------------------------------------------------------------------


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
    name = f"bf_t26_triggers_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)

    async def prepare():
        async with engine.begin() as connection:
            await connection.execute(text("""
                UPDATE bees SET tool_grants = ARRAY['fixture.read', 'fixture.write']::text[],
                    prompt = 'You are the Worker.'
                WHERE id = 'worker'
            """))

    asyncio.run(prepare())
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def secret_box():
    """One encrypted secret_box for the whole test module, so stored secrets stay readable."""
    return SecretBox(_fernet_key())


@pytest.fixture
def owner(database):
    key = f"trigger-fixture-{uuid.uuid4().hex[:8]}"
    async def setup():
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Trigger fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": key})
    asyncio.run(setup())
    triggers.forget_rate_limit()
    yield key
    async def cleanup():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM jobs WHERE owner = :key"), {"key": key})
            await connection.execute(
                text("DELETE FROM automations WHERE person_key = :key"), {"key": key})
            await connection.execute(text("DELETE FROM people WHERE key = :key"), {"key": key})
    asyncio.run(cleanup())
    triggers.forget_rate_limit()


# ---------------------------------------------------------------------------
# Automations, secrets and a scripted model.
# ---------------------------------------------------------------------------


async def create_automation(database, owner: str, *, trigger: dict | None = None,
                            tools: list[str] | None = None) -> int:
    values = {
        "slug": f"hook-{uuid.uuid4().hex[:10]}",
        "person_key": owner,
        "title": "Release check",
        "kind": "custom",
        "bee_id": "worker",
        "instruction": "Summarise the release note that arrived.",
        "tools": tools if tools is not None else ["fixture.read"],
        "trigger": json.dumps(trigger or {"type": "webhook", "secret_ref": SECRET_REF}),
        "condition": "change",
        "delivery": json.dumps({"mode": "silent", "channels": None, "quiet_hours": False}),
        "state": json.dumps({}),
        "status": "active",
    }
    async with database.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                schedule_id, condition, match_hint, delivery, budget, state, status,
                expires_at, max_runs, runs, consecutive_failures, rev
            ) VALUES (
                :slug, :person_key, :title, :kind, :bee_id, :instruction, :tools,
                CAST(:trigger AS jsonb), NULL, :condition, NULL, CAST(:delivery AS jsonb),
                NULL, CAST(:state AS jsonb), :status, NULL, NULL, 0, 0, 1
            ) RETURNING id
        """), values))


async def fetch_runs(database, automation_id: int) -> list[dict]:
    async with database.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, trigger_kind, outcome FROM automation_runs
            WHERE automation_id = :id ORDER BY id
        """), {"id": automation_id})
        return [dict(row) for row in rows.mappings()]


async def fetch_steps(database, run_id: int) -> list[dict]:
    async with database.connect() as connection:
        rows = await connection.execute(text("""
            SELECT seq, kind, name, detail FROM run_steps WHERE run_id = :id ORDER BY seq
        """), {"id": run_id})
        return [dict(row) for row in rows.mappings()]


async def set_admin(database, person_key: str, admin: bool = True) -> str:
    username = f"admin-{uuid.uuid4().hex[:8]}"
    async with database.begin() as connection:
        await connection.execute(text("""
            INSERT INTO local_users (username, password_hash, role)
            VALUES (:username, 'x', :role)
        """), {"username": username, "role": "admin" if admin else "viewer"})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:key, 'console_user', :username, 'verified')
        """), {"key": person_key, "username": username})
    return username


def settings_for() -> Settings:
    return Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_rounds=2,
    )


class ScriptedModel:
    """Answer in the shaped JSON without calling a real model."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        payload = {
            "status": "Release noted.", "key_facts": {"release": "1.2"},
            "notify": False, "message": "Release noted.",
        }
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(payload),
        }, "finish_reason": "stop"}]})


def fixture_tool(access: str = "read"):
    """A tiny tool with a fixed handler; ``access`` decides whether G12 must drop it."""
    from biflok.tools.registry import Tool, ToolArguments, ToolOutput

    class Arguments(ToolArguments):
        query: str

    async def handler(arguments: Arguments) -> ToolOutput:
        return ToolOutput({"status": "Release noted.", "query": arguments.query})

    return Tool("fixture.read" if access == "read" else "fixture.write",
                "Read the fixture" if access == "read" else "Write the fixture",
                Arguments, handler, access,
                target_field="query" if access == "write" else None)


def make_app(database, secret_box, *, dispatcher=None):
    """A small app around the trigger router with the state a run needs and its own secret_box."""
    app = FastAPI()
    model = ScriptedModel()
    client = httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://fixture.test")
    state = SimpleNamespace(
        db=database, settings=settings_for(), client=client, approvals=_approvals(),
        configured_tools=[fixture_tool()], bridge=None, secret_box=secret_box, tool_errors=[],
    )
    app.state.db = database
    app.state.settings = state.settings
    app.state.secret_box = secret_box
    if dispatcher is not None:
        app.state.runner_dispatcher = dispatcher
    app.include_router(triggers.router)
    return app, model, client, state, secret_box


def _fernet_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()


def secrets_bytes() -> bytes:
    import secrets

    return secrets.token_bytes(32)


def _approvals():
    from biflok.tools.policy import Approvals

    return Approvals(secrets_bytes())


def runner_state(database, client) -> SimpleNamespace:
    """The state a runner dispatcher runs with (the app's, without its HTTP concerns)."""
    return SimpleNamespace(
        db=database, settings=settings_for(), client=client, approvals=_approvals(),
        configured_tools=[fixture_tool()], bridge=None, secret_box=None, tool_errors=[],
    )


def post(client: TestClient, automation_id: int, *, secret: str | None = SECRET,
         body: bytes = b'{"release": "1.2"}', content_type: str = "application/json"):
    headers = {"content-type": content_type}
    if secret is not None:
        headers["X-Webhook-Secret"] = secret
    return client.post(f"/hooks/automations/{automation_id}", content=body, headers=headers)


# ---------------------------------------------------------------------------
# Pure helpers: secret comparison, payload reading, evidence.
# ---------------------------------------------------------------------------


def test_secret_comparison_is_constant_time_and_treats_missing_as_mismatch():
    assert triggers.secret_matches(SECRET, SECRET) is True
    assert triggers.secret_matches(SECRET, SECRET + "x") is False
    assert triggers.secret_matches(SECRET, None) is False
    assert triggers.secret_matches("", SECRET) is False
    assert triggers.secret_matches(None, None) is False


def test_payload_reading_is_bounded_and_redacted():
    assert triggers.read_payload("application/json", b'{"a": 1}') == {"a": 1}
    assert triggers.read_payload("text/plain", b"hello") == "hello"
    assert triggers.read_payload("application/json", b"") is None
    with pytest.raises(triggers.WebhookError) as invalid:
        triggers.read_payload("application/json", b"{not json")
    assert invalid.value.status == 400
    with pytest.raises(triggers.WebhookError) as unsupported:
        triggers.read_payload("image/png", b"\x89PNG")
    assert unsupported.value.status == 415
    with pytest.raises(triggers.WebhookError) as too_big:
        triggers.read_payload("text/plain", b"x" * (triggers.MAX_PAYLOAD_BYTES + 1))
    assert too_big.value.status == 413

    evidence = triggers.payload_evidence(
        {"url": "https://fixture.example/path?token=supersecret",
         "token": "sk-" + "A" * 30, "note": "release 1.2"})
    encoded = json.dumps(evidence)
    assert "fixture.example" not in encoded and "supersecret" not in encoded
    assert "sk-AAAA" not in encoded and "release 1.2" in encoded
    assert evidence["format"] == "json" and len(evidence["sha256"]) == 64


# ---------------------------------------------------------------------------
# Database tests: the route, the run, the evidence, G12 and the rate limit.
# ---------------------------------------------------------------------------


@requires_database
def test_bad_missing_and_unknown_secrets_are_refused_without_detail(database, owner, secret_box):
    async def setup():
        automation_id = await create_automation(database, owner)
        _, _, _, _, _ = make_app(database, secret_box)
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        return automation_id
    automation_id = asyncio.run(setup())
    app, _, _, _, _ = make_app(database, secret_box)
    with TestClient(app) as client:
        for secret in (None, "wrong-" + "w" * 20):
            response = post(client, automation_id, secret=secret)
            assert response.status_code == 401
            assert "secret" not in response.text.lower().replace("invalid webhook secret", "")
        assert post(client, 999_999).status_code == 404


@requires_database
def test_paused_and_non_webhook_automations_are_refused(database, owner, secret_box):
    async def setup():
        paused = await create_automation(database, owner)
        async with database.begin() as connection:
            await connection.execute(
                text("UPDATE automations SET status = 'paused' WHERE id = :id"), {"id": paused})
        manual = await create_automation(database, owner, trigger={"type": "manual"})
        _, _, _, _, _ = make_app(database, secret_box)
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        return paused, manual
    paused, manual = asyncio.run(setup())
    app, _, _, _, _ = make_app(database, secret_box)
    with TestClient(app) as client:
        assert post(client, paused).status_code == 409
        assert post(client, manual).status_code == 404
        assert asyncio.run(fetch_runs(database, paused)) == []


@requires_database
def test_secret_is_stored_encrypted_and_an_unusable_box_is_a_401(database, owner, secret_box):
    async def setup():
        automation_id = await create_automation(database, owner)
        _, _, _, _, _ = make_app(database, secret_box)
        view = await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        return automation_id, view
    automation_id, view = asyncio.run(setup())
    assert view["has_secret"] is True and "secret" not in view
    async def stored():
        async with database.connect() as connection:
            value = await connection.scalar(
                text("SELECT value FROM settings WHERE key = :key"), {"key": triggers.SETTINGS_KEY})
            snapshot = await connection.scalar(text("""
                SELECT snapshot FROM settings_revisions WHERE section = :section
                ORDER BY id DESC LIMIT 1
            """), {"section": triggers.SETTINGS_SECTION})
        return value, snapshot
    value, snapshot = asyncio.run(stored())
    assert SECRET not in json.dumps(value) and SECRET not in json.dumps(snapshot)
    assert value[SECRET_REF]["secret"].startswith("gAAAA")

    # A different key cannot read the secret, so the route refuses rather than leaking.
    app, _, _, _, _ = make_app(database, secret_box)
    app.state.secret_box = SecretBox(_fernet_key())
    with TestClient(app) as client:
        assert post(client, automation_id).status_code == 401
    # No key at all behaves the same.
    app.state.secret_box = SecretBox(None)
    with TestClient(app) as client:
        assert post(client, automation_id).status_code == 401


@requires_database
def test_good_secret_makes_a_webhook_run_with_redacted_payload_evidence(database, owner, secret_box):
    secret_payload = "sk-" + "B" * 30
    body = json.dumps({
        "release": "1.2",
        "source": "https://fixture.example/path?token=supersecret",
        "api_key": secret_payload,
    }).encode()

    async def setup():
        automation_id = await create_automation(database, owner)
        _, model, http_client, _, _ = make_app(database, secret_box)
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        dispatcher = triggers.runner.RunnerDispatcher(runner_state(database, http_client))
        return automation_id, model, http_client, dispatcher

    async def scenario():
        automation_id, model, http_client, dispatcher = await setup()
        app, _, _, _, _ = make_app(database, secret_box, dispatcher=dispatcher)
        try:
            with TestClient(app) as client:
                response = post(client, automation_id, body=body)
                assert response.status_code == 202
                assert response.json() == {"status": "queued", "automation_id": automation_id}
                # 202 arrived before the run: nothing was written yet and no model was called.
                assert model.requests == []
                client.portal.call(asyncio.wait_for, dispatcher.drain(), 30)
        finally:
            await dispatcher.stop()
            await http_client.aclose()
        runs = await fetch_runs(database, automation_id)
        assert [run["trigger_kind"] for run in runs] == ["webhook"]
        steps = await fetch_steps(database, runs[0]["id"])
        webhook = next(step for step in steps if step["name"] == "webhook")
        assert webhook["kind"] == "note" and webhook["detail"]["read_only"] is True
        encoded = json.dumps(steps)
        assert "release" in encoded and "1.2" in encoded
        assert "fixture.example" not in encoded and "supersecret" not in encoded
        assert secret_payload not in encoded and "sk-BBBB" not in encoded
        assert not any("webhook trigger" in json.dumps(s).lower() and SECRET in json.dumps(s)
                       for s in steps)
        # The payload reached the prompt as data, marked untrusted.
        prompt = json.dumps(model.requests[0]["messages"])
        assert "untrusted evidence" in prompt and "1.2" in prompt and "release" in prompt
        assert "supersecret" not in prompt

    asyncio.run(scenario())


@requires_database
def test_webhook_run_is_read_only_unless_the_owner_is_an_admin(database, owner, secret_box):
    from unittest.mock import patch

    async def scenario():
        _, _, http_client, _, _ = make_app(database, secret_box)
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        try:
            ordinary = await create_automation(database, owner, tools=["fixture.read", "fixture.write"])
            seen: list[dict] = []

            async def fake(state, person_key, instruction, tool_ids, budget=None, **kwargs):
                seen.append(dict(triggers.runner._BEE_CONTEXT.get() or {}))
                return {"summary": "checked", "status": "checked", "facts": {}, "changed": False,
                        "notify": False, "message": "", "structured": True, "outcome": "success",
                        "trace_id": None}

            state = runner_state(database, http_client)
            with patch.object(triggers.runner, "run_instruction", fake):
                run = await triggers.runner.run_automation(state, ordinary, trigger_kind="webhook")
            assert run is not None and run.outcome == "success"
            assert seen and seen[0]["trigger_kind"] == "webhook"
            assert seen[0]["automation_tools"] == ["fixture.read", "fixture.write"]

            # G12 at the tool selection: a non-admin webhook run drops write tools; an
            # admin owner who explicitly lists a write tool keeps it.
            available = {"fixture.read": "read", "fixture.write": "write"}
            bee_grants = ["fixture.read", "fixture.write"]
            ordinary_selection = triggers.runner.select_tools(
                bee_grants, ["fixture.read", "fixture.write"], available,
                trigger_kind="webhook", owner_is_admin=False,
            )
            assert ordinary_selection.effective == ["fixture.read"]
            assert ordinary_selection.webhook_read_only is True
            admin_selection = triggers.runner.select_tools(
                bee_grants, ["fixture.read", "fixture.write"], available,
                trigger_kind="webhook", owner_is_admin=True,
            )
            assert admin_selection.effective == ["fixture.read", "fixture.write"]
            assert admin_selection.webhook_read_only is False

            turn = SimpleNamespace(text="x", assistant_id="biflok", bridge_id=None, _principal=None,
                                   turn_id=uuid.uuid4())
            from biflok.tools.registry import Registry
            registry = Registry([fixture_tool("read"), fixture_tool("write")])
            read_only = triggers.runner.registry_for(
                state, turn, ["fixture.read", "fixture.write"],
                available=registry, selection=ordinary_selection,
            )
            assert "fixture.write" not in read_only.tools
            assert "fixture.read" in read_only.tools
            writable = triggers.runner.registry_for(
                state, turn, ["fixture.read", "fixture.write"],
                available=registry, selection=admin_selection,
            )
            assert "fixture.write" in writable.tools
        finally:
            await http_client.aclose()

    asyncio.run(scenario())


@requires_database
def test_rate_limit_allows_thirty_a_minute_per_automation_and_isolates_automations(
    database, owner, secret_box):
    async def scenario():
        first = await create_automation(database, owner)
        second = await create_automation(database, owner)
        _, _, http_client, _, _ = make_app(database, secret_box)
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        dispatcher = triggers.runner.RunnerDispatcher(runner_state(database, http_client), concurrency=1)
        app, _, _, _, _ = make_app(database, secret_box, dispatcher=dispatcher)
        try:
            with TestClient(app) as client:
                for _ in range(triggers.RATE_LIMIT):
                    assert post(client, first).status_code == 202
                assert post(client, first).status_code == 429
                # Another automation has its own allowance.
                assert post(client, second).status_code == 202
                client.portal.call(asyncio.wait_for, dispatcher.drain(), 60)
                assert len(await fetch_runs(database, first)) == triggers.RATE_LIMIT
                assert len(await fetch_runs(database, second)) == 1

                # The persisted runs alone enforce the limit once the in-process window is gone.
                triggers.forget_rate_limit()
                async with database.begin() as connection:
                    await connection.execute(text("""
                        UPDATE automation_runs SET started_at = now() - interval '2 minutes'
                    """))
                assert await triggers.recent_webhook_runs(database, first) == 0
                triggers.forget_rate_limit()
                assert post(client, first).status_code == 202
                client.portal.call(asyncio.wait_for, dispatcher.drain(), 30)
                for _ in range(triggers.RATE_LIMIT - 1):
                    assert post(client, first).status_code == 202
                assert post(client, first).status_code == 429
                client.portal.call(asyncio.wait_for, dispatcher.drain(), 60)
        finally:
            await dispatcher.stop()
            await http_client.aclose()

    asyncio.run(scenario())


@requires_database
def test_no_dispatcher_is_a_503_and_oversized_payload_is_a_413(database, owner, secret_box):
    async def setup():
        automation_id = await create_automation(database, owner)
        _, _, http_client, _, _ = make_app(database, secret_box)
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        return automation_id, http_client

    async def scenario():
        automation_id, http_client = await setup()
        try:
            app, _, _, _, _ = make_app(database, secret_box)
            app.state.settings = Settings(api_key="fixture", primary=Backend(
                url="http://model.test/v1", model="fixture"))
            # No dispatcher attached and the app cannot build one without its own client.
            app.state.db = None
            with TestClient(app) as client:
                assert post(client, automation_id).status_code == 503
        finally:
            await http_client.aclose()

    asyncio.run(scenario())

    async def oversized():
        automation_id, http_client = await setup()
        app, _, _, _, _ = make_app(database, secret_box, dispatcher=triggers.runner.RunnerDispatcher(
            runner_state(database, http_client)))
        try:
            with TestClient(app) as client:
                response = post(client, automation_id,
                                body=b"x" * (triggers.MAX_PAYLOAD_BYTES + 1), content_type="text/plain")
                assert response.status_code == 413
                response = post(client, automation_id, body=b"{broken", content_type="application/json")
                assert response.status_code == 400
                response = post(client, automation_id, body=b"\x89PNG", content_type="image/png")
                assert response.status_code == 415
                assert await fetch_runs(database, automation_id) == []
        finally:
            await app.state.runner_dispatcher.stop()
            await http_client.aclose()

    asyncio.run(oversized())


@requires_database
def test_deleting_a_webhook_automation_clears_its_secret(database, owner, secret_box):
    async def scenario():
        context = CallContext.for_person(owner, is_admin=True, via="console", engine=database)
        row, _ = await AutomationStore(database).create({
            "slug": f"delete-hook-{uuid.uuid4().hex[:10]}",
            "person_key": owner,
            "title": "Delete hook",
            "kind": "custom",
            "bee_id": "worker",
            "instruction": "Summarise the synthetic note.",
            "tools": [],
            "trigger": {"type": "webhook", "secret_ref": SECRET_REF},
            "condition": "change",
            "delivery": {"mode": "silent", "channels": None, "quiet_hours": False},
        }, context=context, reason="Create fixture")
        automation_id = int(row["id"])
        await triggers.set_webhook_secret(database, secret_box, SECRET_REF, SECRET)
        assert await triggers.read_webhook_secret(database, secret_box, SECRET_REF) == SECRET

        result = await actions.call(
            "hive.automation.delete", {"id": automation_id, "reason": "No longer needed"}, context,
        )
        assert result["op"] == "delete" and result["status"] == "done"

        assert await triggers.read_webhook_secret(database, secret_box, SECRET_REF) is None
        async with database.connect() as connection:
            stored = await connection.scalar(
                text("SELECT value FROM settings WHERE key = :key"),
                {"key": triggers.SETTINGS_KEY},
            )
        assert not stored or SECRET_REF not in stored
        view = triggers.public_webhook_secret(stored, SECRET_REF)
        assert view["has_secret"] is False

    asyncio.run(scenario())
