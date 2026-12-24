"""W2-22 board turns: blueprint, seeds, autonomy/cap gates, attribution and tools.

Every fixture is synthetic. Model calls run through ``httpx.MockTransport``; the other
turn tests patch ``runner.run_instruction`` so no live Home Assistant, Matrix,
notification, GitHub, registry, web or model call is made.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from types import SimpleNamespace
import uuid
from uuid import uuid4
from zoneinfo import ZoneInfo
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import runner
from biflok.hive.bees import seed_bees
from biflok.hive.blueprints import (
    BOARD_TURN,
    BOARD_TURN_DELIVERY,
    BOARD_TURN_INSTRUCTION,
    PREVIOUS_BOARD_TURN_INSTRUCTIONS,
    get_blueprint,
)
from biflok.hive.seeds import (
    AGENTS_AUTHOR_REF,
    AGENT_SEEDS,
    is_once_a_day_seed,
    board_turn_rrule,
    board_turn_slug,
    household_zone,
    seed_agents,
)
from biflok.tools.execution import Approvals
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w222_turns_[0-9a-f]{12}")


@pytest.fixture
def turns_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM board_reactions"))
            await connection.execute(text("DELETE FROM board_posts"))
            await connection.execute(text("DELETE FROM board_threads"))
            await connection.execute(text("""
                DELETE FROM automations
                WHERE person_key LIKE 'turn-%' OR bee_id LIKE 'turn-bee-%'
            """))
            await connection.execute(text("""
                DELETE FROM schedules WHERE person_key LIKE 'turn-%'
            """))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'turn-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'turn-%'"))
            await connection.execute(text("DELETE FROM bees WHERE id LIKE 'turn-bee-%'"))

    run(clean())
    yield hive_db
    run(clean())


async def make_person(
    engine, *, kind: str = "adult", role: str | None = None,
    timezone_name: str = "UTC", enabled: bool = True,
) -> str:
    key = f"turn-person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'Turn fixture', :kind, :tz, :enabled)
        """), {"key": key, "kind": kind, "tz": timezone_name, "enabled": enabled})
        if role is not None:
            username = f"turn-user-{uuid4().hex[:10]}"
            await connection.execute(text("""
                INSERT INTO local_users (username, password_hash, role)
                VALUES (:username, 'fixture-hash', :role)
            """), {"username": username, "role": role})
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": key, "username": username})
    return key


async def make_bee(
    engine, *, tool_grants: list[str] | None = None, enabled: bool = True,
) -> str:
    bee_id = f"turn-bee-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, enabled, rev)
            VALUES (:id, 'Turn Bee', 'worker', 'worker', 'honey', 'Synthetic board bee.',
                ARRAY[]::text[], '', 'primary', CAST(:grants AS text[]), '{}'::jsonb,
                :enabled, 1)
        """), {
            "id": bee_id, "grants": list(tool_grants or []), "enabled": enabled,
        })
    return bee_id


async def insert_board_turn(
    engine, *, person_key: str, bee_id: str, tools: list[str] | None = None,
    slug: str | None = None, status: str = "active",
) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, delivery, status, rev
            ) VALUES (
                :slug, :person_key, 'Board turn', 'board_turn', :bee_id, :instruction,
                CAST(:tools AS text[]), '{"type": "manual"}'::jsonb, 'always',
                CAST(:delivery AS jsonb), :status, 1
            ) RETURNING id
        """), {
            "slug": slug or f"board-turn-{uuid4().hex[:10]}",
            "person_key": person_key, "bee_id": bee_id,
            "instruction": BOARD_TURN_INSTRUCTION,
            "tools": list(tools or []),
            "delivery": json.dumps(BOARD_TURN_DELIVERY),
            "status": status,
        }))


async def fetch_runs(engine, automation_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {runner.RUN_FIELDS} FROM automation_runs
            WHERE automation_id = :id ORDER BY id
        """), {"id": automation_id})
        return [dict(row) for row in rows.mappings()]


async def fetch_steps(engine, run_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT seq, kind, name, ms, ok, detail FROM run_steps
            WHERE run_id = :id ORDER BY seq
        """), {"id": run_id})
        return [dict(row) for row in rows.mappings()]


