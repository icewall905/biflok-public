"""Seed the daily what-changed digest automation on a disposable database."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.hive import actions
from biflok.hive.bees import seed_bees, template_body
from biflok.hive.blueprints import DIGEST_RULE, DIGEST_TOOLS
from biflok.hive.context import CallContext
from biflok.hive.revisions import history
from biflok.hive.seeds import (
    DIGEST_DELIVERY,
    DIGEST_INSTRUCTION,
    DIGEST_SLUG,
    DIGEST_TITLE,
    SEED_AUTHOR_REF,
    seed_daily_digest,
)

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t73_digest_[0-9a-f]{12}")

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
    name = f"bf_t73_digest_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        run(seed_bees(engine))
        yield engine
    finally:
        run(engine.dispose())
        run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(autouse=True)
def clean(database):
    async def reset():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM definition_revisions WHERE kind = 'automation'"))
            await connection.execute(text("DELETE FROM people"))
            await connection.execute(text("DELETE FROM schedules"))

    run(reset())
    yield
    run(reset())


async def make_person(engine, *, kind: str = "adult", enabled: bool = True) -> str:
    key = f"person-{uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, enabled)
            VALUES (:key, 'Digest fixture', :kind, :enabled)
        """), {"key": key, "kind": kind, "enabled": enabled})
    return key


async def digest_rows(engine) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT a.*, s.kind AS schedule_kind, s.title AS schedule_title,
                s.rrule AS schedule_rrule, s.timezone AS schedule_timezone,
                s.next_run_at AS schedule_next_run_at, s.enabled AS schedule_enabled
            FROM automations a
            LEFT JOIN schedules s ON s.id = a.schedule_id
            WHERE a.slug = :slug
            ORDER BY a.person_key
        """), {"slug": DIGEST_SLUG})).mappings()
        return [dict(row) for row in rows]


async def digest_row(engine, person_key: str) -> dict:
    rows = [row for row in await digest_rows(engine) if row["person_key"] == person_key]
    assert len(rows) == 1
    return rows[0]


async def insert_parent_run(engine, person_key: str) -> int:
    async with engine.begin() as connection:
        automation_id = int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                condition, delivery, status, rev
            ) VALUES (
                :slug, :person_key, 'Parent run fixture', 'custom', 'coordinator',
                'Parent fixture instruction.', ARRAY[]::text[],
                CAST('{"type": "manual"}' AS jsonb), 'change',
                CAST('{"mode": "notify", "channels": null, "quiet_hours": true}' AS jsonb),
                'active', 1
            ) RETURNING id
        """), {"slug": f"parent-{uuid4().hex[:8]}", "person_key": person_key}))
        return int(await connection.scalar(text("""
            INSERT INTO automation_runs
                (automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
                 finished_at, outcome)
            VALUES (:automation, 1, 'coordinator', 1, 'manual', now(), now(), 'cancelled')
            RETURNING id
        """), {"automation": automation_id}))


