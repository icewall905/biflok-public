"""Revision repository checks on a disposable PostgreSQL database."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.hive.revisions import Author, Conflict, Saved, get_rev, history, revert, save

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t13_revisions_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    url = make_url(value).set(drivername="postgresql+asyncpg")
    assert url.database == "postgres"
    return url


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "",
        "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_t13_revisions_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def unique_ref() -> str:
    return uuid.uuid4().hex


def test_save_update_history_and_get_rev(database):
    async def run():
        ref = unique_ref()
        owner = Author("person", "fixture-resident")
        first = await save(database, "bee", ref, {"name": "Scout"}, 0, owner, "console")
        assert isinstance(first, Saved) and first.rev == 1 and first.op == "create"
        second = await save(database, "bee", ref, {"name": "Scout v2"}, 1, Author("bee", "scout"),
                            "chat", reason="Owner asked for a clearer name")
        assert isinstance(second, Saved) and second.rev == 2 and second.op == "update"
        conflict = await save(database, "bee", ref, {"name": "Stale"}, 1, owner, "console")
        assert isinstance(conflict, Conflict)
        assert conflict.rev == 2
        assert conflict.updated_by["author_kind"] == "bee"
        assert conflict.updated_by["author_ref"] == "scout"
        assert (await get_rev(database, "bee", ref, 1))["body"] == {"name": "Scout"}
        assert (await get_rev(database, "bee", ref))["rev"] == 2
        rows = await history(database, "bee", ref)
        assert [row["rev"] for row in rows] == [2, 1]
        assert rows[1]["author_kind"] == "person"

    asyncio.run(run())


def test_concurrent_saves_one_wins_one_conflicts(database):
    async def run():
        ref = unique_ref()
        owner = Author("person", "fixture-resident")
        created = await save(database, "automation", ref, {"title": "Daily"}, 0, owner, "console")
        assert isinstance(created, Saved)
        results = await asyncio.gather(
            save(database, "automation", ref, {"title": "A"}, 1, owner, "console"),
            save(database, "automation", ref, {"title": "B"}, 1, owner, "console"),
        )
        assert sum(isinstance(item, Saved) for item in results) == 1
        assert sum(isinstance(item, Conflict) for item in results) == 1
        conflict = next(item for item in results if isinstance(item, Conflict))
        assert conflict.rev == 2
        latest = await get_rev(database, "automation", ref)
        assert latest["rev"] == 2
        winner = next(item for item in results if isinstance(item, Saved))
        assert latest["body"] == winner.body

    asyncio.run(run())


def test_concurrent_first_create_has_one_winner(database):
    async def run():
        ref = unique_ref()
        owner = Author("person", "fixture-resident")
        results = await asyncio.gather(
            save(database, "prompt", ref, {"body": "A"}, 0, owner, "console"),
            save(database, "prompt", ref, {"body": "B"}, 0, owner, "console"),
        )
        assert sum(isinstance(item, Saved) for item in results) == 1
        assert sum(isinstance(item, Conflict) for item in results) == 1
        conflict = next(item for item in results if isinstance(item, Conflict))
        assert conflict.rev == 1 and conflict.updated_by["rev"] == 1

    asyncio.run(run())


def test_revert_writes_a_new_revision_copying_the_target(database):
    async def run():
        ref = unique_ref()
        owner = Author("person", "fixture-resident")
        await save(database, "automation", ref, {"instruction": "old"}, 0, owner, "console")
        await save(database, "automation", ref, {"instruction": "new"}, 1, owner, "console")
        reverted = await revert(database, "automation", ref, 1, Author("person", "fixture-resident"),
                                "console", base_rev=2)
        assert isinstance(reverted, Saved)
        assert reverted.rev == 3 and reverted.op == "revert"
        assert reverted.body == {"instruction": "old"}
        row = await get_rev(database, "automation", ref, 3)
        assert row["reverted_from"] == 1
        assert row["body"] == {"instruction": "old"}
        rows = await history(database, "automation", ref)
        assert [item["rev"] for item in rows] == [3, 2, 1]
        with pytest.raises(ValueError):
            await revert(database, "automation", ref, 99, owner, "console")

    asyncio.run(run())


def test_validation_matches_the_revision_constraints(database):
    async def run():
        ref = unique_ref()
        with pytest.raises(ValueError):
            await save(database, "unknown", ref, {}, 0, Author("person", "p"), "console")
        with pytest.raises(ValueError):
            await save(database, "bee", ref, {}, 0, Author("person", "p"), "nowhere")
        with pytest.raises(ValueError):
            await save(database, "bee", ref, {}, 0, Author("bee", "scout"), "chat")
        with pytest.raises(ValueError):
            await save(database, "bee", ref, {}, -1, Author("person", "p"), "console")
        saved = await save(database, "bee", ref, {"ok": True}, 0,
                           Author("bee", "scout"), "chat", reason="Valid reason")
        assert isinstance(saved, Saved)
        with pytest.raises(ValueError):
            await save(database, "bee", ref, {"ok": False}, 1, Author("system", "worker"),
                       "migration", reason="   ")

    asyncio.run(run())