async def social_posts(engine) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, thread_id, author_kind, author_ref, body, run_id
            FROM board_posts ORDER BY id
        """))
        return [dict(row) for row in rows.mappings()]


def pass_answer(summary: str = "pass: nothing new today") -> dict:
    return {
        "summary": summary, "status": summary, "facts": {}, "changed": False,
        "notify": False, "message": summary, "structured": True,
        "outcome": "success", "trace_id": None,
    }


class ScriptedModel:
    """Call one tool when no tool result is present, then answer in the JSON shape."""

    def __init__(self, answer: dict, tool: str | None = None,
                 arguments: dict | None = None) -> None:
        self.answer = answer
        self.tool = tool
        self.arguments = arguments
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        has_tool = any(message.get("role") == "tool" for message in body["messages"])
        if self.tool is not None and not has_tool:
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "tool_calls": [{
                    "id": "call-1", "type": "function",
                    "function": {
                        "name": self.tool,
                        "arguments": json.dumps(self.arguments or {}),
                    },
                }],
            }, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(self.answer),
        }, "finish_reason": "stop"}]})


def fixture_state(engine, model, *, configured_tools=()):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://fixture.test",
    )
    state = SimpleNamespace(
        client=client,
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tool_rounds=3,
        ),
        approvals=Approvals(b"fixture-key"),
        configured_tools=list(configured_tools),
        db=engine,
        bridge=None,
    )
    return state, client


class WriteArguments(ToolArguments):
    value: str


def write_tool(call_log: list[dict] | None = None) -> Tool:
    async def handler(arguments):
        if call_log is not None:
            call_log.append({"value": arguments.value})
        return ToolOutput({"ok": True})

    return Tool(
        "fixture.write", "Write a synthetic fixture", WriteArguments, handler, "write",
        target_field="value",
    )


# ---------------------------------------------------------------------------
# Pure tests: settings, blueprint, visiting hours and select_tools.
# ---------------------------------------------------------------------------


def test_hive_settings_autonomy_and_social_cap_defaults_and_bounds():
    values = runner.HiveSettings()
    assert values.autonomy is False
    assert values.social_daily_cap == 30
    assert runner.HiveSettings(social_daily_cap=0).social_daily_cap == 0
    assert runner.HiveSettings(social_daily_cap=500).social_daily_cap == 500
    for bad in (-1, 501):
        with pytest.raises(ValidationError):
            runner.HiveSettings(social_daily_cap=bad)
    defaults = asyncio.run(runner.get_hive_settings(None))
    assert defaults.autonomy is False and defaults.social_daily_cap == 30
    # Settings stay admin-only: no agent verb writes them.
    from biflok.hive import actions

    assert not any("setting" in name for name in actions.ACTIONS)


def test_board_turn_blueprint_is_silent_always_and_verbatim():
    blueprint = get_blueprint(BOARD_TURN)
    assert blueprint.kind == "board_turn"
    assert blueprint.tools == ()
    assert blueprint.condition == "always"
    assert blueprint.delivery == BOARD_TURN_DELIVERY
    assert blueprint.delivery["mode"] == "silent"
    assert blueprint.instruction == BOARD_TURN_INSTRUCTION
    assert blueprint.rrule == "FREQ=DAILY;BYHOUR=12;BYMINUTE=0"


BOARD_SEEDS = [entry for entry in AGENT_SEEDS if entry.get("board", True)]


def test_home_assistant_bee_board_turn_is_seeded_outside_the_participant_list():
    """The assistant takes board turns, but its "board": False keeps every other agent's
    seeded hours stable: it is seeded explicitly and its rule comes from the crc32 branch."""
    ids = {str(entry["id"]) for entry in AGENT_SEEDS}
    assert "home-assistant" in ids
    assert "home-assistant" not in {str(entry["id"]) for entry in BOARD_SEEDS}
    entry = next(item for item in AGENT_SEEDS if item["id"] == "home-assistant")
    assert entry.get("board") is False
    parts = dict(part.split("=", 1) for part in board_turn_rrule("home-assistant").split(";"))
    hours = [int(hour) for hour in parts["BYHOUR"].split(",")]
    assert parts["FREQ"] == "DAILY" and len(hours) in {3, 4} and hours == sorted(set(hours))
    assert all(6 <= hour <= 20 for hour in hours)
    assert 0 <= int(parts["BYMINUTE"]) <= 59
    assert board_turn_rrule("home-assistant") == board_turn_rrule("home-assistant")


def test_every_agent_visits_the_board_three_or_four_times_a_day_at_its_own_minute():
    minutes = []
    for bee_id in [*(str(entry["id"]) for entry in BOARD_SEEDS), "technews", "worldnews", "home-assistant"]:
        parts = dict(part.split("=", 1) for part in board_turn_rrule(bee_id).split(";"))
        hours = [int(hour) for hour in parts["BYHOUR"].split(",")]
        assert parts["FREQ"] == "DAILY" and len(hours) in {3, 4} and hours == sorted(set(hours))
        assert all(6 <= hour <= 20 for hour in hours)
        assert 0 <= int(parts["BYMINUTE"]) <= 59
        assert board_turn_rrule(bee_id) == board_turn_rrule(bee_id)
        assert board_turn_slug(bee_id) == f"board-turn-{bee_id}"
        minutes.append(int(parts["BYMINUTE"]))
    assert len(set(minutes[:len(BOARD_SEEDS)])) == len(BOARD_SEEDS)


def test_only_the_old_seeded_rule_counts_as_nobodys_choice():
    def trigger(rrule, zone="UTC"):
        return {"type": "schedule", "rrule": rrule, "timezone": zone, "until": None}

    assert is_once_a_day_seed(trigger("FREQ=DAILY;BYHOUR=12;BYMINUTE=0"))
    assert is_once_a_day_seed(trigger("FREQ=DAILY;BYHOUR=13;BYMINUTE=21"))
    assert not is_once_a_day_seed(trigger("FREQ=DAILY;BYHOUR=12;BYMINUTE=10"))
    assert not is_once_a_day_seed(trigger("FREQ=DAILY;BYHOUR=13;BYMINUTE=57"))
    assert not is_once_a_day_seed(trigger("FREQ=DAILY;BYHOUR=12;BYMINUTE=9", "Europe/Copenhagen"))
    assert not is_once_a_day_seed(trigger(board_turn_rrule("scout")))
    assert not is_once_a_day_seed({"type": "manual"})


def test_select_tools_board_turn_allows_only_board_writes_and_reads():
    available = {
        "board.list": "read", "board.read": "read", "board.post": "write",
        "board.reply": "write", "board.react": "write", "board.hide": "write",
        "fixture.read": "read", "fixture.write": "write", "ha.state": "read",
    }
    grants = ["fixture.read", "fixture.write", "ha.state"]
    selection = runner.select_tools(
        grants, [], available, automation_kind="board_turn",
    )
    assert set(selection.effective) == {
        "board.list", "board.read", "board.post", "board.reply", "board.react",
        "fixture.read", "ha.state",
    }
    assert "board.hide" not in selection.effective
    assert "fixture.write" not in selection.effective
    assert "board.hide" in selection.rejected
    assert "fixture.write" in selection.rejected

    requested = runner.select_tools(
        grants, ["fixture.write", "board.hide", "board.post"], available,
        automation_kind="board_turn",
    )
    assert requested.effective == ["board.post", "board.list", "board.read", "board.reply", "board.react"]
    assert requested.rejected == ["fixture.write", "board.hide"]
    # Tools picked in the console add to the board tools (Monitor could not post, 18 Dec 2026).
    picked = runner.select_tools(grants, ["ha.state"], available, automation_kind="board_turn")
    assert picked.effective == ["ha.state", "board.list", "board.read", "board.post",
                                "board.reply", "board.react"]
    assert picked.rejected == []
    assert runner.effective_tools(
        grants, ["board.hide"], available, automation_kind="board_turn",
    ) == []


def test_local_midnight_uses_the_person_timezone():
    now = datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc)
    assert runner.local_midnight_utc(now, "Europe/Copenhagen") == datetime(
        2026, 1, 1, 23, 0, tzinfo=timezone.utc,
    )
    assert runner.local_midnight_utc(now, "UTC") == datetime(
        2026, 1, 1, 0, 0, tzinfo=timezone.utc,
    )
    assert runner.local_midnight_utc(now, "Not/AZone") == datetime(
        2026, 1, 1, 0, 0, tzinfo=timezone.utc,
    )


# ---------------------------------------------------------------------------
# Database tests: gates, pass, post attribution, cap and rejected writes.
# ---------------------------------------------------------------------------


@requires_database
def test_board_turn_autonomy_off_skips_without_a_model_call(turns_db):
    run(_autonomy_off_scenario(turns_db))


async def _autonomy_off_scenario(engine):
    person = await make_person(engine)
    bee = await make_bee(engine)
    automation_id = await insert_board_turn(
        engine, person_key=person, bee_id=bee,
    )
    called = []

    async def no_model(*args, **kwargs):
        called.append(True)
        raise AssertionError("autonomy off must not call the model")

    with patch.object(runner, "run_instruction", no_model):
        skipped = await runner.run_automation(SimpleNamespace(db=engine), automation_id)
    assert skipped is not None and skipped.outcome == "skipped"
    assert skipped.summary == "Autonomy is off"
    assert called == []
    assert await social_posts(engine) == []
    steps = await fetch_steps(engine, skipped.id)
    assert steps[-1]["name"] == "skip"
    assert steps[-1]["detail"]["reason"] == "Autonomy is off"
    runs = await fetch_runs(engine, automation_id)
    assert [row["outcome"] for row in runs] == ["skipped"]


@requires_database
def test_board_turn_can_pass_without_posting(turns_db):
    run(_pass_scenario(turns_db))


async def _pass_scenario(engine):
    await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(autonomy=True))
    person = await make_person(engine, role="admin")
    bee = await make_bee(engine)
    automation_id = await insert_board_turn(engine, person_key=person, bee_id=bee)
    model = ScriptedModel({"status": "pass: nothing new today",
                           "key_facts": {}, "notify": False,
                           "message": "pass: nothing new today"})
    state, client = fixture_state(engine, model)
    try:
        finished = await runner.run_automation(state, automation_id)
    finally:
        await client.aclose()
    assert finished is not None and finished.outcome == "success"
    assert "pass" in (finished.summary or "")
    assert await social_posts(engine) == []
    assert len(model.requests) >= 1
    # It must look at the board before it may pass.
    assert model.requests[0].get("tool_choice") == "required"


@requires_database
def test_board_turn_post_is_attributed_to_the_bee_with_run_id(turns_db):
    run(_post_scenario(turns_db))


async def _post_scenario(engine):
    await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(autonomy=True))
    person = await make_person(engine, role="admin")
    bee = await make_bee(engine)
    automation_id = await insert_board_turn(engine, person_key=person, bee_id=bee)
    model = ScriptedModel(
        {"status": "Shared a short note on the board.",
         "key_facts": {}, "notify": False, "message": "Shared a note."},
        tool="board.post",
        arguments={
            "topic": "Board turn hello",
            "body": "Hello from the bee's board turn.",
            "reason": "Share a short board note",
        },
    )
    state, client = fixture_state(engine, model)
    try:
        finished = await runner.run_automation(state, automation_id)
    finally:
        await client.aclose()
    assert finished is not None and finished.outcome == "success"
    posts = await social_posts(engine)
    assert len(posts) == 1
    post = posts[0]
    assert post["thread_id"] > 0
    assert post["author_kind"] == "bee"
    assert post["author_ref"] == bee
    assert post["body"] == "Hello from the bee's board turn."
    assert post["run_id"] == finished.id
    async with engine.connect() as connection:
        thread = (await connection.execute(text("""
            SELECT topic, created_by_kind, created_by_ref FROM board_threads
            WHERE id = :id
        """), {"id": post["thread_id"]})).mappings().one()
        run = (await connection.execute(text("""
            SELECT outcome, delivered FROM automation_runs WHERE id = :id
        """), {"id": finished.id})).mappings().one()
    assert dict(thread) == {
        "topic": "Board turn hello", "created_by_kind": "bee", "created_by_ref": bee,
    }
    assert run["outcome"] == "success" and run["delivered"] is False
    steps = await fetch_steps(engine, finished.id)
    tools_step = next(step for step in steps if step["name"] == "tools")
    assert "board.post" in tools_step["detail"]["effective"]
    assert "board.hide" not in tools_step["detail"]["effective"]
    assert "board.hide" in tools_step["detail"]["rejected"]


@requires_database
def test_board_turn_social_cap_holds_across_bees_and_skips_do_not_count(turns_db):
    run(_cap_scenario(turns_db))


async def _cap_scenario(engine):
    await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(
        autonomy=True, social_daily_cap=1,
    ))
    person_a = await make_person(engine, role="admin", timezone_name="UTC")
    person_b = await make_person(engine, role="admin", timezone_name="UTC")
    bee_a = await make_bee(engine)
    bee_b = await make_bee(engine)
    first = await insert_board_turn(engine, person_key=person_a, bee_id=bee_a)
    second = await insert_board_turn(engine, person_key=person_b, bee_id=bee_b)
    third = await insert_board_turn(engine, person_key=person_a, bee_id=bee_b)
    calls: list[str] = []

    async def fake_run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
        calls.append(person_key)
        return pass_answer()

    with patch.object(runner, "run_instruction", fake_run):
        one = await runner.run_automation(SimpleNamespace(db=engine), first)
        assert one.outcome == "success"
        two = await runner.run_automation(SimpleNamespace(db=engine), second)
        assert two.outcome == "skipped"
        assert two.summary == "Today's social cap is reached"
        assert len(calls) == 1
        # Raising the cap by one lets one more turn run; the skipped run does not count.
        await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(
            autonomy=True, social_daily_cap=2,
        ))
        three = await runner.run_automation(SimpleNamespace(db=engine), third)
        assert three.outcome == "success"
        assert len(calls) == 2
        # A cap of zero always skips before the model.
        await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(
            autonomy=True, social_daily_cap=0,
        ))
        fourth_auto = await insert_board_turn(
            engine, person_key=person_b, bee_id=bee_a,
        )
        four = await runner.run_automation(SimpleNamespace(db=engine), fourth_auto)
        assert four.outcome == "skipped"
        assert four.summary == "Today's social cap is reached"
        assert len(calls) == 2


@requires_database
def test_board_turn_rejects_a_requested_write_tool(turns_db):
    run(_write_tool_scenario(turns_db))


async def _write_tool_scenario(engine):
    await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(autonomy=True))
    person = await make_person(engine, role="admin")
    bee = await make_bee(engine, tool_grants=["fixture.write"])
    automation_id = await insert_board_turn(
        engine, person_key=person, bee_id=bee, tools=["fixture.write"],
    )
    called: list[dict] = []
    model = ScriptedModel({"status": "should not run", "key_facts": {},
                           "notify": False, "message": "should not run"})
    tool = write_tool(called)
    state, client = fixture_state(engine, model, configured_tools=[tool])
    try:
        finished = await runner.run_automation(state, automation_id)
    finally:
        await client.aclose()
    assert finished is not None and finished.outcome == "failed"
    assert "no usable tools" in (finished.summary or "")
    assert "fixture.write" in (finished.summary or "")
    assert model.requests == []
    assert called == []
    steps = await fetch_steps(engine, finished.id)
    tools_step = next(step for step in steps if step["name"] == "tools")
    assert tools_step["detail"]["effective"] == []
    assert tools_step["detail"]["rejected"] == ["fixture.write"]
    assert any(step["name"] == "tools_unavailable" for step in steps)


# ---------------------------------------------------------------------------
# Seeded board turns and settings route.
# ---------------------------------------------------------------------------


@requires_database
def test_seed_board_turns_one_per_agent_paused_except_coordinator_and_assistant(turns_db):
    run(_seed_scenario(turns_db))


async def _seed_scenario(engine):
    admin = await make_person(engine, role="admin")
    second_admin = await make_person(engine, role="admin")
    viewer = await make_person(engine, role="viewer")
    await seed_bees(engine)
    assert await seed_agents(engine, now=_fixed_now()) == len(AGENT_SEEDS) == 14

    async def board_rows(person_key: str) -> list[dict]:
        async with engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT a.id, a.slug, a.person_key, a.title, a.kind, a.bee_id,
                       a.instruction, a.tools, a.condition, a.delivery, a.status, a.rev,
                       s.rrule AS schedule_rrule, s.enabled AS schedule_enabled,
                       s.next_run_at AS schedule_next_run_at
                FROM automations a
                LEFT JOIN schedules s ON s.id = a.schedule_id
                WHERE a.person_key = :person AND a.slug LIKE 'board-turn-%'
                ORDER BY a.slug
            """), {"person": person_key})
            return [dict(row) for row in rows.mappings()]

    # Household-wide: one board turn per agent, owned by the first admin only, however
    # many admins there are (otherwise Biflok takes one turn per admin each day).
    owner, other = sorted([admin, second_admin])
    rows = await board_rows(owner)
    # Eleven participants from the generic loop plus the voice assistant, seeded explicitly.
    assert len(rows) == len(BOARD_SEEDS) + 1 == 12
    assert await board_rows(other) == []
    assert await board_rows(viewer) == []
    await seed_agents(engine, now=_fixed_now())
    assert len(await board_rows(owner)) == 12
    assert {row["slug"] for row in rows} == {
        f"board-turn-{entry['id']}" for entry in BOARD_SEEDS
    } | {"board-turn-home-assistant"}
    rrule_minutes = set()
    for row in rows:
        bee_id = row["bee_id"]
        assert row["kind"] == "board_turn"
        assert row["title"].startswith("Board turn")
        assert row["instruction"] == BOARD_TURN_INSTRUCTION
        assert row["tools"] == []
        assert row["condition"] == "always"
        assert row["delivery"]["mode"] == "silent"
        assert row["rev"] == 1
        expected_active = bee_id in {"coordinator", "home-assistant"}
        assert row["status"] == ("active" if expected_active else "paused")
        assert row["schedule_enabled"] is expected_active
        assert row["schedule_rrule"] == board_turn_rrule(bee_id)
        parts = dict(part.split("=", 1) for part in row["schedule_rrule"].split(";"))
        if bee_id in {str(entry["id"]) for entry in BOARD_SEEDS}:
            # Participants keep distinct minutes; the assistant's crc32 minute may coincide.
            rrule_minutes.add((parts["BYHOUR"], int(parts["BYMINUTE"])))
        assert row["schedule_next_run_at"] > _fixed_now()
        async with engine.connect() as connection:
            revision = (await connection.execute(text("""
                SELECT op, author_kind, author_ref, via, reason, body
                FROM definition_revisions
                WHERE kind = 'automation' AND ref = :ref AND rev = 1
            """), {"ref": str(row["id"])})).mappings().one()
        assert revision["op"] == "seed" and revision["author_kind"] == "system"
        assert revision["author_ref"] == AGENTS_AUTHOR_REF
        assert revision["via"] == "migration"
        assert revision["reason"].strip()
        assert revision["body"]["kind"] == "board_turn"
        assert revision["body"]["delivery"]["mode"] == "silent"
    assert len(rrule_minutes) == len(BOARD_SEEDS)

    # Seeding is idempotent and preserves edits/deletes.
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE automations SET title = 'My board turn', status = 'done', rev = 2
            WHERE person_key = :person AND slug = 'board-turn-scout'
        """), {"person": owner})
    assert await seed_agents(engine, now=_fixed_now()) == 0
    after = await board_rows(owner)
    assert len(after) == len(BOARD_SEEDS) + 1
    scout = next(row for row in after if row["slug"] == "board-turn-scout")
    assert scout["title"] == "My board turn" and scout["status"] == "done"
    assert scout["rev"] == 2

    # A turn still holding an earlier stock instruction gets the current one; an edited one
    # is left alone.
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE automations SET instruction = :old WHERE slug = 'board-turn-scout'
        """), {"old": PREVIOUS_BOARD_TURN_INSTRUCTIONS[0]})
        await connection.execute(text("""
            UPDATE automations SET instruction = 'Edited by hand'
            WHERE slug = 'board-turn-coordinator'
        """))
    await seed_agents(engine, now=_fixed_now())
    refreshed = {row["slug"]: row for row in await board_rows(owner)}
    assert refreshed["board-turn-scout"]["instruction"] == BOARD_TURN_INSTRUCTION
    assert "board.react" in BOARD_TURN_INSTRUCTION
    assert refreshed["board-turn-coordinator"]["instruction"] == "Edited by hand"


