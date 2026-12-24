"""Route inventory checks for the Hive read APIs."""

from __future__ import annotations

import asyncio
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

from biflok import agent_api, auth
from biflok.api import create_app
from biflok.hive.revisions import Author, save

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t15_hive_api_[0-9a-f]{12}")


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
    name = f"bf_t15_hive_api_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))



def test_admin_hive_routes_are_mounted():
    paths = {route.path for route in create_app().routes if hasattr(route, "path")}
    paths |= set(create_app().openapi()["paths"])
    expected = {
        "/admin/api/hive/overview",
        "/admin/api/hive/bees",
        "/admin/api/hive/bees/{bee_id}",
        "/admin/api/hive/bees/{bee_id}/history",
        "/admin/api/hive/automations",
        "/admin/api/hive/automations/{ref}",
        "/admin/api/hive/automations/{ref}/history",
        "/admin/api/hive/runs/{run_id}",
        "/admin/api/hive/prompts",
        "/admin/api/hive/prompts/{key}",
        "/admin/api/hive/tools",
        "/admin/api/hive/changes",
    }
    assert expected <= paths


def test_agent_hive_routes_are_read_only_and_guarded():
    paths = {
        route.path for route in agent_api.router.routes
        if route.path.startswith("/agent/api/hive")
    }
    assert paths == {
        "/agent/api/hive/bees",
        "/agent/api/hive/automations",
        "/agent/api/hive/runs",
        "/agent/api/hive/changes",
    }
    # The one write on /agent/api clears a follow-up mark; nothing else may join it unseen.
    writes = {(route.path, method) for route in agent_api.router.routes for method in route.methods
              if method != "GET"}
    assert writes == {("/agent/api/turns/{turn_id}/followup", "DELETE")}


def test_the_changes_route_reads_the_revision_log(database):
    async def scenario():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM definition_revisions"))
        edited = await save(database, "bee", "fixture-scout", {"name": "Scout"}, 0,
                            Author("person", "fixture"), "console", reason="UP-15 route fixture")
        app = create_app()
        app.state.db = database

        async def admin():
            return {"username": "fixture", "role": "admin"}

        app.dependency_overrides[auth.require_admin] = admin
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test") as client:
            listed = (await client.get("/admin/api/hive/changes", params={"kind": "bee", "ref": "fixture-scout"}))
            assert listed.status_code == 200
            changes = listed.json()["changes"]
            assert [change["ref"] for change in changes] == ["fixture-scout"]
            assert changes[0]["kind"] == "bee" and changes[0]["rev"] == 1
            assert changes[0]["reason"] == "UP-15 route fixture"
            assert changes[0]["id"] == edited.id

    asyncio.run(scenario())
