"""Automations repository and schedule glue checks on a disposable database."""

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

from biflok.hive.automations import AutomationStore
from biflok.hive.context import CallContext
from biflok.hive.revisions import Conflict, history

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t22_automations_[0-9a-f]{12}")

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
    name = f"bf_t22_automations_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    asyncio.run(_setup(engine))
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


async def _setup(engine):
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind) VALUES ('fixture-auto', 'Fixture Auto', 'adult')
            ON CONFLICT (key) DO NOTHING
        """))


def definition(slug: str) -> dict:
    return {
        "slug": slug,
        "person_key": "fixture-auto",
        "title": "Daily check",
        "kind": "watch",
        "bee_id": "worker",
        "instruction": "Check the synthetic page for changes.",
        "tools": [],
        "trigger": {"type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                    "timezone": "Europe/Copenhagen"},
        "condition": "change",
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
    }


def test_create_update_rrule_sync_conflict_pause_resume_delete_and_revert(database):
    async def run():
        store = AutomationStore(database)
        context = CallContext.for_person("fixture-auto", is_admin=True, via="console")
        row, saved = await store.create(definition(f"daily-{uuid.uuid4().hex[:8]}"),
                                        context=context, reason="Create from test")
        assert saved.rev == 1 and saved.op == "create"
        assert row["schedule_id"] is not None and row["rev"] == 1
        first_schedule = await _schedule(database, row["schedule_id"])
        assert first_schedule["kind"] == "automation" and first_schedule["enabled"] is True
        assert first_schedule["rrule"] == "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
        assert first_schedule["timezone"] == "Europe/Copenhagen"
        first_next = first_schedule["next_run_at"]

        updated, saved = await store.update(
            row["id"], {"trigger": {
                "type": "schedule", "rrule": "FREQ=HOURLY;INTERVAL=5;BYMINUTE=17",
                "timezone": "Europe/Copenhagen",
            }},
            base_rev=1, context=context, reason="Change cadence",
        )
        assert saved.rev == 2 and updated["rev"] == 2
        second_schedule = await _schedule(database, updated["schedule_id"])
        assert second_schedule["rrule"] == "FREQ=HOURLY;INTERVAL=5;BYMINUTE=17"
        assert second_schedule["next_run_at"] != first_next

        stale_row, conflict = await store.update(
            row["id"], {"title": "Stale"}, base_rev=1, context=context, reason="Stale edit",
        )
        assert isinstance(conflict, Conflict) and conflict.rev == 2
        assert stale_row["rev"] == 2

        manual, saved = await store.update(
            row["id"], {"trigger": {"type": "manual"}}, base_rev=2,
            context=context, reason="Only run now",
        )
        assert saved.rev == 3
        disabled = await _schedule(database, manual["schedule_id"])
        assert disabled["enabled"] is False

        paused, saved = await store.pause(row["id"], context=context, reason="Hold it")
        assert paused["status"] == "paused" and saved.rev == 4 and saved.op == "pause"
        assert (await _schedule(database, paused["schedule_id"]))["enabled"] is False

        # Switching back to a schedule and resuming turns it on and recalculates next_run_at.
        back, saved = await store.update(
            row["id"], {"trigger": {
                "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                "timezone": "Europe/Copenhagen", "until": None,
            }},
            base_rev=4, context=context, reason="Back to daily",
        )
        assert saved.rev == 5
        assert (await _schedule(database, back["schedule_id"]))["enabled"] is False
        resumed, saved = await store.resume(row["id"], context=context, reason="Resume")
        assert resumed["status"] == "active" and saved.rev == 6 and saved.op == "resume"
        assert (await _schedule(database, resumed["schedule_id"]))["enabled"] is True

        deleted, saved = await store.delete(row["id"], context=context, reason="Done")
        assert deleted["status"] == "done" and saved.rev == 7 and saved.op == "delete"
        assert (await _schedule(database, deleted["schedule_id"]))["enabled"] is False

        reverted, saved = await store.revert(row["id"], 1, context=context, reason="Undo all")
        assert saved.rev == 8 and saved.op == "revert"
        assert reverted["title"] == "Daily check"
        assert (reverted["trigger"] or {}).get("type") == "schedule"
        assert (await _schedule(database, reverted["schedule_id"]))["enabled"] is True
        revisions = await history(database, "automation", str(row["id"]))
        assert [item["rev"] for item in revisions] == [8, 7, 6, 5, 4, 3, 2, 1]

    asyncio.run(run())


async def _schedule(engine, schedule_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            "SELECT id, kind, title, message, rrule, dtstart, timezone, next_run_at, until, enabled "
            "FROM schedules WHERE id = :id"
        ), {"id": schedule_id})).mappings().one()
        return dict(row)


def test_list_filters_and_scope(database):
    async def run():
        store = AutomationStore(database)
        admin = CallContext.for_person("fixture-auto", is_admin=True, via="console")
        row, _ = await store.create(definition(f"list-{uuid.uuid4().hex[:8]}"),
                                    context=admin, reason="List filter fixture")
        other = CallContext.for_person("other-person", is_admin=False, via="console")
        assert (await store.list(person_key="other-person")) == []
        found = await store.list(person_key="fixture-auto", status="active", text_query="synthetic")
        assert any(item["id"] == row["id"] for item in found)
        assert await store.get(row["id"], person_key="other-person") is None
        assert (await store.get(row["id"], person_key="fixture-auto"))["id"] == row["id"]
        try:
            await store.create(definition(f"denied-{uuid.uuid4().hex[:8]}"), context=other)
        except PermissionError:
            pass
        else:
            raise AssertionError("non-admin created an automation for another person")

    asyncio.run(run())
