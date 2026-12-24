"""UP-72 Morning brief as a Hive digest automation: seed, parity and worker checks."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
import uuid
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import proactive
from biflok.config import Settings
from biflok.hive import morning_brief, runner
from biflok.hive.automations import AutomationStore
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.hive.revisions import history
from biflok.jobs import JobQueue, NewJob
from biflok.package_store import NewPackage, PackageStore
from biflok.schedules import expand_due
from biflok.watches import NewWatch, WatchStore

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t72_brief_[0-9a-f]{12}")
FIXED_NOW = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
DAY_BEFORE = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)
DUE_UTC = datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)  # 07:00 Europe/Copenhagen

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
    name = f"bf_t72_brief_{uuid.uuid4().hex[:12]}"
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


async def create_person(engine, *, timezone_name: str = "Europe/Copenhagen",
                        enabled: bool = True, morning=True,
                        brief_sections: list[str] | None = None,
                        prefix: str = "brief-fixture") -> str:
    key = f"{prefix}-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone, enabled)
            VALUES (:key, 'Brief fixture', 'adult', :timezone, :enabled)
        """), {"key": key, "timezone": timezone_name, "enabled": enabled})
        await connection.execute(text("""
            INSERT INTO person_preferences (person_key, key, value, source, confidence)
            VALUES (:person, 'morning_brief', CAST(:value AS jsonb), 'explicit', 1)
        """), {"person": key, "value": json.dumps(
            {"enabled": morning, "time": "07:00"},
        )})
        if brief_sections is not None:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'brief_sections', CAST(:value AS jsonb), 'explicit', 1)
            """), {"person": key, "value": json.dumps(brief_sections)})
    return key


def make_person(engine, **kwargs) -> str:
    return asyncio.run(create_person(engine, **kwargs))


async def remove_person(engine, person: str) -> None:
    async with engine.begin() as connection:
        ids = list(await connection.scalars(text("""
            SELECT id::text FROM automations WHERE person_key = :person
        """), {"person": person}))
        if ids:
            await connection.execute(text("""
                DELETE FROM definition_revisions
                WHERE kind = 'automation' AND ref = ANY(CAST(:refs AS text[]))
            """), {"refs": ids})
        await connection.execute(text(
            "DELETE FROM jobs WHERE owner = :person OR person_key = :person"
        ), {"person": person})
        await connection.execute(text(
            "DELETE FROM packages WHERE person_key = :person"
        ), {"person": person})
        await connection.execute(text(
            "DELETE FROM automations WHERE person_key = :person"
        ), {"person": person})
        await connection.execute(text(
            "DELETE FROM schedules WHERE person_key = :person"
        ), {"person": person})
        await connection.execute(text(
            "DELETE FROM people WHERE key = :person"
        ), {"person": person})


def cleanup(engine, person: str) -> None:
    asyncio.run(remove_person(engine, person))


async def fetch_jobs(engine, person: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, kind, message, due_at, idempotency_key, status
            FROM jobs WHERE owner = :person ORDER BY id
        """), {"person": person})
        return [dict(row) for row in rows.mappings()]


