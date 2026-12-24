"""UP-41 write verbs and guardrails on the Hive action layer.

Every guardrail in ``upgrade-plan/05-guardrails.md`` named in the ticket has a test here:
G1, G2, G5, G6, G7, G9, G10, G11 and G12, plus the worked example from
``upgrade-plan/03-agent-self-editing.md``. Database tests create a disposable
PostgreSQL database offered by ``tools/fresh_install_db.py``; nothing touches the live
database, Home Assistant, Matrix or notification channels.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
import uuid
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.hive import actions, prompts, revisions, runner
from biflok.hive.context import CallContext
from biflok.hive.revisions import Author
from biflok.schedules import ScheduleStore, expand_due
from biflok.tools.registry import Registry, Tool, ToolArguments, ToolOutput

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t41_guardrails_[0-9a-f]{12}")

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
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_t41_guardrails_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def hive_db(database):
    """A clean Hive settings and schedule slate for one test."""
    async def reset():
        async with database.begin() as connection:
            await connection.execute(text(
                "UPDATE automations SET status = 'paused' WHERE status IN ('active', 'needs_you')"
            ))
            await connection.execute(text("DELETE FROM settings WHERE key = 'hive'"))
            await connection.execute(text("DELETE FROM settings_revisions WHERE section = 'hive'"))
        prompts.invalidate()
    run(reset())
    yield database
    run(reset())


# ---------------------------------------------------------------------------
# Synthetic fixtures.
# ---------------------------------------------------------------------------


class ReadArguments(ToolArguments):
    query: str


class WriteArguments(ToolArguments):
    value: str


async def _tool_handler(arguments):
    return ToolOutput({"ok": True})


def fixture_registry() -> Registry:
    return Registry([
        Tool("fixture.read", "Read a synthetic fixture", ReadArguments, _tool_handler, "read"),
        Tool("fixture.write", "Write a synthetic fixture", WriteArguments, _tool_handler, "write",
             target_field="value"),
    ])


async def make_person(engine, *, kind: str = "adult", rules: dict | None = None) -> str:
    key = f"person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind)
            VALUES (:key, 'Guardrail fixture', :kind)
        """), {"key": key, "kind": kind})
        if rules is not None:
            await connection.execute(text("""
                INSERT INTO person_permissions (person_key, rules)
                VALUES (:key, CAST(:rules AS jsonb))
            """), {"key": key, "rules": __import__("json").dumps(rules)})
    return key


async def make_bee(
    engine, *,
    tool_grants: list[str],
    owner_person: str | None = None,
    prompt: str = "You are a synthetic test bee.",
    bee_id: str | None = None,
    enabled: bool = True,
) -> str:
    bee_id = bee_id or f"bee-{uuid4().hex[:10]}"
    body = {
        "id": bee_id, "name": f"Bee {bee_id}", "role": "custom", "mascot": "bee",
        "accent": "honey", "description": "Synthetic guardrail bee.", "skills": [],
        "prompt": prompt, "model_role": "primary", "tool_grants": list(tool_grants),
        "budget": {"max_seconds": 60, "max_output_tokens": 4096, "max_tool_calls": 6},
        "colony_role": None, "owner_person": owner_person, "enabled": enabled,
        "seeded_from": None,
    }
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, colony_role, owner_person, enabled,
                seeded_from, rev)
            VALUES (:id, :name, :role, :mascot, :accent, :description, :skills, :prompt,
                :model_role, :tool_grants, CAST(:budget AS jsonb), :colony_role,
                :owner_person, :enabled, :seeded_from, 1)
        """), {
            **body,
            "skills": [],
            "tool_grants": list(tool_grants),
            "budget": __import__("json").dumps(body["budget"]),
        })
    from biflok.hive import revisions
    await revisions.save(
        engine, "bee", bee_id, {**body, "rev": 1}, 0,
        Author("system", "fixture"), "migration", reason="Seed fixture bee", op="seed",
    )
    return bee_id


def automation_definition(person_key: str, **overrides) -> dict:
    data = {
        "slug": f"auto-{uuid4().hex[:10]}",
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
    data.update(overrides)
    return data


def admin_context(engine, person_key: str, *, tool_registry=None, **kwargs) -> CallContext:
    return CallContext.for_person(
        person_key, is_admin=True, via="console", engine=engine,
        tool_registry=tool_registry, **kwargs,
    )


def person_context(engine, person_key: str, *, tool_registry=None, **kwargs) -> CallContext:
    return CallContext.for_person(
        person_key, is_admin=False, via="console", engine=engine,
        tool_registry=tool_registry, **kwargs,
    )


async def create_automation_via_action(engine, person_key: str, definition: dict,
                                       *, tool_registry=None) -> dict:
    return await actions.call(
        "hive.automation.create",
        {"definition": definition, "reason": "Create fixture automation"},
        admin_context(engine, person_key, tool_registry=tool_registry),
    )


async def insert_automation_row(
    engine, *, person_key: str, slug: str, bee_id: str = "scout",
    created_by_run: int | None = None, status: str = "active",
    trigger: dict | None = None, title: str = "Synthetic automation",
    kind: str = "custom",
) -> int:
    trigger = trigger or {"type": "manual"}
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, delivery, status, created_by_run, rev
            ) VALUES (
                :slug, :person_key, :title, :kind, :bee_id, 'Synthetic instruction.',
                ARRAY[]::text[], CAST(:trigger AS jsonb), 'change',
                CAST('{"mode": "notify", "channels": null, "quiet_hours": true}' AS jsonb),
                :status, :created_by_run, 1
            ) RETURNING id
        """), {
            "slug": slug, "person_key": person_key, "title": title, "kind": kind,
            "bee_id": bee_id, "trigger": __import__("json").dumps(trigger),
            "status": status, "created_by_run": created_by_run,
        }))