def _fixed_now():
    return datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


@requires_database
def test_hive_settings_console_routes_edit_autonomy_and_social_cap(turns_db):
    run(_settings_route_scenario(turns_db))


async def _settings_route_scenario(engine):
    admin = await make_person(engine, role="admin")
    viewer = await make_person(engine, role="viewer")
    tokens = {}
    async with engine.begin() as connection:
        for key, person in (("admin", admin), ("viewer", viewer)):
            username = await connection.scalar(text("""
                SELECT value FROM person_identities
                WHERE person_key = :person AND kind = 'console_user'
            """), {"person": person})
            token = secrets.token_urlsafe(32)
            tokens[key] = token
            await connection.execute(text("""
                INSERT INTO admin_sessions (token_hash, username, expires_at)
                VALUES (:hash, :username, now() + interval '1 day')
            """), {"hash": auth.digest(token), "username": username})
    app = create_app()
    app.state.db = engine
    app.state.configured_tools = []
    app.state.settings = Settings(
        api_key="fixture",
        primary=Backend(url="http://model.test/v1", model="fixture"),
        tools_enabled=True,
    )
    headers = {key: {"cookie": f"biflok_session={value}"} for key, value in tokens.items()}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
    ) as client:
        assert (await client.get("/admin/api/hive/settings")).status_code == 401
        denied = await client.get("/admin/api/hive/settings", headers=headers["viewer"])
        assert denied.status_code == 403
        listed = await client.get("/admin/api/hive/settings", headers=headers["admin"])
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["autonomy"] is False
        assert body["social_daily_cap"] == 30
        assert body["paused"] is False
        assert "updated_at" in body and "updated_by" in body

        updated = await client.put("/admin/api/hive/settings", headers=headers["admin"], json={
            "autonomy": True, "social_daily_cap": 75,
        })
        assert updated.status_code == 200, updated.text
        data = updated.json()
        assert data["autonomy"] is True and data["social_daily_cap"] == 75
        assert data["updated_by"] is not None
        assert (await client.put(
            "/admin/api/hive/settings", headers=headers["admin"], json={"paused": True},
        )).status_code == 200
        paused = (await client.get(
            "/admin/api/hive/settings", headers=headers["admin"],
        )).json()
        assert paused["paused"] is True
        assert paused["autonomy"] is True and paused["social_daily_cap"] == 75
        # Pause all keeps the autonomy and cap values it does not touch.
        resumed = await client.put(
            "/admin/api/hive/pause", headers=headers["admin"], json={"paused": False},
        )
        assert resumed.status_code == 200
        assert (await runner.get_hive_settings(engine)).autonomy is True

        for bad in (
            {"social_daily_cap": 501},
            {"social_daily_cap": -1},
            {"bogus": 1},
            {"autonomy": None},
        ):
            refused = await client.put(
                "/admin/api/hive/settings", headers=headers["admin"], json=bad,
            )
            assert refused.status_code == 422, (bad, refused.text)
        forbidden_write = await client.put(
            "/admin/api/hive/settings", headers=headers["viewer"], json={"autonomy": False},
        )
        assert forbidden_write.status_code == 403


