"""W2-41 teams as data: validation, migration 0057 and repository round-trips.

Pure model tests need no database. Database tests use the disposable PostgreSQL server
offered by ``tools/fresh_install_db.py`` and synthetic fixture rows only.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.hive import revisions, teams
from biflok.hive.revisions import Author, Conflict
from biflok.hive.teams import (
    TeamBudget,
    TeamDef,
    TeamMember,
    TeamPatch,
    apply_team_patch,
)

from migration_head import migration_head

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w241_(?:teams|mig)_[0-9a-f]{12}")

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


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@asynccontextmanager
async def _engine(url: URL):
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


def _member(bee_id: str = "team-bee-a", role: str = "side_a", stance: str = "For") -> dict:
    return {"bee_id": bee_id, "stance": stance, "role": role}


def _definition(protocol: str = "debate", **overrides) -> dict:
    members = {
        "debate": [
            _member("team-bee-a", "side_a", "Argue for"),
            _member("team-bee-b", "side_b", "Argue against"),
            _member("team-bee-c", "judge", "Weigh both sides"),
        ],
        "red_team": [
            _member("team-bee-a", "author", "Draft the plan"),
            _member("team-bee-b", "critic", "Find flaws"),
        ],
        "parallel_reconcile": [
            _member("team-bee-a", "member", "Analyse the first angle"),
            _member("team-bee-b", "member", "Analyse the second angle"),
            _member("team-bee-c", "reconciler", "Combine the answers"),
        ],
        "review_board": [
            _member("team-bee-a", "author", "Write the proposal"),
            _member("team-bee-b", "reviewer", "Review correctness"),
            _member("team-bee-c", "reviewer", "Review safety"),
        ],
    }[protocol]
    definition = {
        "id": "team-test",
        "name": "Synthetic team",
        "description": "A synthetic test team.",
        "protocol": protocol,
        "members": members,
        "rounds": 2,
        "budget": {"model_calls": 16, "seconds": 600},
    }
    definition.update(overrides)
    return definition


# ---------------------------------------------------------------------------
# Pure validation.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("protocol", ["debate", "red_team", "parallel_reconcile", "review_board"])
def test_valid_protocol_member_sets_pass(protocol):
    model = TeamDef.model_validate(_definition(protocol))
    assert model.protocol == protocol
    assert model.rounds == 2
    assert model.budget.model_dump() == {"model_calls": 16, "seconds": 600}


def test_member_counts_must_be_two_to_five():
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("debate", members=[_member("team-bee-a", "side_a")]))
    too_many = [
        _member("team-bee-a", "side_a"),
        _member("team-bee-b", "side_a"),
        _member("team-bee-c", "side_a"),
        _member("team-bee-a", "side_b"),
        _member("team-bee-b", "side_b"),
        _member("team-bee-c", "judge"),
    ]
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("debate", members=too_many))


@pytest.mark.parametrize("protocol,members,match", [
    # Missing and wrong roles for each protocol.
    ("debate", [_member("team-bee-a", "side_a"), _member("team-bee-b", "side_b")], "judge"),
    ("debate", [_member("team-bee-a", "side_a"), _member("team-bee-b", "judge")], "side_b"),
    ("debate", [_member("team-bee-a", "side_a"), _member("team-bee-b", "side_b"),
                _member("team-bee-c", "critic")], "not used"),
    ("red_team", [_member("team-bee-a", "critic"), _member("team-bee-b", "critic")], "author"),
    ("red_team", [_member("team-bee-a", "author"), _member("team-bee-b", "author")], "author"),
    ("red_team", [_member("team-bee-a", "author"), _member("team-bee-b", "judge")], "not used"),
    ("parallel_reconcile", [_member("team-bee-a", "member"),
                            _member("team-bee-b", "member")], "reconciler"),
    ("parallel_reconcile", [_member("team-bee-a", "member"),
                            _member("team-bee-b", "reconciler")], "member"),
    ("parallel_reconcile", [_member("team-bee-a", "member"),
                            _member("team-bee-b", "member"),
                            _member("team-bee-c", "reconciler"),
                            _member("team-bee-a", "reconciler")], "reconciler"),
    ("review_board", [_member("team-bee-a", "reviewer"),
                      _member("team-bee-b", "reviewer")], "author"),
    ("review_board", [_member("team-bee-a", "author"),
                      _member("team-bee-b", "reviewer")], "at least 2 reviewer"),
    ("review_board", [_member("team-bee-a", "author"),
                      _member("team-bee-b", "author"),
                      _member("team-bee-c", "reviewer")], "author"),
])
def test_protocol_role_rules_reject_missing_or_extra_roles(protocol, members, match):
    with pytest.raises(ValidationError, match=match):
        TeamDef.model_validate(_definition(protocol, members=members))


def test_same_bee_may_hold_different_roles_but_not_the_same_pair_twice():
    allowed = _definition("red_team", members=[
        _member("team-bee-a", "author"), _member("team-bee-a", "critic"),
    ])
    assert TeamDef.model_validate(allowed).members[0].bee_id == "team-bee-a"
    duplicate = _definition("review_board", members=[
        _member("team-bee-a", "author"),
        _member("team-bee-b", "reviewer"),
        _member("team-bee-b", "reviewer"),
    ])
    with pytest.raises(ValidationError, match="repeat"):
        TeamDef.model_validate(duplicate)


def test_budget_cap_is_per_run_budget_times_members():
    # Two members: 600 seconds and 64 model calls are at the cap.
    at_cap = _definition("red_team", budget={"model_calls": 64, "seconds": 600})
    assert TeamDef.model_validate(at_cap).budget.seconds == 600
    for budget in ({"model_calls": 65, "seconds": 600}, {"model_calls": 16, "seconds": 601}):
        with pytest.raises(ValidationError, match="exceeds"):
            TeamDef.model_validate(_definition("red_team", budget=budget))

    # Five members: cap is 1500 seconds and 160 model calls.
    five = _definition("review_board", members=[
        _member("team-bee-a", "author"),
        _member("team-bee-b", "reviewer"),
        _member("team-bee-c", "reviewer"),
        _member("team-bee-d", "reviewer"),
        _member("team-bee-e", "reviewer"),
    ])
    five["budget"] = {"model_calls": 160, "seconds": 1500}
    assert TeamDef.model_validate(five).budget.model_calls == 160
    five["budget"] = {"model_calls": 161, "seconds": 1500}
    with pytest.raises(ValidationError, match="exceeds"):
        TeamDef.model_validate(five)
    five["budget"] = {"model_calls": 160, "seconds": 1501}
    with pytest.raises(ValidationError, match="exceeds"):
        TeamDef.model_validate(five)


def test_bad_fields_and_extra_keys_are_rejected():
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", id="Bad_Id"))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", id="a" * 42))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", id="a"))
    for rounds in (0, 5):
        with pytest.raises(ValidationError):
            TeamDef.model_validate(_definition("red_team", rounds=rounds))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", description="x" * 501))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", extra="nope"))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", members=[
            _member("team-bee-a", "author", ""), _member("team-bee-b", "critic"),
        ]))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", members=[
            _member("team-bee-a", "author", "x" * 201), _member("team-bee-b", "critic"),
        ]))
    with pytest.raises(ValidationError):
        TeamDef.model_validate(_definition("red_team", members=[
            {"bee_id": "team-bee-a", "stance": "Draft", "role": "boss"},
            _member("team-bee-b", "critic"),
        ]))
    with pytest.raises(ValidationError):
        TeamBudget.model_validate({"model_calls": 0, "seconds": 10})
    with pytest.raises(ValidationError):
        TeamBudget.model_validate({"model_calls": 1, "seconds": 0})
    with pytest.raises(ValidationError):
        TeamMember.model_validate({"bee_id": "Bad Bee", "stance": "x", "role": "author"})


def test_team_patch_applies_and_rejects_nulls():
    base = TeamDef.model_validate(_definition("red_team"))
    patched = apply_team_patch(base, {"rounds": 4, "name": "  Renamed  "})
    assert patched.rounds == 4 and patched.name == "Renamed"
    assert patched.members == base.members
    with pytest.raises(ValidationError):
        TeamPatch.model_validate({"name": None})
    with pytest.raises(ValidationError, match="exceeds"):
        apply_team_patch(base, {"budget": {"model_calls": 999, "seconds": 10}})


# ---------------------------------------------------------------------------
# Database fixtures.
# ---------------------------------------------------------------------------


async def _setup_database(engine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES ('team-owner', 'Team Owner', 'adult')
            ON CONFLICT (key) DO NOTHING
        """))
        for bee_id, kind, enabled in (
            ("team-bee-a", "custom", True),
            ("team-bee-b", "custom", True),
            ("team-bee-c", "custom", True),
            ("team-bee-d", "custom", True),
            ("team-bee-e", "custom", True),
            ("team-bee-off", "custom", False),
            ("team-bee-pet", "pet", True),
        ):
            await connection.execute(text("""
                INSERT INTO bees (
                    id, name, role, kind, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev
                ) VALUES (
                    :id, :name, 'custom', :kind, 'bee', 'honey', 'Synthetic team bee.',
                    ARRAY[]::text[], 'You are a fixture bee.', 'primary', ARRAY[]::text[],
                    '{}'::jsonb, :enabled, 1
                ) ON CONFLICT (id) DO NOTHING
            """), {"id": bee_id, "name": f"Bee {bee_id}", "kind": kind, "enabled": enabled})


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w241_teams_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name, "upgrade", "head")
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    run(_setup_database(engine))
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _author() -> Author:
    return Author("person", "team-owner")


