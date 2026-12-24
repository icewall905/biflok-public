"""Verify opt-in schedules and intention completion on disposable PostgreSQL."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok.db import database_url
from biflok.hive.bees import seed_bees
from biflok.jobs import JobQueue
from biflok.package_store import NewPackage, PackageStore
from biflok.proactive import brief_sections, schedule_due
from biflok.schedules import NewSchedule, ScheduleStore
from biflok.watches import NewWatch, WatchStore

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t72_proactive_[0-9a-f]{12}")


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
    offered = os.getenv(OFFERED)
    if offered is not None:
        url = make_url(offered).set(drivername="postgresql+asyncpg")
        name = f"bf_t72_proactive_{uuid4().hex[:12]}"
        assert DATABASE_NAME.fullmatch(name)
        asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
        _alembic(url, name)
        engine = create_async_engine(url.set(database=name), poolclass=NullPool)
        try:
            asyncio.run(seed_bees(engine))
            yield engine
        finally:
            asyncio.run(engine.dispose())
            asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        return
    if os.getenv("POSTGRES_DB") != "biflok_tool_test":
        pytest.skip("requires disposable PostgreSQL")
    # Every test runs a loop of its own, so no connection may outlive the one that opened it.
    engine = create_async_engine(database_url(), poolclass=NullPool)
    try:
        asyncio.run(seed_bees(engine))
        yield engine
    finally:
        asyncio.run(engine.dispose())


def test_schedule_is_opt_in_idempotent_and_completes(database):
    async def exercise():
        engine = database
        person = f"alex-{uuid4().hex[:12]}"
        params = {"person": person}
        now = datetime(2026, 12, 6, 22, tzinfo=timezone.utc)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind) VALUES (:person, 'Alex', 'adult')
                """), params)
            assert await schedule_due(engine, now) == 0
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO person_preferences (person_key, key, value, source, confidence) VALUES
                    (:person, 'morning_brief', CAST(:brief AS jsonb), 'explicit', 1),
                    (:person, 'weekly_digest', CAST(:digest AS jsonb), 'explicit', 1),
                    (:person, 'brief_sections', '["packages", "reminders"]'::jsonb, 'explicit', 1)
                """), {"person": person, "brief": json.dumps({"enabled": True, "time": "07:00"}),
                        "digest": json.dumps({"enabled": True, "time": "18:00", "weekday": 6})})
            later = now + timedelta(hours=1)
            await PackageStore(engine).create(NewPackage(
                person_key=person, carrier="PostNord", number="fixture", label="Shoes",
                eta=later, source="console",
            ))
            await ScheduleStore(engine).create(NewSchedule(
                person_key=person, title="Create the VM", message="Create the VM", dtstart=later,
            ))
            # The default path seeds the Morning brief automation and leaves only the
            # weekly digest to the old loop.
            assert await schedule_due(engine, now) == 1
            async with engine.connect() as connection:
                automations = await connection.scalar(text("""
                    SELECT count(*) FROM automations WHERE person_key = :person AND kind = 'digest'
                """), params)
                old_briefs = await connection.scalar(text("""
                    SELECT count(*) FROM jobs WHERE person_key = :person
                        AND message LIKE 'Good morning.%'
                """), params)
            assert (automations, old_briefs) == (1, 0)
            # The one-release legacy switch restores the old proactive morning path.
            assert await schedule_due(engine, now, legacy=True) == 1
            assert await schedule_due(engine, now, legacy=True) == 0
            queue = JobQueue(engine)
            for _ in range(2):
                lease = await queue.claim()
                assert lease is not None
                assert await queue.deliver(lease)
            async with engine.connect() as connection:
                statuses = (await connection.scalars(text("""
                    SELECT status FROM jobs WHERE person_key = :person AND kind = 'intention'
                        ORDER BY id
                """), params)).all()
                brief = await connection.scalar(text("""
                    SELECT message FROM jobs WHERE person_key = :person AND message LIKE 'Good morning.%'
                """), params)
            assert statuses == ["delivered", "delivered"]
            assert brief.index("Shoes") < brief.index("Create the VM")
        finally:
            async with engine.begin() as connection:
                refs = list(await connection.scalars(text("""
                    SELECT id::text FROM automations WHERE person_key = :person
                """), params))
                if refs:
                    await connection.execute(text("""
                        DELETE FROM definition_revisions
                        WHERE kind = 'automation' AND ref = ANY(CAST(:refs AS text[]))
                    """), {"refs": refs})
                await connection.execute(text("DELETE FROM jobs WHERE person_key = :person"), params)
                await connection.execute(text("DELETE FROM packages WHERE person_key = :person"), params)
                await connection.execute(text("DELETE FROM automations WHERE person_key = :person"), params)
                await connection.execute(text("DELETE FROM schedules WHERE person_key = :person"), params)
                await connection.execute(text("DELETE FROM people WHERE key = :person"), params)

    asyncio.run(exercise())


def test_the_morning_brief_reads_new_store_watch_updates(database):
    async def exercise():
        engine = database
        person = f"alex-{uuid4().hex[:12]}"
        params = {"person": person}
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind, timezone)
                    VALUES (:person, 'Alex', 'adult', 'UTC')
                """), params)
            store = WatchStore(engine)
            watch = await store.create(NewWatch(
                person_key=person, title="Qwen4 release",
                instruction="Check Hugging Face for a Qwen4 27B release",
            ))
            await store.record_run(
                watch.id, outcome="success", summary="Qwen4 27B is out today",
                started_at=datetime.now(timezone.utc),
            )
            async with engine.connect() as connection:
                assert await connection.scalar(text("""
                    SELECT count(*) FROM watches WHERE person_key = :person
                """), params) == 0
                sections = await brief_sections(connection, person, datetime.now(timezone.utc))
            assert sections["watches"] == "Watch updates — Qwen4 27B is out today"
        finally:
            async with engine.begin() as connection:
                refs = list(await connection.scalars(text("""
                    SELECT id::text FROM automations WHERE person_key = :person
                """), params))
                if refs:
                    await connection.execute(text("""
                        DELETE FROM definition_revisions
                        WHERE kind = 'automation' AND ref = ANY(CAST(:refs AS text[]))
                    """), {"refs": refs})
                await connection.execute(text("DELETE FROM automations WHERE person_key = :person"), params)
                await connection.execute(text("DELETE FROM schedules WHERE person_key = :person"), params)
                await connection.execute(text("DELETE FROM people WHERE key = :person"), params)

    asyncio.run(exercise())