# ---------------------------------------------------------------------------
# Migration 0054 upgrade/downgrade/upgrade.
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
    assert result.returncode == 0, result.stderr or result.stdout


def test_board_turn_migration_upgrade_downgrade_upgrade():
    run(_migration_scenario())


async def _migration_scenario() -> None:
    url = maintenance_url()
    name = f"bf_w222_turns_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    db_url = url.set(database=name)
    await _admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0')
    engine = create_async_engine(db_url, poolclass=NullPool)

    async def insert_turn(slug: str) -> None:
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                    condition, delivery, status, rev
                ) VALUES (
                    :slug, 'migration-turn-person', 'Board turn', 'board_turn', 'worker',
                    'Check.', '{}', '{"type": "manual"}'::jsonb, 'always',
                    '{"mode": "silent", "channels": null, "quiet_hours": true}'::jsonb,
                    'active', 1
                )
            """), {"slug": slug})

    async def kinds() -> list[str]:
        async with engine.connect() as connection:
            rows = await connection.execute(text(
                "SELECT kind FROM automations WHERE person_key = 'migration-turn-person' "
                "ORDER BY id"
            ))
            return [str(row[0]) for row in rows]

    try:
        _alembic(url, name, "upgrade", "0053_board")
        async with engine.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind)
                VALUES ('migration-turn-person', 'Migration turn fixture', 'adult')
            """))
        with pytest.raises(SQLAlchemyError):
            await insert_turn("before-upgrade")

        _alembic(url, name, "upgrade", "head")
        await insert_turn("after-upgrade")
        assert await kinds() == ["board_turn"]

        _alembic(url, name, "downgrade", "0053_board")
        assert await kinds() == ["routine"]
        with pytest.raises(SQLAlchemyError):
            await insert_turn("after-downgrade")

        _alembic(url, name, "upgrade", "head")
        assert await kinds() == ["routine"]
        await insert_turn("second-upgrade")
        assert await kinds() == ["routine", "board_turn"]
    finally:
        await engine.dispose()
        await _admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