async def fetch_automation(engine, automation_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(
            text(f"SELECT {runner.AUTOMATION_FIELDS} FROM automations WHERE id = :id"),
            {"id": automation_id},
        )).mappings().one()
        return dict(row)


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
            SELECT seq, kind, name, ok, detail FROM run_steps
            WHERE run_id = :id ORDER BY seq
        """), {"id": run_id})
        return [dict(row) for row in rows.mappings()]


async def create_fixture_content(engine, person: str) -> None:
    await JobQueue(engine).create(person, NewJob(
        kind="reminder", message="Create the VM",
        due_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        idempotency_key=uuid4(),
    ))
    await PackageStore(engine).create(NewPackage(
        person_key=person, carrier="PostNord", number=f"P-{person}", label="Shoes",
        eta=datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc), source="console",
    ))
    store = WatchStore(engine)
    watch = await store.create(NewWatch(
        person_key=person, title="Qwen4 release",
        instruction="Check Hugging Face for a Qwen4 27B release",
    ))
    await store.record_run(
        watch.id, outcome="success", summary="Qwen4 27B is out today",
        started_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
    )


def add_fixture_content(engine, person: str) -> None:
    asyncio.run(create_fixture_content(engine, person))


async def _external(state, person: str, section: str) -> str | None:
    return {
        "weather": "Weather in Aarhus — Cloudy, 5 degrees Celsius",
        "calendar": "Calendar — Dentist",
        "news": "News — Item one, Item two",
    }.get(section)


async def fetch_schedules(engine, person: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, kind, title, message, rrule, dtstart, timezone, next_run_at, enabled
            FROM schedules WHERE person_key = :person ORDER BY id
        """), {"person": person})
        return [dict(row) for row in rows.mappings()]


@requires_database
def test_seed_is_idempotent_per_opted_in_person_and_edits_survive(database):
    person = make_person(database, brief_sections=["packages", "reminders"])
    opted_out = make_person(database, morning=False, prefix="brief-optout")
    disabled = make_person(database, enabled=False, prefix="brief-disabled")
    try:
        async def scenario():
            assert await morning_brief.seed_opted_in(database, now=FIXED_NOW) == 1
            assert await morning_brief.seed_opted_in(database, now=FIXED_NOW) == 0
            async with database.connect() as connection:
                rows = (await connection.execute(text("""
                    SELECT id FROM automations WHERE person_key = :person
                """), {"person": person})).scalars().all()
                assert len(rows) == 1
                auto_id = int(rows[0])
                for other in (opted_out, disabled):
                    assert await connection.scalar(text("""
                        SELECT count(*) FROM automations WHERE person_key = :other
                    """), {"other": other}) == 0
            row = await fetch_automation(database, auto_id)
            assert row["title"] == "Morning brief"
            assert (row["kind"], row["bee_id"], row["status"]) == ("digest", "planner", "active")
            assert row["slug"] == f"morning-brief-{person}"
            assert row["condition"] == "always"
            assert row["tools"] == []
            state_value = json.loads(row["state"]) if isinstance(row["state"], str) else row["state"]
            assert state_value["seeded_from"] == "morning_brief"
            assert state_value["blueprint"] == "daily_digest"
            trigger = json.loads(row["trigger"]) if isinstance(row["trigger"], str) else row["trigger"]
            assert trigger == {
                "type": "schedule", "rrule": "FREQ=DAILY;BYHOUR=7;BYMINUTE=0",
                "timezone": "Europe/Copenhagen", "until": None,
            }
            delivery = json.loads(row["delivery"]) if isinstance(row["delivery"], str) else row["delivery"]
            assert delivery == {"mode": "notify", "channels": None, "quiet_hours": True}
            assert "Summarise what changed in the Hive" in row["instruction"]
            assert "packages, reminders" in row["instruction"]
            schedules = await fetch_schedules(database, person)
            assert len(schedules) == 1
            schedule = schedules[0]
            assert schedule["kind"] == "automation" and schedule["enabled"] is True
            assert schedule["rrule"] == "FREQ=DAILY;BYHOUR=7;BYMINUTE=0"
            assert schedule["timezone"] == "Europe/Copenhagen"
            assert schedule["next_run_at"] == datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
            revs = await history(database, "automation", str(auto_id))
            assert len(revs) == 1
            assert revs[0]["rev"] == 1 and revs[0]["op"] == "seed"
            assert (revs[0]["author_kind"], revs[0]["author_ref"], revs[0]["via"]) == (
                "system", "seed_morning_brief", "migration",
            )
            assert "daily_digest" in revs[0]["reason"]
            assert revs[0]["body"]["seeded_from"] == "morning_brief"
            assert revs[0]["body"]["blueprint"] == "daily_digest"

            store = AutomationStore(database)
            context = CallContext.for_person(person, is_admin=True, via="console")
            updated, saved = await store.update(
                auto_id, {"title": "My morning brief"}, base_rev=1,
                context=context, reason="Person customised the brief",
            )
            assert saved.rev == 2 and updated["title"] == "My morning brief"
            assert await morning_brief.seed_opted_in(database, now=FIXED_NOW) == 0
            assert (await fetch_automation(database, auto_id))["title"] == "My morning brief"
            assert len(await fetch_schedules(database, person)) == 1
            assert [item["rev"] for item in await history(database, "automation", str(auto_id))] == [2, 1]
        asyncio.run(scenario())
    finally:
        for key in (person, opted_out, disabled):
            cleanup(database, key)