@requires_database
def test_database_validation_rejects_missing_disabled_and_pet_bees(database):
    async def scenario():
        valid = await teams.validate_team(database, _definition("debate"))
        assert valid.id == "team-test"
        async with database.connect() as connection:
            assert (await teams.validate_team(connection, _definition("debate"))).id == "team-test"

        missing = _definition("red_team", members=[
            _member("team-bee-missing", "author"), _member("team-bee-b", "critic"),
        ])
        with pytest.raises(ValueError, match="Unknown bee"):
            await teams.validate_team(database, missing)

        disabled = _definition("red_team", members=[
            _member("team-bee-a", "author"), _member("team-bee-off", "critic"),
        ])
        with pytest.raises(ValueError, match="disabled"):
            await teams.validate_team(database, disabled)

        pet = _definition("red_team", members=[
            _member("team-bee-a", "author"), _member("team-bee-pet", "critic"),
        ])
        with pytest.raises(ValueError, match="pet"):
            await teams.validate_team(database, pet)

        with pytest.raises(ValueError, match="exceeds"):
            await teams.validate_team(
                database, _definition("debate"),
                hive_budget={"model_calls": 5, "seconds": 300},
            )

    run(scenario())


@requires_database
def test_repository_create_update_conflict_revert_delete_and_history(database):
    async def scenario():
        team_id = _unique("team-repo")
        definition = _definition("debate", id=team_id, owner_person="team-owner")
        row, saved = await teams.create_team(
            database, definition, author=_author(), via="console", reason="Create team",
        )
        assert row["id"] == team_id and row["rev"] == 1
        assert row["members"][0]["role"] == "side_a"
        assert row["budget"] == {"model_calls": 16, "seconds": 600}
        assert saved.rev == 1 and saved.op == "create" and saved.kind == "team"
        assert (await teams.get_team(database, team_id))["name"] == "Synthetic team"

        history = await teams.team_history(database, team_id)
        assert [(item["rev"], item["op"]) for item in history] == [(1, "create")]
        assert history[0]["body"]["rounds"] == 2
        assert history[0]["author_kind"] == "person"

        updated, saved = await teams.update_team(
            database, team_id, {"name": "Renamed team", "rounds": 3},
            base_rev=1, author=_author(), via="console", reason="Tune the team",
        )
        assert updated["rev"] == 2 and updated["name"] == "Renamed team"
        assert updated["rounds"] == 3 and saved.rev == 2 and saved.op == "update"

        stale_row, conflict = await teams.update_team(
            database, team_id, {"name": "Stale edit"},
            base_rev=1, author=_author(), via="console", reason="Stale",
        )
        assert isinstance(conflict, Conflict) and conflict.rev == 2
        assert stale_row["rev"] == 2
        assert teams.conflict_payload(team_id, conflict) == {
            "conflict": True, "id": team_id, "rev": 2, "updated_by": conflict.updated_by,
        }
        assert len(await teams.team_history(database, team_id)) == 2

        # An update that makes the team invalid is rejected before a revision is written.
        with pytest.raises(ValueError, match="disabled"):
            await teams.update_team(
                database, team_id, {"members": [
                    _member("team-bee-a", "author"), _member("team-bee-off", "critic"),
                ], "protocol": "red_team", "rounds": 2, "budget": {"model_calls": 16, "seconds": 600}},
                base_rev=2, author=_author(), via="console", reason="Bad update",
            )
        assert (await teams.get_team(database, team_id))["rev"] == 2
        assert len(await teams.team_history(database, team_id)) == 2

        reverted, saved = await teams.revert_team(
            database, team_id, 1, base_rev=2, author=_author(), via="console",
            reason="Back to the first version",
        )
        assert reverted["rev"] == 3 and reverted["name"] == "Synthetic team"
        assert reverted["rounds"] == 2 and saved.rev == 3 and saved.op == "revert"
        history = await teams.team_history(database, team_id)
        assert [(item["rev"], item["op"]) for item in history] == [
            (3, "revert"), (2, "update"), (1, "create"),
        ]
        assert history[0]["reverted_from"] == 1

        with pytest.raises(ValueError, match="does not exist"):
            await teams.revert_team(
                database, team_id, 99, author=_author(), via="console", reason="Missing",
            )

        deleted, saved = await teams.delete_team(
            database, team_id, base_rev=3, author=_author(), via="console",
            reason="Delete the team",
        )
        assert deleted["id"] == team_id and saved.rev == 4 and saved.op == "delete"
        assert await teams.get_team(database, team_id) is None
        assert (await teams.team_history(database, team_id))[0]["op"] == "delete"
        with pytest.raises(teams.TeamNotFound):
            await teams.update_team(
                database, team_id, {"name": "Gone"}, base_rev=4,
                author=_author(), via="console", reason="Gone",
            )
        with pytest.raises(teams.TeamNotFound):
            await teams.delete_team(database, team_id, author=_author(), via="console")

    run(scenario())