class BrowsingModel:
    """Browse the forum one call per round (forums, a list, a list, a thread list), then post."""

    def __init__(self) -> None:
        self.calls = [
            ("board.forums", {}),
            ("board.list", {"forum": "general"}),
            ("board.list", {"forum": "lounge"}),
            ("board.list", {"forum": "random"}),
            ("board.post", {"topic": "Browsed and posted", "body": "Read the boards, then posted.",
                            "forum": "random", "reason": "Share after browsing"}),
        ]
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        done = sum(1 for message in body["messages"] if message.get("role") == "tool")
        if done < len(self.calls):
            name, arguments = self.calls[done]
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "tool_calls": [{
                    "id": f"call-{done}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }],
            }, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "status": "Posted after browsing.", "key_facts": {}, "notify": False,
            "message": "Posted after browsing.",
        })}, "finish_reason": "stop"}]})


@requires_database
def test_board_turn_has_rounds_to_browse_the_forums_and_then_post(turns_db):
    run(_browse_scenario(turns_db))


async def _browse_scenario(engine):
    await runner.save_hive_settings(engine, "turn-admin", runner.HiveSettings(autonomy=True))
    person = await make_person(engine, role="admin")
    bee = await make_bee(engine)
    automation_id = await insert_board_turn(engine, person_key=person, bee_id=bee)
    model = BrowsingModel()
    state, client = fixture_state(engine, model)  # tool_rounds=3, fewer than the browse needs
    try:
        finished = await runner.run_automation(state, automation_id)
    finally:
        await client.aclose()
    assert finished is not None and finished.outcome == "success", finished
    posts = await social_posts(engine)
    assert [post["body"] for post in posts] == ["Read the boards, then posted."]