async def insert_run_row(engine, *, automation_id: int, bee_id: str) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automation_runs (
                automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                started_at, finished_at, outcome
            ) VALUES (:automation, 1, :bee, 1, 'manual', now(), now(), 'cancelled')
            RETURNING id
        """), {"automation": automation_id, "bee": bee_id}))


async def insert_turn_row(engine) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO turns (turn_id, source, outcome, duration_ms, revision, spans)
            VALUES (CAST(:turn_id AS uuid), 'chat', 'ok', 1.0, 1, '[]'::jsonb)
            RETURNING id
        """), {"turn_id": str(uuid4())}))


async def save_settings(engine, **values) -> None:
    await runner.save_hive_settings(engine, "fixture-admin", runner.HiveSettings(**values))


# ---------------------------------------------------------------------------
# G1: no guardrail verbs; protected settings unavailable.
# ---------------------------------------------------------------------------


def test_g1_no_guardrail_verbs_and_protected_settings_unavailable():
    expected_write_verbs = {
        "hive.automation.create", "hive.automation.update", "hive.automation.dry_run",
        "hive.automation.run_now", "hive.automation.pause", "hive.automation.resume",
        "hive.automation.revert", "hive.automation.delete",
        "hive.bee.create", "hive.bee.update", "hive.bee.revert",
        "hive.prompt.set", "hive.prompt.reset",
        "hive.pack.update", "pet.create", "pet.update",
    }
    assert expected_write_verbs <= {
        action.name for action in actions.list_actions() if action.access == "write"
    }
    for name in actions.ACTIONS:
        lowered = name.lower()
        assert not any(part in lowered for part in actions.FORBIDDEN_ACTION_PARTS)
        assert not any(part in lowered for part in (
            "pause_all", "blocklist", "device", "permission", "channel", "budget_global",
            "model_endpoint", "local_user", "settings",
        ))
        assert name.startswith((
            "hive.overview", "hive.automation.", "hive.bee.", "hive.prompt.",
            "hive.run.", "hive.digest.list", "hive.tools.catalog", "hive.pack.", "hive.role.",
            "probe.test", "probe.kinds", "board.", "research.", "pet.", "team.",
            "mailtriage.", "hive.health.",
        ))
    context = CallContext.for_person("fixture-admin", is_admin=True)
    for protected in (
        "hive.settings.set", "hive.pause_all", "hive.blocklist.update",
        "hive.person_permissions.set", "hive.api_tokens.create",
        "hive.device_control.set", "hive.notification_channels.set",
        "hive.model_endpoints.set", "hive.global_budget.set", "hive.local_users.create",
    ):
        with pytest.raises(actions.ActionError) as error:
            run(actions.call(protected, {}, context))
        assert error.value.code == "unknown_action"


# ---------------------------------------------------------------------------
# G2: grant validation follows the owner's permissions and the bee's grants.
# ---------------------------------------------------------------------------


@requires_database
def test_g2_tool_grants_checked_against_person_permissions_and_bee_grants(hive_db):
    async def scenario():
        engine = hive_db
        registry = fixture_registry()
        restricted = await make_person(
            engine, rules={
                "verified": {"memory": False, "schedule": True, "device_writes": False},
                "recognized": {"memory": False, "schedule": True, "device_writes": False},
            },
        )
        admin = await make_person(engine)
        admin_ctx = admin_context(engine, admin, tool_registry=registry)

        # A bee owned by the person may not be granted a tool the person cannot use.
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.create", {
                "id": f"owned-{uuid4().hex[:8]}", "name": "Owned Bee", "role": "custom",
                "description": "Owned synthetic bee.", "owner_person": restricted,
                "tool_grants": ["fixture.write"], "reason": "Grant too much",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "not permitted" in error.value.message

        # A person without device writes may not be given a write tool on an automation.
        bee_id = await make_bee(engine, tool_grants=["fixture.read", "fixture.write",
                                                     "web_search", "web.fetch"])
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(
                    restricted, slug=f"g2-{uuid4().hex[:8]}", bee_id=bee_id,
                    tools=["fixture.write"],
                ),
                "reason": "Grant a tool the person lacks",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "not permitted" in error.value.message

        # A tool outside the bee's grants is rejected as well.
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(
                    admin, slug=f"g2-{uuid4().hex[:8]}", tools=["fixture.write"],
                ),
                "reason": "Grant a tool the bee lacks",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "not granted to bee" in error.value.message

    run(scenario())


# ---------------------------------------------------------------------------
# G5: write caps, console person exception, daily cap.
# ---------------------------------------------------------------------------


