"""W2-14 probe action and console route tests.

Every test is offline: HTTP goes through ``httpx.MockTransport``, the URL uses a literal
public IP so no DNS lookup happens, and the database tests use the disposable PostgreSQL
server offered by ``tools/fresh_install_db.py``.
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

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.hive import actions, probes
from biflok.hive.context import CallContext
from biflok.hive.probes import KINDS
from biflok.hive.probes.base import Observation
from biflok.hive.probes.describe import FIELD_KINDS
from biflok.hive.probes.rate import RateLimit
from biflok.hive.schema import ProbeSpec
from biflok.settings_store import SecretBox, write_home_assistant_row

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w214_probe_actions_[0-9a-f]{12}")
PUBLIC_URL = "https://93.184.216.34/status"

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


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w214_probe_actions_{uuid.uuid4().hex[:12]}"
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
def reset_rate_limiter():
    probes.reset()
    yield
    probes.reset()


def stub_state(*, status: int = 200, db=None, settings=None, payload: bytes = b"down"):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, content=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    state = SimpleNamespace(
        client=client,
        db=db,
        settings=settings or SimpleNamespace(web_fetch_user_agent="FixtureBot/1.0"),
        secret_box=None,
    )
    return state, requests, client


# ---------------------------------------------------------------------------
# probe.kinds.
# ---------------------------------------------------------------------------


EXPECTED_KINDS = {
    "http": {
        "fields": ["url", "mode", "selector", "json_path", "pattern"],
        "rate": (30, 3600, "host"),
    },
    "rss": {"fields": ["url"], "rate": (12, 3600, "host")},
    "github_release": {
        "fields": ["repo", "include_prereleases"],
        "rate": (50, 3600, "global"),
    },
    "pypi": {"fields": ["package"], "rate": (60, 3600, "global")},
    "npm": {"fields": ["package"], "rate": (60, 3600, "global")},
    "docker_tag": {"fields": ["image", "tag_pattern"], "rate": (30, 3600, "global")},
    "ha_state": {"fields": ["entity_id", "attribute"], "rate": (60, 3600, "host")},
    "syndex": {"fields": ["query", "filter"], "rate": (12, 3600, "host")},
}


def test_probe_kinds_returns_every_builtin_with_fields_and_rates():
    result = run(actions.call(
        "probe.kinds", {}, CallContext.for_person("fixture", is_admin=True),
    ))
    described = result["kinds"]
    assert [item["name"] for item in described] == [
        "http", "rss", "github_release", "pypi", "npm", "docker_tag", "ha_state", "syndex",
    ]
    by_name = {item["name"]: item for item in described}
    for name, expected in EXPECTED_KINDS.items():
        entry = by_name[name]
        assert [field["name"] for field in entry["fields"]] == expected["fields"], name
        for descriptor in entry["fields"]:
            assert set(descriptor) >= {"name", "label", "kind"}
            assert descriptor["label"]
            assert descriptor["kind"] in FIELD_KINDS
            if descriptor["kind"] == "select":
                assert descriptor["options"]
                assert all(isinstance(option, str) for option in descriptor["options"])
        calls, per_seconds, scope = expected["rate"]
        assert entry["rate"] == {
            "calls": calls, "per_seconds": per_seconds, "scope": scope,
        }, name


def test_probe_kinds_select_options_match_the_schema_choices():
    result = run(actions.call(
        "probe.kinds", {}, CallContext.for_person("fixture", is_admin=True),
    ))
    by_name = {item["name"]: item for item in result["kinds"]}
    def field_options(kind: str, field_name: str) -> list[str]:
        field = next(
            item for item in by_name[kind]["fields"] if item["name"] == field_name
        )
        return field["options"]

    assert field_options("http", "mode") == [
        "status", "hash", "selector", "json_path", "regex",
    ]
    assert field_options("github_release", "include_prereleases") == ["false", "true"]
    assert field_options("syndex", "query") == ["incidents", "health"]


# ---------------------------------------------------------------------------
# probe.test.
# ---------------------------------------------------------------------------


def test_probe_test_runs_an_http_status_fetch_and_stores_nothing():
    async def scenario():
        state, requests, client = stub_state(status=503)
        context = CallContext.for_person("fixture", is_admin=True)
        context.extra["state"] = state
        try:
            result = await actions.call("probe.test", {
                "probe": {"kind": "http", "url": PUBLIC_URL, "mode": "status"},
            }, context)
        finally:
            await client.aclose()
        assert result == {"display": "HTTP 503", "value": {"status": 503}}
        assert len(requests) == 1
        assert str(requests[0].url) == PUBLIC_URL
        assert requests[0].headers["user-agent"] == "FixtureBot/1.0"
        assert state.db is None

    run(scenario())


def test_probe_test_rejects_unknown_kind_and_invalid_specs():
    async def scenario():
        state, _, client = stub_state()
        context = CallContext.for_person("fixture", is_admin=True)
        context.extra["state"] = state
        try:
            with pytest.raises(actions.ActionError) as error:
                await actions.call("probe.test", {"probe": {"kind": "bogus"}}, context)
            assert error.value.code == "invalid"
            assert "Unknown probe kind" in str(error.value)

            for spec in (
                {"kind": "http", "url": PUBLIC_URL},
                {"kind": "http", "url": PUBLIC_URL, "mode": "status", "unknown": True},
                {"kind": "pypi", "package": "fixture-pkg", "repo": "owner/name"},
            ):
                with pytest.raises(actions.ActionError) as error:
                    await actions.call("probe.test", {"probe": spec}, context)
                assert error.value.code == "invalid", spec
                assert error.value.message
        finally:
            await client.aclose()

    run(scenario())


def test_probe_test_without_a_runtime_state_is_unavailable():
    context = CallContext.for_person("fixture", is_admin=True)
    with pytest.raises(actions.ActionError) as error:
        run(actions.call("probe.test", {
            "probe": {"kind": "http", "url": PUBLIC_URL, "mode": "status"},
        }, context))
    assert error.value.code == "unavailable"
    assert "runtime" in str(error.value) or "state" in str(error.value)


def test_probe_test_honours_the_rate_limit_and_defers():
    async def scenario():
        name = "fixture_rate_probe"
        class FakeRateKind:
            def __init__(self) -> None:
                self.name = name
                self.spec = ProbeSpec
                self.rate = RateLimit(calls=1, per_seconds=3600, scope="global")

            async def fetch(self, spec, http, ctx) -> Observation:
                return Observation(value={"v": 1}, display="v1")

            def compare(self, before, after, spec):
                return None

        probes.register(FakeRateKind())
        state, _, client = stub_state()
        context = CallContext.for_person("fixture", is_admin=True)
        context.extra["state"] = state
        try:
            first = await actions.call(
                "probe.test", {"probe": {"kind": name}}, context,
            )
            assert first == {"display": "v1", "value": {"v": 1}}
            with pytest.raises(actions.ActionError) as error:
                await actions.call("probe.test", {"probe": {"kind": name}}, context)
            assert error.value.code == "unavailable"
            message = error.value.message.lower()
            assert "rate" in message or "retry" in message
        finally:
            KINDS.pop(name, None)
            probes.reset(name)
            await client.aclose()

    run(scenario())


@requires_database
def test_probe_test_writes_no_probe_state_or_revisions_with_a_database(database):
    async def scenario():
        engine = database

        async def counts() -> tuple[int, int]:
            async with engine.connect() as connection:
                probe_rows = int(await connection.scalar(
                    text("SELECT count(*) FROM probe_state")
                ) or 0)
                revisions = int(await connection.scalar(
                    text("SELECT count(*) FROM definition_revisions")
                ) or 0)
            return probe_rows, revisions

        before = await counts()
        state, _, client = stub_state(status=200, db=engine)
        context = CallContext.for_person("fixture", is_admin=True, engine=engine)
        context.extra["state"] = state
        try:
            result = await actions.call("probe.test", {
                "probe": {"kind": "http", "url": PUBLIC_URL, "mode": "status"},
            }, context)
        finally:
            await client.aclose()
        assert result == {"display": "HTTP 200", "value": {"status": 200}}
        assert await counts() == before

    run(scenario())


@requires_database
def test_probe_test_rejects_a_blocklisted_ha_entity_through_the_database(database):
    async def scenario():
        engine = database
        value = {
            "url": "https://ha.example",
            "verify_tls": True,
            "token": None,
            "control": {
                "enabled": True,
                "mode": "blocklist",
                "allowlist": [],
                "blocklist": ["sensor.blocked"],
            },
        }

        async def setup() -> None:
            async with engine.begin() as connection:
                await write_home_assistant_row(
                    connection, "fixture", "home_assistant_control", value,
                )

        async def cleanup() -> None:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM settings WHERE key = 'home_assistant'"
                ))
                await connection.execute(text(
                    "DELETE FROM settings_revisions WHERE section = 'home_assistant_control'"
                ))

        await setup()
        state, _, client = stub_state(db=engine)
        context = CallContext.for_person("fixture", is_admin=True, engine=engine)
        context.extra["state"] = state
        try:
            with pytest.raises(actions.ActionError) as error:
                await actions.call("probe.test", {
                    "probe": {"kind": "ha_state", "entity_id": "sensor.blocked"},
                }, context)
            assert error.value.code == "invalid"
            assert "blocklist" in str(error.value)

            allowed_state, _, allowed_client = stub_state(status=200, db=engine)
            allowed_context = CallContext.for_person("fixture", is_admin=True, engine=engine)
            allowed_context.extra["state"] = allowed_state
            try:
                # The allowed entity passes schema validation and reaches the fetch step,
                # which then fails without a live Home Assistant connection.
                with pytest.raises(actions.ActionError) as error:
                    await actions.call("probe.test", {
                        "probe": {"kind": "ha_state", "entity_id": "sensor.allowed"},
                    }, allowed_context)
                assert error.value.code == "unavailable"
                assert "blocklist" not in str(error.value).lower()
            finally:
                await allowed_client.aclose()
        finally:
            await client.aclose()
            await cleanup()

    run(scenario())


# ---------------------------------------------------------------------------
# Console routes.
# ---------------------------------------------------------------------------


@requires_database
def test_console_probe_routes_return_shapes_and_error_codes(database):
    async def scenario():
        engine = database
        person = f"probe-route-{uuid.uuid4().hex[:10]}"
        username = f"probe-admin-{uuid.uuid4().hex[:8]}"
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind)
                VALUES (:person, 'Probe route fixture', 'adult')
            """), {"person": person})
            await connection.execute(text(
                "INSERT INTO local_users (username, password_hash, role) VALUES (:u, 'x', 'admin')"
            ), {"u": username})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:p, 'console_user', :u, 'verified')
            """), {"p": person, "u": username})

        state, _, probe_client = stub_state(status=200)
        app = create_app()
        app.state.db = engine
        app.state.client = state.client
        app.state.settings = SimpleNamespace(web_fetch_user_agent="FixtureBot/1.0")
        app.state.configured_tools = []
        app.state.secret_box = SecretBox(None)

        async def admin():
            return {"username": username, "role": "admin"}

        app.dependency_overrides[auth.require_admin] = admin

        async def cleanup() -> None:
            async with engine.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM person_identities WHERE person_key = :p"
                ), {"p": person})
                await connection.execute(text(
                    "DELETE FROM local_users WHERE username = :u"
                ), {"u": username})
                await connection.execute(text(
                    "DELETE FROM people WHERE key = :p"
                ), {"p": person})

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
            ) as client:
                kinds = await client.get("/admin/api/hive/probes/kinds")
                assert kinds.status_code == 200, kinds.text
                names = {item["name"] for item in kinds.json()["kinds"]}
                assert set(EXPECTED_KINDS) <= names

                tested = await client.post("/admin/api/hive/probes/test", json={
                    "probe": {"kind": "http", "url": PUBLIC_URL, "mode": "status"},
                })
                assert tested.status_code == 200, tested.text
                assert tested.json() == {
                    "display": "HTTP 200", "value": {"status": 200},
                }

                invalid = await client.post("/admin/api/hive/probes/test", json={
                    "probe": {"kind": "http", "url": PUBLIC_URL},
                })
                assert invalid.status_code == 422, invalid.text
                detail = invalid.json()["detail"]
                assert detail["code"] == "invalid" and detail["message"]

                unknown = await client.post("/admin/api/hive/probes/test", json={
                    "probe": {"kind": "bogus"},
                })
                assert unknown.status_code == 422, unknown.text
                unknown_detail = unknown.json()["detail"]
                assert unknown_detail["code"] == "invalid"
                assert "Unknown probe kind" in unknown_detail["message"]
        finally:
            await probe_client.aclose()
            await cleanup()

    run(scenario())
