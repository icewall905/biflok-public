"""W2-43 teams in chat and the console: seeds, actions, routes and eval cases.

Every fixture is synthetic. Model calls run through ``httpx.MockTransport`` or a
monkeypatched team runner; no live Home Assistant, Matrix, notification, GitHub,
registry, web or model call is made.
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
from uuid import uuid4
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.bridge import BridgeCache
from biflok.config import Backend, Settings
from biflok.conversation import Turn, run_turn
from biflok.hive import actions, prompts, revisions, team_runner, teams
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.hive.seeds import AGENTS_AUTHOR_REF, seed_agents, seed_teams
from biflok.identity import Principal
from biflok.settings_store import SecretBox
from biflok.tools.execution import Approvals
from biflok.tools.hive import hive_tools
from biflok.tools.registry import Registry
from biflok import pipeline

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    admin_context,
    database,
    hive_db,
    make_bee,
    make_person,
    person_context,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent
CASES_FILE = ROOT / "eval" / "team_cases.json"
DATABASE_NAME = re.compile(r"bf_w243_team_[0-9a-f]{12}")


@pytest.fixture(scope="module")
def database():
    url = maintenance_url() if os.getenv("BIFLOK_FRESH_INSTALL_URL") else None
    if url is None:
        pytest.skip("no disposable database")
    name = f"bf_w243_team_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


OFFERED = "BIFLOK_FRESH_INSTALL_URL"


def maintenance_url() -> URL | None:
    value = os.environ.get(OFFERED)
    if value is None:
        return None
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


@pytest.fixture
def team_db(database):
    async def clean():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM jobs"))
            await connection.execute(text("DELETE FROM board_reactions"))
            await connection.execute(text("DELETE FROM board_posts"))
            await connection.execute(text("DELETE FROM board_threads"))
            await connection.execute(text("DELETE FROM team_runs"))
            await connection.execute(text("DELETE FROM teams"))
            await connection.execute(text("DELETE FROM automation_runs"))
            await connection.execute(text("DELETE FROM automations"))
            await connection.execute(text("DELETE FROM schedules"))
            await connection.execute(text("DELETE FROM definition_revisions"))
            await connection.execute(text("DELETE FROM pet_self_revisions"))
            await connection.execute(text("DELETE FROM pet_profiles"))
            await connection.execute(text("DELETE FROM bees"))
            await connection.execute(text("DELETE FROM tool_packs"))
            await connection.execute(text("DELETE FROM local_users"))
            await connection.execute(text("DELETE FROM person_identities"))
            await connection.execute(text("DELETE FROM people"))

    run(clean())
    prompts.invalidate()
    yield database
    run(clean())
    prompts.invalidate()


# ---------------------------------------------------------------------------
# Pure chat wording, keywords and guidance.
# ---------------------------------------------------------------------------


def test_team_request_wording_defaults_and_named_teams():
    assert teams.team_request_default("have a team argue whether we should buy a heat pump") == "research-debate"
    assert teams.team_request_default("lad et hold diskutere om vi skal købe en varmepumpe") == "research-debate"
    assert teams.team_request_default("have the plan review team check our schedule") == "plan-review"
    assert teams.team_request_default("start config-review on the new firewall rule") == "config-review"
    assert teams.team_request_default("have purchase-decision weigh in on a new sofa") == "purchase-decision"
    assert teams.team_request_default("what's the weather?") is None
    assert teams.team_request_default("buy a heat pump") is None


def test_team_tools_are_keyword_matched_and_guidance_names_the_team():
    state = SimpleNamespace(db=None, configured_tools=[], client=None, settings=None,
                            runner_dispatcher=None)
    turn = Turn(text="have a team argue whether we should buy a heat pump", assistant_id="biflok")
    turn._principal = Principal("alice", "verified", "console_user", (), "adult")
    tools = hive_tools(state, turn, owner="alice", channel="chat")
    registry = Registry(tools)
    matched = {tool.id for tool in pipeline.matching_tools(tools, turn.text)}
    assert "team.start" in matched
    assert matched & {"team.list", "team.get"}
    assert "team.start" in registry.tools

    messages = [{"role": "system", "content": "system"},
                {"role": "user", "content": turn.text}]
    assert pipeline.add_team_request_guidance(messages, turn.text) is True
    assert "team.start" in messages[-1]["content"]
    assert "research-debate" in messages[-1]["content"]
    assert pipeline.add_team_request_guidance(messages, turn.text) is False

    messages = [{"role": "system", "content": "system"},
                {"role": "user", "content": "lad et hold diskutere om vi skal købe en varmepumpe"}]
    assert pipeline.add_team_request_guidance(messages, messages[-1]["content"]) is True
    assert "Team request:" in messages[-1]["content"]

    messages = [{"role": "system", "content": "system"},
                {"role": "user", "content": "have the config review team check the router"}]
    assert pipeline.add_team_request_guidance(messages, messages[-1]["content"]) is True
    assert "config-review" in messages[-1]["content"]


def test_eval_cases_file_has_da_and_en_team_debate_shape():
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert {item["id"] for item in cases} == {"team-debate-en", "team-debate-da"}
    by_id = {item["id"]: item for item in cases}
    assert by_id["team-debate-en"]["language"] == "en"
    assert "team argue" in by_id["team-debate-en"]["utterance"]
    assert by_id["team-debate-da"]["language"] == "da"
    assert "hold diskutere" in by_id["team-debate-da"]["utterance"]
    for item in cases:
        call = item["expected_tool_call"]
        assert call["tool"] == "team.start"
        assert call["arguments"]["team_id"] == "research-debate"
        assert call["arguments"]["question"]
        assert call["arguments"]["reason"]


# ---------------------------------------------------------------------------
# Seeds.
# ---------------------------------------------------------------------------


@requires_database
def test_seeded_teams_are_household_idempotent_and_keep_edits(team_db):
    run(_seeded_scenario(team_db))


async def _seeded_scenario(engine):
    await seed_bees(engine)
    assert await seed_agents(engine) == 14
    rows = await teams.list_teams(engine)
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {"research-debate", "plan-review", "purchase-decision", "config-review"}
    expected_protocols = {
        "research-debate": "debate",
        "plan-review": "review_board",
        "purchase-decision": "debate",
        "config-review": "red_team",
    }
    for team_id, protocol in expected_protocols.items():
        row = by_id[team_id]
        assert row["protocol"] == protocol
        assert row["seeded_from"] == team_id
        assert row["owner_person"] is None
        assert row["rev"] == 1
        assert row["rounds"] == 2
        assert row["budget"] == {"model_calls": 16, "seconds": 600}
        assert row["name"] and row["description"]

    def members(team_id):
        return [
            (item["bee_id"], item["role"], item["stance"])
            for item in by_id[team_id]["members"]
        ]

    assert members("research-debate") == [
        ("scout", "side_a", "argue for the strongest reading of the evidence"),
        ("scout", "side_b", "look for what's missing or overstated"),
        ("verifier", "judge", "weigh both sides fairly and name what remains uncertain"),
    ]
    assert {item[0] for item in members("research-debate")} == {"scout", "verifier"}
    assert members("plan-review") == [
        ("planner", "author", "draft a concrete plan with steps and owners"),
        ("coordinator", "reviewer", "will it actually happen?"),
        ("verifier", "reviewer", "is anything wrong or missing?"),
    ]
    assert members("purchase-decision") == [
        ("scout", "side_a", "reasons to buy"),
        ("kitchen", "side_b", "reasons not to, cost and clutter"),
        ("planner", "judge", "budget-minded"),
    ]
    assert members("config-review") == [
        ("homelab", "author", "propose the configuration change step by step"),
        ("sentinel", "critic", "what could break?"),
        ("verifier", "critic", "is it reversible?"),
    ]
    for team_id in expected_protocols:
        history = await teams.team_history(engine, team_id)
        assert [(item["rev"], item["op"]) for item in history] == [(1, "seed")]
        item = history[0]
        assert item["author_kind"] == "system"
        assert item["author_ref"] == AGENTS_AUTHOR_REF
        assert item["via"] == "migration"
        assert item["reason"]
        assert item["body"]["seeded_from"] == team_id
        assert item["body"]["owner_person"] is None

    # A second seed changes nothing (seed_agents returns 0 for agents and inserts no team).
    async with engine.connect() as connection:
        before = {
            table: await connection.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in ("teams", "definition_revisions")
        }
    assert await seed_agents(engine) == 0
    assert await seed_teams(engine) == 0
    async with engine.connect() as connection:
        after = {
            table: await connection.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in ("teams", "definition_revisions")
        }
    assert after == before

    # An admin edit survives the next seed.
    admin = await make_person(engine)
    ctx = admin_context(engine, admin)
    updated = await actions.call("team.update", {
        "id": "research-debate", "base_rev": 1, "patch": {"name": "My debate"},
    }, ctx)
    assert updated == {"id": "research-debate", "rev": 2}
    assert await seed_agents(engine) == 0
    assert (await teams.get_team(engine, "research-debate"))["name"] == "My debate"


# ---------------------------------------------------------------------------
# Actions: reads, CRUD, permissions, optimistic conflict, runs.
# ---------------------------------------------------------------------------


@requires_database
def test_team_actions_crud_views_and_permissions(team_db):
    run(_actions_scenario(team_db))


def _team_payload(team_id: str) -> dict:
    return {
        "id": team_id,
        "name": "Synthetic panel",
        "description": "A synthetic team for action tests.",
        "protocol": "debate",
        "members": [
            {"bee_id": "team-bee-a", "role": "side_a", "stance": "For"},
            {"bee_id": "team-bee-b", "role": "side_b", "stance": "Against"},
            {"bee_id": "team-bee-c", "role": "judge", "stance": "Decide"},
        ],
        "rounds": 2,
        "budget": {"model_calls": 8, "seconds": 120},
    }


async def _make_bees(engine):
    for bee_id, name, avatar in (
        ("team-bee-a", "Alpha", "keeper-home"),
        ("team-bee-b", "Beta", None),
        ("team-bee-c", "Gamma", None),
    ):
        await make_bee(engine, tool_grants=[], bee_id=bee_id)
        async with engine.begin() as connection:
            await connection.execute(text(
                "UPDATE bees SET name = :name, avatar = :avatar WHERE id = :id"
            ), {"id": bee_id, "name": name, "avatar": avatar})


async def _actions_scenario(engine):
    admin = await make_person(engine)
    other = await make_person(engine)
    await _make_bees(engine)
    ctx = admin_context(engine, admin)
    team_id = f"team-{uuid.uuid4().hex[:6]}"
    created = await actions.call("team.create", _team_payload(team_id), ctx)
    assert created == {"id": team_id, "rev": 1}

    listed = await actions.call("team.list", {}, ctx)
    row = next(item for item in listed["teams"] if item["id"] == team_id)
    assert row == {
        "id": team_id, "name": "Synthetic panel",
        "description": "A synthetic team for action tests.",
        "protocol": "debate",
        "members": [
            {"bee_id": "team-bee-a", "role": "side_a", "stance": "For",
             "name": "Alpha", "avatar": "keeper-home"},
            {"bee_id": "team-bee-b", "role": "side_b", "stance": "Against",
             "name": "Beta", "avatar": None},
            {"bee_id": "team-bee-c", "role": "judge", "stance": "Decide",
             "name": "Gamma", "avatar": None},
        ],
        "rounds": 2, "budget": {"model_calls": 8, "seconds": 120},
        "rev": 1, "seeded": False,
    }
    assert await actions.call("team.get", {"id": team_id}, ctx) == row
    assert await actions.call("team.get", {"id": "no-such-team"}, ctx) is None
    # Household teams (owner_person NULL) are readable by any signed-in person.
    non_admin_list = await actions.call("team.list", {}, person_context(engine, other))
    assert [item["id"] for item in non_admin_list["teams"]] == [team_id]

    # Validation errors surface as invalid.
    bad = _team_payload(f"bad-{uuid.uuid4().hex[:6]}")
    bad["members"] = bad["members"][:2]
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.create", bad, ctx)
    assert error.value.code == "invalid"
    missing_bee = _team_payload(f"bad-{uuid.uuid4().hex[:6]}")
    missing_bee["members"][0]["bee_id"] = "no-such-bee"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.create", missing_bee, ctx)
    assert error.value.code == "invalid"

    # A duplicate create conflicts.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.create", _team_payload(team_id), ctx)
    assert error.value.code == "conflict"

    # Update with optimistic concurrency, then stale conflict.
    updated = await actions.call("team.update", {
        "id": team_id, "base_rev": 1, "patch": {"name": "Renamed panel", "rounds": 3},
    }, ctx)
    assert updated == {"id": team_id, "rev": 2}
    stale = await actions.call("team.update", {
        "id": team_id, "base_rev": 1, "patch": {"name": "Stale"},
    }, ctx)
    assert stale["conflict"] is True and stale["id"] == team_id and stale["rev"] == 2
    assert "updated_by" in stale
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.update", {
            "id": team_id, "base_rev": 2, "patch": {"protocol": "bogus"},
        }, ctx)
    assert error.value.code == "invalid"

    # Revert restores revision 1 as revision 3.
    reverted = await actions.call("team.revert", {
        "id": team_id, "to_rev": 1, "base_rev": 2,
    }, ctx)
    assert reverted == {"id": team_id, "rev": 3}
    assert (await teams.get_team(engine, team_id))["name"] == "Synthetic panel"
    stale_revert = await actions.call("team.revert", {
        "id": team_id, "to_rev": 1, "base_rev": 2,
    }, ctx)
    assert stale_revert["conflict"] is True and stale_revert["rev"] == 3
    history = await teams.team_history(engine, team_id)
    assert [(item["rev"], item["op"]) for item in history] == [
        (3, "revert"), (2, "update"), (1, "create"),
    ]

    # Human-only management: agents, tokens and non-admin people are forbidden.
    token_ctx = CallContext.for_person(
        admin, is_admin=True, via="mcp", author_kind="token",
        author_ref="token:1", token_name="fixture-token", engine=engine,
    )
    bee_ctx = CallContext.for_bee("scout", admin, is_admin=True, engine=engine)
    for forbidden_ctx in (token_ctx, bee_ctx, person_context(engine, other)):
        for name, arguments in (
            ("team.create", _team_payload(f"deny-{uuid.uuid4().hex[:6]}")),
            ("team.update", {"id": team_id, "base_rev": 3, "patch": {"name": "Nope"}}),
            ("team.delete", {"id": team_id}),
            ("team.revert", {"id": team_id, "to_rev": 1}),
        ):
            with pytest.raises(actions.ActionError) as error:
                await actions.call(name, arguments, forbidden_ctx)
            assert error.value.code == "forbidden", (name, forbidden_ctx.author_kind)
    # Non-admin person can read household teams but not another person's owned team.
    assert await actions.call(
        "team.get", {"id": team_id}, person_context(engine, other),
    ) is not None
    owner_id = f"owned-{uuid.uuid4().hex[:6]}"
    owned = await actions.call("team.create", {**_team_payload(owner_id), "owner_person": admin}, ctx)
    assert owned["rev"] == 1
    assert await actions.call("team.get", {"id": owner_id}, person_context(engine, other)) is None
    assert await actions.call("team.get", {"id": owner_id}, person_context(engine, admin)) is not None
    anonymous = CallContext(engine=engine)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.list", {}, anonymous)
    assert error.value.code == "forbidden"

    # Delete.
    deleted = await actions.call("team.delete", {"id": team_id}, ctx)
    assert deleted == {"ok": True}
    assert await actions.call("team.get", {"id": team_id}, ctx) is None
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.delete", {"id": team_id}, ctx)
    assert error.value.code == "not_found"


@requires_database
def test_team_start_creates_run_thread_completes_and_cancels(team_db):
    run(_start_scenario(team_db))


async def _start_scenario(engine):
    admin = await make_person(engine)
    other = await make_person(engine)
    await _make_bees(engine)
    ctx = admin_context(engine, admin)
    team_id = f"run-team-{uuid.uuid4().hex[:6]}"
    await actions.call("team.create", _team_payload(team_id), ctx)

    # Inline run with a stub runner completes the run and returns the answer.
    async def fake_run(state_arg, team_run_id):
        assert state_arg is not None
        await teams.update_team_run(engine, int(team_run_id), {
            "status": "done", "answer": "Team answer", "dissent": "Beta disagrees",
            "round": 2, "stats": {"model_calls": 3, "rounds": 2, "posts": 3},
        })
        return await teams.get_team_run(engine, int(team_run_id))

    inline_ctx = CallContext.for_person(
        admin, is_admin=True, via="console", engine=engine,
    )
    inline_ctx.extra["state"] = SimpleNamespace(
        db=engine, client=object(), settings=object(),
    )
    inline_ctx.extra["run_team_inline"] = True
    with patch.object(team_runner, "run_team", side_effect=fake_run):
        started = await actions.call("team.start", {
            "team_id": team_id, "question": "  Should we buy it?  ",
        }, inline_ctx)
    assert set(started) == {"team_run_id", "thread_id"}
    run_id = started["team_run_id"]
    thread_id = started["thread_id"]
    detail = await actions.call("team.run.get", {"id": run_id}, inline_ctx)
    assert detail["thread_id"] == thread_id
    assert detail["run"]["id"] == run_id
    assert detail["run"]["team_id"] == team_id
    assert detail["run"]["person_key"] == admin
    assert detail["run"]["question"] == "Should we buy it?"
    assert detail["run"]["status"] == "done"
    assert detail["run"]["answer"] == "Team answer"
    assert detail["run"]["dissent"] == "Beta disagrees"
    assert detail["run"]["stats"]["model_calls"] == 3
    async with engine.connect() as connection:
        thread = (await connection.execute(text("""
            SELECT topic, visibility, person_key, created_by_kind, created_by_ref
            FROM board_threads WHERE id = :id
        """), {"id": thread_id})).mappings().one()
    assert thread["visibility"] == "person"
    assert thread["person_key"] == admin
    assert thread["created_by_kind"] == "team"
    assert thread["created_by_ref"] == team_id
    assert "Should we buy it?" in thread["topic"]
    assert len(thread["topic"]) <= 120

    # The owner can read the run; another person cannot.
    other_ctx = CallContext.for_person(other, engine=engine)
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.run.get", {"id": run_id}, other_ctx)
    assert error.value.code == "forbidden"
    assert (await actions.call("team.run.get", {"id": run_id}, admin_context(engine, admin)))["run"]["id"] == run_id

    # Background task tracking on state.team_tasks.
    task_state = SimpleNamespace(
        db=engine, client=object(), settings=object(),
        approvals=Approvals(b"fixture-key"), configured_tools=[], bridge=None,
    )
    bg_ctx = CallContext.for_person(admin, is_admin=True, via="console", engine=engine)
    bg_ctx.extra["state"] = task_state
    calls = []

    async def fake_bg_run(state_arg, run_id_arg):
        calls.append(int(run_id_arg))
        await teams.update_team_run(engine, int(run_id_arg), {"status": "done", "answer": "BG"})
        return await teams.get_team_run(engine, int(run_id_arg))

    with patch.object(team_runner, "run_team", side_effect=fake_bg_run):
        queued = await actions.call("team.start", {
            "team_id": team_id, "question": "Background?",
            "reason": "Owner asked a team question",
        }, bg_ctx)
    tasks = getattr(task_state, "team_tasks", set())
    if tasks:
        await asyncio.gather(*list(tasks))
    assert calls == [queued["team_run_id"]]
    after = await actions.call("team.run.get", {"id": queued["team_run_id"]}, bg_ctx)
    assert after["run"]["status"] == "done" and after["run"]["answer"] == "BG"

    # Cancel a queued run sets cancelled; cancellation by owner only.
    async with engine.begin() as connection:
        await connection.execute(text(
            "UPDATE team_runs SET status = 'queued' WHERE id = :id"
        ), {"id": run_id})
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.cancel", {"id": run_id}, other_ctx)
    assert error.value.code == "forbidden"
    cancelled = await actions.call("team.cancel", {"id": run_id}, inline_ctx)
    assert cancelled == {"status": "cancelled"}
    stored = await teams.get_team_run(engine, run_id)
    assert stored["status"] == "cancelled" and stored["finished_at"] is not None
    again = await actions.call("team.cancel", {"id": run_id}, inline_ctx)
    assert again == {"status": "cancelled"}

    # Missing team and blank question.
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.start", {"team_id": "missing-team", "question": "Q?"}, inline_ctx)
    assert error.value.code == "not_found"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.start", {"team_id": team_id, "question": "   "}, inline_ctx)
    assert error.value.code == "invalid"
    with pytest.raises(actions.ActionError) as error:
        await actions.call("team.run.get", {"id": 999999999}, inline_ctx)
    assert error.value.code == "not_found"


# ---------------------------------------------------------------------------
# Console routes.
# ---------------------------------------------------------------------------


@requires_database
def test_console_team_routes_paths_shapes_and_errors(team_db):
    run(_console_scenario(team_db))


async def _console_admin(engine) -> tuple[str, str]:
    person = await make_person(engine)
    username = f"team-admin-{uuid.uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text(
            "INSERT INTO local_users (username, password_hash, role) VALUES (:u, 'x', 'admin')"
        ), {"u": username})
        await connection.execute(text("""
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:p, 'console_user', :u, 'verified')
        """), {"p": person, "u": username})
    return username, person


def _client(engine, username: str) -> httpx.AsyncClient:
    app = create_app()
    app.state.db = engine

    async def admin():
        return {"username": username, "role": "admin"}

    app.dependency_overrides[auth.require_admin] = admin
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://biflok.test")


async def _console_scenario(engine):
    username, person = await _console_admin(engine)
    await _make_bees(engine)
    team_id = f"console-{uuid.uuid4().hex[:6]}"
    async with _client(engine, username) as client:
        created = await client.post("/admin/api/hive/teams", json=_team_payload(team_id))
        assert created.status_code == 200, created.text
        assert created.json() == {"id": team_id, "rev": 1}

        listed = await client.get("/admin/api/hive/teams")
        assert listed.status_code == 200
        team = next(item for item in listed.json()["teams"] if item["id"] == team_id)
        assert set(team) == {
            "id", "name", "description", "protocol", "members", "rounds", "budget",
            "rev", "seeded",
        }
        assert team["members"][0]["name"] == "Alpha"

        got = await client.get(f"/admin/api/hive/teams/{team_id}")
        assert got.status_code == 200 and got.json() == team
        missing = await client.get("/admin/api/hive/teams/no-such-team")
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "not_found"

        changed = await client.put(f"/admin/api/hive/teams/{team_id}", json={
            "base_rev": 1, "patch": {"name": "Console team"},
        })
        assert changed.status_code == 200, changed.text
        assert changed.json() == {"id": team_id, "rev": 2}
        stale = await client.put(f"/admin/api/hive/teams/{team_id}", json={
            "base_rev": 1, "patch": {"name": "Stale"},
        })
        assert stale.status_code == 409
        detail = stale.json()["detail"]
        assert detail["code"] == "conflict" and detail["rev"] == 2

        bad = await client.post("/admin/api/hive/teams", json={"id": team_id})
        assert bad.status_code == 422
        assert bad.json()["detail"]["code"] == "invalid"

        history = await client.get(f"/admin/api/hive/teams/{team_id}/history")
        assert history.status_code == 200
        revisions_rows = history.json()["revisions"]
        assert [item["rev"] for item in revisions_rows] == [2, 1]
        assert revisions_rows[0]["op"] == "update"
        missing_history = await client.get("/admin/api/hive/teams/no-such-team/history")
        assert missing_history.status_code == 404

        started = await client.post(f"/admin/api/hive/teams/{team_id}/start", json={
            "question": "Should we do it?",
        })
        assert started.status_code == 200, started.text
        started_body = started.json()
        assert set(started_body) == {"team_run_id", "thread_id"}
        run_id = started_body["team_run_id"]
        assert isinstance(started_body["thread_id"], int)

        run_response = await client.get(f"/admin/api/hive/team-runs/{run_id}")
        assert run_response.status_code == 200, run_response.text
        body = run_response.json()
        assert body["thread_id"] == started_body["thread_id"]
        assert body["run"]["id"] == run_id
        assert body["run"]["team_id"] == team_id
        assert body["run"]["person_key"] == person
        assert body["run"]["question"] == "Should we do it?"
        assert body["run"]["status"] == "queued"
        assert "answer" in body["run"] and "dissent" in body["run"]
        assert "stats" in body["run"] and "created_at" in body["run"]

        listed = await client.get("/admin/api/hive/team-runs?limit=5")
        assert listed.status_code == 200, listed.text
        listed_run = next(item for item in listed.json()["runs"] if item["id"] == run_id)
        assert listed_run["team_id"] == team_id and listed_run["status"] == "queued"
        assert listed_run["question"] == "Should we do it?" and listed_run["team_name"]

        cancelled = await client.post(f"/admin/api/hive/team-runs/{run_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json() == {"status": "cancelled"}

        missing_run = await client.get("/admin/api/hive/team-runs/999999999")
        assert missing_run.status_code == 404
        assert missing_run.json()["detail"]["code"] == "not_found"

        removed = await client.delete(f"/admin/api/hive/teams/{team_id}")
        assert removed.status_code == 200
        assert removed.json() == {"ok": True}
        assert (await client.get(f"/admin/api/hive/teams/{team_id}")).status_code == 404

    # Without an admin session the routes are refused.
    app = create_app()
    app.state.db = engine
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
    ) as anonymous:
        response = await anonymous.get("/admin/api/hive/teams")
        assert response.status_code in {401, 403}

    # Routes are mounted in OpenAPI at the exact paths.
    paths = set(create_app().openapi()["paths"])
    assert {
        "/admin/api/hive/teams",
        "/admin/api/hive/teams/{team_id}",
        "/admin/api/hive/teams/{team_id}/history",
        "/admin/api/hive/teams/{team_id}/start",
        "/admin/api/hive/team-runs",
        "/admin/api/hive/team-runs/{run_id}",
        "/admin/api/hive/team-runs/{run_id}/cancel",
    } <= paths


# ---------------------------------------------------------------------------
# Chat eval through the coordinator tool loop.
# ---------------------------------------------------------------------------


def _chat_turn(person: str, text: str) -> Turn:
    turn = Turn(text=text, assistant_id="biflok")
    turn._principal = Principal(person, "verified", "console_user", (), "adult")
    return turn


def _tool_call_response(name: str, arguments: dict) -> dict:
    return {"choices": [{"message": {"content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}, "finish_reason": "tool_calls"}]}


def _text_response(content: str) -> dict:
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


class TeamChatModel:
    def __init__(self, arguments: dict, reply: str) -> None:
        self.arguments = arguments
        self.reply = reply
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "model.test"
        body = json.loads(request.content)
        self.requests.append(body)
        tool_messages = [item for item in body["messages"] if item.get("role") == "tool"]
        if not tool_messages:
            return httpx.Response(200, json=_tool_call_response("team.start", self.arguments))
        return httpx.Response(200, json=_text_response(self.reply))


@requires_database
@pytest.mark.parametrize("case_id", ["team-debate-da", "team-debate-en"])
def test_chat_team_request_calls_team_start_and_creates_run(team_db, case_id):
    async def scenario():
        engine = team_db
        await seed_bees(engine)
        await seed_agents(engine)
        admin = await make_person(engine)
        username = f"chat-team-{uuid.uuid4().hex[:8]}"
        async with engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO local_users (username, password_hash, role) VALUES (:u, 'x', 'admin')"
            ), {"u": username})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:p, 'console_user', :u, 'verified')
            """), {"p": admin, "u": username})
        case = next(item for item in json.loads(CASES_FILE.read_text()) if item["id"] == case_id)
        model = TeamChatModel(
            case["expected_tool_call"]["arguments"], "The team is on it.",
        )
        app = create_app()
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(model), base_url="http://model.test/v1",
        )
        app.state.db = engine
        app.state.client = client
        app.state.settings = Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tools_enabled=True,
            tool_selection="keywords",
            tool_rounds=6,
        )
        app.state.bridge = BridgeCache()
        app.state.approvals = Approvals(b"fixture-key")
        app.state.secret_box = SecretBox(None)
        app.state.configured_tools = []
        app.state.tool_confirmations = {}

        async def fake_run(state_arg, team_run_id):
            await teams.update_team_run(engine, int(team_run_id), {"status": "done"})
            return await teams.get_team_run(engine, int(team_run_id))

        try:
            with patch("biflok.conversation.direct_reply", AsyncMock(return_value=None)), \
                    patch.object(team_runner, "run_team", side_effect=fake_run):
                reply, trace_id = await run_turn(
                    _chat_turn(admin, case["utterance"]),
                    SimpleNamespace(app=app), "console",
                )
            tasks = getattr(app.state, "team_tasks", set())
            if tasks:
                await asyncio.gather(*list(tasks))
        finally:
            await client.aclose()

        assert trace_id
        assert reply.text == "The team is on it."
        assert model.requests
        offered = {
            tool["function"]["name"] for tool in model.requests[0].get("tools", [])
        }
        assert "team.start" in offered
        user_text = "\n".join(
            str(message.get("content") or "") for message in model.requests[0]["messages"]
            if message.get("role") == "user"
        )
        assert "team.start" in user_text and "research-debate" in user_text
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id, team_id, person_key, question, thread_id, status
                FROM team_runs ORDER BY id DESC LIMIT 1
            """))).mappings().one()
            thread = (await connection.execute(text("""
                SELECT topic, visibility, person_key, created_by_kind, created_by_ref
                FROM board_threads WHERE id = :id
            """), {"id": row["thread_id"]})).mappings().one()
        assert row["team_id"] == "research-debate"
        assert row["person_key"] == admin
        assert row["question"] == case["expected_tool_call"]["arguments"]["question"]
        assert thread["visibility"] == "person" and thread["person_key"] == admin
        assert thread["created_by_kind"] == "team"
        assert thread["created_by_ref"] == "research-debate"

    run(scenario())