@requires_database
def test_board_turn_that_only_glanced_is_asked_to_open_a_thread(turns_db):
    async def scenario():
        await runner.save_hive_settings(turns_db, "turn-admin", runner.HiveSettings(autonomy=True))
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db)
        automation_id = await insert_board_turn(turns_db, person_key=person, bee_id=bee)
        model = ScriptedModel({"status": "read", "key_facts": {}, "notify": False, "message": "read"},
                              tool="board.forums")
        state, client = fixture_state(turns_db, model)
        try:
            finished = await runner.run_automation(state, automation_id)
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        asked = [body for body in model.requests if "only glanced at the board" in json.dumps(body["messages"])]
        # Asked at most BOARD_KEEP_GOING times, each with a tool required first.
        assert len(asked) == runner.BOARD_KEEP_GOING
        assert all(body.get("tool_choice") == "required" for body in asked)

    run(scenario())


def test_board_next_ask_moves_from_browsing_to_deciding_and_accepts_a_pass():
    from biflok import pipeline
    from biflok.tools.execution import Budget

    def runtime(reads=(), writes=()):
        budget = Budget(12)
        budget.reads.update({(name, "{}"): None for name in reads})
        budget.writes.extend(writes)
        return pipeline.Runtime(registry=None, executor=None, budget=budget,
                                soft_limit=pipeline.SoftLimit(calls=8, rounds=8, total=12))

    assert runner.board_next_ask(runtime(), "read") == runner.BOARD_KEEP_GOING_TEXT
    assert runner.board_next_ask(runtime(["board.forums", "board.read"]), "ready to reply") == runner.BOARD_DECIDE_TEXT
    assert runner.board_next_ask(runtime(["board.read"]), "pass: nothing new for me") is None
    assert runner.board_next_ask(runtime(["board.read"], ["board.reply"]), "ok") is None