@requires_database
def test_seed_daily_digest_is_idempotent_and_has_blueprint_fields(database):
    async def scenario():
        first_person = await make_person(database)
        guest_person = await make_person(database, kind="guest")
        disabled_person = await make_person(database, enabled=False)

        assert await seed_daily_digest(database) == 1
        assert await seed_daily_digest(database) == 0

        rows = await digest_rows(database)
        assert [row["person_key"] for row in rows] == [first_person]
        assert guest_person not in {row["person_key"] for row in rows}
        assert disabled_person not in {row["person_key"] for row in rows}
        assert len(rows) == 1
        async with database.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM schedules")) == 1

        for row in rows:
            assert DIGEST_SLUG in row["slug"] and "daily-what-changed" in row["slug"]
            assert row["title"] == DIGEST_TITLE == "Daily what changed"
            assert row["kind"] == "digest"
            assert row["bee_id"] == "sentinel"
            assert row["instruction"] == DIGEST_INSTRUCTION
            assert "24 hours" in row["instruction"]
            assert "changed in the Hive" in row["instruction"]
            assert "read-only" in row["instruction"]
            assert row["tools"] == list(DIGEST_TOOLS)
            assert row["tools"] == ["hive.automation.list", "hive.automation.history"]
            assert row["trigger"]["type"] == "schedule"
            assert row["trigger"]["rrule"] == DIGEST_RULE == "FREQ=DAILY;BYHOUR=5;BYMINUTE=0"
            assert row["trigger"]["timezone"] == "UTC"
            assert row["condition"] == "always"
            assert row["delivery"] == DIGEST_DELIVERY
            assert row["delivery"]["mode"] == "inbox"
            assert row["status"] == "active"
            assert row["max_runs"] is None
            assert row["rev"] == 1
            assert row["created_by_run"] is None
            assert row["schedule_id"] is not None
            assert row["schedule_kind"] == "automation"
            assert row["schedule_title"] == DIGEST_TITLE
            assert row["schedule_rrule"] == DIGEST_RULE
            assert row["schedule_timezone"] == "UTC"
            assert row["schedule_enabled"] is True
            next_run = row["schedule_next_run_at"]
            assert isinstance(next_run, datetime)
            assert next_run.tzinfo is not None and next_run.utcoffset() == timezone.utc.utcoffset(next_run)
            assert next_run.astimezone(timezone.utc).hour == 5
            assert next_run.astimezone(timezone.utc).minute == 0

            revisions = await history(database, "automation", str(row["id"]))
            assert len(revisions) == 1
            revision = revisions[0]
            assert revision["rev"] == 1 and revision["op"] == "seed"
            assert revision["author_kind"] == "system"
            assert revision["author_ref"] == SEED_AUTHOR_REF == "seed_daily_digest"
            assert revision["via"] == "migration"
            assert revision["reason"] and revision["reason"].strip()
            body = revision["body"]
            assert isinstance(body, dict)
            assert body["slug"] == DIGEST_SLUG
            assert body["person_key"] == row["person_key"]
            assert body["tools"] == list(DIGEST_TOOLS)
            assert body["delivery"]["mode"] == "inbox"

        sentinel_grants = template_body("sentinel")["tool_grants"]
        assert set(DIGEST_TOOLS) <= set(sentinel_grants)
        assert "hive.write" not in sentinel_grants

    run(scenario())


@requires_database
def test_seed_bees_startup_call_path_seeds_digest_idempotently(database):
    async def scenario():
        person = await make_person(database)
        await seed_bees(database)
        await seed_bees(database)
        rows = await digest_rows(database)
        assert [row["person_key"] for row in rows] == [person]
        async with database.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM schedules")) == 1
        revisions = await history(database, "automation", str(rows[0]["id"]))
        assert len(revisions) == 1 and revisions[0]["op"] == "seed"
        assert await seed_daily_digest(database) == 0

    run(scenario())


@requires_database
def test_user_edits_to_the_digest_survive_reseeding(database):
    async def scenario():
        person = await make_person(database)
        await seed_daily_digest(database)
        original = await digest_row(database, person)
        admin = CallContext.for_person(person, is_admin=True, via="console", engine=database)

        updated = await actions.call("hive.automation.update", {
            "id": original["id"], "base_rev": 1,
            "patch": {"title": "My own digest", "instruction": "My custom instruction."},
            "reason": "Customise the digest",
        }, admin)
        assert updated["rev"] == 2
        paused = await actions.call("hive.automation.pause", {
            "id": original["id"], "base_rev": 2, "reason": "Pause the digest",
        }, admin)
        assert paused["status"] == "paused" and paused["rev"] == 3

        assert await seed_daily_digest(database) == 0
        await seed_bees(database)
        row = await digest_row(database, person)
        assert row["id"] == original["id"]
        assert row["title"] == "My own digest"
        assert row["instruction"] == "My custom instruction."
        assert row["status"] == "paused"
        assert row["rev"] == 3
        assert row["schedule_id"] == original["schedule_id"]
        assert row["schedule_enabled"] is False
        async with database.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM schedules")) == 1
        revisions = await history(database, "automation", str(original["id"]))
        assert [item["rev"] for item in revisions] == [3, 2, 1]

    run(scenario())


@requires_database
def test_protected_predicate_matches_only_the_seeded_digest(database):
    async def scenario():
        person = await make_person(database)
        await seed_daily_digest(database)
        seeded = await digest_row(database, person)
        assert actions._is_protected_automation(seeded) is True
        assert DIGEST_SLUG in actions.PROTECTED_AUTOMATION_SLUGS
        for other in (
            {"slug": "daily-auto-search", "title": "Daily auto-search", "kind": "watch"},
            {"slug": "weekly-summary", "title": "Weekly summary", "kind": "digest"},
            {"slug": "custom-thing", "title": "Other", "kind": "custom"},
        ):
            assert actions._is_protected_automation(other) is False

    run(scenario())