@requires_database
def test_morning_brief_timing_message_and_delivery_match_legacy_path(database):
    sections = ["packages", "reminders", "watches", "weather", "calendar", "news"]
    old_person = make_person(database, brief_sections=sections, prefix="brief-old")
    new_person = None
    state = SimpleNamespace(db=database)
    try:
        add_fixture_content(database, old_person)

        async def scenario():
            nonlocal new_person
            with patch.object(proactive, "external_section", _external):
                assert await proactive.schedule_due(
                    database, FIXED_NOW, state=state, legacy=True,
                ) == 1
                old_jobs = [job for job in await fetch_jobs(database, old_person) if job["kind"] == "intention"]
                assert len(old_jobs) == 1
                old_brief = old_jobs[0]
                async with database.begin() as connection:
                    await connection.execute(text("""
                        UPDATE person_preferences
                        SET value = '{"enabled": false, "time": "07:00"}'::jsonb
                        WHERE person_key = :person AND key = 'morning_brief'
                    """), {"person": old_person})
                new_person = await create_person(
                    database, brief_sections=sections, prefix="brief-new",
                )
                await create_fixture_content(database, new_person)
                # Seeded the evening before, so today's 07:00 occurrence is its next run.
                assert await morning_brief.seed_opted_in(database, now=DAY_BEFORE) == 1
                assert await proactive.schedule_due(database, FIXED_NOW, state=state) == 0
                seeded = await fetch_schedules(database, new_person)
                assert len(seeded) == 1
                assert seeded[0]["next_run_at"] == DUE_UTC
                async with database.connect() as connection:
                    new_auto_id = int(await connection.scalar(text("""
                        SELECT id FROM automations WHERE person_key = :person
                            AND kind = 'digest'
                    """), {"person": new_person}))

                disp = runner.RunnerDispatcher(state)
                async def forbidden_model(*args, **kwargs):
                    raise AssertionError("the digest branch must not call the model")
                try:
                    with patch.object(proactive, "external_section", _external), \
                            patch.object(runner, "run_instruction", forbidden_model):
                        assert await expand_due(database, FIXED_NOW, dispatch=disp) == 1
                        await disp.drain()
                finally:
                    await disp.stop()

            new_jobs = [job for job in await fetch_jobs(database, new_person) if job["kind"] == "intention"]
            assert len(new_jobs) == 1
            new_brief = new_jobs[0]
            expected = (
                "Good morning. Packages expected today — Shoes. Reminders — Create the VM. "
                "Watch updates — Qwen4 27B is out today. Weather in Aarhus — Cloudy, 5 degrees "
                "Celsius. Calendar — Dentist. News — Item one, Item two."
            )
            assert old_brief["message"] == expected
            assert new_brief["message"] == old_brief["message"]
            assert old_brief["message"].index("Shoes") < old_brief["message"].index("Create the VM")
            assert new_brief["due_at"] == old_brief["due_at"] == DUE_UTC
            assert new_brief["idempotency_key"] == proactive.brief_idempotency(
                new_person, "morning_brief", "2026-12-06",
            )
            assert old_brief["idempotency_key"] == proactive.brief_idempotency(
                old_person, "morning_brief", "2026-12-06",
            )

            automation = await fetch_automation(database, new_auto_id)
            assert automation["status"] == "active" and automation["runs"] == 1
            state_value = (
                json.loads(automation["state"])
                if isinstance(automation["state"], str) else automation["state"]
            )
            assert state_value["seeded_from"] == "morning_brief"
            runs = await fetch_runs(database, new_auto_id)
            assert len(runs) == 1
            assert (runs[0]["outcome"], runs[0]["delivered"], runs[0]["trigger_kind"]) == (
                "success", True, "schedule",
            )
            assert runs[0]["automation_rev"] == 1 and runs[0]["bee_id"] == "planner"
            kinds = [step["kind"] for step in await fetch_steps(database, runs[0]["id"])]
            assert "note" in kinds and "condition" in kinds and "delivery" in kinds
            assert "model" not in kinds
            schedules = await fetch_schedules(database, new_person)
            assert schedules[0]["next_run_at"] == datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
        asyncio.run(scenario())
    finally:
        for key in [old_person, new_person]:
            if key is not None:
                cleanup(database, key)


