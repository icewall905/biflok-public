"""W2-24 bee life: migration 0055, life notes, journal caps, prompts and console routes.

Every fixture is synthetic. Model calls run through ``httpx.MockTransport``; no live
Home Assistant, Matrix, notification, GitHub, registry, web or model call is made.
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
import uuid
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions, life, runner, state
from biflok.hive.bees import seed_bees
from biflok.hive.blueprints import BOARD_TURN_DELIVERY, BOARD_TURN_INSTRUCTION
from biflok.hive.context import CallContext
from biflok.hive.seeds import seed_agents
from biflok.tools.execution import Approvals

from test_hive_guardrails import (  # noqa: F401  (fixtures are used by name)
    database,
    hive_db,
    requires_database,
    run,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w224_life_[0-9a-f]{12}")
BUILTIN_IDS = (
    "coordinator", "home", "scout", "sentinel", "archivist", "planner",
    "kitchen", "media", "homelab", "worker", "speaker", "verifier",
)


@pytest.fixture
def life_db(hive_db):
    async def clean():
        async with hive_db.begin() as connection:
            await connection.execute(text("DELETE FROM board_reactions"))
            await connection.execute(text("DELETE FROM board_posts"))
            await connection.execute(text("DELETE FROM board_threads"))
            await connection.execute(text("""
                DELETE FROM definition_revisions
                WHERE kind IN ('automation', 'bee')
                  AND (ref IN (SELECT id::text FROM automations
                               WHERE person_key LIKE 'life-%' OR bee_id LIKE 'life-bee-%'
                                  OR bee_id = ANY(:builtins))
                       OR ref LIKE 'life-%' OR ref = ANY(:builtins))
            """), {"builtins": list(BUILTIN_IDS)})
            await connection.execute(text("""
                DELETE FROM jobs WHERE owner LIKE 'life-%' OR person_key LIKE 'life-%'
            """))
            await connection.execute(text("""
                DELETE FROM automation_runs
                WHERE automation_id IN (
                    SELECT id FROM automations
                    WHERE person_key LIKE 'life-%' OR bee_id LIKE 'life-bee-%'
                       OR bee_id = ANY(:builtins)
                )
            """), {"builtins": list(BUILTIN_IDS)})
            await connection.execute(text("""
                DELETE FROM automations
                WHERE person_key LIKE 'life-%' OR bee_id LIKE 'life-bee-%'
                   OR bee_id = ANY(:builtins)
            """), {"builtins": list(BUILTIN_IDS)})
            await connection.execute(text("""
                DELETE FROM schedules WHERE person_key LIKE 'life-%'
            """))
            await connection.execute(text("DELETE FROM bee_journal"))
            await connection.execute(text("DELETE FROM bee_life"))
            await connection.execute(text("DELETE FROM local_users WHERE username LIKE 'life-%'"))
            await connection.execute(text("DELETE FROM people WHERE key LIKE 'life-%'"))
            await connection.execute(text("""
                DELETE FROM bees WHERE id LIKE 'life-bee-%' OR id = ANY(:builtins)
            """), {"builtins": list(BUILTIN_IDS)})

    run(clean())
    yield hive_db
    run(clean())


async def make_person(
    engine, *, role: str | None = None, timezone_name: str = "UTC",
) -> str:
    key = f"life-person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'Life fixture', 'adult', :tz, true)
        """), {"key": key, "tz": timezone_name})
        if role is not None:
            username = f"life-user-{uuid4().hex[:10]}"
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
    engine, *, tool_grants: list[str] | None = None,
    life_mood: str | None = None, interests: list[str] | None = None,
) -> str:
    bee_id = f"life-bee-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, enabled, rev)
            VALUES (:id, 'Life Bee', 'worker', 'worker', 'honey', 'Synthetic life bee.',
                ARRAY[]::text[], '', 'primary', CAST(:grants AS text[]), '{}'::jsonb,
                true, 1)
        """), {"id": bee_id, "grants": list(tool_grants or [])})
        if life_mood is not None or interests is not None:
            await connection.execute(text("""
                INSERT INTO bee_life (bee_id, mood, interests)
                VALUES (:bee, :mood, CAST(:interests AS text[]))
            """), {
                "bee": bee_id, "mood": life_mood or "content",
                "interests": list(interests or []),
            })
    return bee_id


async def insert_automation(
    engine, *, person_key: str, bee_id: str, kind: str = "board_turn",
    instruction: str = BOARD_TURN_INSTRUCTION, tools: list[str] | None = None,
) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, delivery, status, rev
            ) VALUES (
                :slug, :person_key, 'Life automation', :kind, :bee_id, :instruction,
                CAST(:tools AS text[]), '{"type": "manual"}'::jsonb, 'always',
                CAST(:delivery AS jsonb), 'active', 1
            ) RETURNING id
        """), {
            "slug": f"life-auto-{uuid4().hex[:10]}",
            "person_key": person_key, "kind": kind, "bee_id": bee_id,
            "instruction": instruction, "tools": list(tools or []),
            "delivery": json.dumps(BOARD_TURN_DELIVERY),
        }))


async def insert_run(
    engine, *, automation_id: int, bee_id: str, outcome: str = "success",
    started_at: datetime | None = None,
) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automation_runs (
                automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                started_at, finished_at, outcome
            ) VALUES (
                :auto, 1, :bee, 1, 'schedule', :started, :started, :outcome
            ) RETURNING id
        """), {
            "auto": automation_id, "bee": bee_id,
            "started": started_at or datetime.now(timezone.utc),
            "outcome": outcome,
        }))


async def journal_rows(engine, bee_id: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, kind, text, run_id, created_at
            FROM bee_journal WHERE bee_id = :bee ORDER BY id DESC
        """), {"bee": bee_id})
        return [dict(row) for row in rows.mappings()]