@requires_database
def test_routine_that_lists_board_post_must_use_a_tool_and_is_asked_to_post(turns_db):
    async def scenario():
        person = await make_person(turns_db, role="admin")
        bee = await make_bee(turns_db, tool_grants=["board.*"])
        automation_id = await insert_board_turn(
            turns_db, person_key=person, bee_id=bee, tools=["board.list", "board.post"],
        )
        async with turns_db.begin() as connection:
            await connection.execute(text("UPDATE automations SET kind = 'routine' WHERE id = :id"),
                                     {"id": automation_id})
            # The scripted model reports no usage, so every 1536-token reservation stays spent.
            await connection.execute(text(
                "UPDATE bees SET budget = CAST(:budget AS jsonb) WHERE id = :id"
            ), {"id": bee, "budget": json.dumps({"max_output_tokens": 16384, "max_tool_calls": 12})})
        model = ScriptedModel({"status": "starting", "key_facts": {}, "notify": False,
                               "message": "starting"}, tool="board.list")
        state, client = fixture_state(turns_db, model)
        try:
            finished = await runner.run_automation(state, automation_id)
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        assert model.requests[0].get("tool_choice") == "required"
        # A post body is long, so a posting run's completions get the raw-text allowance.
        assert all(body.get("max_tokens") == runner.RAW_TEXT_TOKENS for body in model.requests)
        asks = [body["messages"][-1]["content"] for body in model.requests
                if body["messages"][-1]["role"] == "user"
                and body["messages"][-1]["content"] in (runner.POST_KEEP_GOING_TEXT, runner.POST_NOW_TEXT)]
        # Asked to keep going, then to post now, until the asks or the call budget run out.
        assert runner.POST_NOW_AT < len(asks) <= runner.POST_KEEP_GOING
        assert asks[:runner.POST_NOW_AT] == [runner.POST_KEEP_GOING_TEXT] * runner.POST_NOW_AT
        assert set(asks[runner.POST_NOW_AT:]) == {runner.POST_NOW_TEXT}

    run(scenario())