@requires_database
def test_worker_tick_does_not_double_send_and_legacy_switch_uses_old_path(database):
    person = make_person(database, brief_sections=["packages", "reminders"])
    state = SimpleNamespace(db=database)
    try:
        add_fixture_content(database, person)

        async def scenario():
            with patch.object(proactive, "external_section", _external):
                # Seeded the evening before, so today's 07:00 occurrence is its next run.
                assert await morning_brief.seed_opted_in(database, now=DAY_BEFORE) == 1
                # Default path: old schedule_due skips the morning brief and keeps the automation.
                assert await proactive.schedule_due(database, FIXED_NOW, state=state) == 0
                assert [job for job in await fetch_jobs(database, person) if job["kind"] == "intention"] == []
                async with database.connect() as connection:
                    auto_id = int(await connection.scalar(text("""
                        SELECT id FROM automations WHERE person_key = :person
                            AND kind = 'digest'
                    """), {"person": person}))
                disp = runner.RunnerDispatcher(state)
                try:
                    with patch.object(proactive, "external_section", _external):
                        assert await expand_due(database, FIXED_NOW, dispatch=disp) == 1
                        await disp.drain()
                finally:
                    await disp.stop()
                intentions = [job for job in await fetch_jobs(database, person) if job["kind"] == "intention"]
                assert len(intentions) == 1
                # The schedule moved on and the old loop still skips morning_brief.
                disp = runner.RunnerDispatcher(state)
                try:
                    with patch.object(proactive, "external_section", _external):
                        assert await expand_due(database, FIXED_NOW, dispatch=disp) == 0
                        await disp.drain()
                finally:
                    await disp.stop()
                assert await proactive.schedule_due(database, FIXED_NOW, state=state) == 0
                # A manual rerun the same day records a run but never queues a second job.
                with patch.object(proactive, "external_section", _external):
                    rerun = await runner.run_automation(
                        state, auto_id, trigger_kind="manual", occurrence=FIXED_NOW,
                    )
                assert rerun is not None and rerun.outcome == "success"
                assert len([job for job in await fetch_jobs(database, person)
                            if job["kind"] == "intention"]) == 1
                assert len(await fetch_runs(database, auto_id)) == 2

                # The legacy switch restores the old direct schedule_due path and seeds nothing.
                legacy_person = await create_person(
                    database, brief_sections=["packages", "reminders"], prefix="brief-legacy",
                )
                try:
                    await create_fixture_content(database, legacy_person)
                    with patch.object(proactive, "external_section", _external):
                        assert await proactive.schedule_due(
                            database, FIXED_NOW, state=state, legacy=True,
                        ) == 1
                    async with database.connect() as connection:
                        assert await connection.scalar(text("""
                            SELECT count(*) FROM automations WHERE person_key = :person
                                AND kind = 'digest'
                        """), {"person": legacy_person}) == 0
                    legacy_jobs = [job for job in await fetch_jobs(database, legacy_person)
                                   if job["kind"] == "intention"]
                    assert len(legacy_jobs) == 1
                    with patch.dict(os.environ, {
                        "BIFLOK_PROACTIVE_LEGACY_MORNING_BRIEF": "true",
                    }):
                        assert await proactive.schedule_due(database, FIXED_NOW, state=state) == 0
                finally:
                    await remove_person(database, legacy_person)
        asyncio.run(scenario())
    finally:
        cleanup(database, person)