async def life_row(engine, bee_id: str) -> dict | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT mood, interests FROM bee_life WHERE bee_id = :bee
        """), {"bee": bee_id})).mappings().first()
        return dict(row) if row is not None else None


class StubModel:
    """Call any scripted tools one after another, then return the JSON answer."""

    def __init__(
        self, answer: dict | None = None,
        calls: list[tuple[str, dict]] | None = None,
    ) -> None:
        self.answer = answer or {
            "status": "Done.", "key_facts": {}, "notify": False, "message": "Done.",
        }
        self.calls = list(calls or [])
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        tool_results = sum(
            1 for message in body.get("messages", []) if message.get("role") == "tool"
        )
        if tool_results < len(self.calls):
            name, arguments = self.calls[tool_results]
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "tool_calls": [{
                    "id": f"call-{tool_results + 1}", "type": "function",
                    "function": {
                        "name": name, "arguments": json.dumps(arguments),
                    },
                }],
            }, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(self.answer),
        }, "finish_reason": "stop"}]})


def fixture_state(engine, model, *, configured_tools=()):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://fixture.test/v1",
    )
    value = SimpleNamespace(
        client=client,
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://fixture.test/v1", model="fixture"),
            tool_rounds=4,
        ),
        approvals=Approvals(b"fixture-key"),
        configured_tools=list(configured_tools),
        db=engine,
        bridge=None,
    )
    return value, client


# ---------------------------------------------------------------------------
# Migration 0055 upgrade/downgrade/upgrade and pure helpers.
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


def test_bee_life_migration_upgrade_downgrade_upgrade():
    async def scenario() -> None:
        url = maintenance_url()
        name = f"bf_w224_life_{uuid.uuid4().hex[:12]}"
        assert DATABASE_NAME.fullmatch(name)
        db_url = url.set(database=name)
        await _admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0')
        engine = create_async_engine(db_url, poolclass=NullPool)

        async def tables() -> set[str]:
            async with engine.connect() as connection:
                rows = await connection.execute(text("""
                    SELECT table_name FROM information_schema.tables
                    WHERE table_schema = 'public'
                """))
                return {str(row[0]) for row in rows}

        async def columns(table: str) -> set[str]:
            async with engine.connect() as connection:
                rows = await connection.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = :table
                """), {"table": table})
                return {str(row[0]) for row in rows}

        try:
            _alembic(url, name, "upgrade", "0054_board_turn")
            assert not ({"bee_life", "bee_journal"} & await tables())

            _alembic(url, name, "upgrade", "head")
            assert {"bee_life", "bee_journal"} <= await tables()
            assert {"bee_id", "interests", "mood", "updated_at"} <= await columns("bee_life")
            assert {"id", "bee_id", "kind", "text", "run_id", "created_at"} <= await columns(
                "bee_journal")
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO bees (id, name, role, mascot, accent, description, skills,
                        prompt, model_role, tool_grants, budget, enabled, rev)
                    VALUES ('migration-life-bee', 'Life Bee', 'worker', 'worker', 'honey',
                        'Fixture.', ARRAY[]::text[], '', 'primary', ARRAY[]::text[],
                        '{}'::jsonb, true, 1)
                """))
                await connection.execute(text("""
                    INSERT INTO bee_life (bee_id, interests, mood)
                    VALUES ('migration-life-bee', ARRAY['servers'], 'curious')
                """))
                await connection.execute(text("""
                    INSERT INTO bee_journal (bee_id, kind, text)
                    VALUES ('migration-life-bee', 'did', 'Checked the fixture.')
                """))
                assert await connection.scalar(text("""
                    SELECT count(*) FROM pg_indexes
                    WHERE indexname = 'bee_journal_bee_idx'
                """)) == 1
                with pytest.raises(Exception):
                    await connection.execute(text("""
                        INSERT INTO bee_journal (bee_id, kind, text)
                        VALUES ('migration-life-bee', 'bogus', 'Nope.')
                    """))

            _alembic(url, name, "downgrade", "0054_board_turn")
            assert not ({"bee_life", "bee_journal"} & await tables())

            _alembic(url, name, "upgrade", "head")
            assert {"bee_life", "bee_journal"} <= await tables()
        finally:
            await engine.dispose()
            await _admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    run(scenario())


def test_relative_time_and_life_note_arguments_strict():
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    assert life.relative_time(now - timedelta(seconds=10), now=now) == "just now"
    assert life.relative_time(now - timedelta(minutes=5), now=now) == "5m ago"
    assert life.relative_time(now - timedelta(hours=2), now=now) == "2h ago"
    assert life.relative_time(now - timedelta(days=3), now=now) == "3d ago"
    arguments = life.LifeNoteArguments(kind="noticed", text="  A note.  ")
    assert arguments.text == "A note."
    with pytest.raises(ValidationError):
        life.LifeNoteArguments(kind="noticed", text="x", extra=1)
    with pytest.raises(ValidationError):
        life.LifeNoteArguments(kind="noticed", text="   ")
    # A note that runs on is cut, not refused: a refusal lost what the bee learned.
    cut = life.LifeNoteArguments(kind="noticed", text="word " * 200).text
    assert len(cut) <= life.TEXT_LIMIT and cut.endswith("…")
    with pytest.raises(ValidationError):
        life.LifeNoteArguments(kind="decided", text="x", importance=6)
    assert len(life.LifeNoteArguments(kind="decided", text="x", open_thread="y" * 161).open_thread) == 160
    assert life.LifeNoteArguments(kind="considered", text="x").kind == "considered"
    assert len(life.LifeNoteArguments(kind="noticed", text="x", add_interest="y" * 41).add_interest) == 40
    with pytest.raises(ValidationError):
        life.LifeNoteArguments(kind="bogus", text="x")


# ---------------------------------------------------------------------------
# Journal and interest caps.
# ---------------------------------------------------------------------------


@requires_database
def test_journal_is_capped_newest_first(life_db):
    cap = life.JOURNAL_LIMIT
    async def scenario():
        bee = await make_bee(life_db)
        async with life_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bee_journal (bee_id, kind, text)
                SELECT :bee, 'did', 'note ' || n FROM generate_series(0, :last) AS n
            """), {"bee": bee, "last": cap - 2})
        for index in range(cap - 1, cap + 4):
            await life.add_note(life_db, bee, "did", f"note {index}")
            assert len(await journal_rows(life_db, bee)) <= cap
        rows = await journal_rows(life_db, bee)
        assert len(rows) == cap
        assert [row["text"] for row in rows] == [
            f"note {index}" for index in range(cap + 3, 3, -1)
        ]
        assert [row["id"] for row in rows] == sorted((row["id"] for row in rows), reverse=True)

    run(scenario())


