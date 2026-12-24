"""Prompt registry, code-default snapshots and overrides (UP-51)."""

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

from biflok import agent_runs, conversation, delegation, matrix_research, orchestration, proactive
from biflok.health import prompt as health_prompt
from biflok.research import prompts as research_prompts
from biflok.hive import actions, prompts
from biflok.hive.context import CallContext
from biflok.hive.revisions import Conflict, Saved, history

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t51_prompts_[0-9a-f]{12}")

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
    name = f"bf_t51_prompts_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture()
def prompt_db(database):
    async def clear():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM prompt_overrides"))
            await connection.execute(text("DELETE FROM definition_revisions WHERE kind = 'prompt'"))
        prompts.invalidate()

    asyncio.run(clear())
    yield database
    asyncio.run(clear())


def run(coro):
    return asyncio.run(coro)


def test_defaults_match_owner_constants_exactly():
    expected = {
        "agent_runs.system": agent_runs.SYSTEM,
        "agent_runs.answer_rule": agent_runs.ANSWER_RULE,
        "delegation.guidance": delegation.GUIDANCE,
        "delegation.worker_guidance": delegation.WORKER_GUIDANCE,
        "orchestration.guidance": orchestration.GUIDANCE,
        "orchestration.specialist_guidance": orchestration.SPECIALIST_GUIDANCE,
        "matrix_research.guidance": matrix_research.GUIDANCE,
        "research.plan": research_prompts.PLAN,
        "research.note": research_prompts.NOTE,
        "research.write": research_prompts.WRITE,
        "research.verify": research_prompts.VERIFY,
        "conversation.clarify": conversation.CLARIFY,
        "conversation.fun_fact_line": conversation.FUN_FACT_LINE,
        "proactive.morning": proactive.MORNING_LINE,
        "proactive.morning_sections": proactive.MORNING_SECTIONS_LINE,
    }
    assert set(expected) <= set(prompts.keys())
    for key, body in expected.items():
        assert prompts.default(key) == body
        assert run(prompts.get(key)) == body
    assert prompts.render(prompts.default("proactive.morning"), count=2) == (
        "Good morning. You have 2 reminders due today."
    )
    assert prompts.render(
        prompts.default("proactive.morning_sections"), parts="Packages - Shoes"
    ) == "Good morning. Packages - Shoes."
    assert prompts.render(
        prompts.default("conversation.fun_fact_line"), name="Alex", who="an adult"
    ) == conversation.FUN_FACT_LINE.format(name="Alex", who="an adult")


HEALTH_PROMPT_KEYS = {
    "health.rules.logging": "HEALTH_RULES_LOGGING",
    "health.rules.planning": "HEALTH_RULES_PLANNING",
    "health.rules.training": "HEALTH_RULES_TRAINING",
    "health.rules.wellness": "HEALTH_RULES_WELLNESS",
    "health.rules.cycle": "HEALTH_RULES_CYCLE",
    "health.rules.onboarding": "HEALTH_RULES_ONBOARDING",
    "health.note_taker": "HEALTH_NOTE_TAKER",
    "health.photo": "HEALTH_PHOTO",
    "health.routine.morning": "HEALTH_ROUTINE_MORNING",
    "health.routine.evening": "HEALTH_ROUTINE_EVENING",
    "health.routine.dinner": "HEALTH_ROUTINE_DINNER",
    "health.routine.insights": "HEALTH_ROUTINE_INSIGHTS",
    "health.routine.reminders": "HEALTH_ROUTINE_REMINDERS",
    "health.routine.cycle": "HEALTH_ROUTINE_CYCLE",
    "health.routine.track_guard": "HEALTH_ROUTINE_TRACK_GUARD",
    "health.routine.weekly": "HEALTH_ROUTINE_WEEKLY",
    "health.routine.lifehub_insights": "HEALTH_ROUTINE_LIFEHUB_INSIGHTS",
    "health.routine.journal_summary": "HEALTH_ROUTINE_JOURNAL_SUMMARY",
    "health.routine.about_reflection": "HEALTH_ROUTINE_ABOUT_REFLECTION",
    "health.routine.meal_week": "HEALTH_ROUTINE_MEAL_WEEK",
    "health.routine.pebble_trainer": "HEALTH_ROUTINE_PEBBLE_TRAINER",
    "health.principle_draft": "HEALTH_PRINCIPLE_DRAFT",
}