@requires_database
def test_digest_branch_respects_pause_all_and_failure_auto_pause(database):
    person = make_person(database, brief_sections=["reminders"])
    state = SimpleNamespace(db=database)
    try:
        async def scenario():
            assert await morning_brief.seed_opted_in(database, now=FIXED_NOW) == 1
            async with database.connect() as connection:
                auto_id = int(await connection.scalar(text("""
                    SELECT id FROM automations WHERE person_key = :person
                        AND kind = 'digest'
                """), {"person": person}))
            author = f"brief-admin-{uuid4().hex[:8]}"
            await runner.save_hive_settings(database, author, runner.HiveSettings(paused=True))
            try:
                called = []

                async def no_model(*args, **kwargs):
                    called.append(True)
                    raise AssertionError("paused morning brief must not run")

                with patch.object(runner, "run_instruction", no_model):
                    paused = await runner.run_automation(state, auto_id)
                assert paused is not None and paused.outcome == "skipped"
                assert "paused" in (paused.summary or "").casefold()
                assert called == []
                assert [job for job in await fetch_jobs(database, person)
                        if job["kind"] == "intention"] == []
                assert (await fetch_automation(database, auto_id))["runs"] == 0

                await runner.save_hive_settings(database, author, runner.HiveSettings(paused=False))
                with patch.object(morning_brief, "build_answer",
                                  AsyncMock(side_effect=RuntimeError("fixture failure"))):
                    for attempt in range(3):
                        failed = await runner.run_automation(state, auto_id)
                        assert failed is not None and failed.outcome == "failed"
                        current = await fetch_automation(database, auto_id)
                        assert current["consecutive_failures"] == attempt + 1
                        expected = "needs_you" if attempt == 2 else "active"
                        assert current["status"] == expected
                assert (await fetch_automation(database, auto_id))["status"] == "needs_you"
                assert (await fetch_schedules(database, person))[0]["enabled"] is False
                async with database.connect() as connection:
                    intentions = await connection.scalar(text("""
                        SELECT count(*) FROM jobs WHERE owner = :person AND kind = 'intention'
                    """), {"person": person})
                assert intentions == 0
            finally:
                await runner.save_hive_settings(database, author, runner.HiveSettings())
                async with database.begin() as connection:
                    await connection.execute(text("DELETE FROM settings WHERE key = 'hive'"))
                    await connection.execute(text(
                        "DELETE FROM settings_revisions WHERE section = 'hive'"
                    ))
        asyncio.run(scenario())
    finally:
        cleanup(database, person)


def test_legacy_morning_brief_setting_defaults_off_and_parses_env(monkeypatch):
    minimal = {
        "BIFLOK_API_KEY": "fixture-api-key",
        "BIFLOK_PRIMARY_URL": "http://primary.fixture/v1",
        "BIFLOK_PRIMARY_MODEL": "fixture-primary-model",
    }
    with patch.dict(os.environ, minimal, clear=True):
        assert Settings.from_env().proactive_legacy_morning_brief is False
        assert proactive.legacy_morning_brief_enabled() is False
    with patch.dict(os.environ, {
        **minimal, "BIFLOK_PROACTIVE_LEGACY_MORNING_BRIEF": "true",
    }, clear=True):
        assert Settings.from_env().proactive_legacy_morning_brief is True
        assert proactive.legacy_morning_brief_enabled() is True