@requires_database
def test_journal_trim_happens_in_the_insert_transaction(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        async with life_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bee_journal (bee_id, kind, text)
                SELECT :bee, 'did', 'old ' || n FROM generate_series(1, :count) AS n
            """), {"bee": bee, "count": life.JOURNAL_LIMIT + 4})
        created = await life.add_note(life_db, bee, "felt", "newest")
        rows = await journal_rows(life_db, bee)
        assert len(rows) == life.JOURNAL_LIMIT
        assert rows[0]["id"] == created["journal_id"]
        assert rows[0]["text"] == "newest"
        assert all(row["text"] != "old 1" for row in rows)

    run(scenario())


@requires_database
def test_interests_are_capped_at_8_and_add_drop_work(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        for index in range(8):
            await life.add_note(
                life_db, bee, "noticed", f"interest note {index}",
                add_interest=f"interest {index}",
            )
        stored = await life_row(life_db, bee)
        assert len(stored["interests"]) == 8
        result = await life.add_note(
            life_db, bee, "learned", "ninth interest", add_interest="interest 8", mood="curious",
        )
        assert len(result["interests"]) == 8
        assert result["interests"][0] == "interest 1"
        assert result["interests"][-1] == "interest 8"
        assert result["mood"] == "curious"
        dropped = await life.add_note(
            life_db, bee, "felt", "drop one", drop_interest="interest 4",
        )
        assert "interest 4" not in dropped["interests"]
        assert len(dropped["interests"]) == 7
        stored = await life_row(life_db, bee)
        assert len(stored["interests"]) <= 8
        assert stored["mood"] == "curious"
        with pytest.raises(ValueError):
            await life.add_note(
                life_db, bee, "felt", "too long", add_interest="x" * 41,
            )

    run(scenario())


# ---------------------------------------------------------------------------
# Seeded interests.
# ---------------------------------------------------------------------------


@requires_database
def test_seeded_interests_are_verbatim_and_idempotent(life_db):
    async def scenario():
        await seed_bees(life_db)
        await seed_agents(life_db)
        expected = {
            "coordinator": ["how the hive is doing", "tidy automations"],
            "home": ["the weather", "energy use", "a quiet house"],
            "scout": ["new science", "good sources", "odd facts"],
            "sentinel": ["release notes", "uptime"],
            "archivist": ["old notes", "lists", "family history"],
            "planner": ["calendars", "mornings"],
            "kitchen": ["seasonal food", "using leftovers"],
            "media": ["new music", "films"],
            "homelab": ["servers", "backups"],
        }
        for bee_id, interests in expected.items():
            row = await life_row(life_db, bee_id)
            assert row is not None, bee_id
            assert row["mood"] == "content"
            assert list(row["interests"]) == interests
        assert await life_row(life_db, "worker") is None

        async with life_db.begin() as connection:
            await connection.execute(text("""
                UPDATE bee_life SET mood = 'proud', interests = ARRAY['my own thing']
                WHERE bee_id = 'home'
            """))
        await seed_agents(life_db)
        home = await life_row(life_db, "home")
        assert home["mood"] == "proud"
        assert list(home["interests"]) == ["my own thing"]
        assert await life_row(life_db, "scout") is not None

    run(scenario())


# ---------------------------------------------------------------------------
# life.note tool: holder, refusal, max calls and availability.
# ---------------------------------------------------------------------------


@requires_database
def test_every_bee_run_and_team_turn_may_journal(life_db):
    assert "life.note" not in actions.ACTIONS
    assert "life.note" not in actions.VIRTUAL_TOOL_IDS
    known, _, _ = actions._tool_catalog(CallContext.for_person("fixture", is_admin=True))
    assert "life.note" not in known

    async def scenario():
        bee = await make_bee(life_db)
        # A team member may note in its own journal too: it is not household work (G17).
        holder = runner.LifeNote(
            bee_id=bee, run_id=None, automation_kind="team", engine=life_db,
        )
        tool = runner.life_note_tool(holder)
        await tool.handler(life.LifeNoteArguments(kind="considered", text="Weighed both sides."))
        rows = await journal_rows(life_db, bee)
        assert [row["text"] for row in rows] == ["Weighed both sides."]
        async with life_db.begin() as connection:
            await connection.execute(text("DELETE FROM bee_journal WHERE bee_id = :bee"), {"bee": bee})
        selection = runner.select_tools(
            ["fixture.write"], [], {"fixture.write": "write", "life.note": "write"},
            automation_kind="team",
        )
        assert selection.effective == ["life.note"]
        # An ordinary automation is offered life.note and carries the bee's history; its
        # own run is journalled whether or not the bee noted anything.
        person = await make_person(life_db)
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="custom",
            instruction="Say hello.", tools=[],
        )
        model = StubModel(calls=[("life.note", {
            "kind": "decided", "text": "Greet in Danish from now on.",
            "open_thread": "Check whether the Danish greeting lands",
        })])
        state_value, client = fixture_state(life_db, model)
        try:
            finished = await runner.run_automation(state_value, automation_id)
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        offered = json.dumps(model.requests[0].get("tools", []))
        assert "life.note" in offered
        system = model.requests[0]["messages"][0]["content"]
        assert "About you: mood content." in system
        assert "open_thread" in system
        rows = await journal_rows(life_db, bee)
        assert [row["kind"] for row in rows] == ["did", "decided"]
        assert rows[0]["text"].startswith("Ran 'Life automation'")
        assert rows[0]["run_id"] == finished.id

        # The next run remembers the decision and the open thread.
        second = StubModel()
        state_value, client = fixture_state(life_db, second)
        try:
            await runner.run_automation(state_value, automation_id)
        finally:
            await client.aclose()
        system = second.requests[0]["messages"][0]["content"]
        assert "decided: Greet in Danish from now on." in system
        assert "On your mind (open threads you are carrying):" in system
        assert "- Check whether the Danish greeting lands (since" in system

        # A narrowed tool list still keeps the bee's own journal tool.
        explicit_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="custom",
            instruction="Say hello.", tools=["life.note"],
        )
        explicit_model = StubModel()
        state_value, client = fixture_state(life_db, explicit_model)
        try:
            done = await runner.run_automation(state_value, explicit_id)
        finally:
            await client.aclose()
        assert done is not None and done.outcome == "success"
        assert "life.note" in json.dumps(explicit_model.requests[0].get("tools", []))

    run(scenario())


@requires_database
def test_life_note_max_two_calls_and_mood_interest_updates(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        holder = runner.LifeNote(
            bee_id=bee, run_id=None, automation_kind="board_turn", engine=life_db,
        )
        tool = runner.life_note_tool(holder)
        assert tool.access == "write"
        first = await tool.handler(life.LifeNoteArguments(
            kind="noticed", text="First note.", mood="curious", add_interest="tea",
        ))
        assert first.verified is True and first.data["ok"] is True
        second = await tool.handler(life.LifeNoteArguments(
            kind="felt", text="Second note.", drop_interest="tea",
        ))
        assert second.verified is True and second.data["ok"] is True
        assert holder.calls == 2
        with pytest.raises(ValueError, match="already called"):
            await tool.handler(life.LifeNoteArguments(kind="did", text="Third note."))
        rows = await journal_rows(life_db, bee)
        assert [row["text"] for row in rows] == ["Second note.", "First note."]
        stored = await life_row(life_db, bee)
        assert stored["mood"] == "curious"
        assert "tea" not in stored["interests"]

    run(scenario())


# ---------------------------------------------------------------------------
# Board-turn prompts, second turn and automatic did entries.
# ---------------------------------------------------------------------------


@requires_database
def test_life_block_appears_in_board_turn_prompt_with_life_tool(life_db):
    async def scenario():
        await runner.save_hive_settings(life_db, "life-admin", runner.HiveSettings(autonomy=True))
        person = await make_person(life_db, role="admin")
        bee = await make_bee(
            life_db, life_mood="content",
            interests=["how the hive is doing", "tidy automations"],
        )
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="board_turn",
        )
        model = StubModel()
        state_value, client = fixture_state(life_db, model)
        try:
            finished = await runner.run_automation(state_value, automation_id)
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        request = model.requests[0]
        system = request["messages"][0]["content"]
        user = next(m["content"] for m in request["messages"] if m["role"] == "user")
        assert "About you: mood content. You care about: how the hive is doing, tidy automations." in system
        assert "Your last notes, newest first:" in system
        assert life.LIFE_BLOCK_SUFFIX in system
        assert life.LIFE_INSTRUCTION_SUFFIX.strip() in user
        assert "life.note" in json.dumps(request.get("tools", []))

    run(scenario())


@requires_database
def test_second_board_turn_prompt_contains_first_turn_journal_entry(life_db):
    async def scenario():
        await runner.save_hive_settings(life_db, "life-admin", runner.HiveSettings(autonomy=True))
        person = await make_person(life_db, role="admin")
        bee = await make_bee(life_db, interests=["lists"])
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="board_turn",
        )
        first_model = StubModel(calls=[("life.note", {
            "kind": "noticed", "text": "First turn note.", "mood": "curious",
        })])
        state_value, client = fixture_state(life_db, first_model)
        try:
            first = await runner.run_automation(state_value, automation_id)
        finally:
            await client.aclose()
        assert first is not None and first.outcome == "success"
        rows = await journal_rows(life_db, bee)
        assert len(rows) == 1 and rows[0]["kind"] == "noticed"
        assert rows[0]["text"] == "First turn note."

        second_model = StubModel()
        state_value, client = fixture_state(life_db, second_model)
        try:
            second = await runner.run_automation(state_value, automation_id)
        finally:
            await client.aclose()
        assert second is not None and second.outcome == "success"
        system = second_model.requests[0]["messages"][0]["content"]
        assert "About you: mood curious (" in system and "You care about: lists." in system
        assert "- noticed: First turn note. (" in system

    run(scenario())


@requires_database
def test_autonomy_off_writes_nothing(life_db):
    async def scenario():
        person = await make_person(life_db)
        bee = await make_bee(life_db, life_mood="proud", interests=["quiet"])
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="board_turn",
        )
        called = []

        async def no_model(*args, **kwargs):
            called.append(True)
            raise AssertionError("autonomy off must not call the model")

        from unittest.mock import patch

        with patch.object(runner, "run_instruction", no_model):
            skipped = await runner.run_automation(SimpleNamespace(db=life_db), automation_id)
        assert skipped is not None and skipped.outcome == "skipped"
        assert skipped.summary == "Autonomy is off"
        assert called == []
        assert await journal_rows(life_db, bee) == []
        stored = await life_row(life_db, bee)
        assert stored["mood"] == "proud"
        assert list(stored["interests"]) == ["quiet"]
        async with life_db.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM board_posts")) == 0

    run(scenario())


@requires_database
def test_board_post_writes_an_automatic_did_journal_entry(life_db):
    async def scenario():
        await runner.save_hive_settings(life_db, "life-admin", runner.HiveSettings(autonomy=True))
        person = await make_person(life_db, role="admin")
        bee = await make_bee(life_db, life_mood="proud", interests=["quiet"])
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="board_turn",
        )
        model = StubModel(
            calls=[("board.post", {
                "topic": "Life test topic",
                "body": "A short synthetic board post.",
                "reason": "Share a brief note",
            })],
        )
        state_value, client = fixture_state(life_db, model)
        try:
            finished = await runner.run_automation(state_value, automation_id)
        finally:
            await client.aclose()
        assert finished is not None and finished.outcome == "success"
        rows = await journal_rows(life_db, bee)
        assert len(rows) == 1
        assert rows[0]["kind"] == "did"
        assert rows[0]["text"] == "Posted in 'Life test topic'"
        assert rows[0]["run_id"] == finished.id
        stored = await life_row(life_db, bee)
        assert stored["mood"] == "proud"
        assert list(stored["interests"]) == ["quiet"]
        async with life_db.connect() as connection:
            post_run = await connection.scalar(text("""
                SELECT run_id FROM board_posts
                WHERE author_kind = 'bee' AND author_ref = :bee
            """), {"bee": bee})
            assert post_run == finished.id

    run(scenario())


# ---------------------------------------------------------------------------
# Console route, overview and live state mood.
# ---------------------------------------------------------------------------


@requires_database
def test_console_bees_life_route_shape_and_404(life_db):
    async def scenario():
        bee = await make_bee(life_db, life_mood="sleepy", interests=["servers"])
        first = await life.add_note(life_db, bee, "did", "First note.")
        await life.add_note(life_db, bee, "felt", "Second note.", mood="cheerful")
        app = create_app()
        app.state.db = life_db
        app.state.configured_tools = []

        async def admin():
            return {"username": "life-admin", "role": "admin"}

        app.dependency_overrides[auth.require_admin] = admin
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
        ) as client:
            response = await client.get(f"/admin/api/hive/bees/{bee}/life")
            assert response.status_code == 200, response.text
            body = response.json()
            assert set(body) == {
                "mood", "mood_cause", "interests", "journal", "story", "story_updated_at", "threads",
            }
            assert body["mood"] == "cheerful"
            assert body["interests"] == ["servers"]
            assert [item["text"] for item in body["journal"]] == [
                "Second note.", "First note.",
            ]
            assert set(body["journal"][0]) == {"kind", "text", "created_at", "run_id", "importance"}
            assert body["journal"][1]["run_id"] is None
            assert body["journal"][1]["kind"] == "did"
            missing = await client.get("/admin/api/hive/bees/no-such-bee/life")
            assert missing.status_code == 404
            assert missing.json()["detail"]["code"] == "not_found"
        assert first["journal_id"] > 0

    run(scenario())


@requires_database
def test_overview_gains_autonomy_and_social_today(life_db):
    async def scenario():
        await runner.save_hive_settings(life_db, "life-admin", runner.HiveSettings(
            autonomy=True, social_daily_cap=5,
        ))
        person = await make_person(life_db, timezone_name="UTC")
        bee = await make_bee(life_db)
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="board_turn",
        )
        await insert_run(life_db, automation_id=automation_id, bee_id=bee, outcome="success")
        await insert_run(life_db, automation_id=automation_id, bee_id=bee, outcome="failed")
        await insert_run(life_db, automation_id=automation_id, bee_id=bee, outcome="skipped")
        await insert_run(
            life_db, automation_id=automation_id, bee_id=bee, outcome="success",
            started_at=datetime.now(timezone.utc) - timedelta(days=2),
        )
        context = CallContext.for_person(person, is_admin=True, engine=life_db)
        overview = await actions.call("hive.overview", {}, context)
        assert overview["autonomy"] is True
        assert overview["social_today"] == {"used": 2, "cap": 5}
        assert {"counts", "attention", "paused"} <= set(overview)
        assert {"bees", "automations", "runs_today", "changes_today", "needs_you"} <= set(
            overview["counts"])

    run(scenario())


@requires_database
def test_bee_states_include_life_mood(life_db):
    async def scenario():
        curious = await make_bee(life_db, life_mood="curious", interests=["odd facts"])
        plain = await make_bee(life_db)
        states = {item["id"]: item for item in await state.bee_states(life_db)}
        assert states[curious]["mood"] == "curious"
        assert states[plain]["mood"] == "content"

    run(scenario())


# ---------------------------------------------------------------------------
# Continuous history: migration 0063, working memory, recall, story and run notes.
# ---------------------------------------------------------------------------


def test_bee_history_migration_upgrade_downgrade_upgrade():
    async def scenario() -> None:
        url = maintenance_url()
        name = f"bf_w224_life_{uuid.uuid4().hex[:12]}"
        await _admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0')
        engine = create_async_engine(url.set(database=name), poolclass=NullPool)

        async def columns(table: str) -> set[str]:
            async with engine.connect() as connection:
                rows = await connection.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = :table
                """), {"table": table})
                return {str(row[0]) for row in rows}

        try:
            _alembic(url, name, "upgrade", "0063_bee_history")
            assert {"story", "story_through", "story_updated_at", "threads"} <= await columns(
                "bee_life")
            assert "importance" in await columns("bee_journal")
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO bees (id, name, role, mascot, accent, description, skills,
                        prompt, model_role, tool_grants, budget, enabled, rev)
                    VALUES ('migration-history-bee', 'History Bee', 'worker', 'worker',
                        'honey', 'Fixture.', ARRAY[]::text[], '', 'primary',
                        ARRAY[]::text[], '{}'::jsonb, true, 1)
                """))
                await connection.execute(text("""
                    INSERT INTO bee_journal (bee_id, kind, text, importance) VALUES
                        ('migration-history-bee', 'decided', 'Keep it.', 4),
                        ('migration-history-bee', 'did', repeat('x', 500), 2)
                """))
                with pytest.raises(Exception):
                    async with connection.begin_nested():
                        await connection.execute(text("""
                            INSERT INTO bee_journal (bee_id, kind, text, importance)
                            VALUES ('migration-history-bee', 'did', 'x', 9)
                        """))
            _alembic(url, name, "downgrade", "0062_desktop_bee")
            assert "story" not in await columns("bee_life")
            async with engine.connect() as connection:
                rows = (await connection.execute(text("""
                    SELECT kind, char_length(text) FROM bee_journal
                    WHERE bee_id = 'migration-history-bee'
                """))).all()
            assert rows == [("did", 280)]
            _alembic(url, name, "upgrade", "head")
            assert "threads" in await columns("bee_life")
        finally:
            await engine.dispose()
            await _admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    run(scenario())


@requires_database
def test_threads_open_and_close_and_importance_defaults(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        first = await life.add_note(
            life_db, bee, "decided", "Watch the boiler pressure.",
            open_thread="Boiler pressure follow-up",
        )
        assert first["threads"] == ["Boiler pressure follow-up"]
        for index in range(life.THREADS_LIMIT + 2):
            await life.add_note(life_db, bee, "did", f"step {index}", open_thread=f"thread {index}")
        current = await life.get_life(life_db, bee)
        assert len(current["threads"]) == life.THREADS_LIMIT
        assert current["threads"][0]["text"] == "thread 2"
        closed = await life.add_note(life_db, bee, "did", "Done.", close_thread="THREAD 5")
        assert closed["closed_thread"] == "thread 5"
        assert "thread 5" not in closed["threads"]
        rows = {row["text"]: row for row in (await life.get_life(life_db, bee))["journal"]}
        assert rows["Watch the boiler pressure."]["importance"] == 4
        assert rows["Done."]["importance"] == 2
        with pytest.raises(ValueError):
            await life.add_note(life_db, bee, "did", "x", importance=0)

    run(scenario())


@requires_database
def test_recall_brings_back_relevant_and_important_old_notes(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        await life.add_note(
            life_db, bee, "learned", "The parcel courier GLS delivers after 18:00.",
            now=now - timedelta(days=9),
        )
        await life.add_note(
            life_db, bee, "decided", "Never ping about the weather before 7.", importance=5,
            now=now - timedelta(days=8),
        )
        for index in range(life.PROMPT_JOURNAL_LIMIT + 20):
            await life.add_note(
                life_db, bee, "did", f"Routine sweep {index}.", importance=1,
                now=now - timedelta(hours=40 - index),
            )
        block = await life.life_block(
            life_db, bee, now=now, focus="Track the GLS parcel courier today",
        )
        assert "Older memories that may matter now:" in block
        assert "learned: The parcel courier GLS delivers after 18:00." in block
        assert "decided: Never ping about the weather before 7." in block
        assert "It is Wednesday 16 December 2026, 12:00 UTC. You last acted" in block
        recent = block.split("Your last notes, newest first:")[1].split("Older memories")[0]
        assert recent.count("- did: Routine sweep") == life.PROMPT_JOURNAL_LIMIT

    run(scenario())


@requires_database
def test_story_folds_old_notes_once_due_and_appears_in_the_block(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        for index in range(life.PROMPT_JOURNAL_LIMIT + life.FOLD_THRESHOLD - 1):
            await life.add_note(life_db, bee, "did", f"note {index}")
        calls: list[str] = []

        async def write(prompt: str, content: str) -> str:
            calls.append(content)
            return "I started as a helper and learned to keep notes."

        assert await life.fold_story(life_db, bee, write) is False
        assert calls == []
        await life.add_note(life_db, bee, "decided", "Fold now.")
        assert await life.fold_story(life_db, bee, write) is True
        assert "note 0" in calls[0] and "Your story so far:\n(nothing yet)" in calls[0]
        current = await life.get_life(life_db, bee)
        assert current["story"] == "I started as a helper and learned to keep notes."
        assert current["story_through"] > 0
        block = await life.life_block(life_db, bee)
        assert "Your story so far, in your own words:\nI started as a helper" in block
        # Folded notes are not offered again.
        assert await life.fold_story(life_db, bee, write) is False

        async def broken(prompt: str, content: str) -> str:
            raise RuntimeError("model down")

        for index in range(life.FOLD_THRESHOLD + 1):
            await life.add_note(life_db, bee, "did", f"later {index}")
        assert await life.fold_story(life_db, bee, broken) is False
        assert (await life.get_life(life_db, bee))["story"].startswith("I started")

    run(scenario())


def test_run_journal_text_marks_expectation_and_importance():
    automation = SimpleNamespace(title="Parcel tracking", slug="parcels", id=3)
    same = SimpleNamespace(outcome="unchanged", summary="Still in Padborg.", changed=False,
                           delivered=False, id=1)
    news = SimpleNamespace(outcome="success", summary="Out for delivery.", changed=True,
                           delivered=True, id=2)
    broke = SimpleNamespace(outcome="failed", summary="Site down.", changed=False,
                            delivered=False, id=3)
    skipped = SimpleNamespace(outcome="skipped", summary="", changed=False,
                              delivered=False, id=4)
    assert runner.run_journal_text(automation, same, "schedule") == (
        "Ran 'Parcel tracking' — Still in Padborg. (same as last time)")
    assert runner.run_journal_text(automation, news, "manual") == (
        "Ran 'Parcel tracking' (manual) — Out for delivery. (changed since last time) "
        "(told the person)")
    assert runner.run_journal_text(automation, broke, "schedule").startswith(
        "Ran 'Parcel tracking' [failed]")
    assert runner.run_journal_text(automation, skipped, "schedule") is None
    assert runner.run_journal_importance(same) == 1
    assert runner.run_journal_importance(news) == 3
    assert runner.run_journal_importance(broke) == 3


# ---------------------------------------------------------------------------
# Person-scoped history (0064) and the chat persona.
# ---------------------------------------------------------------------------


@requires_database
def test_notes_and_threads_are_scoped_to_their_person(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        await life.add_note(life_db, bee, "did", "Posted a household roundup.")
        await life.add_note(
            life_db, bee, "decided", "Ava's surprise party is on Friday.",
            person_key="ava", open_thread="Book the party venue for Ava",
        )
        await life.add_note(life_db, bee, "learned", "Ben prefers tea.", person_key="ben")
        ava = await life.life_block(life_db, bee, audience="ava")
        ben = await life.life_block(life_db, bee, audience="ben")
        house = await life.life_block(life_db, bee)
        for block in (ava, ben, house):
            assert "Posted a household roundup." in block
        assert "surprise party" in ava and "Book the party venue" in ava
        assert "surprise party" not in ben and "Book the party venue" not in ben
        assert "Ben prefers tea." in ben and "Ben prefers tea." not in ava
        assert "surprise party" not in house and "Ben prefers tea." not in house
        with pytest.raises(ValueError):
            await life.life_block(life_db, bee, audience=life.EVERYONE)
        # Ben cannot close Ava's thread.
        closed = await life.add_note(
            life_db, bee, "did", "Done.", person_key="ben", close_thread="Book the party venue",
        )
        assert closed["closed_thread"] is None
        everyone = await life.get_life(life_db, bee)
        assert len(everyone["journal"]) == 4
        assert await life.get_journal(life_db, bee) == [
            row for row in everyone["journal"] if row["person_key"] is None
        ]

    run(scenario())


@requires_database
def test_only_household_notes_fold_into_the_story(life_db):
    async def scenario():
        bee = await make_bee(life_db)
        for index in range(life.FOLD_THRESHOLD + 5):
            await life.add_note(life_db, bee, "did", f"private {index}", person_key="ava")
        for index in range(life.PROMPT_JOURNAL_LIMIT + life.FOLD_THRESHOLD):
            await life.add_note(life_db, bee, "did", f"house {index}")
        seen: list[str] = []

        async def write(prompt: str, content: str) -> str:
            seen.append(content)
            return "A household story."

        assert await life.fold_story(life_db, bee, write) is True
        assert "house 0" in seen[0]
        assert "private" not in seen[0]

    run(scenario())


@requires_database
def test_chat_persona_reads_and_writes_the_home_assistant_bees_scoped_history(life_db):
    from biflok import persona_history
    from biflok.identity import Principal

    async def scenario():
        async with life_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES ('home-assistant', 'Home Assistant', 'speaker', 'speaker', 'honey', 'x',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 1)
                ON CONFLICT (id) DO NOTHING
            """))
        ava = Principal("ava", "verified", "voice", ("fixture",), "adult")
        stranger = Principal(None, "unknown", "voice", ("fixture",), "adult")
        assert await persona_history.block(life_db, ava, "hello") == ""
        await life.add_note(life_db, "home-assistant", "decided", "Moved the digest to 7.")
        await life.add_note(
            life_db, "home-assistant", "did", "Ava asked about her dentist.", person_key="ava",
        )
        ava_block = await persona_history.block(life_db, ava, "dentist")
        assert ava_block.startswith("<your_history>")
        assert "Moved the digest to 7." in ava_block and "dentist" in ava_block
        stranger_block = await persona_history.block(life_db, stranger, "dentist")
        assert "Moved the digest to 7." in stranger_block and "dentist" not in stranger_block

        turn = SimpleNamespace(
            text="What's on tomorrow?", satellite_id="office", _principal=ava,
        )
        persona_history.remember(SimpleNamespace(db=life_db), turn, "Your dentist at 9.")
        await asyncio.gather(*list(persona_history._TASKS))
        notes = await life.get_journal(life_db, "home-assistant", audience="ava", limit=1)
        assert notes[0]["text"] == (
            'Talked with ava by voice. They said: "What\'s on tomorrow?" I said: '
            '"Your dentist at 9."'
        )
        assert notes[0]["person_key"] == "ava"
        assert persona_history.note_text(turn, "") is None

    run(scenario())