def test_health_prompt_keys_resolve_with_a_24k_bound_and_no_core_key():
    assert "health.core" not in prompts.keys()
    health_keys = {key for key in prompts.keys() if key.startswith("health.")}
    assert health_keys == set(HEALTH_PROMPT_KEYS)
    listed = {row["key"]: row for row in run(prompts.list_prompts())}
    for key, attribute in HEALTH_PROMPT_KEYS.items():
        spec = prompts.SPECS[key]
        assert spec.module == "biflok.health.prompt"
        assert spec.attribute == attribute
        assert spec.max_length == 24_000 == prompts.HEALTH_PROMPT_CHARS
        assert spec.description.strip()
        expected = getattr(health_prompt, attribute)
        assert expected.strip() and len(expected) <= 24_000
        assert prompts.default(key) == expected
        assert run(prompts.get(key)) == expected
        assert run(prompts.get(key, None)) == expected
        assert prompts.cached(key) == expected
        row = listed[key]
        assert row["default"] == expected and row["max_length"] == 24_000
        assert row["description"] == spec.description
        assert row["override"] is None and row["rev"] == 0

    admin = CallContext.for_person("fixture-admin", is_admin=True)
    for key in HEALTH_PROMPT_KEYS:
        with pytest.raises(ValueError, match="longer"):
            run(prompts.set_prompt(None, key, "x" * 24_001, 0, admin))
        with pytest.raises(ValueError, match="database engine"):
            run(prompts.set_prompt(None, key, "x" * 24_000, 0, admin))


def test_registry_has_metadata_and_refuses_secrets_and_length():
    listed = run(prompts.list_prompts())
    assert {row["key"] for row in listed} == set(prompts.keys())
    for row in listed:
        assert row["description"]
        assert row["max_length"] > 0
        assert row["override"] is None and row["rev"] == 0 and row["updated_at"] is None
    assert run(prompts.get_prompt("agent_runs.system"))["effective"] == agent_runs.SYSTEM
    assert run(prompts.get_prompt("no.such.key")) is None

    admin = CallContext.for_person("fixture-admin", is_admin=True)
    with pytest.raises(ValueError, match="secret"):
        run(prompts.set_prompt(
            None, "agent_runs.system", "Use sk-" + "x" * 24, 0, admin, reason="Try secret",
        ))
    too_long = "x" * (prompts.SPECS["agent_runs.system"].max_length + 1)
    with pytest.raises(ValueError, match="longer"):
        run(prompts.set_prompt(
            None, "agent_runs.system", too_long, 0, admin, reason="Try length",
        ))
    with pytest.raises(prompts.UnknownPromptError):
        run(prompts.get("no.such.key"))
    with pytest.raises(prompts.UnknownPromptError):
        run(prompts.set_prompt(None, "no.such.key", "Body", 0, admin))


def test_non_admin_cannot_edit_prompts_even_without_a_database():
    person = CallContext.for_person("fixture-person", is_admin=False, via="console")
    admin = CallContext.for_person("fixture-admin", is_admin=True, via="console")
    with pytest.raises(PermissionError):
        run(prompts.set_prompt(None, "agent_runs.system", "Changed", 0, person))
    with pytest.raises(PermissionError):
        run(prompts.reset_prompt(None, "agent_runs.system", 0, person))
    with pytest.raises(actions.ActionError) as error:
        run(actions.call(
            "hive.prompt.set",
            {"key": "agent_runs.system", "body": "Changed", "base_rev": 0},
            person,
        ))
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        run(actions.call(
            "hive.prompt.reset",
            {"key": "agent_runs.system", "base_rev": 0, "reason": "Reset"},
            person,
        ))
    assert error.value.code == "forbidden"
    assert admin.can_edit_household()


