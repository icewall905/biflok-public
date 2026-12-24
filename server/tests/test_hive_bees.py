"""Seed bees and reset-to-template checks on a disposable database."""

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

from biflok.hive.bees import BEE_TEMPLATES, reset_bee, seed_bees, template_body
from biflok.hive.revisions import Author, Saved, get_rev, history, save
from biflok.hive.schema import BeeDef

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t31_bees_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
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
    name = f"bf_t31_bees_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_eight_brand_templates_are_valid_bee_definitions():
    assert {item["id"] for item in BEE_TEMPLATES} == {
        "coordinator", "worker", "scout", "archivist", "sentinel", "planner", "verifier", "speaker",
    }
    for item in BEE_TEMPLATES:
        body = template_body(item["id"])
        model = BeeDef.model_validate(body)
        assert model.id == item["id"]
        assert model.seeded_from == item["id"]
        assert len(model.skills) <= 3
        assert item["prompt"]
    coordinator = next(item for item in BEE_TEMPLATES if item["id"] == "coordinator")
    assert "hive.write" in coordinator["tool_grants"]
    assert all("hive.write" not in item["tool_grants"]
               for item in BEE_TEMPLATES if item["id"] != "coordinator")
    for colony_only in ("verifier", "speaker"):
        item = next(entry for entry in BEE_TEMPLATES if entry["id"] == colony_only)
        assert item["tool_grants"] == []
        assert "colony" in item["prompt"].casefold()
    sentinel = next(item for item in BEE_TEMPLATES if item["id"] == "sentinel")
    assert any(grant.startswith("mail.") for grant in sentinel["tool_grants"])
    assert any(grant.startswith("packages.") for grant in sentinel["tool_grants"])


def test_seed_is_idempotent_and_writes_seed_revisions(database):
    async def run():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM bees"))
        first = await seed_bees(database)
        second = await seed_bees(database)
        assert first == 8 and second == 0
        async with database.connect() as connection:
            rows = (await connection.execute(text(
                "SELECT id, role, seeded_from, rev, enabled, owner_person, tool_grants FROM bees ORDER BY id"
            ))).mappings().all()
        assert len(rows) == 8
        assert {row["id"] for row in rows} == {item["id"] for item in BEE_TEMPLATES}
        assert all(row["enabled"] and row["rev"] == 1 and row["seeded_from"] == row["id"] for row in rows)
        assert all(row["owner_person"] is None for row in rows)
        scout = next(row for row in rows if row["id"] == "scout")
        assert set(scout["tool_grants"]) == {"web_search", "web.fetch", "hf.search_models"}
        revisions = await history(database, "bee", "scout")
        assert len(revisions) == 1
        assert revisions[0]["op"] == "seed" and revisions[0]["via"] == "migration"
        assert revisions[0]["author_kind"] == "system" and revisions[0]["reason"]

    asyncio.run(run())


def test_user_edits_survive_restart_and_reset_restores_the_template(database):
    async def run():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM bees"))
        await seed_bees(database)
        edited = await save(
            database, "bee", "scout", {"name": "Custom Scout"}, 1,
            Author("person", "fixture-admin"), "console",
        )
        assert isinstance(edited, Saved) and edited.rev == 2
        async with database.begin() as connection:
            await connection.execute(text(
                "UPDATE bees SET name = 'Custom Scout', prompt = 'Custom prompt', rev = 2 WHERE id = 'scout'"
            ))
        assert await seed_bees(database) == 0
        async with database.connect() as connection:
            row = (await connection.execute(text(
                "SELECT name, prompt, rev FROM bees WHERE id = 'scout'"
            ))).mappings().one()
        assert row["name"] == "Custom Scout" and row["prompt"] == "Custom prompt" and row["rev"] == 2
        reverted = await reset_bee(database, "scout", author=Author("person", "fixture-admin"),
                                   via="console")
        assert isinstance(reverted, Saved)
        assert reverted.rev == 3 and reverted.op == "revert"
        assert reverted.body["name"] == "Scout"
        async with database.connect() as connection:
            row = (await connection.execute(text(
                "SELECT name, prompt, rev FROM bees WHERE id = 'scout'"
            ))).mappings().one()
        assert row["name"] == "Scout" and row["prompt"] == template_body("scout")["prompt"]
        assert row["rev"] == 3
        rows = await history(database, "bee", "scout")
        assert [item["rev"] for item in rows] == [3, 2, 1]
        assert (await get_rev(database, "bee", "scout"))["rev"] == 3

    asyncio.run(run())


def test_seed_upgrades_untouched_migration_placeholders(database):
    async def run():
        async with database.begin() as connection:
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE kind = 'bee'"
            ))
            await connection.execute(text(
                "DELETE FROM bees WHERE id NOT IN ('worker', 'scout', 'sentinel')"
            ))
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, seeded_from, rev)
                VALUES
                    ('worker', 'Worker', 'worker', 'worker', 'honey', 'General household helper.',
                     ARRAY['General','Drafting','Summary']::text[], '', 'primary',
                     ARRAY[]::text[], '{}'::jsonb, true, NULL, 1),
                    ('scout', 'Scout', 'scout', 'scout', 'teal', 'Researches the web for new things.',
                     ARRAY['Research','Search','Sources']::text[], '', 'primary',
                     ARRAY['web_search','web.fetch']::text[], '{}'::jsonb, true, NULL, 1),
                    ('sentinel', 'Sentinel', 'sentinel', 'sentinel', 'bronze',
                     'Watches mail, parcels and the house.', ARRAY['Watch','Mail','Parcels']::text[],
                     '', 'primary', ARRAY['mail.search','mail.read']::text[], '{}'::jsonb,
                     true, NULL, 1)
                ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, role = EXCLUDED.role,
                    mascot = EXCLUDED.mascot, accent = EXCLUDED.accent,
                    description = EXCLUDED.description, skills = EXCLUDED.skills,
                    prompt = EXCLUDED.prompt, model_role = EXCLUDED.model_role,
                    tool_grants = EXCLUDED.tool_grants, budget = EXCLUDED.budget,
                    enabled = EXCLUDED.enabled, seeded_from = NULL, rev = 1, updated_at = now()
            """))
        assert await seed_bees(database) >= 3
        async with database.connect() as connection:
            row = (await connection.execute(text(
                "SELECT name, prompt, tool_grants, seeded_from, rev FROM bees WHERE id = 'sentinel'"
            ))).mappings().one()
        assert row["name"] == "Sentinel"
        assert row["prompt"] == template_body("sentinel")["prompt"]
        assert "web_search" in row["tool_grants"] and "mail.*" in row["tool_grants"]
        assert row["seeded_from"] == "sentinel" and row["rev"] == 1
        assert await seed_bees(database) == 0
        history_rows = await history(database, "bee", "sentinel")
        assert len(history_rows) == 1 and history_rows[0]["op"] == "seed"

    asyncio.run(run())