@requires_database
def test_g5_write_caps_per_turn_and_day_and_console_person_exception(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        owner = await make_person(engine)
        coordinator = await make_bee(engine, tool_grants=["hive.write", "hive.*"])
        created = await create_automation_via_action(engine, owner, automation_definition(owner))
        automation_id = created["id"]

        # Per-turn/run cap: default 5 definition writes by an author bee.
        settings = await runner.get_hive_settings(engine)
        assert (settings.write_cap_per_run, settings.write_cap_per_day) == (5, 50)
        bee_ctx = CallContext.for_bee(coordinator, admin, is_admin=True, via="chat", engine=engine)
        base_rev = 1
        for index in range(5):
            result = await actions.call("hive.automation.update", {
                "id": automation_id, "base_rev": base_rev,
                "patch": {"title": f"Daily auto-search {index}"},
                "reason": "Iterate the synthetic task",
            }, bee_ctx)
            assert result["rev"] == base_rev + 1
            base_rev = result["rev"]
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": automation_id, "base_rev": base_rev,
                "patch": {"title": "One too many"},
                "reason": "Iterate past the cap",
            }, bee_ctx)
        assert error.value.code == "write_cap"
        assert "ask the person" in error.value.message.lower()

        # Console person edits skip only the per-run cap: six in one day succeed.
        console_ctx = admin_context(engine, admin)
        created2 = await actions.call("hive.automation.create", {
            "definition": automation_definition(owner), "reason": "Console create",
        }, console_ctx)
        rev = created2["rev"]
        for index in range(6):
            updated = await actions.call("hive.automation.update", {
                "id": created2["id"], "base_rev": rev,
                "patch": {"title": f"Console edit {index}"}, "reason": "Console edit",
            }, console_ctx)
            rev = updated["rev"]
        assert rev == 7

        # The daily cap still applies to a console person as well as bees.
        await save_settings(engine, write_cap_per_day=2, write_cap_per_run=100)
        daily_admin = await make_person(engine)
        daily_console = admin_context(engine, daily_admin)
        for _ in range(2):
            updated = await actions.call("hive.automation.update", {
                "id": created2["id"], "base_rev": rev,
                "patch": {"title": "Daily allowance"}, "reason": "Console edit",
            }, daily_console)
            rev = updated["rev"]
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": created2["id"], "base_rev": rev,
                "patch": {"title": "Over daily"}, "reason": "Console edit",
            }, daily_console)
        assert error.value.code == "write_cap"
        assert "Today's limit" in error.value.message

        # A bee is stopped at 50 writes a day even when the per-run cap is raised.
        await save_settings(engine, write_cap_per_day=50, write_cap_per_run=100)
        daily_bee = await make_bee(engine, tool_grants=["hive.write", "hive.*"])
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                SELECT 'automation', :ref, gs, '{}'::jsonb, 'update', 'bee', :bee, 'chat',
                       'Seed daily cap fixture'
                FROM generate_series(1, 50) AS gs
                ON CONFLICT (kind, ref, rev) DO NOTHING
            """), {"ref": f"cap-{uuid4().hex[:8]}", "bee": daily_bee})
        daily_ctx = CallContext.for_bee(daily_bee, admin, is_admin=True, via="chat", engine=engine)
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": automation_id, "base_rev": base_rev,
                "patch": {"title": "Over daily bee cap"},
                "reason": "Over the daily cap",
            }, daily_ctx)
        assert error.value.code == "write_cap"
        assert "50" in error.value.message

    run(scenario())


# ---------------------------------------------------------------------------
# G6: no self-amplification, lineage depth, protected digest.
# ---------------------------------------------------------------------------


@requires_database
def test_g6_no_self_amplification_lineage_and_protected_digest(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        owner = await make_person(engine)
        coordinator = await make_bee(engine, tool_grants=["hive.write", "hive.*"])
        worker = await make_bee(engine, tool_grants=["web_search", "web.fetch"])

        # A run or bee without hive.write may not create or edit automations.
        no_write_bee = CallContext.for_bee(worker, admin, is_admin=True, via="chat", engine=engine)
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(admin), "reason": "Try create",
            }, no_write_bee)
        assert error.value.code == "forbidden"
        assert "hive.write" in error.value.message

        parent_id = await insert_automation_row(
            engine, person_key=owner, slug=f"parent-{uuid4().hex[:8]}", bee_id=coordinator,
        )
        run_id = await insert_run_row(engine, automation_id=parent_id, bee_id=coordinator)
        run_ctx = CallContext(
            person_key=admin, is_admin=True, via="chat", author_kind="run",
            author_ref=str(run_id), run_id=run_id, engine=engine,
        )
        # A run may not edit the automation it is running.
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": parent_id, "base_rev": 1, "patch": {"title": "Self edit"},
                "reason": "Edit the running automation",
            }, run_ctx)
        assert error.value.code == "forbidden"
        assert "it is running" in error.value.message

        # A bee may not edit its own definition.
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.update", {
                "id": coordinator, "base_rev": 1, "patch": {"name": "Renamed"},
                "reason": "Edit its own bee",
            }, CallContext.for_bee(coordinator, admin, is_admin=True, via="chat", engine=engine))
        assert error.value.code == "forbidden"
        assert "own definition" in error.value.message

        # Creating from a run records created_by_run; that automation cannot create more.
        created = await actions.call("hive.automation.create", {
            "definition": automation_definition(owner), "reason": "Created by a run",
        }, run_ctx)
        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT created_by_run FROM automations WHERE id = :id"
            ), {"id": created["id"]})).mappings().one()
        assert row["created_by_run"] == run_id

        child_run = await insert_run_row(
            engine, automation_id=created["id"], bee_id=coordinator,
        )
        child_ctx = CallContext(
            person_key=admin, is_admin=True, via="chat", author_kind="run",
            author_ref=str(child_run), run_id=child_run, engine=engine,
        )
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(owner), "reason": "Second generation",
            }, child_ctx)
        assert error.value.code == "forbidden"
        assert "further automations" in error.value.message

        # The seeded daily what-changed digest is protected from agent self-edits.
        digest_id = await insert_automation_row(
            engine, person_key=owner, slug="daily-what-changed",
            bee_id="sentinel", title="Daily what changed", kind="digest",
            trigger={"type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=18;BYMINUTE=0",
                     "timezone": "Europe/Copenhagen"},
        )
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": digest_id, "base_rev": 1, "patch": {"title": "Changed"},
                "reason": "Agent tries to edit the digest",
            }, CallContext.for_bee(coordinator, admin, is_admin=True, via="chat", engine=engine))
        assert error.value.code == "forbidden"
        assert "protected" in error.value.message

    run(scenario())


# ---------------------------------------------------------------------------
# G7: schedule floors and daily limits (schema + admin-editable settings).
# ---------------------------------------------------------------------------


@requires_database
def test_g7_schedule_floors_daily_limits_and_admin_settings(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        owner = await make_person(engine)
        ctx = admin_context(engine, admin)

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(owner, trigger={
                    "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=1",
                    "timezone": "UTC",
                }),
                "reason": "Too frequent",
            }, ctx)
        assert error.value.code == "invalid"
        assert "5 minutes" in error.value.message

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(owner, trigger={
                    "type": "schedule", "rrule": "FREQ=MINUTELY;INTERVAL=5",
                    "timezone": "UTC",
                }),
                "reason": "Above the daily cap",
            }, ctx)
        assert error.value.code == "invalid"
        assert "96" in error.value.message

        # The daily cap is admin-editable: lowering it below 24/day rejects an hourly task.
        await save_settings(engine, max_runs_per_day=2, max_hive_runs_per_day=500)
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(owner, trigger={
                    "type": "schedule", "rrule": "FREQ=HOURLY",
                    "timezone": "UTC",
                }),
                "reason": "Admin lowered the per-automation cap",
            }, ctx)
        assert error.value.code == "invalid"
        assert "at most 2 times per day" in error.value.message

        await save_settings(engine, max_runs_per_day=96, max_hive_runs_per_day=1)
        await actions.call("hive.automation.create", {
            "definition": automation_definition(owner), "reason": "First daily task",
        }, ctx)
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(owner), "reason": "Second daily task",
            }, ctx)
        assert error.value.code == "invalid"
        assert "at most 1 scheduled runs per day" in error.value.message

    run(scenario())


# ---------------------------------------------------------------------------
# G9: secret-looking strings rejected in the action layer too.
# ---------------------------------------------------------------------------


@requires_database
def test_g9_secret_looking_strings_rejected_without_echo(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        admin_ctx = admin_context(engine, admin)
        secret = "sk-" + "z" * 24

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(admin, instruction=f"Use {secret}"),
                "reason": "Secret in instruction",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "secret" in error.value.message.lower()
        assert secret not in error.value.message

        created = await create_automation_via_action(engine, admin, automation_definition(admin))
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": created["id"], "base_rev": created["rev"],
                "patch": {"instruction": f"Use {secret}"},
                "reason": "Secret in patch",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "secret" in error.value.message.lower()
        assert secret not in error.value.message

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.create", {
                "id": f"secret-bee-{uuid4().hex[:6]}", "name": "Secret Bee",
                "role": "custom", "description": "Synthetic.", "prompt": f"Key {secret}",
                "reason": "Secret in bee prompt",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "secret" in error.value.message.lower()
        assert secret not in error.value.message

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.prompt.set", {
                "key": "agent_runs.system", "body": f"Key {secret}",
                "base_rev": 0, "reason": "Secret in prompt",
            }, admin_ctx)
        assert error.value.code == "invalid"
        assert "secret" in error.value.message.lower()
        assert secret not in error.value.message

    run(scenario())


# ---------------------------------------------------------------------------
# G10: kill switches: Pause all unavailable; pause/resume work; admin scope.
# ---------------------------------------------------------------------------


@requires_database
def test_g10_kill_switches_pause_resume_and_pause_all_unavailable(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        owner = await make_person(engine)
        owner_ctx = person_context(engine, owner)
        admin_ctx = admin_context(engine, admin)

        created = await actions.call("hive.automation.create", {
            "definition": automation_definition(owner), "reason": "Create for pause test",
        }, owner_ctx)
        paused = await actions.call("hive.automation.pause", {
            "id": created["id"], "reason": "Pause it",
        }, owner_ctx)
        assert paused["status"] == "paused" and paused["op"] == "pause"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.run_now", {
                "id": created["id"], "reason": "Try run while paused",
            }, owner_ctx)
        assert error.value.code == "not_active"
        resumed = await actions.call("hive.automation.resume", {
            "id": created["id"], "reason": "Resume it",
        }, owner_ctx)
        assert resumed["status"] == "active" and resumed["op"] == "resume"

        # Pause all lives only in admin settings, not behind any hive verb.
        await save_settings(engine, paused=True)
        overview = await actions.call("hive.overview", {}, admin_ctx)
        assert overview["paused"] is True
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.pause_all", {"paused": False}, admin_ctx)
        assert error.value.code == "unknown_action"
        for name in actions.ACTIONS:
            assert "pause_all" not in name and "paused" not in name

        # Bee enabled remains an admin attribute; non-admins cannot toggle it.
        bee_id = await make_bee(engine, tool_grants=["web_search"])
        owner_bee_ctx = person_context(engine, owner)
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.update", {
                "id": bee_id, "base_rev": 1, "patch": {"enabled": False},
                "reason": "Non-admin disable",
            }, owner_bee_ctx)
        assert error.value.code == "forbidden"
        disabled = await actions.call("hive.bee.update", {
            "id": bee_id, "base_rev": 1, "patch": {"enabled": False},
            "reason": "Admin disable",
        }, admin_ctx)
        assert disabled["rev"] == 2

    run(scenario())


@requires_database
def test_list_hides_soft_deleted_unless_requested(hive_db):
    async def scenario():
        engine = hive_db
        owner = await make_person(engine)
        ctx = admin_context(engine, owner)
        created = await create_automation_via_action(engine, owner, automation_definition(owner))
        active = await actions.call("hive.automation.list", {"owner": owner}, ctx)
        assert any(item["id"] == created["id"] for item in active["automations"])

        deleted = await actions.call("hive.automation.delete", {
            "id": created["id"], "reason": "Soft delete listing fixture",
        }, ctx)
        assert deleted["status"] == "done"

        default_list = await actions.call("hive.automation.list", {"owner": owner}, ctx)
        assert all(item["id"] != created["id"] for item in default_list["automations"])
        included = await actions.call("hive.automation.list", {
            "owner": owner, "include_done": True,
        }, ctx)
        assert any(item["id"] == created["id"] for item in included["automations"])
        explicit = await actions.call("hive.automation.list", {
            "owner": owner, "status": "done",
        }, ctx)
        assert any(item["id"] == created["id"] for item in explicit["automations"])
        other_status = await actions.call("hive.automation.list", {
            "owner": owner, "status": "active",
        }, ctx)
        assert all(item["id"] != created["id"] and item["status"] == "active"
                   for item in other_status["automations"])
        fetched = await actions.call("hive.automation.get", {"ref": str(created["id"])}, ctx)
        assert fetched is not None and fetched["id"] == created["id"] and fetched["status"] == "done"

    run(scenario())


# ---------------------------------------------------------------------------
# G11: attribution, soft deletes, revertable writes.
# ---------------------------------------------------------------------------


@requires_database
def test_g11_every_write_attributed_soft_delete_and_revert(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        owner = await make_person(engine)
        coordinator = await make_bee(engine, tool_grants=["hive.write", "hive.*"])
        created = await create_automation_via_action(engine, owner, automation_definition(owner))
        turn_id = await insert_turn_row(engine)
        bee_ctx = CallContext.for_bee(
            coordinator, admin, is_admin=True, via="chat", turn_id=turn_id, engine=engine,
        )
        updated = await actions.call("hive.automation.update", {
            "id": created["id"], "base_rev": 1,
            "patch": {"instruction": "Check the synthetic page only."},
            "reason": "Owner asked for a narrower check",
        }, bee_ctx)
        assert updated["rev"] == 2
        history = await actions.call(
            "hive.automation.history", {"ref": str(created["id"])},
            admin_context(engine, admin),
        )
        latest = history["revisions"][0]
        assert latest["rev"] == 2 and latest["op"] == "update"
        assert latest["author_kind"] == "bee" and latest["author_ref"] == coordinator
        assert latest["via"] == "chat" and latest["reason"] == "Owner asked for a narrower check"
        assert latest["turn_id"] == turn_id
        assert latest["diff"]["changed_fields"] == ["instruction"]
        assert "synthetic page" in latest["diff"]["text"]

        deleted = await actions.call("hive.automation.delete", {
            "id": created["id"], "reason": "Soft delete for test",
        }, bee_ctx)
        assert deleted["op"] == "delete" and deleted["status"] == "done"
        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT status FROM automations WHERE id = :id"
            ), {"id": created["id"]})).mappings().one()
        assert row["status"] == "done"

        reverted = await actions.call("hive.automation.revert", {
            "id": created["id"], "to_rev": 1, "base_rev": deleted["rev"],
            "reason": "Undo the synthetic change",
        }, bee_ctx)
        assert reverted["rev"] == deleted["rev"] + 1 and reverted["op"] == "revert"
        assert reverted["status"] == "active"
        history = await actions.call(
            "hive.automation.history", {"ref": str(created["id"])},
            admin_context(engine, admin),
        )
        newest = history["revisions"][0]
        assert newest["op"] == "revert" and newest["reverted_from"] == 1
        assert newest["author_kind"] == "bee" and newest["reason"] == "Undo the synthetic change"

        # Missing reason for a non-person author is rejected before any revision is written.
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": created["id"], "base_rev": reverted["rev"],
                "patch": {"title": "No reason"},
            }, bee_ctx)
        assert error.value.code == "invalid"

    run(scenario())


# ---------------------------------------------------------------------------
# G12: webhook runs read-only unless the owner is an admin with explicit writes.
# ---------------------------------------------------------------------------


@requires_database
def test_g12_webhook_runs_read_only_unless_owner_admin_lists_write_tools(hive_db):
    async def scenario():
        engine = hive_db
        registry = fixture_registry()
        admin_owner = await make_person(engine)
        plain_owner = await make_person(engine)
        bee_id = await make_bee(engine, tool_grants=["fixture.read", "fixture.write"])
        definition = {
            "slug": f"hook-{uuid4().hex[:8]}",
            "person_key": plain_owner,
            "title": "Webhook task",
            "kind": "custom",
            "bee_id": bee_id,
            "instruction": "Read the fixture and maybe write it.",
            "tools": ["fixture.read", "fixture.write"],
            "trigger": {"type": "webhook", "secret_ref": "hook_secret_ref"},
            "condition": "always",
            "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
        }
        plain_ctx = person_context(engine, plain_owner, tool_registry=registry)
        created = await actions.call("hive.automation.create", {
            "definition": definition, "reason": "Create webhook task",
        }, plain_ctx)
        dry = await actions.call("hive.automation.dry_run", {
            "id": created["id"], "reason": "Check webhook tools",
        }, plain_ctx)
        assert dry["tools"] == ["fixture.read"]
        assert dry["webhook_read_only"] is True
        assert dry["next_runs"] == []
        assert "untrusted evidence" in dry["prompt"].casefold()

        admin_ctx = admin_context(engine, admin_owner, tool_registry=registry)
        admin_definition = {**definition, "slug": f"hook-{uuid4().hex[:8]}",
                            "person_key": admin_owner}
        admin_created = await actions.call("hive.automation.create", {
            "definition": admin_definition, "reason": "Create admin webhook task",
        }, admin_ctx)
        dry_admin = await actions.call("hive.automation.dry_run", {
            "id": admin_created["id"], "reason": "Check admin webhook tools",
        }, admin_ctx)
        assert dry_admin["tools"] == ["fixture.read", "fixture.write"]
        assert dry_admin["webhook_read_only"] is False

    run(scenario())


# ---------------------------------------------------------------------------
# Worked example: rev 4 -> dry_run -> rev 5 -> diff -> revert rev 6 == rev 4.
# ---------------------------------------------------------------------------


@requires_database
def test_worked_example_bilbasen_update_diff_and_revert(hive_db):
    async def scenario():
        engine = hive_db
        owner = await make_person(engine)
        ctx = CallContext.for_person(
            owner, is_admin=True, via="chat", author_kind="person", engine=engine,
        )
        definition = automation_definition(owner, slug=f"daily-{uuid4().hex[:8]}")
        created = await actions.call("hive.automation.create", {
            "definition": definition, "reason": "Seed worked example",
        }, ctx)
        automation_id = created["id"]
        # Advance to revision 4 so the worked example starts from the documented state.
        rev = created["rev"]
        for index in range(3):
            updated = await actions.call("hive.automation.update", {
                "id": automation_id, "base_rev": rev,
                "patch": {"title": f"Daily auto-search {index + 2}"},
                "reason": "Seed revision history",
            }, ctx)
            rev = updated["rev"]
        assert rev == 4

        new_instruction = (
            "Also search bilbasen.dk for a new car and only report listings under "
            "150 000 kr."
        )
        dry = await actions.call("hive.automation.dry_run", {
            "id": automation_id,
            "patch": {"instruction": new_instruction, "condition": "change"},
            "reason": "Owner asked to add Bilbasen and a 150k price cap",
        }, ctx)
        assert dry["ok"] is True
        assert "bilbasen.dk" in dry["prompt"].lower()
        assert dry["tools"] == ["web_search", "web.fetch"]
        assert len(dry["next_runs"]) == 3
        assert dry["next_runs"] == sorted(dry["next_runs"])
        parsed = [datetime.fromisoformat(value) for value in dry["next_runs"]]
        assert all(moment.tzinfo is not None and moment.hour == 8 for moment in parsed)

        updated = await actions.call("hive.automation.update", {
            "id": automation_id, "base_rev": 4,
            "patch": {"instruction": new_instruction, "condition": "change"},
            "reason": "Owner asked to add Bilbasen and a 150k price cap",
        }, ctx)
        assert updated["rev"] == 5
        history = await actions.call(
            "hive.automation.history", {"ref": str(automation_id)}, ctx,
        )
        rev5 = next(item for item in history["revisions"] if item["rev"] == 5)
        assert rev5["op"] == "update"
        assert rev5["reason"] == "Owner asked to add Bilbasen and a 150k price cap"
        assert rev5["author_kind"] == "person" and rev5["author_ref"] == owner
        assert rev5["via"] == "chat"
        assert "instruction" in rev5["diff"]["changed_fields"]
        assert "bilbasen.dk" in rev5["diff"]["text"]
        rev4_body = next(
            item for item in history["revisions"] if item["rev"] == 4
        )["body"]

        reverted = await actions.call("hive.automation.revert", {
            "id": automation_id, "to_rev": 4, "base_rev": 5,
            "reason": "Undo the Bilbasen change",
        }, ctx)
        assert reverted["rev"] == 6 and reverted["op"] == "revert"
        history = await actions.call(
            "hive.automation.history", {"ref": str(automation_id)}, ctx,
        )
        rev6 = next(item for item in history["revisions"] if item["rev"] == 6)
        assert rev6["body"] == rev4_body
        assert rev6["op"] == "revert" and rev6["reverted_from"] == 4

    run(scenario())


# ---------------------------------------------------------------------------
# Additional action contracts: conflict payload, scope, run_now, bee CRUD,
# dry_run execute_once.
# ---------------------------------------------------------------------------


@requires_database
def test_automation_update_base_rev_conflict_returns_payload(hive_db):
    async def scenario():
        engine = hive_db
        owner = await make_person(engine)
        ctx = person_context(engine, owner)
        created = await create_automation_via_action(engine, owner, automation_definition(owner))
        first = await actions.call("hive.automation.update", {
            "id": created["id"], "base_rev": 1, "patch": {"title": "First edit"},
            "reason": "Edit once",
        }, ctx)
        assert first["rev"] == 2
        conflict = await actions.call("hive.automation.update", {
            "id": created["id"], "base_rev": 1, "patch": {"title": "Stale edit"},
            "reason": "Stale edit",
        }, ctx)
        assert conflict["conflict"] is True and conflict["rev"] == 2
        assert conflict["updated_by"]["author_kind"] == "person"
        assert conflict["updated_by"]["author_ref"] == owner

    run(scenario())


@requires_database
def test_scope_non_admin_cannot_edit_others_or_household_and_admin_can(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        alice = await make_person(engine)
        bob = await make_person(engine)
        alice_ctx = person_context(engine, alice)
        bob_ctx = person_context(engine, bob)
        admin_ctx = admin_context(engine, admin)
        created = await create_automation_via_action(engine, alice, automation_definition(alice))

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": created["id"], "base_rev": 1, "patch": {"title": "Bob edit"},
                "reason": "Bob edit",
            }, bob_ctx)
        assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.create", {
                "definition": automation_definition(alice), "reason": "For Alice",
            }, bob_ctx)
        assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.bee.update", {
                "id": "scout", "base_rev": 1, "patch": {"name": "Bob Bee"},
                "reason": "Bob edits a household bee",
            }, bob_ctx)
        assert error.value.code == "forbidden"
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.prompt.set", {
                "key": "agent_runs.system", "body": "Bob prompt", "base_rev": 0,
                "reason": "Bob edits a prompt",
            }, bob_ctx)
        assert error.value.code == "forbidden"

        admin_edit = await actions.call("hive.automation.update", {
            "id": created["id"], "base_rev": 1, "patch": {"title": "Admin edit"},
            "reason": "Admin edit",
        }, admin_ctx)
        assert admin_edit["rev"] == 2
        prompt = await actions.call("hive.prompt.set", {
            "key": "agent_runs.system", "body": "Admin prompt", "base_rev": 0,
            "reason": "Admin prompt test",
        }, admin_ctx)
        assert prompt["rev"] == 1
        reset = await actions.call("hive.prompt.reset", {
            "key": "agent_runs.system", "base_rev": 1, "reason": "Restore default",
        }, admin_ctx)
        assert reset["op"] == "delete" and reset["rev"] == 2

    run(scenario())


@requires_database
def test_bee_create_update_revert_write_rows_and_revisions(hive_db):
    async def scenario():
        engine = hive_db
        admin = await make_person(engine)
        owner = await make_person(engine)
        ctx = admin_context(engine, admin)
        bee_id = f"custom-{uuid4().hex[:8]}"
        created = await actions.call("hive.bee.create", {
            "id": bee_id, "name": "Custom Bee", "role": "custom",
            "description": "A synthetic custom bee.", "owner_person": owner,
            "tool_grants": ["web_search"], "prompt": "Search carefully.",
            "reason": "Create a custom synthetic bee",
        }, ctx)
        assert created["rev"] == 1 and created["op"] == "create"
        detail = await actions.call("hive.bee.get", {"id": bee_id}, ctx)
        assert detail["name"] == "Custom Bee" and detail["owner_person"] == owner

        updated = await actions.call("hive.bee.update", {
            "id": bee_id, "base_rev": 1, "patch": {"prompt": "Search very carefully."},
            "reason": "Sharpen the synthetic bee prompt",
        }, ctx)
        assert updated["rev"] == 2
        conflict = await actions.call("hive.bee.update", {
            "id": bee_id, "base_rev": 1, "patch": {"name": "Stale"},
            "reason": "Stale bee edit",
        }, ctx)
        assert conflict["conflict"] is True and conflict["rev"] == 2

        reverted = await actions.call("hive.bee.revert", {
            "id": bee_id, "to_rev": 1, "base_rev": 2,
            "reason": "Restore the original synthetic bee",
        }, ctx)
        assert reverted["rev"] == 3 and reverted["op"] == "revert"
        detail = await actions.call("hive.bee.get", {"id": bee_id}, ctx)
        assert detail["prompt"] == "Search carefully." and detail["rev"] == 3
        history = await actions.call("hive.bee.history", {"id": bee_id}, ctx)
        assert [item["rev"] for item in history["revisions"]] == [3, 2, 1]
        assert history["revisions"][0]["op"] == "revert"
        assert history["revisions"][0]["reason"] == "Restore the original synthetic bee"

    run(scenario())


@requires_database
def test_dry_run_execute_once_has_no_delivery_and_no_write_tools(hive_db):
    async def scenario():
        engine = hive_db
        registry = fixture_registry()
        admin = await make_person(engine)
        ctx = admin_context(engine, admin, tool_registry=registry)
        bee_id = await make_bee(engine, tool_grants=["fixture.read", "fixture.write"])
        definition = automation_definition(
            admin, bee_id=bee_id, tools=["fixture.read", "fixture.write"],
            trigger={"type": "manual"},
        )
        created = await create_automation_via_action(
            engine, admin, definition, tool_registry=registry,
        )
        seen: list[dict] = []

        async def hook(definition_arg, prompt, tool_ids, context):
            seen.append({"prompt": prompt, "tools": list(tool_ids)})
            return {"summary": "Synthetic dry run", "outcome": "success"}

        dry_ctx = CallContext.for_person(
            admin, is_admin=True, via="console", engine=engine,
            tool_registry=registry,
        )
        dry_ctx.extra["execute_once"] = hook
        dry = await actions.call("hive.automation.dry_run", {
            "id": created["id"], "execute_once": True, "reason": "Preview with execution",
        }, dry_ctx)
        assert dry["execution"]["outcome"] == "success"
        assert dry["execution_tools"] == ["fixture.read"]
        assert seen and seen[0]["tools"] == ["fixture.read"]
        assert dry["next_runs"] == []
        async with engine.connect() as connection:
            runs = await connection.scalar(text(
                "SELECT count(*) FROM automation_runs WHERE automation_id = :id"
            ), {"id": created["id"]})
        assert int(runs or 0) == 0

    run(scenario())


@requires_database
def test_automation_run_now_queues_through_dispatcher_without_blocking(hive_db):
    async def scenario():
        engine = hive_db
        owner = await make_person(engine)
        ctx = person_context(engine, owner)
        created = await create_automation_via_action(engine, owner, automation_definition(owner))

        class StubDispatcher:
            def __init__(self):
                self.calls = []

            def submit_automation(self, automation_id, *, trigger_kind="manual", occurrence=None):
                self.calls.append((automation_id, trigger_kind))

        dispatcher = StubDispatcher()
        ctx.extra["dispatcher"] = dispatcher
        result = await actions.call("hive.automation.run_now", {
            "id": created["id"], "reason": "Run now test",
        }, ctx)
        assert result["queued"] is True and result["via"] == "dispatcher"
        assert dispatcher.calls == [(created["id"], "manual")]
        async with engine.connect() as connection:
            runs = await connection.scalar(text(
                "SELECT count(*) FROM automation_runs WHERE automation_id = :id"
            ), {"id": created["id"]})
        assert int(runs or 0) == 0

    run(scenario())


@requires_database
def test_automation_run_now_schedule_path_runs_manual_on_next_tick(hive_db):
    async def scenario():
        engine = hive_db
        owner = await make_person(engine)
        ctx = person_context(engine, owner)
        created = await create_automation_via_action(engine, owner, automation_definition(owner))

        result = await actions.call("hive.automation.run_now", {
            "id": created["id"], "reason": "Run now through the schedule path",
        }, ctx)
        assert result["queued"] is True and result["via"] == "schedule"
        assert result["trigger_kind"] == "manual"

        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT state FROM automations WHERE id = :id"
            ), {"id": created["id"]})).mappings().one()
        state = row["state"] if isinstance(row["state"], dict) else json.loads(row["state"])
        assert state["pending_trigger"] == "manual"

        # Another state key must survive clearing the one-shot marker.
        async with engine.begin() as connection:
            await connection.execute(text("""
                UPDATE automations
                SET state = state || CAST('{"keep": "still here"}' AS jsonb)
                WHERE id = :id
            """), {"id": created["id"]})

        schedule = await ScheduleStore(engine).get(result["schedule_id"])
        assert schedule is not None

        observed = []
        original = runner.run_automation

        async def spy(state, automation, *, trigger_kind="schedule", occurrence=None):
            observed.append((automation.id, trigger_kind, occurrence))
            return await original(
                state, automation, trigger_kind=trigger_kind, occurrence=occurrence,
            )

        answer = {
            "summary": "No release yet.", "status": "No release yet.",
            "facts": {"release": "none"}, "changed": False, "notify": False, "message": "",
            "structured": True, "outcome": "success", "trace_id": None,
        }

        async def no_model(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            return answer

        dispatcher = runner.RunnerDispatcher(SimpleNamespace(db=engine), concurrency=1)
        try:
            with patch.object(runner, "run_automation", spy), \
                    patch.object(runner, "run_instruction", no_model):
                moment = datetime.fromisoformat(result["next_run_at"]) + timedelta(seconds=1)
                assert await expand_due(engine, moment, dispatch=dispatcher) == 1
                await dispatcher.drain()
        finally:
            await dispatcher.stop()

        assert [(automation_id, kind) for automation_id, kind, _ in observed] == [
            (created["id"], "manual"),
        ]
        async with engine.connect() as connection:
            runs = (await connection.execute(text(
                "SELECT trigger_kind FROM automation_runs WHERE automation_id = :id ORDER BY id"
            ), {"id": created["id"]})).mappings().all()
            final_state = await connection.scalar(text(
                "SELECT state FROM automations WHERE id = :id"
            ), {"id": created["id"]})
        assert [run["trigger_kind"] for run in runs] == ["manual"]
        final_state = (
            final_state if isinstance(final_state, dict) else json.loads(final_state)
        )
        assert "pending_trigger" not in final_state
        assert final_state["keep"] == "still here"

    run(scenario())


# ---------------------------------------------------------------------------
# W2-00e: revision history exposes author_name while keeping author_ref.
# ---------------------------------------------------------------------------


@requires_database
def test_w2_00e_revision_history_resolves_author_names(hive_db):
    async def scenario():
        engine = hive_db
        owner = await make_person(engine)
        async with engine.begin() as connection:
            await connection.execute(text(
                "UPDATE people SET display_name = 'Synthetic Owner' WHERE key = :key"
            ), {"key": owner})
        bee_id = await make_bee(
            engine, tool_grants=["hive.write"], bee_id="fixture-bee-w2-00e",
        )
        async with engine.begin() as connection:
            token_id = int(await connection.scalar(text("""
                INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by)
                VALUES ('Synthetic MCP Token', :hash, 'full', NULL, 'fixture-admin')
                RETURNING id
            """), {"hash": f"synthetic-w2-00e-{uuid4().hex}"}))
            await connection.execute(text("""
                INSERT INTO assistant_profiles (id, name, system_prompt, version)
                VALUES (:id, 'Synthetic Assistant', 'You are synthetic.', 1)
            """), {"id": str(uuid4())})
            profile_id = await connection.scalar(text(
                "SELECT id FROM assistant_profiles WHERE name = 'Synthetic Assistant'"
            ))
            configured_name = await connection.scalar(text(
                "SELECT assistant_name FROM config_revisions ORDER BY id DESC LIMIT 1"
            )) or "Biflok"

        pairs = [
            ("person", owner, "Synthetic Owner"),
            ("bee", bee_id, f"Bee {bee_id}"),
            ("bee", "bob", "Bob"),
            ("bee", "biflok", configured_name),
            ("bee", profile_id, "Synthetic Assistant"),
            ("token", f"token:{token_id}", "Synthetic MCP Token"),
            ("token", "deployment-token", "deployment-token"),
            ("bee", "missing-bee-xyz", "missing-bee-xyz"),
            ("person", "missing-person-xyz", "missing-person-xyz"),
            ("system", "migration", "migration"),
            ("run", "run-42", "run-42"),
        ]

        automation_id = await insert_automation_row(
            engine, person_key=owner, slug=f"w2-00e-{uuid4().hex[:8]}",
        )
        expected = {}
        base_rev = 0
        for index, (kind, ref, name) in enumerate(pairs, start=1):
            saved = await revisions.save(
                engine, "automation", str(automation_id), {"title": f"Revision {index}"},
                base_rev, Author(kind, ref), "console" if kind == "person" else "chat",
                reason=f"Synthetic revision for {kind} {ref}",
            )
            assert saved.rev == index
            base_rev = saved.rev
            expected[index] = (kind, ref, name)

        base_rev = 1  # make_bee seeded revision 1 as system/fixture
        bee_expected = {1: ("system", "fixture", "fixture")}
        for index, (kind, ref, name) in enumerate(pairs, start=2):
            saved = await revisions.save(
                engine, "bee", bee_id, {"name": f"Revision {index}"},
                base_rev, Author(kind, ref), "console" if kind == "person" else "chat",
                reason=f"Synthetic revision for {kind} {ref}",
            )
            assert saved.rev == index
            base_rev = saved.rev
            bee_expected[index] = (kind, ref, name)

        ctx = admin_context(engine, owner)
        automation_history = await actions.call(
            "hive.automation.history", {"ref": str(automation_id)}, ctx,
        )
        bee_history = await actions.call("hive.bee.history", {"id": bee_id}, ctx)

        for history, wanted in (
            (automation_history, expected),
            (bee_history, bee_expected),
        ):
            by_rev = {item["rev"]: item for item in history["revisions"]}
            assert set(by_rev) == set(wanted)
            for rev, (kind, ref, name) in wanted.items():
                item = by_rev[rev]
                assert item["author_kind"] == kind
                assert item["author_ref"] == ref
                assert item["author_name"] == name

    run(scenario())