@requires_database
def test_set_get_list_reset_conflict_revisions_and_cache(prompt_db):
    async def scenario():
        admin = CallContext.for_person("fixture-admin", is_admin=True, via="console")
        person = CallContext.for_person("fixture-person", is_admin=False, via="console")
        key = "agent_runs.system"
        with pytest.raises(PermissionError):
            await prompts.set_prompt(prompt_db, key, "Nope", 0, person, reason="Not admin")

        before = await prompts.get_prompt(key, prompt_db)
        assert before["default"] == agent_runs.SYSTEM
        assert before["override"] is None and before["effective"] == agent_runs.SYSTEM
        assert before["rev"] == 0 and before["updated_at"] is None
        assert await prompts.get(key, prompt_db) == agent_runs.SYSTEM

        saved = await prompts.set_prompt(prompt_db, key, "Custom system prompt.", 0, admin)
        assert isinstance(saved, Saved) and saved.rev == 1 and saved.op == "update"
        current = await prompts.get_prompt(key, prompt_db)
        assert current["override"] == "Custom system prompt."
        assert current["effective"] == "Custom system prompt."
        assert current["rev"] == 1 and current["updated_at"] is not None
        assert await prompts.get(key, prompt_db) == "Custom system prompt."
        assert prompts.cached(key) == "Custom system prompt."
        listed = await prompts.list_prompts(prompt_db)
        entry = next(row for row in listed if row["key"] == key)
        assert set(entry) == {
            "key", "description", "default", "override", "max_length", "rev", "updated_at",
        }
        assert entry["override"] == "Custom system prompt." and entry["rev"] == 1

        rows = await history(prompt_db, "prompt", key)
        assert len(rows) == 1 and rows[0]["op"] == "update"
        assert rows[0]["body"] == {"body": "Custom system prompt."}
        assert rows[0]["author_kind"] == "person" and rows[0]["author_ref"] == "fixture-admin"
        assert rows[0]["via"] == "console"

        conflict = await prompts.set_prompt(prompt_db, key, "Stale", 0, admin, reason="Stale")
        assert isinstance(conflict, Conflict) and conflict.rev == 1
        assert await prompts.get(key, prompt_db) == "Custom system prompt."
        stale_reset = await prompts.reset_prompt(prompt_db, key, 0, admin)
        assert isinstance(stale_reset, Conflict) and stale_reset.rev == 1

        bee = CallContext.for_bee("coordinator", "fixture-admin", is_admin=True, via="chat")
        with pytest.raises(ValueError):
            await prompts.set_prompt(prompt_db, key, "Agent edit", 1, bee)
        agent_saved = await prompts.set_prompt(
            prompt_db, key, "Agent edit", 1, bee, reason="Adjust the system prompt",
        )
        assert isinstance(agent_saved, Saved) and agent_saved.rev == 2
        assert (await history(prompt_db, "prompt", key))[0]["author_kind"] == "bee"
        assert (await history(prompt_db, "prompt", key))[0]["reason"] == "Adjust the system prompt"

        reset = await prompts.reset_prompt(prompt_db, key, 2, admin, reason="Restore default")
        assert isinstance(reset, Saved) and reset.rev == 3 and reset.op == "delete"
        restored = await prompts.get_prompt(key, prompt_db)
        assert restored["override"] is None and restored["effective"] == agent_runs.SYSTEM
        assert restored["rev"] == 3 and restored["updated_at"] is None
        assert await prompts.get(key, prompt_db) == agent_runs.SYSTEM
        assert prompts.cached(key) == agent_runs.SYSTEM
        async with prompt_db.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM prompt_overrides")) == 0
        ops = [row["op"] for row in await history(prompt_db, "prompt", key)]
        assert ops == ["delete", "update", "update"]

        again = await prompts.set_prompt(prompt_db, key, "Next override", 3, admin, reason="Again")
        assert isinstance(again, Saved) and again.rev == 4
        assert await prompts.get(key, prompt_db) == "Next override"
        # Empty override is an explicit value, not a reset.
        empty = await prompts.set_prompt(prompt_db, key, "", 4, admin, reason="Blank")
        assert isinstance(empty, Saved)
        assert (await prompts.get_prompt(key, prompt_db))["override"] == ""
        assert await prompts.get(key, prompt_db) == ""
        blank_reset = await prompts.reset_prompt(prompt_db, key, 5, admin, reason="Default")
        assert isinstance(blank_reset, Saved) and blank_reset.rev == 6
        assert await prompts.get(key, prompt_db) == agent_runs.SYSTEM

    asyncio.run(scenario())


@requires_database
def test_actions_round_trip_through_a_disposable_database(prompt_db):
    async def scenario():
        admin = CallContext.for_person("fixture-admin", is_admin=True, via="console")
        admin = CallContext(
            person_key=admin.person_key, is_admin=True, via="console",
            author_kind="person", author_ref="fixture-admin", engine=prompt_db,
        )
        key = "delegation.guidance"
        listed = await actions.call("hive.prompt.list", {}, admin)
        entries = {row["key"]: row for row in listed["prompts"]}
        assert entries[key]["override"] is None

        saved = await actions.call("hive.prompt.set", {
            "key": key, "body": "Delegate carefully.", "base_rev": 0, "reason": "Test override",
        }, admin)
        assert saved["key"] == key and saved["rev"] == 1 and saved["op"] == "update"
        detail = await actions.call("hive.prompt.get", {"key": key}, admin)
        assert detail["override"] == "Delegate carefully."
        assert detail["effective"] == "Delegate carefully."
        assert prompts.cached(key) == "Delegate carefully."
        assert await prompts.get(key, prompt_db) == "Delegate carefully."

        conflict = await actions.call("hive.prompt.set", {
            "key": key, "body": "Stale", "base_rev": 0, "reason": "Stale",
        }, admin)
        assert conflict["conflict"] is True and conflict["rev"] == 1

        reset = await actions.call("hive.prompt.reset", {
            "key": key, "base_rev": 1, "reason": "Restore guidance",
        }, admin)
        assert reset["op"] == "delete" and reset["rev"] == 2
        detail = await actions.call("hive.prompt.get", {"key": key}, admin)
        assert detail["override"] is None and detail["effective"] == delegation.GUIDANCE
        assert await prompts.get(key, prompt_db) == delegation.GUIDANCE

        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.prompt.set", {
                "key": key, "body": "Use sk-" + "y" * 24, "base_rev": 2, "reason": "Secret",
            }, admin)
        assert error.value.code == "invalid"
        assert await prompts.get(key, prompt_db) == delegation.GUIDANCE

    asyncio.run(scenario())