@requires_database
def test_g6_blocks_agent_edits_but_allows_human_admin_console(database):
    async def scenario():
        person = await make_person(database)
        await seed_daily_digest(database)
        digest = await digest_row(database, person)
        async with database.connect() as connection:
            grants = list(await connection.scalar(text(
                "SELECT tool_grants FROM bees WHERE id = 'coordinator'"
            )))
        assert any(grant in {"hive.write", "hive.*"} for grant in grants)

        bee_context = CallContext.for_bee(
            "coordinator", person, is_admin=True, via="chat", engine=database,
        )
        forbidden_calls = (
            ("hive.automation.update", {
                "id": digest["id"], "base_rev": 1,
                "patch": {"title": "Agent edit"}, "reason": "Agent tries to edit the digest",
            }),
            ("hive.automation.pause", {
                "id": digest["id"], "reason": "Agent tries to pause the digest",
            }),
            ("hive.automation.delete", {
                "id": digest["id"], "reason": "Agent tries to delete the digest",
            }),
            ("hive.automation.revert", {
                "id": digest["id"], "to_rev": 1, "reason": "Agent tries to revert the digest",
            }),
        )
        for name, arguments in forbidden_calls:
            with pytest.raises(actions.ActionError) as error:
                await actions.call(name, arguments, bee_context)
            assert error.value.code == "forbidden"
            assert "protected" in error.value.message

        run_id = await insert_parent_run(database, person)
        run_context = CallContext(
            person_key=person, is_admin=True, via="chat", author_kind="run",
            author_ref=str(run_id), run_id=run_id, engine=database,
        )
        with pytest.raises(actions.ActionError) as error:
            await actions.call("hive.automation.update", {
                "id": digest["id"], "base_rev": 1,
                "patch": {"title": "Run edit"}, "reason": "Run tries to edit the digest",
            }, run_context)
        assert error.value.code == "forbidden"
        assert "protected" in error.value.message

        unchanged = await digest_row(database, person)
        assert unchanged["title"] == DIGEST_TITLE
        assert unchanged["status"] == "active" and unchanged["rev"] == 1

        human = CallContext.for_person(person, is_admin=True, via="console", engine=database)
        updated = await actions.call("hive.automation.update", {
            "id": digest["id"], "base_rev": 1,
            "patch": {"title": "Human edited digest"},
            "reason": "Human admin edits the digest",
        }, human)
        assert updated["rev"] == 2
        paused = await actions.call("hive.automation.pause", {
            "id": digest["id"], "base_rev": 2, "reason": "Human admin pauses the digest",
        }, human)
        assert paused["status"] == "paused" and paused["rev"] == 3
        row = await digest_row(database, person)
        assert row["title"] == "Human edited digest"
        assert row["status"] == "paused"

    run(scenario())


@requires_database
def test_seed_bees_adds_digest_grants_to_an_untouched_sentinel(database):
    async def scenario():
        async with database.begin() as connection:
            await connection.execute(text("DELETE FROM definition_revisions WHERE kind = 'bee' AND ref = 'sentinel'"))
            await connection.execute(text("""
                UPDATE bees SET tool_grants = ARRAY['mail.search', 'mail.read']::text[],
                    seeded_from = 'sentinel', rev = 1, prompt = :prompt
                WHERE id = 'sentinel'
            """), {"prompt": template_body("sentinel")["prompt"]})
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                VALUES ('bee', 'sentinel', 1, CAST(:body AS jsonb), 'seed', 'system',
                    'seed_bees', 'migration', 'Seed sentinel brand template')
            """), {"body": '{"id": "sentinel", "rev": 1, "tool_grants": ["mail.search", "mail.read"]}'})
        await seed_bees(database)
        async with database.connect() as connection:
            row = (await connection.execute(text(
                "SELECT tool_grants, rev FROM bees WHERE id = 'sentinel'"
            ))).mappings().one()
        assert "hive.automation.list" in row["tool_grants"]
        assert "hive.automation.history" in row["tool_grants"]
        assert row["rev"] == 2
        revisions = await history(database, "bee", "sentinel")
        assert [item["rev"] for item in revisions[:2]] == [2, 1]
        assert revisions[0]["op"] == "update"
        await seed_bees(database)
        async with database.connect() as connection:
            assert await connection.scalar(text("SELECT rev FROM bees WHERE id = 'sentinel'")) == 2

    run(scenario())