@requires_database
def test_repository_list_teams_scopes_to_person_and_household(database):
    async def scenario():
        person_key = _unique("team-list")
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind)
                VALUES (:key, 'List person', 'adult')
            """), {"key": person_key})
        owned_id = _unique("team-owned")
        household_id = _unique("team-house")
        await teams.create_team(
            database, _definition("red_team", id=owned_id, owner_person=person_key),
            author=Author("person", person_key), via="console", reason="Own team",
        )
        await teams.create_team(
            database, _definition("red_team", id=household_id, owner_person=None),
            author=_author(), via="console", reason="Household team",
        )
        own_only = await teams.list_teams(
            database, person_key=person_key, include_household=False,
        )
        assert [row["id"] for row in own_only] == [owned_id]
        with_household = await teams.list_teams(
            database, person_key=person_key, include_household=True,
        )
        ids = {row["id"] for row in with_household}
        assert {owned_id, household_id} <= ids
        assert all(row["owner_person"] in (person_key, None) for row in with_household)
        all_teams = {row["id"] for row in await teams.list_teams(database, include_household=True)}
        assert {owned_id, household_id} <= all_teams
        owned_only = {row["id"] for row in await teams.list_teams(database, include_household=False)}
        assert owned_id in owned_only and household_id not in owned_only

    run(scenario())


@requires_database
def test_team_runs_create_get_and_update(database):
    async def scenario():
        team_id = _unique("team-run")
        row, _saved = await teams.create_team(
            database, _definition("red_team", id=team_id),
            author=_author(), via="console", reason="Team for a run",
        )
        created = await teams.create_team_run(
            database, team_id, "team-owner", "  Should we change the plan?  ",
        )
        assert created["team_id"] == team_id and created["team_rev"] == row["rev"]
        assert created["status"] == "queued" and created["round"] == 0
        assert created["question"] == "Should we change the plan?"
        assert created["thread_id"] is None and created["stats"] == {}
        assert (await teams.get_team_run(database, created["id"]))["id"] == created["id"]

        finished = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
        updated = await teams.update_team_run(database, created["id"], {
            "status": "done", "round": 2, "answer": "Yes.", "dissent": "One critic disagreed.",
            "stats": {"member_turns": 6}, "finished_at": finished,
        })
        assert updated["status"] == "done" and updated["round"] == 2
        assert updated["answer"] == "Yes." and updated["dissent"].startswith("One critic")
        assert updated["stats"] == {"member_turns": 6}
        assert updated["finished_at"] == finished

        with pytest.raises(ValueError, match="Unknown team run field"):
            await teams.update_team_run(database, created["id"], {"team_id": team_id})
        with pytest.raises(ValueError, match="status"):
            await teams.update_team_run(database, created["id"], {"status": "bogus"})
        with pytest.raises(ValueError, match="question"):
            await teams.create_team_run(database, team_id, "team-owner", "x" * 2001)
        with pytest.raises(teams.TeamNotFound):
            await teams.create_team_run(database, _unique("team-missing"), "team-owner", "Q?")
        with pytest.raises(teams.TeamRunNotFound):
            await teams.update_team_run(database, 999999999, {"round": 1})

    run(scenario())


@requires_database
def test_0057_migration_upgrades_downgrades_and_upgrades_again():
    url = maintenance_url()
    name = f"bf_w241_mig_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    db_url = url.set(database=name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    try:
        _alembic(url, name, "upgrade", "0056_research")

        async def schema():
            async with _engine(db_url) as probe:
                async with probe.connect() as connection:
                    version = await connection.scalar(text(
                        "SELECT version_num FROM alembic_version"
                    ))
                    tables = set(await connection.scalars(text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public'"
                    )))
                    columns = set(await connection.scalars(text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'automation_runs'"
                    )))
                    constraints = {
                        row["conname"]: row["definition"]
                        for row in (await connection.execute(text("""
                            SELECT conname, pg_get_constraintdef(oid) AS definition
                            FROM pg_constraint WHERE conname IN (
                                'automation_runs_trigger_kind_check',
                                'definition_revisions_kind_check'
                            )
                        """))).mappings()
                    }
                    return version, tables, columns, constraints

        version, tables_before, columns_before, constraints_before = run(schema())
        assert version == "0056_research"
        assert not {"teams", "team_runs"} & tables_before
        assert "team_run_id" not in columns_before
        assert "team" not in constraints_before["automation_runs_trigger_kind_check"]
        assert "mention" in constraints_before["automation_runs_trigger_kind_check"]
        assert "team" not in constraints_before["definition_revisions_kind_check"]
        assert "pack" in constraints_before["definition_revisions_kind_check"]

        _alembic(url, name, "upgrade", "head")
        version, tables_after, columns_after, constraints_after = run(schema())
        assert version == migration_head()
        assert {"teams", "team_runs"} <= tables_after
        assert {"pet_profiles", "pet_self_revisions"} <= tables_after
        assert "team_run_id" in columns_after
        assert "team" in constraints_after["automation_runs_trigger_kind_check"]
        assert "team" in constraints_after["definition_revisions_kind_check"]

        async def seed():
            async with _engine(db_url) as probe:
                async with probe.begin() as connection:
                    await connection.execute(text("""
                        INSERT INTO people (key, display_name, kind)
                        VALUES ('team-mig-person', 'Migration Person', 'adult')
                    """))
                    automation_id = await connection.scalar(text("""
                        INSERT INTO automations (
                            slug, person_key, title, kind, bee_id, instruction, trigger
                        ) VALUES (
                            'mig-team-automation', 'team-mig-person', 'Migration team test',
                            'custom', 'worker', 'Synthetic migration automation.',
                            CAST('{"type": "manual"}' AS jsonb)
                        ) RETURNING id
                    """))
                    await connection.execute(text("""
                        INSERT INTO teams (id, name, protocol, members)
                        VALUES ('mig-team', 'Migration team', 'debate',
                                '[{"bee_id": "worker", "stance": "For", "role": "side_a"}]'::jsonb)
                    """))
                    team_run_id = await connection.scalar(text("""
                        INSERT INTO team_runs (team_id, team_rev, person_key, question, status)
                        VALUES ('mig-team', 1, 'team-mig-person', 'Migration question?', 'queued')
                        RETURNING id
                    """))
                    await connection.execute(text("""
                        INSERT INTO automation_runs (
                            automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                            outcome, team_run_id
                        ) VALUES (
                            :automation_id, 1, 'worker', 1, 'team', 'success', :team_run_id
                        )
                    """), {"automation_id": automation_id, "team_run_id": team_run_id})
                    await connection.execute(text("""
                        INSERT INTO definition_revisions
                            (kind, ref, rev, body, op, author_kind, author_ref, via)
                        VALUES (
                            'team', 'mig-team', 1, '{}'::jsonb, 'create',
                            'person', 'team-mig-person', 'console'
                        )
                    """))

        run(seed())

        _alembic(url, name, "downgrade", "0056_research")
        version, tables_down, columns_down, constraints_down = run(schema())
        assert version == "0056_research"
        assert not {"teams", "team_runs", "pet_profiles", "pet_self_revisions"} & tables_down
        assert "team_run_id" not in columns_down
        assert "team" not in constraints_down["automation_runs_trigger_kind_check"]
        assert "team" not in constraints_down["definition_revisions_kind_check"]
        assert "pack" in constraints_down["definition_revisions_kind_check"]

        async def after_downgrade():
            async with _engine(db_url) as probe:
                async with probe.connect() as connection:
                    assert await connection.scalar(text(
                        "SELECT trigger_kind FROM automation_runs LIMIT 1"
                    )) == "manual"
                    assert await connection.scalar(text(
                        "SELECT count(*) FROM definition_revisions WHERE kind = 'team'"
                    )) == 0
                with pytest.raises(SQLAlchemyError):
                    async with probe.begin() as connection:
                        await connection.execute(text("""
                            INSERT INTO definition_revisions
                                (kind, ref, rev, body, op, author_kind, author_ref, via)
                            VALUES (
                                'team', 'mig-team', 1, '{}'::jsonb, 'create',
                                'person', 'team-mig-person', 'console'
                            )
                        """))
                with pytest.raises(SQLAlchemyError):
                    async with probe.begin() as connection:
                        await connection.execute(text("""
                            INSERT INTO automation_runs (
                                automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                                outcome
                            ) SELECT id, 1, 'worker', 1, 'team', 'success'
                              FROM automations LIMIT 1
                        """))

        run(after_downgrade())

        _alembic(url, name, "upgrade", "head")
        version, tables_up, columns_up, constraints_up = run(schema())
        assert version == migration_head()
        assert {"teams", "team_runs"} <= tables_up
        assert {"pet_profiles", "pet_self_revisions"} <= tables_up
        assert "team_run_id" in columns_up
        assert "team" in constraints_up["automation_runs_trigger_kind_check"]
        assert "team" in constraints_up["definition_revisions_kind_check"]
    finally:
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
