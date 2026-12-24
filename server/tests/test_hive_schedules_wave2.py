"""W2-00a: new schedules start strictly after now and never fire at creation.

Database tests use a disposable PostgreSQL server offered by ``tools/fresh_install_db.py``
(``BIFLOK_FRESH_INSTALL_URL``) and create a database of their own, never the live one.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.hive import automations, morning_brief, seeds
from biflok.hive.automations import AutomationStore
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.schedules import expand_due

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w2_00a_sched_[0-9a-f]{12}")
COPENHAGEN = ZoneInfo("Europe/Copenhagen")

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
    name = f"bf_w2_00a_sched_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    asyncio.run(seed_bees(engine))
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(autouse=True)
def clean(database):
    async def reset():
        async with database.begin() as connection:
            await connection.execute(text(
                "DELETE FROM definition_revisions WHERE kind = 'automation'"
            ))
            await connection.execute(text("DELETE FROM people"))
            await connection.execute(text("DELETE FROM schedules"))

    asyncio.run(reset())
    yield
    asyncio.run(reset())


async def make_person(
    engine, *, timezone_name: str = "UTC", morning: bool = False,
) -> str:
    key = f"wave2-{uuid.uuid4().hex[:10]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'Wave 2 fixture', 'adult', :timezone, true)
        """), {"key": key, "timezone": timezone_name})
        if morning:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'morning_brief', CAST(:value AS jsonb), 'explicit', 1)
            """), {"person": key, "value": json.dumps(
                {"enabled": True, "time": "07:00"},
            )})
    return key


def definition(slug: str, person: str, rrule: str) -> dict:
    return {
        "slug": slug,
        "person_key": person,
        "title": "Daily check",
        "kind": "watch",
        "bee_id": "worker",
        "instruction": "Check the synthetic page for changes.",
        "tools": [],
        "trigger": {
            "type": "schedule", "rrule": rrule, "timezone": "Europe/Copenhagen",
            "until": None,
        },
        "condition": "change",
        "delivery": {"mode": "notify", "channels": None, "quiet_hours": True},
    }


async def fetch_schedule(engine, schedule_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, kind, rrule, timezone, next_run_at, enabled
            FROM schedules WHERE id = :id
        """), {"id": schedule_id})).mappings().one()
        return dict(row)


async def fetch_schedules(engine, person: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, kind, rrule, timezone, next_run_at, enabled
            FROM schedules WHERE person_key = :person ORDER BY id
        """), {"person": person})
        return [dict(row) for row in rows.mappings()]


@requires_database
def test_create_daily_0900_at_1000_starts_tomorrow_0900(database, monkeypatch):
    fixed = datetime(2027, 1, 15, 10, 0, tzinfo=COPENHAGEN)
    monkeypatch.setattr(automations, "_now", lambda: fixed)

    async def scenario():
        person = await make_person(database, timezone_name="Europe/Copenhagen")
        store = AutomationStore(database)
        context = CallContext.for_person(person, is_admin=True, via="console")
        row, _ = await store.create(
            definition(
                f"daily-{uuid.uuid4().hex[:8]}", person,
                "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
            ),
            context=context, reason="Create from wave 2 test",
        )
        schedule = await fetch_schedule(database, row["schedule_id"])
        assert schedule["next_run_at"] == datetime(2027, 1, 16, 8, 0, tzinfo=timezone.utc)

    asyncio.run(scenario())


@requires_database
def test_create_daily_0900_at_0800_starts_today_0900(database, monkeypatch):
    fixed = datetime(2027, 1, 15, 8, 0, tzinfo=COPENHAGEN)
    monkeypatch.setattr(automations, "_now", lambda: fixed)

    async def scenario():
        person = await make_person(database, timezone_name="Europe/Copenhagen")
        store = AutomationStore(database)
        context = CallContext.for_person(person, is_admin=True, via="console")
        row, _ = await store.create(
            definition(
                f"daily-{uuid.uuid4().hex[:8]}", person,
                "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
            ),
            context=context, reason="Create from wave 2 test",
        )
        schedule = await fetch_schedule(database, row["schedule_id"])
        assert schedule["next_run_at"] == datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)

    asyncio.run(scenario())


@requires_database
def test_updating_trigger_uses_first_occurrence_strictly_after_now(database, monkeypatch):
    clock = {"now": datetime(2027, 1, 15, 8, 0, tzinfo=COPENHAGEN)}
    monkeypatch.setattr(automations, "_now", lambda: clock["now"])

    async def scenario():
        person = await make_person(database, timezone_name="Europe/Copenhagen")
        store = AutomationStore(database)
        context = CallContext.for_person(person, is_admin=True, via="console")
        row, _ = await store.create(
            definition(
                f"daily-{uuid.uuid4().hex[:8]}", person,
                "FREQ=DAILY;BYHOUR=11;BYMINUTE=0",
            ),
            context=context, reason="Create from wave 2 test",
        )
        clock["now"] = datetime(2027, 1, 15, 10, 0, tzinfo=COPENHAGEN)
        updated, _ = await store.update(
            row["id"],
            {"trigger": {
                "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=10;BYMINUTE=0",
                "timezone": "Europe/Copenhagen",
            }},
            base_rev=1, context=context, reason="Change schedule trigger",
        )
        schedule = await fetch_schedule(database, updated["schedule_id"])
        assert schedule["next_run_at"] == datetime(2027, 1, 16, 9, 0, tzinfo=timezone.utc)

    asyncio.run(scenario())


@requires_database
def test_morning_brief_seed_does_not_fire_immediately(database):
    fixed = datetime(2027, 1, 15, 17, 11, tzinfo=timezone.utc)

    async def scenario():
        person = await make_person(database, timezone_name="Europe/Copenhagen", morning=True)
        assert await morning_brief.seed_opted_in(database, now=fixed) == 1
        schedules = await fetch_schedules(database, person)
        assert len(schedules) == 1
        schedule = schedules[0]
        assert schedule["next_run_at"] == datetime(2027, 1, 16, 6, 0, tzinfo=timezone.utc)
        assert schedule["next_run_at"] > fixed
        assert await expand_due(database, fixed) == 0

    asyncio.run(scenario())


@requires_database
def test_daily_digest_seed_does_not_fire_immediately(database):
    fixed = datetime(2027, 1, 15, 5, 0, tzinfo=timezone.utc)

    async def scenario():
        person = await make_person(database)
        assert await seeds.seed_daily_digest(database, now=fixed) == 1
        schedules = await fetch_schedules(database, person)
        assert len(schedules) == 1
        schedule = schedules[0]
        assert schedule["next_run_at"] == datetime(2027, 1, 16, 5, 0, tzinfo=timezone.utc)
        assert schedule["next_run_at"] > fixed
        assert await expand_due(database, fixed) == 0

    asyncio.run(scenario())
