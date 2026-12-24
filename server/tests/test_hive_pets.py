"""W2-51 pets: migration 0058, PetSelf validation, Pip seed, G16 sandbox, actions and chat.

Every database test creates its own disposable database through
``BIFLOK_FRESH_INSTALL_URL``; all rows are synthetic. Model calls go through
``httpx.MockTransport`` and no live Home Assistant, Matrix, notification, GitHub,
registry, web or model call is made.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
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
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.hive import actions, life, pets, revisions, runner, schema, seeds, teams
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    person_context,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w251_(?:pets|mig)_[0-9a-f]{12}")
FIXED_NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def base_seed(**overrides) -> dict:
    value = copy.deepcopy(pets.PIP_SEED)
    value.update(overrides)
    return value


def pet_payload(pet_id: str = "w251-pet", *, owner: str, **overrides) -> dict:
    data = {
        "id": pet_id,
        "name": "Synthetic Pet",
        "species": "bumblebee",
        "owner_person": owner,
        "seed": base_seed(),
        "reason": "Create a synthetic pet",
    }
    data.update(overrides)
    return data


async def make_person(
    engine, *, role: str | None = None, kind: str = "adult",
    key: str | None = None, username: str | None = None,
    enabled: bool = True,
) -> tuple[str, str | None]:
    key = key or f"w251-person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, enabled)
            VALUES (:key, 'W251 fixture', :kind, :enabled)
        """), {"key": key, "kind": kind, "enabled": enabled})
        if role is not None:
            username = username or f"w251-user-{uuid4().hex[:10]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key, username