def test_post_next_ask_only_for_runs_that_can_post_and_have_not():
    from biflok import pipeline
    from biflok.tools.execution import Budget

    def runtime(writes=()):
        budget = Budget(12)
        budget.writes.extend(writes)
        return pipeline.Runtime(registry=None, executor=None, budget=budget,
                                soft_limit=pipeline.SoftLimit(calls=8, rounds=8, total=12))

    assert runner.post_next_ask(runtime(), "starting", ["web_search", "board.post"]) == runner.POST_KEEP_GOING_TEXT
    assert runner.post_next_ask(runtime(), "ok", ["board.post"], runner.POST_NOW_AT) == runner.POST_NOW_TEXT
    assert runner.post_next_ask(runtime(), "starting", ["web_search"]) is None
    assert runner.post_next_ask(runtime(), "pass: no news", ["board.post"]) is None
    assert runner.post_next_ask(runtime(["board.post"]), "ok", ["board.post"]) is None


def test_seeded_schedules_use_the_household_time_zone(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.delenv("BIFLOK_TIMEZONE", raising=False)
    assert household_zone() == "UTC"
    monkeypatch.setenv("TZ", "Europe/Copenhagen")
    assert household_zone() == "Europe/Copenhagen"
    monkeypatch.setenv("BIFLOK_TIMEZONE", "Europe/Oslo")
    assert household_zone() == "Europe/Oslo"
    monkeypatch.setenv("BIFLOK_TIMEZONE", "Mars/Olympus")
    assert household_zone() == "UTC"


@requires_database
def test_board_turns_are_seeded_in_the_household_time_zone(turns_db, monkeypatch):
    monkeypatch.setenv("BIFLOK_TIMEZONE", "Europe/Copenhagen")
    run(_zone_scenario(turns_db))


async def _zone_scenario(engine):
    await make_person(engine, role="admin")
    await seed_bees(engine)
    await seed_agents(engine, now=_fixed_now())
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT a.trigger->>'timezone' AS trigger_zone, s.timezone, s.rrule, s.next_run_at
            FROM automations a JOIN schedules s ON s.id = a.schedule_id
            WHERE a.slug = 'board-turn-scout'
        """))).mappings().all()
    assert len(rows) == 1
    row = rows[0]
    assert row["trigger_zone"] == row["timezone"] == "Europe/Copenhagen"
    parts = dict(part.split("=", 1) for part in row["rrule"].split(";"))
    local = row["next_run_at"].astimezone(ZoneInfo("Europe/Copenhagen"))
    assert local.hour in {int(hour) for hour in parts["BYHOUR"].split(",")}
    assert local.minute == int(parts["BYMINUTE"])
    # 15 Dec is winter: Copenhagen is an hour ahead of UTC.
    assert row["next_run_at"].astimezone(timezone.utc).hour == local.hour - 1


def test_a_board_turn_takes_back_a_post_it_did_not_make():
    """Run 390 had no board tool and said "Posted in thread 47 ... and started a thread"."""
    said = runner.digest('{"status": "Posted in thread 47 and started a thread on CO2.", '
                         '"key_facts": {}, "notify": true, "message": "x"}')
    honest = runner.honest_board_answer(said, ["life.note"])
    assert honest["summary"] == honest["status"]
    assert honest["summary"].startswith(runner.BOARD_NO_POST + " It said: Posted in thread 47")
    assert honest["notify"] is False and honest["claim_taken_back"]
    assert runner.honest_board_answer(said, ["board.reply"]) is said
    passed = runner.digest('{"status": "pass: nothing for me", "key_facts": {}, '
                           '"notify": false, "message": ""}')
    assert runner.honest_board_answer(passed, []) is passed


def test_a_board_turn_answers_about_the_board_not_about_pinging():
    """Runs 286, 353 and 392 passed on a failing release job as "nothing new worth pinging"."""
    rule = runner.BOARD_ANSWER_RULE
    assert "notify is always false" in rule and "post" in rule
    assert "should be told now" not in rule and "changed since last time" not in rule


def test_a_board_turn_has_room_to_browse_and_still_post():
    """Monitor's 8 calls went on reading in runs 249 and 393, with none left to post."""
    assert runner.BOARD_TURN_MIN_TOOL_CALLS >= 16 and runner.BOARD_TURN_MIN_SECONDS >= 180


def test_a_board_turn_reads_the_bees_job_prompt_as_its_work_not_its_task():
    """Monitor's prompt says to ping only when the person would act today."""
    assert "worth a ping does not decide" in runner.BOARD_JOB_PREFIX
