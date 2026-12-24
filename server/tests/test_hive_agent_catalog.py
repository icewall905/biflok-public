"""W2-01 agent catalog: kinds, tool packs, roles and effective grants.

Pure tests cover the shared effective-grants union. Database tests use the disposable
PostgreSQL database offered by ``tools/fresh_install_db.py`` through the guardrail
fixtures; the migration test creates its own database at revision 0048 so it can
exercise the 0049 upgrade, downgrade and upgrade again.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.hive import actions, packs
from biflok.hive.bees import effective_grants, template_body
from biflok.hive.context import CallContext

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    admin_context,
    database,
    fixture_registry,
    hive_db,
    make_bee,
    make_person,
    person_context,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"


def _token_context(engine, person: str) -> CallContext:
    return CallContext.for_person(
        person, is_admin=True, via="mcp", author_kind="token",
        author_ref="token:1", token_name="fixture-token", engine=engine,
    )


async def _insert_pack(
    engine, pack_id: str, *, grants: list[str], name: str = "Fixture pack",
    description: str = "Synthetic pack.", seeded_from: str | None = None,
) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO tool_packs (id, name, description, grants, seeded_from, rev)
            VALUES (:id, :name, :description, CAST(:grants AS text[]), :seeded_from, 1)
            ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name,
                description = EXCLUDED.description, grants = EXCLUDED.grants,
                seeded_from = EXCLUDED.seeded_from, rev = 1, updated_at = now()
        """), {
            "id": pack_id, "name": name, "description": description,
            "grants": list(grants), "seeded_from": seeded_from,
        })


async def _delete_pack(engine, pack_id: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE bees SET tool_pack = NULL WHERE tool_pack = :id"),
                                 {"id": pack_id})
        await connection.execute(text("DELETE FROM tool_packs WHERE id = :id"), {"id": pack_id})
        await connection.execute(text(
            "DELETE FROM definition_revisions WHERE kind = 'pack' AND ref = :id"
        ), {"id": pack_id})