async def make_bee(engine, bee_id: str, *, kind: str = "custom", enabled: bool = True) -> str:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, kind, mascot, accent, description, skills,
                prompt, model_role, tool_grants, budget, enabled, rev)
            VALUES (:id, 'Fixture bee', 'worker', :kind, 'bee', 'honey',
                'Synthetic fixture bee.', ARRAY[]::text[], '', 'primary', ARRAY[]::text[],
                '{"max_seconds": 60, "max_output_tokens": 4096, "max_tool_calls": 4}'::jsonb,
                :enabled, 1)
        """), {"id": bee_id, "kind": kind, "enabled": enabled})
    return bee_id


@pytest.fixture
def pet_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM pet_self_revisions"))
            await connection.execute(text("DELETE FROM pet_profiles"))
            await connection.execute(text("DELETE FROM bee_journal"))
            await connection.execute(text("DELETE FROM bee_life"))
            await connection.execute(text(
                "DELETE FROM turns WHERE messages::jsonb #>> '{context,pet,id}' IS NOT NULL"
            ))
            await connection.execute(text("DELETE FROM automation_runs"))
            await connection.execute(text("DELETE FROM schedules"))
            await connection.execute(text("DELETE FROM automations"))
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM bees"))
            await connection.execute(text("DELETE FROM tool_packs"))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'w251-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'w251-%'"))

    run(clean())
    yield hive_db
    run(clean())


async def create_pet(engine, admin: str, owner: str, pet_id: str = "w251-pet", **overrides) -> dict:
    return await actions.call(
        "pet.create", pet_payload(pet_id, owner=owner, **overrides),
        CallContext.for_person(admin, is_admin=True, via="console", engine=engine),
    )


# ---------------------------------------------------------------------------
# Pure PetSelf schema and limits.
# ---------------------------------------------------------------------------


def test_pet_self_accepts_the_seed_and_forbids_extra_fields():
    model = pets.PetSelf.model_validate(base_seed())
    assert model.summary.startswith("Pip is a small")
    assert model.traits == ["curious", "cheerful", "easily distracted"]
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(extra="nope"))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(summary=""))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(summary="x" * 301))


@pytest.mark.parametrize("field,limit", [
    ("traits", 40), ("likes", 60), ("dislikes", 60), ("quirks", 80), ("goals", 100),
])
def test_pet_self_list_item_limits(field, limit):
    ok = pets.PetSelf.model_validate(base_seed(**{field: ["a" * limit]}))
    assert getattr(ok, field) == ["a" * limit]
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(**{field: ["a" * (limit + 1)]}))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(**{field: ["   "]}))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(**{field: [1]}))


@pytest.mark.parametrize("field,count", [
    ("traits", 8), ("likes", 10), ("dislikes", 10), ("quirks", 6), ("goals", 5),
])
def test_pet_self_list_count_limits(field, count):
    accepted = [f"item-{index}" for index in range(count)]
    assert len(getattr(pets.PetSelf.model_validate(base_seed(**{field: accepted})), field)) == count
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(**{field: [*accepted, "one-more"]}))


def test_pet_self_scalar_limits():
    assert len(pets.PetSelf.model_validate(base_seed(voice="v" * 200)).voice) == 200
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(voice="v" * 201))
    assert len(pets.PetSelf.model_validate(base_seed(backstory="b" * 600)).backstory) == 600
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(backstory="b" * 601))
    assert pets.PetSelf.model_validate(base_seed(summary="s" * 300)).summary == "s" * 300


def test_pet_self_nested_opinion_and_relationship_limits():
    opinion = {"topic": "t" * 40, "view": "v" * 120}
    assert len(pets.PetSelf.model_validate(base_seed(opinions=[opinion])).opinions) == 1
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(opinions=[{"topic": "t" * 41, "view": "ok"}]))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(opinions=[{"topic": "ok", "view": "v" * 141}]))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(opinions=[opinion, *[opinion] * 12]))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(opinions=[{"topic": "ok", "view": "ok", "extra": 1}]))
    relationship = {"who": "bee-123", "feeling": "f" * 80}
    assert pets.PetSelf.model_validate(base_seed(relationships=[relationship])).relationships[0].who == "bee-123"
    owner_relationship = {"who": "owner", "feeling": "fond"}
    assert pets.PetSelf.model_validate(
        base_seed(relationships=[owner_relationship])
    ).relationships[0].who == "owner"
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(relationships=[{"who": "Not A Bee", "feeling": "ok"}]))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(relationships=[{"who": "owner", "feeling": "f" * 141}]))
    with pytest.raises(ValidationError):
        pets.PetSelf.model_validate(base_seed(relationships=[relationship] * 11))


@pytest.mark.parametrize("field", [
    "summary", "traits", "likes", "dislikes", "quirks", "voice", "backstory", "goals",
    "opinions", "relationships",
])
def test_g9_pet_self_rejects_secret_looking_values_in_every_field(field):
    secret = "password = syntheticsecret123"
    values = {
        "summary": secret,
        "traits": [secret],
        "likes": [secret],
        "dislikes": [secret],
        "quirks": [secret],
        "voice": secret,
        "backstory": secret,
        "goals": [secret],
        "opinions": [{"topic": "synthetic", "view": secret}],
        "relationships": [{"who": "owner", "feeling": secret}],
    }
    with pytest.raises(ValidationError, match="secret"):
        pets.PetSelf.model_validate(base_seed(**{field: values[field]}))


@pytest.mark.parametrize("field", [
    "summary", "traits", "likes", "dislikes", "quirks", "voice", "backstory", "goals",
    "opinions", "relationships",
])
def test_pet_self_rejects_harmful_or_profane_values_in_every_field(field):
    harmful = "this is fucking awful"
    values = {
        "summary": harmful,
        "traits": [harmful],
        "likes": [harmful],
        "dislikes": [harmful],
        "quirks": [harmful],
        "voice": harmful,
        "backstory": harmful,
        "goals": [harmful],
        "opinions": [{"topic": "synthetic", "view": harmful}],
        "relationships": [{"who": "owner", "feeling": harmful}],
    }
    with pytest.raises(ValidationError, match="harmful"):
        pets.PetSelf.model_validate(base_seed(**{field: values[field]}))


def test_pet_patch_cadence_quiet_hours_and_change_scan():
    assert pets.Cadence.model_validate({"per": "day", "turns": 24}).turns == 24
    with pytest.raises(ValidationError):
        pets.Cadence.model_validate({"per": "day", "turns": 25})
    with pytest.raises(ValidationError):
        pets.Cadence.model_validate({"per": "hour", "turns": 5})
    with pytest.raises(ValidationError):
        pets.Cadence.model_validate({"per": "week", "turns": 1})
    quiet = pets.QuietHours.model_validate({"from": "9:05", "to": "07:00"})
    assert quiet.model_dump(by_alias=True) == {"from": "09:05", "to": "07:00", "timezone": "Europe/Copenhagen"}
    with pytest.raises(ValidationError):
        pets.QuietHours.model_validate({"from": "24:00", "to": "07:00"})
    with pytest.raises(ValidationError):
        pets.QuietHours.model_validate({"from": "22:00", "to": "07:00", "timezone": "Not/AZone"})
    patch = pets.PetPatch.model_validate({"name": "  Pip 2  "})
    assert patch.name == "Pip 2"
    with pytest.raises(ValidationError):
        pets.PetPatch.model_validate({"name": "api_key = syntheticsecret123"})
    with pytest.raises(ValidationError):
        pets.PetPatch.model_validate({"name": "fucking awful"})
    with pytest.raises(ValidationError):
        pets.PetPatch.model_validate({"seed": base_seed()})
    with pytest.raises(ValidationError):
        pets.PetPatch.model_validate({"name": None})


def test_self_block_renders_personality_and_life_text():
    block = pets.self_block(base_seed(), "About you: mood curious. Synthetic life.")
    assert block.startswith("This is who you are right now. Stay in character.")
    assert "Who you are: Pip is a small, curious bumblebee" in block
    assert "Traits: curious, cheerful, easily distracted" in block
    assert "About you: mood curious. Synthetic life." in block
    assert pets.activity_budget() == {"model_calls": 4, "seconds": 60}


# ---------------------------------------------------------------------------
# Migration 0058_pets.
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


def _alembic(url: URL, database_name: str, *command: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"), "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "", "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "", "POSTGRES_DB": database_name,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command], cwd=SERVER,
        env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr or result.stdout


@requires_database
def test_0058_pets_migration_upgrade_downgrade_and_upgrade_again():
    async def scenario():
        url = maintenance_url()
        name = f"bf_w251_mig_{uuid.uuid4().hex[:12]}"
        assert DATABASE_NAME.fullmatch(name)
        db_url = url.set(database=name)
        await _admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0')
        engine = create_async_engine(db_url, poolclass=NullPool)

        async def tables() -> set[str]:
            async with engine.connect() as connection:
                return set(await connection.scalars(text("""
                    SELECT tablename FROM pg_tables WHERE schemaname = 'public'
                """)))

        async def columns(table: str) -> set[str]:
            async with engine.connect() as connection:
                return set(await connection.scalars(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = :table
                """), {"table": table}))

        try:
            _alembic(url, name, "upgrade", "0057_teams")
            assert not ({"pet_profiles", "pet_self_revisions"} & await tables())

            _alembic(url, name, "upgrade", "head")
            assert {"pet_profiles", "pet_self_revisions"} <= await tables()
            assert {
                "bee_id", "species", "owner_person", "seed", "self", "self_rev",
                "frozen", "cadence", "quiet_hours", "turns_today", "updated_at",
            } <= await columns("pet_profiles")
            assert {
                "id", "bee_id", "rev", "self", "changes", "author", "run_id", "created_at",
            } <= await columns("pet_self_revisions")
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind)
                    VALUES ('w251-mig-person', 'Migration Person', 'adult')
                """))
                await connection.execute(text("""
                    INSERT INTO bees (id, name, role, kind, mascot, accent, description,
                        skills, prompt, model_role, tool_grants, budget,
                        enabled, rev)
                    VALUES ('w251-mig-pet', 'Migration Pet', 'pet', 'pet', 'pet', 'cream',
                        'Synthetic migration pet.', ARRAY[]::text[], '', 'primary',
                        ARRAY[]::text[], '{}'::jsonb, false, 1)
                """))
                await connection.execute(text("""
                    INSERT INTO pet_profiles (bee_id, species, owner_person, seed, self)
                    VALUES ('w251-mig-pet', 'bumblebee', 'w251-mig-person',
                        '{}'::jsonb, '{}'::jsonb)
                """))
                await connection.execute(text("""
                    INSERT INTO pet_self_revisions (bee_id, rev, self, changes, author)
                    VALUES ('w251-mig-pet', 1, '{}'::jsonb, '[]'::jsonb, 'seed')
                """))
                with pytest.raises(IntegrityError):
                    await connection.execute(text("""
                        INSERT INTO pet_self_revisions (bee_id, rev, self, changes, author)
                        VALUES ('w251-mig-pet', 1, '{}'::jsonb, '[]'::jsonb, 'seed')
                    """))
                await connection.rollback()
            async with engine.begin() as connection:
                await connection.execute(text("""
                    DELETE FROM bees WHERE id = 'w251-mig-pet'
                """))
                assert await connection.scalar(text(
                    "SELECT count(*) FROM pet_profiles WHERE bee_id = 'w251-mig-pet'"
                )) == 0
                assert await connection.scalar(text(
                    "SELECT count(*) FROM pet_self_revisions WHERE bee_id = 'w251-mig-pet'"
                )) == 0

            _alembic(url, name, "downgrade", "0057_teams")
            assert not ({"pet_profiles", "pet_self_revisions"} & await tables())
            _alembic(url, name, "upgrade", "head")
            assert {"pet_profiles", "pet_self_revisions"} <= await tables()
        finally:
            await engine.dispose()
            await _admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    run(scenario())


# ---------------------------------------------------------------------------
# Pip seed and seed idempotency.
# ---------------------------------------------------------------------------


@requires_database
def test_pip_seed_is_disabled_verbatim_idempotent_and_preserves_edits(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        assert await seed_bees(pet_db) >= 3
        assert await seeds.seed_agents(pet_db, now=FIXED_NOW) == len(seeds.AGENT_SEEDS)

        async with pet_db.connect() as connection:
            bee = dict((await connection.execute(text("""
                SELECT id, name, role, kind, mascot, tool_pack, owner_person, enabled,
                       prompt, seeded_from, rev, tool_grants
                FROM bees WHERE id = 'pip'
            """))).mappings().one())
            profile = dict((await connection.execute(text("""
                SELECT bee_id, species, owner_person, seed, self, self_rev, frozen,
                       cadence, quiet_hours, turns_today
                FROM pet_profiles WHERE bee_id = 'pip'
            """))).mappings().one())
            revision_rows = [dict(row) for row in (await connection.execute(text("""
                SELECT bee_id, rev, self, changes, author, run_id
                FROM pet_self_revisions WHERE bee_id = 'pip' ORDER BY rev
            """))).mappings()]
            bee_revisions = [dict(row) for row in (await connection.execute(text("""
                SELECT rev, op, author_kind, author_ref, via, reason, body
                FROM definition_revisions WHERE kind = 'bee' AND ref = 'pip' ORDER BY rev
            """))).mappings()]
            life_row = dict((await connection.execute(text("""
                SELECT mood, interests FROM bee_life WHERE bee_id = 'pip'
            """))).mappings().one())

        expected_seed = pets.PetSelf.model_validate(pets.PIP_SEED).model_dump(mode="json")
        assert bee["name"] == pets.PIP_NAME == "Pip"
        assert bee["role"] == "pet" and bee["kind"] == "pet" and bee["mascot"] == "pet"
        assert bee["tool_pack"] == "social"
        assert list(bee["tool_grants"]) == []
        assert bee["owner_person"] == admin
        assert bee["enabled"] is False
        assert bee["seeded_from"] == "pip" and bee["rev"] == 1
        assert "Pip" in bee["prompt"] and "bumblebee" in bee["prompt"]
        assert profile["species"] == "bumblebee"
        assert profile["owner_person"] == admin
        assert profile["seed"] == expected_seed == profile["self"]
        assert profile["self_rev"] == 1 and profile["frozen"] is False
        assert profile["cadence"] == {"per": "day", "turns": 1}
        assert profile["quiet_hours"] is None and profile["turns_today"] == 0
        assert len(revision_rows) == 1
        assert revision_rows[0]["rev"] == 1 and revision_rows[0]["author"] == "seed"
        assert revision_rows[0]["self"] == expected_seed
        assert revision_rows[0]["changes"] == [] and revision_rows[0]["run_id"] is None
        assert len(bee_revisions) == 1
        assert bee_revisions[0]["rev"] == 1 and bee_revisions[0]["op"] == "seed"
        assert bee_revisions[0]["author_kind"] == "system"
        assert bee_revisions[0]["author_ref"] == seeds.PETS_AUTHOR_REF
        assert bee_revisions[0]["via"] == "migration"
        assert bee_revisions[0]["body"]["role"] == "pet"
        assert life_row["mood"] == "content" and list(life_row["interests"]) == []

        # A second seed changes nothing and returns zero.
        before = (bee, profile, revision_rows, bee_revisions)
        assert await seeds.seed_pets(pet_db, now=FIXED_NOW) == 0
        assert await seeds.seed_agents(pet_db, now=FIXED_NOW) == 0
        async with pet_db.connect() as connection:
            assert dict((await connection.execute(text("""
                SELECT id, name, role, kind, mascot, tool_pack, owner_person, enabled,
                       prompt, seeded_from, rev, tool_grants
                FROM bees WHERE id = 'pip'
            """))).mappings().one()) == before[0]
            assert dict((await connection.execute(text("""
                SELECT bee_id, species, owner_person, seed, self, self_rev, frozen,
                       cadence, quiet_hours, turns_today
                FROM pet_profiles WHERE bee_id = 'pip'
            """))).mappings().one()) == before[1]

        # A human edit survives later seeding.
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db)
        updated = await actions.call("pet.update", {
            "id": "pip", "base_rev": 1, "patch": {"name": "Pip My Own", "enabled": True},
            "reason": "Owner renamed Pip",
        }, admin_ctx)
        assert updated == {"id": "pip", "rev": 2}
        assert await seeds.seed_agents(pet_db, now=FIXED_NOW) == 0
        async with pet_db.connect() as connection:
            row = dict((await connection.execute(text("""
                SELECT name, enabled, rev FROM bees WHERE id = 'pip'
            """))).mappings().one())
        assert row == {"name": "Pip My Own", "enabled": True, "rev": 2}

    run(scenario())


@requires_database
def test_no_admin_person_means_no_pip(pet_db):
    async def scenario():
        await make_person(pet_db)
        await seed_bees(pet_db)
        assert await seeds.seed_agents(pet_db, now=FIXED_NOW) == len(seeds.AGENT_SEEDS)
        async with pet_db.connect() as connection:
            assert await connection.scalar(text(
                "SELECT count(*) FROM bees WHERE id = 'pip'"
            )) == 0
            assert await connection.scalar(text(
                "SELECT count(*) FROM pet_profiles WHERE bee_id = 'pip'"
            )) == 0
            assert await connection.scalar(text(
                "SELECT count(*) FROM pet_self_revisions WHERE bee_id = 'pip'"
            )) == 0

    run(scenario())


# ---------------------------------------------------------------------------
# G16: grants, admin creation, automation, teams and budget.
# ---------------------------------------------------------------------------


def test_g16_pet_grants_fixed_and_sandbox_selection():
    assert set(pets.PET_GRANT_PATTERNS) == {
        "board.*", "web_search", "web.fetch", "news.headlines", "life.note",
    }
    assert "life.note" in pets.PET_ALLOWED_TOOLS
    assert "board.post" in pets.PET_ALLOWED_TOOLS
    assert "board.hide" not in pets.PET_ALLOWED_TOOLS
    assert "hive.bee.update" not in pets.PET_ALLOWED_TOOLS

    available = {
        "ha.state": "read",
        "hive.bee.update": "write",
        "board.list": "read",
        "board.read": "read",
        "board.post": "write",
        "board.hide": "write",
        "web_search": "read",
        "news.headlines": "read",
        "life.note": "read",
    }
    requested = [
        "ha.state", "hive.bee.update", "board.post", "board.read",
        "web_search", "life.note", "board.hide",
    ]
    selection = runner.select_tools(
        ["ha.*", "hive.bee.update", "web_search"], requested, available,
        bee_kind="pet",
    )
    assert set(selection.effective) == {"board.post", "board.read", "web_search", "life.note"}
    assert set(selection.rejected) == {"ha.state", "hive.bee.update", "board.hide"}
    assert not any(
        name.startswith("ha.") or name.startswith("hive.") or name == "board.hide"
        for name in selection.effective
    )
    no_catalogue = runner.select_tools(["ha.*"], [], None, bee_kind="pet")
    assert set(no_catalogue.effective) == set(pets.PET_ALLOWED_TOOLS)
    assert set(runner.effective_tools(
        ["ha.*"], [], available, bee_kind="pet",
    )) == {
        "board.list", "board.read", "board.post", "web_search", "news.headlines", "life.note",
    }


@requires_database
def test_g16_bee_update_rejects_added_grant_or_pack_on_a_pet(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        await make_person(pet_db)
        await create_pet(pet_db, admin, owner, "w251-grant-pet")
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db)
        for patch in (
            {"tool_grants": ["web_search"]},
            {"tool_pack": "research"},
            {"tool_pack": "social", "tool_grants": ["board.*"]},
        ):
            with pytest.raises(actions.ActionError) as error:
                await actions.call("hive.bee.update", {
                    "id": "w251-grant-pet", "base_rev": 1, "patch": patch,
                    "reason": "Try to change pet grants",
                }, admin_ctx)
            assert error.value.code == "forbidden"
            assert str(error.value) == "Pets can only read and post on the board."

    run(scenario())


@requires_database
def test_g16_pet_sandbox_fields_cannot_change_via_bee_update_or_revert(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        await make_person(pet_db)
        await create_pet(pet_db, admin, owner, "w251-sandbox-pet")
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db)
        for patch in (
            {"kind": "custom"},
            {"role": "worker"},
            {"mascot": "worker"},
        ):
            with pytest.raises(actions.ActionError) as error:
                await actions.call("hive.bee.update", {
                    "id": "w251-sandbox-pet", "base_rev": 1, "patch": patch,
                    "reason": "Try to escape the pet sandbox",
                }, admin_ctx)
            assert error.value.code == "forbidden"
            assert str(error.value) == "Pets can only read and post on the board."
        async with pet_db.connect() as connection:
            row = (await connection.execute(text(
                "SELECT kind, role, mascot FROM bees WHERE id = 'w251-sandbox-pet'"
            ))).mappings().one()
        assert (row["kind"], row["role"], row["mascot"]) == ("pet", "pet", "pet")

        # A revert to a crafted older revision cannot escape the sandbox either.
        updated = await actions.call("hive.bee.update", {
            "id": "w251-sandbox-pet", "base_rev": 1, "patch": {"name": "Still a pet"},
            "reason": "Rename the pet",
        }, admin_ctx)
        assert updated["rev"] == 2
        async with pet_db.begin() as connection:
            await connection.execute(text("""
                UPDATE definition_revisions
                SET body = jsonb_set(jsonb_set(body, '{role}', '"worker"'), '{mascot}', '"worker"')
                WHERE kind = 'bee' AND ref = 'w251-sandbox-pet' AND rev = 1
            """))
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.revert", {
                "id": "w251-sandbox-pet", "to_rev": 1, "base_rev": 2,
                "reason": "Try to escape through history",
            }, admin_ctx)
        assert error.value.code == "forbidden"
        assert str(error.value) == "Pets can only read and post on the board."

    run(scenario())


@requires_database
def test_g16_only_admin_creates_pets_and_rejects_non_admin_or_non_person(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        other, _ = await make_person(pet_db)
        result = await create_pet(pet_db, admin, owner, "w251-admin-pet")
        assert result == {"id": "w251-admin-pet", "rev": 1}
        async with pet_db.connect() as connection:
            bee = dict((await connection.execute(text("""
                SELECT role, kind, mascot, tool_pack, tool_grants, owner_person, enabled
                FROM bees WHERE id = 'w251-admin-pet'
            """))).mappings().one())
            profile = dict((await connection.execute(text("""
                SELECT species, owner_person, seed, self, self_rev, frozen, cadence
                FROM pet_profiles WHERE bee_id = 'w251-admin-pet'
            """))).mappings().one())
            revision = dict((await connection.execute(text("""
                SELECT rev, self, changes, author, run_id
                FROM pet_self_revisions WHERE bee_id = 'w251-admin-pet'
            """))).mappings().one())
        assert bee["role"] == "pet" and bee["kind"] == "pet" and bee["mascot"] == "pet"
        assert bee["tool_pack"] == "social" and list(bee["tool_grants"]) == []
        assert bee["owner_person"] == owner and bee["enabled"] is False
        expected_seed = pets.PetSelf.model_validate(pets.PIP_SEED).model_dump(mode="json")
        assert profile["species"] == "bumblebee" and profile["owner_person"] == owner
        assert profile["seed"] == expected_seed == profile["self"]
        assert profile["self_rev"] == 1 and profile["frozen"] is False
        assert profile["cadence"] == {"per": "day", "turns": 1}
        assert revision == {
            "rev": 1, "self": expected_seed, "changes": [], "author": "seed", "run_id": None,
        }
        enabled = await create_pet(
            pet_db, admin, owner, "w251-enabled-pet", enabled=True,
            cadence={"per": "hour", "turns": 2},
        )
        assert enabled == {"id": "w251-enabled-pet", "rev": 1}
        detail = await actions.call("pet.get", {"id": "w251-enabled-pet"}, CallContext.for_person(
            owner, via="console", engine=pet_db,
        ))
        assert detail["bee"]["enabled"] is True
        assert detail["profile"]["cadence"] == {"per": "hour", "turns": 2}

        with pytest.raises(actions.ActionError) as error:
            await actions.call(
                "pet.create", pet_payload("w251-other-pet", owner=owner),
                person_context(pet_db, other),
            )
        assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call(
                "pet.create", pet_payload("w251-anon-pet", owner=owner), CallContext(),
            )
        assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.create", {
                "id": "w251-bee-pet", "name": "Not Pet", "role": "pet", "kind": "pet",
                "description": "Synthetic.", "reason": "Try making a pet as a bee",
            }, CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db))
        assert error.value.code == "invalid"

        # Invalid species, owner, cadence, quiet hours, seed and name are rejected.
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db)
        bad_cases = [
            pet_payload("w251-bad-species", owner=owner, species="wasp"),
            pet_payload("w251-bad-owner", owner="w251-no-such-person"),
            pet_payload("w251-bad-cadence", owner=owner, cadence={"per": "week", "turns": 1}),
            pet_payload("w251-bad-cadence2", owner=owner, cadence={"per": "day", "turns": 50}),
            pet_payload("w251-bad-quiet", owner=owner,
                        quiet_hours={"from": "25:00", "to": "07:00"}),
            pet_payload("w251-bad-seed", owner=owner, seed={"summary": "x" * 301}),
            pet_payload("w251-bad-secret", owner=owner,
                        seed=base_seed(summary="password = syntheticsecret123")),
            pet_payload("w251-bad-harm", owner=owner, name="fucking awful pet"),
        ]
        for payload in bad_cases:
            with pytest.raises(actions.ActionError) as error:
                await actions.call("pet.create", payload, admin_ctx)
            assert error.value.code == "invalid", payload["id"]
        with pytest.raises(actions.ActionError) as error:
            await actions.call(
                "pet.create", pet_payload("w251-admin-pet", owner=owner), admin_ctx,
            )
        assert error.value.code in {"conflict", "invalid"}

    run(scenario())


def test_g16_pet_automation_schema_rejects_non_pet_activity_kinds():
    context = schema.HiveContext(
        person_exists={"w251-owner"},
        bee_lookup={"w251-pet": {"kind": "pet", "enabled": True, "tool_grants": [], "tool_pack": "social"}},
        packs={"social": {"grants": ["board.*", "web_search", "web.fetch", "news.headlines"]}},
        known_tools={"board.list", "board.post", "web_search", "web.fetch", "news.headlines"},
    )
    base = {
        "slug": "w251-auto",
        "person_key": "w251-owner",
        "title": "Synthetic pet automation",
        "bee_id": "w251-pet",
        "instruction": "Do a synthetic thing.",
        "tools": [],
        "trigger": {"type": "manual"},
        "condition": "change",
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
    }
    for kind in ("watch", "digest", "routine", "research", "custom", "board_turn"):
        with pytest.raises(ValidationError, match="pet can't be the bee of an automation"):
            schema.AutomationDef.model_validate({**base, "kind": kind}, context=context)


@requires_database
def test_g16_pet_automation_actions_reject_pet_bee(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        await create_pet(pet_db, admin, owner, "w251-auto-pet")
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db)
        for kind in ("watch", "digest", "routine", "research", "custom", "board_turn"):
            definition = {
                "slug": f"w251-auto-{kind.replace('_', '-')}",
                "person_key": owner,
                "title": "Synthetic pet automation",
                "kind": kind,
                "bee_id": "w251-auto-pet",
                "instruction": "Do a synthetic thing.",
                "tools": [],
                "trigger": {"type": "manual"},
                "condition": "change",
                "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
            }
            with pytest.raises(actions.ActionError) as error:
                await actions.call("hive.automation.create", {
                    "definition": definition, "reason": "Try automation on pet",
                }, admin_ctx)
            assert error.value.code == "invalid"
            assert "pet can't be the bee of an automation" in str(error.value)

    run(scenario())


@requires_database
def test_g16_pet_cannot_be_a_team_member(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        await create_pet(pet_db, admin, owner, "w251-team-pet")
        other_bee = await make_bee(pet_db, "w251-team-bee")
        definition = {
            "id": "w251-team",
            "name": "Synthetic team",
            "description": "A synthetic team.",
            "protocol": "red_team",
            "members": [
                {"bee_id": other_bee, "stance": "Author", "role": "author"},
                {"bee_id": "w251-team-pet", "stance": "Critic", "role": "critic"},
            ],
            "rounds": 1,
            "budget": {"model_calls": 4, "seconds": 60},
        }
        with pytest.raises(ValueError) as error:
            await teams.validate_team(pet_db, definition)
        assert str(error.value) == "A pet can't be a team member."

    run(scenario())


def test_g16_fixed_activity_budget_and_rejection_of_other_budgets():
    assert pets.PET_ACTIVITY_BUDGET == {"model_calls": 4, "seconds": 60}
    assert pets.PET_BUDGET == {"model_calls": 4, "seconds": 60}
    assert pets.PET_ACTIVITY_LIMITS == {"model_calls": 4, "seconds": 60}
    budget = pets.activity_budget()
    assert budget == {"model_calls": 4, "seconds": 60}
    budget["model_calls"] = 99
    assert pets.activity_budget() == {"model_calls": 4, "seconds": 60}
    with pytest.raises(ValidationError):
        actions.PetCreateArguments.model_validate({
            **pet_payload("w251-budget-pet", owner="w251-owner"),
            "budget": {"model_calls": 99, "seconds": 60},
        })
    with pytest.raises(ValidationError):
        pets.PetPatch.model_validate({"budget": {"model_calls": 99, "seconds": 60}})


# ---------------------------------------------------------------------------
# Pet actions: list/get/create/update, visibility and validation.
# ---------------------------------------------------------------------------


@requires_database
def test_pet_actions_list_get_visibility_and_update(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        other, _ = await make_person(pet_db)
        admin_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=pet_db)
        owner_ctx = CallContext.for_person(owner, via="console", engine=pet_db)
        other_ctx = CallContext.for_person(other, via="console", engine=pet_db)

        await create_pet(pet_db, admin, owner, "w251-list-pet", avatar="pip-bee")
        await life.add_note(pet_db, "w251-list-pet", "noticed", "Saw a lavender flower.", mood="curious")

        listed = await actions.call("pet.list", {}, owner_ctx)
        assert listed == {"pets": [{
            "id": "w251-list-pet", "name": "Synthetic Pet", "species": "bumblebee",
            "avatar": "pip-bee", "mood": "curious", "enabled": False,
            "last_activity": {
                "kind": "noticed", "text": "Saw a lavender flower.",
                "at": listed["pets"][0]["last_activity"]["at"],
            },
        }]}
        assert listed["pets"][0]["last_activity"]["at"] is not None
        assert (await actions.call("pet.list", {}, admin_ctx))["pets"][0]["id"] == "w251-list-pet"
        assert await actions.call("pet.list", {}, other_ctx) == {"pets": []}
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.list", {}, CallContext())
        assert error.value.code == "forbidden"

        detail = await actions.call("pet.get", {"id": "w251-list-pet"}, owner_ctx)
        assert set(detail) == {"bee", "profile", "life"}
        assert detail["bee"]["id"] == "w251-list-pet"
        assert detail["bee"]["kind"] == "pet"
        assert detail["profile"]["species"] == "bumblebee"
        assert detail["life"]["mood"] == "curious"
        assert detail["life"]["journal"][0]["text"] == "Saw a lavender flower."
        assert (await actions.call("pet.get", {"id": "w251-list-pet"}, admin_ctx))["profile"]["owner_person"] == owner
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.get", {"id": "w251-list-pet"}, other_ctx)
        assert error.value.code == "forbidden"
        assert await actions.call("pet.get", {"id": "w251-missing"}, admin_ctx) is None

        updated = await actions.call("pet.update", {
            "id": "w251-list-pet", "base_rev": 1,
            "patch": {
                "name": "Updated Pet", "avatar": "new-avatar", "enabled": True,
                "cadence": {"per": "hour", "turns": 2},
                "quiet_hours": {"from": "22:30", "to": "07:15", "timezone": "UTC"},
            },
            "reason": "Update synthetic pet",
        }, admin_ctx)
        assert updated == {"id": "w251-list-pet", "rev": 2}
        after = await actions.call("pet.get", {"id": "w251-list-pet"}, owner_ctx)
        assert after["bee"]["name"] == "Updated Pet"
        assert after["bee"]["avatar"] == "new-avatar"
        assert after["bee"]["enabled"] is True and after["bee"]["rev"] == 2
        assert after["profile"]["cadence"] == {"per": "hour", "turns": 2}
        assert after["profile"]["quiet_hours"] == {
            "from": "22:30", "to": "07:15", "timezone": "UTC",
        }
        assert after["profile"]["seed"] == pets.PetSelf.model_validate(pets.PIP_SEED).model_dump(mode="json")
        assert after["profile"]["self"] == after["profile"]["seed"]
        assert after["profile"]["self_rev"] == 1

        stale = await actions.call("pet.update", {
            "id": "w251-list-pet", "base_rev": 1, "patch": {"name": "Stale"},
            "reason": "Stale update",
        }, admin_ctx)
        assert stale["conflict"] is True and stale["rev"] == 2
        assert stale["updated_by"]["rev"] == 2

        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.update", {
                "id": "w251-list-pet", "base_rev": 2, "patch": {"name": "Not Admin"},
                "reason": "Not admin update",
            }, owner_ctx)
        assert error.value.code == "forbidden"
        for patch in (
            {"seed": base_seed()}, {"self": base_seed()},
            {"budget": {"model_calls": 99, "seconds": 60}},
            {"name": "password = syntheticsecret123"},
        ):
            with pytest.raises(actions.ActionError) as error:
                await actions.call("pet.update", {
                    "id": "w251-list-pet", "base_rev": 2, "patch": patch,
                    "reason": "Bad pet update",
                }, admin_ctx)
            assert error.value.code == "invalid", patch
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.update", {
                "id": "w251-list-pet", "base_rev": 2, "patch": {"tool_grants": ["web_search"]},
                "reason": "Change pet grants",
            }, admin_ctx)
        assert error.value.code == "forbidden"
        assert str(error.value) == "Pets can only read and post on the board."
        with pytest.raises(actions.ActionError) as error:
            await actions.call("pet.update", {
                "id": "w251-missing", "base_rev": 1, "patch": {"name": "Missing"},
                "reason": "Missing pet",
            }, admin_ctx)
        assert error.value.code == "not_found"

    run(scenario())


# ---------------------------------------------------------------------------
# Console routes and pet chat.
# ---------------------------------------------------------------------------


def _settings() -> Settings:
    return Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tool_rounds=4,
    )


def _app(engine, *, model_client=None, configured_tools=()):
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = list(configured_tools)
    app.state.settings = _settings()
    app.state.client = model_client
    app.state.bridge = BridgeCache()
    app.state.approvals = Approvals(b"fixture-key")
    app.state.secret_box = SecretBox(None)
    app.state.tool_confirmations = {}
    return app


def _client(app, *, user: dict | None = None, admin: dict | None = None) -> httpx.AsyncClient:
    if user is not None:
        app.dependency_overrides[auth.session_user] = lambda: user
    if admin is not None:
        app.dependency_overrides[auth.require_admin] = lambda: admin
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
    )


@requires_database
def test_console_pet_routes_shapes_permissions_and_errors(pet_db):
    async def scenario():
        admin, admin_user = await make_person(pet_db, role="admin")
        owner, owner_user = await make_person(pet_db, role="viewer")
        other, other_user = await make_person(pet_db, role="viewer")
        admin_identity = {"username": admin_user, "role": "admin"}
        owner_identity = {"username": owner_user, "role": "viewer"}
        other_identity = {"username": other_user, "role": "viewer"}
        await create_pet(pet_db, admin, owner, "w251-route-pet", avatar="pip-bee")
        await life.add_note(pet_db, "w251-route-pet", "noticed", "Noticed a flower.", mood="curious")

        app = _app(pet_db)
        try:
            async with _client(app, user=owner_identity) as client:
                listed = await client.get("/admin/api/hive/pets")
                assert listed.status_code == 200, listed.text
                body = listed.json()
                assert set(body) == {"pets"}
                assert len(body["pets"]) == 1
                item = body["pets"][0]
                assert set(item) == {
                    "id", "name", "species", "avatar", "mood", "enabled", "last_activity",
                }
                assert item["id"] == "w251-route-pet"
                assert item["species"] == "bumblebee"
                assert item["mood"] == "curious"
                assert item["enabled"] is False
                assert item["last_activity"]["kind"] == "noticed"
                assert item["last_activity"]["text"] == "Noticed a flower."
                assert item["last_activity"]["at"] is not None

                detail = await client.get("/admin/api/hive/pets/w251-route-pet")
                assert detail.status_code == 200, detail.text
                full = detail.json()
                assert set(full) == {
                    "id", "name", "species", "avatar", "enabled", "rev", "owner_person",
                    "mood", "seed", "self", "self_rev", "frozen", "cadence",
                    "quiet_hours", "journal", "story", "threads", "last_activity",
                }
                assert full["id"] == "w251-route-pet"
                assert full["owner_person"] == owner
                assert full["mood"] == "curious"
                assert full["journal"][0]["text"] == "Noticed a flower."
                assert full["self"] == full["seed"] and full["self_rev"] == 1
                assert full["cadence"] == {"per": "day", "turns": 1}

            async with _client(app, user=other_identity) as client:
                assert (await client.get("/admin/api/hive/pets")).json() == {"pets": []}
                denied = await client.get("/admin/api/hive/pets/w251-route-pet")
                assert denied.status_code == 403
                assert denied.json()["detail"]["code"] == "forbidden"
                missing = await client.get("/admin/api/hive/pets/w251-missing")
                assert missing.status_code == 404
                assert missing.json()["detail"]["code"] == "not_found"

            async with _client(app, admin=admin_identity, user=admin_identity) as client:
                created = await client.post("/admin/api/hive/pets", json={
                    "id": "w251-route-created",
                    "name": "Route Created",
                    "species": "honeybee",
                    "avatar": "honey-avatar",
                    "owner_person": owner,
                    "seed": base_seed(summary="A synthetic honeybee pet."),
                    "cadence": {"per": "day", "turns": 2},
                    "quiet_hours": {"from": "23:00", "to": "06:00"},
                })
                assert created.status_code == 200, created.text
                assert created.json() == {"id": "w251-route-created", "rev": 1}
                created_detail = await client.get("/admin/api/hive/pets/w251-route-created")
                assert created_detail.status_code == 200
                created_body = created_detail.json()
                assert created_body["enabled"] is False
                assert created_body["species"] == "honeybee"
                assert created_body["cadence"] == {"per": "day", "turns": 2}
                assert created_body["quiet_hours"] == {
                    "from": "23:00", "to": "06:00", "timezone": "Europe/Copenhagen",
                }
                enabled = await client.post("/admin/api/hive/pets", json={
                    "id": "w251-route-enabled",
                    "name": "Route Enabled",
                    "species": "queen",
                    "owner_person": owner,
                    "seed": base_seed(summary="A synthetic queen pet."),
                    "enabled": True,
                })
                assert enabled.status_code == 200, enabled.text
                assert (await client.get(
                    "/admin/api/hive/pets/w251-route-enabled"
                )).json()["enabled"] is True
                async with pet_db.connect() as connection:
                    activity = (await connection.execute(text("""
                        SELECT a.status, s.enabled FROM automations a
                        JOIN schedules s ON s.id = a.schedule_id
                        WHERE a.bee_id = :bee AND a.slug LIKE 'pet-activity-%'
                    """), {"bee": "w251-route-enabled"})).one()
                    assert tuple(activity) == ("active", True)
                    quiet = (await connection.execute(text("""
                        SELECT a.status, s.enabled FROM automations a
                        JOIN schedules s ON s.id = a.schedule_id
                        WHERE a.bee_id = :bee AND a.slug LIKE 'pet-activity-%'
                    """), {"bee": "w251-route-created"})).one()
                    assert tuple(quiet) == ("paused", False)

                updated = await client.put("/admin/api/hive/pets/w251-route-created", json={
                    "base_rev": 1,
                    "patch": {
                        "name": "Route Updated", "avatar": "updated-avatar",
                        "enabled": True, "cadence": {"per": "hour", "turns": 1},
                        "quiet_hours": None,
                    },
                })
                assert updated.status_code == 200, updated.text
                assert updated.json() == {"id": "w251-route-created", "rev": 2}
                after = (await client.get("/admin/api/hive/pets/w251-route-created")).json()
                assert after["name"] == "Route Updated"
                assert after["avatar"] == "updated-avatar"
                assert after["enabled"] is True and after["rev"] == 2
                assert after["cadence"] == {"per": "hour", "turns": 1}
                assert after["quiet_hours"] is None

                conflict = await client.put("/admin/api/hive/pets/w251-route-created", json={
                    "base_rev": 1, "patch": {"name": "Stale"},
                })
                assert conflict.status_code == 409
                assert conflict.json()["detail"]["code"] == "conflict"

                bad = await client.post("/admin/api/hive/pets", json={
                    "id": "w251-route-bad", "name": "Bad", "species": "wasp",
                    "owner_person": owner, "seed": base_seed(),
                })
                assert bad.status_code == 422
                assert bad.json()["detail"]["code"] == "invalid"

            async with _client(app, admin=owner_identity, user=owner_identity) as client:
                forbidden = await client.post("/admin/api/hive/pets", json={
                    "id": "w251-route-nope", "name": "Nope", "species": "bumblebee",
                    "owner_person": owner, "seed": base_seed(),
                })
                assert forbidden.status_code == 403

            unauth_app = _app(pet_db)
            async with _client(unauth_app) as client:
                assert (await client.get("/admin/api/hive/pets")).status_code == 401
        finally:
            await app.state.bridge.close() if hasattr(app.state.bridge, "close") else None

    run(scenario())


class SearchArguments(ToolArguments):
    query: str


class PetChatModel:
    def __init__(self, calls=None, reply: str = "Ooh, a flower!") -> None:
        self.calls = list(calls or [])
        self.reply = reply
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        tool_results = sum(1 for message in body.get("messages", []) if message.get("role") == "tool")
        if tool_results < len(self.calls):
            name, arguments = self.calls[tool_results]
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None,
                "tool_calls": [{
                    "id": f"call-{tool_results + 1}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }],
            }, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": self.reply,
        }, "finish_reason": "stop"}]})


def _search_tool(seen: list[str]) -> Tool:
    async def handler(arguments: SearchArguments) -> ToolOutput:
        seen.append(arguments.query)
        return ToolOutput({"results": ["Synthetic lavender fact."]})

    return Tool("web_search", "Search synthetic pages", SearchArguments, handler, "read")


@requires_database
def test_self_block_for_includes_life_mood_and_recent_notes(pet_db):
    async def scenario():
        admin, _ = await make_person(pet_db, role="admin")
        owner, _ = await make_person(pet_db)
        await create_pet(pet_db, admin, owner, "w251-life-pet")
        for index in range(9):
            await life.add_note(
                pet_db, "w251-life-pet", "noticed", f"synthetic note {index}",
                mood="cheerful" if index == 8 else None,
            )
        block = await pets.self_block_for(
            pet_db, "w251-life-pet", base_seed(), now=FIXED_NOW,
        )
        assert block.startswith("This is who you are right now. Stay in character.")
        assert "About you: mood cheerful (" in block
        assert "synthetic note 8" in block
        assert "synthetic note 1" in block
        assert "synthetic note 0" in block  # all nine fit the recent-notes window

    run(scenario())


@requires_database
def test_pet_chat_uses_self_block_prompt_read_tools_and_console_trace(pet_db):
    async def scenario():
        admin, admin_user = await make_person(pet_db, role="admin")
        owner, owner_user = await make_person(pet_db, role="viewer")
        other, other_user = await make_person(pet_db, role="viewer")
        admin_identity = {"username": admin_user, "role": "admin"}
        owner_identity = {"username": owner_user, "role": "viewer"}
        other_identity = {"username": other_user, "role": "viewer"}
        await create_pet(pet_db, admin, owner, "w251-chat-pet")
        for index in range(9):
            await life.add_note(
                pet_db, "w251-chat-pet", "noticed", f"chat note {index}",
                mood="cheerful" if index == 8 else None,
            )

        seen: list[str] = []
        model = PetChatModel(calls=[("web_search", {"query": "synthetic lavender"})])
        model_client = httpx.AsyncClient(
            transport=httpx.MockTransport(model), base_url="http://model.test/v1",
        )
        app = _app(pet_db, model_client=model_client, configured_tools=[_search_tool(seen)])
        try:
            async with _client(app, user=owner_identity) as client:
                response = await client.post("/admin/api/hive/pets/w251-chat-pet/chat", json={
                    "text": "What flower do you like?", "conversation_id": "w251-conversation",
                })
                assert response.status_code == 200, response.text
                assert response.json() == {
                    "reply": "Ooh, a flower!", "conversation_id": "w251-conversation",
                }
            assert seen == ["synthetic lavender"]
            assert len(model.requests) == 2
            first = model.requests[0]
            system = next(
                message["content"] for message in first["messages"] if message["role"] == "system"
            )
            assert system.startswith("This is who you are right now. Stay in character.")
            assert "Pip is a small, curious bumblebee" in system
            assert "Traits: curious, cheerful, easily distracted" in system
            assert "You are Synthetic Pet, a pet bumblebee in the household. Stay in character." in system
            assert "About you: mood cheerful (" in system
            assert "Your last notes, newest first:" in system
            assert "chat note 8" in system and "chat note 1" in system
            assert "chat note 0" in system  # all nine fit the recent-notes window
            user_message = next(
                message["content"] for message in first["messages"] if message["role"] == "user"
            )
            assert user_message == "What flower do you like?"
            # The chat belongs to the owner who had it, not to the household.
            assert all(
                "What flower" not in note["text"]
                for note in await life.get_journal(pet_db, "w251-chat-pet")
            )
            chat_notes = await life.get_journal(pet_db, "w251-chat-pet", limit=1, audience=owner)
            assert chat_notes[0]["kind"] == "did"
            assert 'They said: "What flower do you like?" I said: "Ooh, a flower!"' in (
                chat_notes[0]["text"])
            offered = {tool["function"]["name"] for tool in first.get("tools", [])}
            assert "web_search" in offered
            assert "life.note" in offered
            assert offered - {"life.note"} <= pets.PET_CHAT_TOOLS
            assert "board.post" not in offered
            assert "hive.bee.update" not in offered

            async with pet_db.connect() as connection:
                row = (await connection.execute(text("""
                    SELECT source, outcome, messages
                    FROM turns
                    WHERE messages::jsonb #>> '{context,pet,id}' = 'w251-chat-pet'
                    ORDER BY id DESC LIMIT 1
                """))).mappings().first()
            assert row is not None
            assert row["source"] == "console" and row["outcome"] == "ok"
            logged = row["messages"]
            if isinstance(logged, str):
                logged = json.loads(logged)
            assert logged["input"] == "What flower do you like?"
            assert logged["output"] == "Ooh, a flower!"
            assert logged["context"]["conversation_id"] == "w251-conversation"
            assert logged["context"]["pet"] == {
                "id": "w251-chat-pet", "name": "Synthetic Pet", "species": "bumblebee",
            }

            # Owner and admin may chat; another person and signed-out callers may not.
            model_admin = PetChatModel(reply="Admin reply.")
            admin_client = httpx.AsyncClient(
                transport=httpx.MockTransport(model_admin), base_url="http://model.test/v1",
            )
            admin_app = _app(pet_db, model_client=admin_client, configured_tools=[])
            try:
                async with _client(admin_app, user=admin_identity) as client:
                    reply = await client.post("/admin/api/hive/pets/w251-chat-pet/chat", json={
                        "text": "Hello pet",
                    })
                    assert reply.status_code == 200, reply.text
                    body = reply.json()
                    assert body["reply"] == "Admin reply."
                    assert isinstance(body["conversation_id"], str) and body["conversation_id"]
            finally:
                await admin_client.aclose()

            model_other = PetChatModel(reply="Should not happen.")
            other_client = httpx.AsyncClient(
                transport=httpx.MockTransport(model_other), base_url="http://model.test/v1",
            )
            other_app = _app(pet_db, model_client=other_client, configured_tools=[])
            try:
                async with _client(other_app, user=other_identity) as client:
                    denied = await client.post("/admin/api/hive/pets/w251-chat-pet/chat", json={
                        "text": "Hello?",
                    })
                    assert denied.status_code == 403
                    assert denied.json()["detail"]["code"] == "forbidden"
                    missing = await client.post("/admin/api/hive/pets/w251-missing/chat", json={
                        "text": "Hello?",
                    })
                    assert missing.status_code == 404
                unauth_app = _app(pet_db, model_client=other_client, configured_tools=[])
                async with _client(unauth_app) as client:
                    assert (await client.post(
                        "/admin/api/hive/pets/w251-chat-pet/chat", json={"text": "Hi"},
                    )).status_code == 401
            finally:
                await other_client.aclose()
            assert model_other.requests == []
        finally:
            await model_client.aclose()

    run(scenario())


def test_pet_speaks_in_first_person() -> None:
    from biflok.hive import pets

    prompt = pets.pet_prompt("Pip", "bumblebee")
    assert "first person" in prompt and "never Pip" in prompt
    assert "first person" in pets.self_block(pets.PIP_SEED)