@requires_database
def test_board_turn_notes_stay_out_of_the_chat_persona_history(life_db):
    """Once the assistant takes board turns, its board chatter must not reach conversations."""
    from biflok import persona_history
    from biflok.identity import Principal

    async def scenario():
        async with life_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES ('home-assistant', 'Home Assistant', 'speaker', 'speaker', 'honey', 'x',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 1)
                ON CONFLICT (id) DO NOTHING
            """))
        person = await make_person(life_db, role="admin")
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id="home-assistant", kind="board_turn",
        )
        run_id = await insert_run(
            life_db, automation_id=automation_id, bee_id="home-assistant",
        )
        await life.add_note(
            life_db, "home-assistant", "did", "Posted in 'Kitchen light'.", run_id=run_id,
        )
        await life.add_note(
            life_db, "home-assistant", "did", "Talked with ava. They said: hi.",
            person_key="ava",
        )
        ava = Principal("ava", "verified", "voice", ("fixture",), "adult")
        block = await persona_history.block(life_db, ava, "kitchen light")
        assert block.startswith("<your_history>")
        assert "Posted in 'Kitchen light'." not in block
        assert "Talked with ava" in block
        # The board turn itself still reads its own notes, and the admin view keeps all.
        board_block = await life.life_block(life_db, "home-assistant", audience=None)
        assert "Posted in 'Kitchen light'." in board_block
        everything = await life.get_life(life_db, "home-assistant")
        assert any("Kitchen light" in item["text"] for item in everything["journal"])

    run(scenario())


@requires_database
def test_story_fold_can_keep_social_run_notes_out(life_db):
    async def scenario():
        person = await make_person(life_db, role="admin")
        bee = await make_bee(life_db)
        automation_id = await insert_automation(
            life_db, person_key=person, bee_id=bee, kind="board_turn",
        )
        run_id = await insert_run(life_db, automation_id=automation_id, bee_id=bee)
        await life.add_note(life_db, bee, "did", "Posted in 'Garden'.", run_id=run_id)
        await life.add_note(life_db, bee, "did", "Talked with someone in the house.")
        for index in range(12):
            await life.add_note(life_db, bee, "did", f"Ava note {index}.", person_key="ava")
        # Fourteen notes: the newest twelve fill the prompt window, the oldest two wait.
        _, _, unfiltered = await life.unfolded_notes(life_db, bee)
        texts = [item["text"] for item in unfiltered]
        assert "Posted in 'Garden'." in texts
        assert "Talked with someone in the house." in texts
        _, _, filtered = await life.unfolded_notes(
            life_db, bee, exclude_run_kinds=life.SOCIAL_RUN_KINDS,
        )
        texts = [item["text"] for item in filtered]
        assert "Posted in 'Garden'." not in texts
        assert "Talked with someone in the house." in texts

    run(scenario())


@requires_database
def test_house_snapshot_reaches_only_the_assistants_board_turn(life_db, monkeypatch):
    async def scenario():
        await runner.save_hive_settings(life_db, "life-admin", runner.HiveSettings(autonomy=True))
        person = await make_person(life_db, role="admin")
        async with life_db.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES ('home-assistant', 'Home Assistant', 'speaker', 'speaker', 'honey', 'x',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 1)
                ON CONFLICT (id) DO NOTHING
            """))
        other_bee = await make_bee(life_db)
        assistant_turn = await insert_automation(
            life_db, person_key=person, bee_id="home-assistant", kind="board_turn",
        )
        other_turn = await insert_automation(
            life_db, person_key=person, bee_id=other_bee, kind="board_turn",
        )
        house_text = "<house>\nLights on: kitchen (ceiling).\n</house>"

        class FakeSnapshot:
            @staticmethod
            def block(state):
                return house_text

        monkeypatch.setattr("biflok.hive.runner.house_snapshot", FakeSnapshot)

        async def run_turn(automation_id):
            model = StubModel()
            state_value, client = fixture_state(life_db, model)
            try:
                finished = await runner.run_automation(state_value, automation_id)
            finally:
                await client.aclose()
            assert finished is not None and finished.outcome == "success"
            return next(
                m["content"] for m in model.requests[0]["messages"] if m["role"] == "user"
            )

        assert house_text in await run_turn(assistant_turn)
        assert house_text not in await run_turn(other_turn)

    run(scenario())