async def _insert_bee_row(
    engine, *, bee_id: str, role: str = "custom", mascot: str = "bee", kind: str = "custom",
    tool_grants: list[str] | None = None, tool_pack: str | None = None,
    owner_person: str | None = None,
) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, kind, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, colony_role, owner_person, enabled,
                seeded_from, tool_pack, rev)
            VALUES (:id, :name, :role, :kind, :mascot, 'honey', 'Synthetic catalog bee.',
                ARRAY[]::text[], 'You are a fixture bee.', 'primary', :grants,
                '{}'::jsonb, NULL, :owner, true, NULL, :tool_pack, 1)
        """), {
            "id": bee_id, "name": f"Bee {bee_id}", "role": role, "kind": kind,
            "mascot": mascot, "grants": list(tool_grants or []),
            "tool_pack": tool_pack, "owner": owner_person,
        })


# ---------------------------------------------------------------------------
# Pure effective grants.
# ---------------------------------------------------------------------------


def test_effective_grants_is_the_union_of_pack_and_extras_deterministically():
    bee = {"tool_grants": ["web_search", " ha.* ", "", "web_search", "lists.*"]}
    pack = {"grants": ["lists.*", "web.fetch", "web_search"]}
    assert effective_grants(bee, pack) == ["lists.*", "web.fetch", "web_search", "ha.*"]
    assert effective_grants(bee, None) == ["web_search", "ha.*", "lists.*"]
    assert effective_grants({}, pack) == ["lists.*", "web.fetch", "web_search"]
    assert effective_grants({}, None) == []
    object_bee = SimpleNamespace(tool_grants=["reminders.*"])
    object_pack = SimpleNamespace(grants=["web_search"])
    assert effective_grants(object_bee, object_pack) == ["web_search", "reminders.*"]


# ---------------------------------------------------------------------------
# Pack and role actions.
# ---------------------------------------------------------------------------


def test_pack_actions_list_get_update_conflict_and_revision(hive_db):
    run(_pack_actions_scenario(hive_db))


async def _pack_actions_scenario(engine):
    admin = await make_person(engine)
    other = await make_person(engine)
    ctx = admin_context(engine, admin)
    pack_id = f"pack_{uuid.uuid4().hex[:8]}"
    custom_id = f"custom_{uuid.uuid4().hex[:8]}"
    await _insert_pack(
        engine, pack_id, grants=["web_search"], name="Research pack",
        description="Web research grants.", seeded_from=pack_id,
    )
    await _insert_pack(
        engine, custom_id, grants=["web.fetch"], name="Custom pack",
        description="Admin-made grants.", seeded_from=None,
    )
    try:
        listed = await actions.call("hive.pack.list", {}, ctx)
        by_id = {item["id"]: item for item in listed["packs"]}
        assert set(by_id[pack_id]) == {"id", "name", "description", "grants", "rev", "seeded"}
        assert by_id[pack_id]["seeded"] is True and by_id[pack_id]["grants"] == ["web_search"]
        assert by_id[custom_id]["seeded"] is False

        got = await actions.call("hive.pack.get", {"id": pack_id}, ctx)
        assert got == by_id[pack_id]
        assert await actions.call("hive.pack.get", {"id": "missing_pack"}, ctx) is None

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.pack.update", {
                "id": pack_id, "base_rev": 1, "patch": {"name": "Nope"},
                "reason": "Non-admin pack edit",
            }, person_context(engine, other))
        assert error.value.code == "forbidden"

        updated = await actions.call("hive.pack.update", {
            "id": pack_id, "base_rev": 1,
            "patch": {"name": "Research pack v2", "description": "Updated.",
                      "grants": ["web_search", "web.fetch"]},
            "reason": "Update the synthetic pack",
        }, ctx)
        assert updated == {"id": pack_id, "rev": 2}
        got = await actions.call("hive.pack.get", {"id": pack_id}, ctx)
        assert got["name"] == "Research pack v2" and got["rev"] == 2
        assert got["grants"] == ["web_search", "web.fetch"]
        history = await actions.call("hive.pack.list", {}, ctx)
        assert next(item for item in history["packs"] if item["id"] == pack_id)["rev"] == 2

        async with engine.connect() as connection:
            revisions = (await connection.execute(text("""
                SELECT rev, body, author_kind, reason
                FROM definition_revisions
                WHERE kind = 'pack' AND ref = :ref ORDER BY rev
            """), {"ref": pack_id})).mappings().all()
        assert [row["rev"] for row in revisions] == [1, 2]
        assert revisions[-1]["author_kind"] == "person"
        assert revisions[-1]["body"]["grants"] == ["web_search", "web.fetch"]
        assert revisions[-1]["reason"] == "Update the synthetic pack"

        conflict = await actions.call("hive.pack.update", {
            "id": pack_id, "base_rev": 1, "patch": {"name": "Stale edit"},
            "reason": "Stale pack edit",
        }, ctx)
        assert conflict["conflict"] is True
        assert conflict["id"] == pack_id and conflict["rev"] == 2
        assert conflict["updated_by"]["rev"] == 2

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.pack.update", {
                "id": pack_id, "base_rev": 2, "patch": {"unknown": 1},
                "reason": "Invalid pack patch",
            }, ctx)
        assert error.value.code == "invalid"

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.pack.update", {
                "id": pack_id, "base_rev": 2, "patch": {"name": "No reason"},
            }, _token_context(engine, admin))
        assert error.value.code == "invalid"

        token_edit = await actions.call("hive.pack.update", {
            "id": pack_id, "base_rev": 2, "patch": {"name": "Token rename"},
            "reason": "Synthetic token pack edit",
        }, _token_context(engine, admin))
        assert token_edit == {"id": pack_id, "rev": 3}
    finally:
        await _delete_pack(engine, pack_id)
        await _delete_pack(engine, custom_id)


def test_role_list_returns_role_templates(hive_db):
    run(_role_list_scenario(hive_db))


async def _role_list_scenario(engine):
    admin = await make_person(engine)
    ctx = admin_context(engine, admin)
    result = await actions.call("hive.role.list", {}, ctx)
    roles = {item["id"]: item for item in result["roles"]}
    assert set(roles) == {
        "coordinator", "worker", "scout", "archivist", "sentinel", "planner",
        "verifier", "speaker", "keeper", "pet",
    }
    assert set(roles["scout"]) == {"id", "name", "mascot", "accent"}
    assert roles["keeper"] == {
        "id": "keeper", "name": "Keeper", "mascot": "keeper", "accent": "honey",
    }
    assert roles["pet"] == {"id": "pet", "name": "Pet", "mascot": "pet", "accent": "cream"}
    async with engine.connect() as connection:
        prompts = (await connection.execute(text(
            "SELECT id, default_prompt FROM bee_roles"
        ))).mappings().all()
    for row in prompts:
        assert row["default_prompt"].strip(), row["id"]


# ---------------------------------------------------------------------------
# Bee additive fields, include_roles, and grant-edit guardrails.
# ---------------------------------------------------------------------------


def test_bee_fields_include_roles_and_update_accepts_catalog_fields(hive_db):
    run(_bee_fields_scenario(hive_db))


async def _bee_fields_scenario(engine):
    admin = await make_person(engine)
    other = await make_person(engine)
    ctx = admin_context(engine, admin)
    registry = fixture_registry()
    ctx = admin_context(engine, admin, tool_registry=registry)
    pack_id = f"pack_{uuid.uuid4().hex[:8]}"
    other_pack = f"pack_{uuid.uuid4().hex[:8]}"
    bee_id = f"bee-{uuid.uuid4().hex[:8]}"
    role_bee = f"speaker-{uuid.uuid4().hex[:6]}"
    await _insert_pack(engine, pack_id, grants=["web_search"], seeded_from=pack_id)
    await _insert_pack(engine, other_pack, grants=["web.fetch"], seeded_from=None)
    await _insert_bee_row(
        engine, bee_id=role_bee, role="speaker", mascot="speaker", kind="role",
        tool_grants=[], tool_pack=None,
    )
    try:
        created = await actions.call("hive.bee.create", {
            "id": bee_id, "name": "Catalog Bee", "role": "keeper", "mascot": "keeper",
            "description": "Synthetic catalog bee.", "prompt": "Keep the house.",
            "tool_pack": pack_id, "tool_grants": ["lists.*"],
            "avatar": "keeper-home", "tagline": "Looks after the house",
            "reason": "Create a synthetic catalog bee",
        }, ctx)
        assert created["rev"] == 1

        detail = await actions.call("hive.bee.get", {"id": bee_id}, ctx)
        assert detail["kind"] == "custom" and detail["tool_pack"] == pack_id
        assert detail["avatar"] == "keeper-home" and detail["tagline"] == "Looks after the house"
        assert detail["effective_grants"] == ["web_search", "lists.*"]

        default_list = await actions.call("hive.bee.list", {}, ctx)
        ids = {item["id"] for item in default_list["bees"]}
        assert bee_id in ids and role_bee not in ids
        with_roles = await actions.call("hive.bee.list", {"include_roles": True}, ctx)
        by_id = {item["id"]: item for item in with_roles["bees"]}
        assert role_bee in by_id and by_id[role_bee]["kind"] == "role"
        assert by_id[bee_id]["effective_grants"] == ["web_search", "lists.*"]
        non_admin = await actions.call("hive.bee.list", {}, person_context(engine, other))
        other_ids = {item["id"] for item in non_admin["bees"]}
        assert role_bee not in other_ids

        updated = await actions.call("hive.bee.update", {
            "id": bee_id, "base_rev": 1,
            "patch": {"tool_pack": other_pack, "avatar": "home-2", "tagline": "Updated line"},
            "reason": "Update catalog fields",
        }, ctx)
        assert updated["rev"] == 2
        detail = await actions.call("hive.bee.get", {"id": bee_id}, ctx)
        assert detail["tool_pack"] == other_pack and detail["avatar"] == "home-2"
        assert detail["tagline"] == "Updated line"
        assert detail["effective_grants"] == ["web.fetch", "lists.*"]

        cleared = await actions.call("hive.bee.update", {
            "id": bee_id, "base_rev": 2,
            "patch": {"tool_pack": None, "avatar": None, "tagline": None},
            "reason": "Clear nullable catalog fields",
        }, ctx)
        assert cleared["rev"] == 3
        detail = await actions.call("hive.bee.get", {"id": bee_id}, ctx)
        assert detail["tool_pack"] is None and detail["avatar"] is None
        assert detail["tagline"] is None and detail["effective_grants"] == ["lists.*"]

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.update", {
                "id": bee_id, "base_rev": 3, "patch": {"kind": "pet"},
                "reason": "Try to patch kind",
            }, ctx)
        assert error.value.code == "invalid"

        token_ctx = _token_context(engine, admin)
        for patch in ({"tool_pack": pack_id}, {"tool_grants": ["web_search"]}):
            with pytest.raises(actions.ActionError) as error:
                await actions.call("hive.bee.update", {
                    "id": bee_id, "base_rev": 3, "patch": patch,
                    "reason": "Token tries to change grants",
                }, token_ctx)
            assert error.value.code == "forbidden"

        token_bee = f"token-bee-{uuid.uuid4().hex[:6]}"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.create", {
                "id": token_bee, "name": "Token Bee", "role": "custom",
                "description": "Synthetic.", "tool_grants": ["web_search"],
                "reason": "Token tries to create with grants",
            }, token_ctx)
        assert error.value.code == "forbidden"
        assert await actions.call("hive.bee.get", {"id": token_bee}, ctx) is None
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": bee_id})
            await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": role_bee})
            await connection.execute(text("DELETE FROM definition_revisions WHERE kind = 'bee' AND ref = :id"),
                                     {"id": bee_id})
            await connection.execute(text("DELETE FROM definition_revisions WHERE kind = 'bee' AND ref = :id"),
                                     {"id": role_bee})
        await _delete_pack(engine, pack_id)
        await _delete_pack(engine, other_pack)


# ---------------------------------------------------------------------------
# Pack grants and G2 in automation validation, preview and catalog.
# ---------------------------------------------------------------------------


def test_pack_grants_feed_automation_validation_preview_and_g2(hive_db):
    run(_pack_grants_scenario(hive_db))


async def _pack_grants_scenario(engine):
    admin = await make_person(engine)
    restricted = await make_person(
        engine, rules={
            "verified": {"memory": False, "schedule": True, "device_writes": False},
            "recognized": {"memory": False, "schedule": True, "device_writes": False},
        },
    )
    registry = fixture_registry()
    ctx = admin_context(engine, admin, tool_registry=registry)
    read_pack = f"pack_{uuid.uuid4().hex[:8]}"
    write_pack = f"pack_{uuid.uuid4().hex[:8]}"
    bee_id = f"bee-{uuid.uuid4().hex[:8]}"
    await _insert_pack(engine, read_pack, grants=["fixture.read"], seeded_from=read_pack)
    await _insert_pack(engine, write_pack, grants=["fixture.write"], seeded_from=write_pack)
    await _insert_bee_row(engine, bee_id=bee_id, tool_grants=[], tool_pack=read_pack)
    try:
        assert (await actions.call("hive.tools.catalog", {}, ctx))["tools"]
        definition = {
            "slug": f"pack-auto-{uuid.uuid4().hex[:8]}", "person_key": admin,
            "title": "Pack grant automation", "kind": "watch", "bee_id": bee_id,
            "instruction": "Read the synthetic fixture page.",
            "tools": ["fixture.read"], "trigger": {"type": "manual"},
            "condition": "change",
            "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
        }
        created = await actions.call("hive.automation.create", {
            "definition": definition, "reason": "Create pack-grant automation",
        }, ctx)
        preview = await actions.call("hive.automation.dry_run", {
            "id": created["id"], "reason": "Preview pack-grant automation",
        }, ctx)
        assert preview["effective_tools"] == ["fixture.read"]

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": {**definition, "slug": f"pack-auto-{uuid.uuid4().hex[:8]}",
                               "tools": ["fixture.write"]},
                "reason": "Ask for a tool outside the pack",
            }, ctx)
        assert error.value.code == "invalid"
        assert "not granted to bee" in error.value.message

        # G2: a pack cannot widen an owner past that person's permissions.
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.create", {
                "id": f"owned-{uuid.uuid4().hex[:8]}", "name": "Owned pack bee",
                "role": "custom", "description": "Synthetic.", "owner_person": restricted,
                "tool_pack": write_pack,
                "reason": "Give restricted owner a write pack",
            }, ctx)
        assert error.value.code == "invalid"
        assert "not permitted" in error.value.message

        # The automation owner's permissions also cap tools granted by a pack at validation.
        write_bee = f"bee-{uuid.uuid4().hex[:8]}"
        await _insert_bee_row(engine, bee_id=write_bee, tool_grants=[], tool_pack=write_pack)
        try:
            with pytest.raises(actions.ActionError) as error:
                await actions.call("hive.automation.create", {
                    "definition": {**definition, "slug": f"pack-auto-{uuid.uuid4().hex[:8]}",
                                   "person_key": restricted, "bee_id": write_bee,
                                   "tools": ["fixture.write"]},
                    "reason": "Restricted owner write tool",
                }, ctx)
            assert error.value.code == "invalid"
            assert "not permitted" in error.value.message
        finally:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": write_bee})
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM automations WHERE id = :id"),
                                     {"id": created["id"]})
            await connection.execute(text("DELETE FROM automations WHERE slug = :slug"),
                                     {"slug": definition["slug"]})
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE kind = 'automation' AND ref = :ref"
            ), {"ref": str(created["id"])})
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": bee_id})
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE kind = 'bee' AND ref = :id"
            ), {"id": bee_id})
        await _delete_pack(engine, read_pack)
        await _delete_pack(engine, write_pack)


# ---------------------------------------------------------------------------
# Migration 0049 upgrade / downgrade / upgrade.
# ---------------------------------------------------------------------------


MIGRATION_DATABASE = "bf_w201_catalog_"


def _maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    url = make_url(value).set(drivername="postgresql+asyncpg")
    assert url.database == "postgres"
    return url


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
        [sys.executable, "-m", "alembic", *command],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr or result.stdout


async def _fetch(url: URL, statement: str, values: dict | None = None) -> list[dict]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(text(statement), values or {})
            return [dict(row) for row in result.mappings()]
    finally:
        await engine.dispose()


async def _execute(url: URL, statement: str, values: dict | None = None) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(statement), values or {})
    finally:
        await engine.dispose()


def test_migration_0049_upgrade_downgrade_upgrade():
    url = _maintenance_url()
    name = f"{MIGRATION_DATABASE}{uuid.uuid4().hex[:12]}"
    db_url = url.set(database=name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    try:
        _alembic(url, name, "upgrade", "0048_token_write_audit")
        # 0047 seeded three placeholders; add the remaining seeded brand bees so the
        # backfill has both builtin and role rows to classify.
        for bee_id in ("coordinator", "speaker", "verifier"):
            asyncio.run(_execute(db_url, """
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, seeded_from, rev)
                VALUES (:id, :name, :role, :mascot, 'honey', 'Fixture brand bee.',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb,
                    true, :id, 1)
            """, {"id": bee_id, "name": bee_id.title(), "role": bee_id, "mascot": bee_id}))

        _alembic(url, name, "upgrade", "head")
        columns = {row["column_name"] for row in asyncio.run(_fetch(db_url, """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'bees'
        """))}
        assert {"kind", "tool_pack", "avatar", "tagline"} <= columns
        tables = {row["tablename"] for row in asyncio.run(_fetch(db_url, """
            SELECT tablename FROM pg_tables WHERE schemaname = 'public'
        """))}
        assert {"bee_roles", "tool_packs"} <= tables

        bee_kinds = {
            row["id"]: row["kind"]
            for row in asyncio.run(_fetch(db_url, "SELECT id, kind FROM bees"))
        }
        assert bee_kinds["worker"] == "builtin" and bee_kinds["scout"] == "builtin"
        assert bee_kinds["coordinator"] == "builtin"
        assert bee_kinds["speaker"] == "role" and bee_kinds["verifier"] == "role"

        roles = {
            row["id"]: row
            for row in asyncio.run(_fetch(db_url, """
                SELECT id, name, mascot, accent, default_prompt FROM bee_roles
            """))
        }
        assert set(roles) == {
            "coordinator", "worker", "scout", "archivist", "sentinel", "planner",
            "verifier", "speaker", "keeper", "pet",
        }
        assert roles["scout"]["default_prompt"] == template_body("scout")["prompt"]
        assert roles["coordinator"]["default_prompt"] == template_body("coordinator")["prompt"]
        assert (roles["keeper"]["name"], roles["keeper"]["mascot"],
                roles["keeper"]["accent"]) == ("Keeper", "keeper", "honey")
        assert (roles["pet"]["name"], roles["pet"]["mascot"],
                roles["pet"]["accent"]) == ("Pet", "pet", "cream")
        assert all(row["default_prompt"].strip() for row in roles.values())

        # New values work before the downgrade, including a pack revision and keeper/pet.
        asyncio.run(_execute(db_url, """
            INSERT INTO tool_packs (id, name, description, grants, seeded_from, rev)
            VALUES ('fixture_pack', 'Fixture pack', 'Synthetic.', ARRAY['web_search']::text[],
                    'fixture_pack', 1)
        """))
        asyncio.run(_execute(db_url, """
            INSERT INTO bees (id, name, role, kind, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, enabled, seeded_from, tool_pack, avatar,
                tagline, rev)
            VALUES ('keeper-fixture', 'Keeper fixture', 'keeper', 'pet', 'pet', 'honey',
                'Fixture keeper bee.', ARRAY[]::text[], '', 'primary', ARRAY[]::text[],
                '{}'::jsonb, true, NULL, 'fixture_pack', 'keeper', 'Cares for the house', 1)
        """))
        asyncio.run(_execute(db_url, """
            INSERT INTO definition_revisions
                (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
            VALUES ('pack', 'fixture_pack', 1, '{"id": "fixture_pack"}'::jsonb, 'seed',
                'system', 'migration', 'migration', 'Seed fixture pack')
        """))

        _alembic(url, name, "downgrade", "0048_token_write_audit")
        columns = {row["column_name"] for row in asyncio.run(_fetch(db_url, """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'bees'
        """))}
        assert not ({"kind", "tool_pack", "avatar", "tagline"} & columns)
        tables = {row["tablename"] for row in asyncio.run(_fetch(db_url, """
            SELECT tablename FROM pg_tables WHERE schemaname = 'public'
        """))}
        assert "bee_roles" not in tables and "tool_packs" not in tables

        converted = asyncio.run(_fetch(db_url, """
            SELECT role, mascot FROM bees WHERE id = 'keeper-fixture'
        """))[0]
        assert converted == {"role": "custom", "mascot": "bee"}
        assert asyncio.run(_fetch(db_url, """
            SELECT count(*) AS count FROM definition_revisions WHERE kind = 'pack'
        """))[0]["count"] == 0

        constraints = {
            row["conname"]: row["def"]
            for row in asyncio.run(_fetch(db_url, """
                SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint
                WHERE conname IN ('bees_role_check', 'bees_mascot_check',
                                  'definition_revisions_kind_check')
            """))
        }
        assert "keeper" not in constraints["bees_role_check"]
        assert "pet" not in constraints["bees_mascot_check"]
        assert "pack" not in constraints["definition_revisions_kind_check"]

        _alembic(url, name, "upgrade", "head")
        tables = {row["tablename"] for row in asyncio.run(_fetch(db_url, """
            SELECT tablename FROM pg_tables WHERE schemaname = 'public'
        """))}
        assert {"bee_roles", "tool_packs"} <= tables
        assert asyncio.run(_fetch(db_url, "SELECT count(*) AS count FROM bee_roles"))[0]["count"] == 10
        kinds = {
            row["id"]: row["kind"]
            for row in asyncio.run(_fetch(db_url, "SELECT id, kind FROM bees"))
        }
        assert kinds["coordinator"] == "builtin" and kinds["speaker"] == "role"
    finally:
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
