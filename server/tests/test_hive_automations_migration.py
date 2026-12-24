"""UP-21 migration checks: watch backfill and clean downgrade on a disposable database."""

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

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t21_automations_[0-9a-f]{12}")

requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def maintenance_url() -> URL:
    value = os.environ.get(OFFERED)
    if value is None:
        pytest.skip("no disposable database")
    url = make_url(value).set(drivername="postgresql+asyncpg")
    assert url.database == "postgres"
    return url


async def _admin(url: URL, statement: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


def _alembic(url: URL, database: str, *command: str) -> None:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "",
        "POSTGRES_DB": database,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *command],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr or result.stdout


async def _run(url: URL, statements: list[tuple[str, dict | None]]) -> list:
    engine = create_async_engine(url, poolclass=NullPool)
    output = []
    try:
        async with engine.begin() as connection:
            for statement, values in statements:
                result = await connection.execute(text(statement), values or {})
                output.append(result.scalar() if result.returns_rows else result.rowcount)
    finally:
        await engine.dispose()
    return output


def _fetch(url: URL, statement: str, values: dict | None = None) -> list[dict]:
    async def run():
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                result = await connection.execute(text(statement), values or {})
                return [dict(row) for row in result.mappings()]
        finally:
            await engine.dispose()
    return asyncio.run(run())


def test_watch_backfill_carries_every_field_and_downgrade_is_clean():
    url = maintenance_url()
    name = f"bf_t21_automations_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    db_url = url.set(database=name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    try:
        _alembic(url, name, "upgrade", "0046_hive_core")
        person = "fixture-hive"
        until = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)
        asyncio.run(_run(db_url, [
            ("INSERT INTO people (key, display_name, kind) VALUES (:key, 'Fixture Hive', 'adult')",
             {"key": person}),
        ]))
        fixtures = [
            # instruction, title, tools, rrule, tz, condition, match_hint
            ("Read https://example.test/page and tell me what changed", "Page watch",
             ["web_search", "web.fetch"], "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "Europe/Copenhagen",
             "change", "changed lines"),
            ("Search for new qwen releases", "Search watch",
             ["web_search", "web.fetch"], "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "UTC", "always", None),
            ("Track parcel 123 at https://example.test/track and tell me where it is", "Parcel",
             ["web_search", "web.fetch"], "FREQ=HOURLY;INTERVAL=2", "Europe/Copenhagen",
             "change", "eta"),
            ("Read the price of tea at https://example.test/tea", "Price",
             ["web_search", "web.fetch"], "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "Europe/Copenhagen",
             "change", None),
            ("Search my mail for new messages from Boss about budget", "Mail",
             ["mail.search", "mail.read"], "FREQ=MINUTELY;INTERVAL=15", "Europe/Copenhagen",
             "change", "from Boss"),
            ("Do something bespoke", "Custom", [], "FREQ=WEEKLY;BYDAY=MO;BYHOUR=8", "UTC",
             "always", "custom hint"),
        ]
        watch_ids = []
        schedule_ids = []
        for index, (instruction, title, tools, rrule, tz, condition, hint) in enumerate(fixtures):
            schedule_id = asyncio.run(_run(db_url, [(
                """
                INSERT INTO schedules (person_key, kind, title, message, rrule, dtstart, timezone,
                    next_run_at, until, created_by)
                VALUES (:person, 'watch', :title, :message, :rrule, now(), :tz, now() + interval '1 hour',
                    :until, 'console') RETURNING id
                """,
                {"person": person, "title": title, "message": instruction, "rrule": rrule,
                 "tz": tz, "until": until if index == 0 else None},
            )]))[0]
            schedule_ids.append(schedule_id)
            watch_id = asyncio.run(_run(db_url, [(
                """
                INSERT INTO watches (person_key, title, instruction, schedule_id, tools, condition,
                    match_hint, state, last_run_at, last_result, status, expires_at, max_runs, runs)
                VALUES (:person, :title, :instruction, :schedule_id, CAST(:tools AS text[]), :condition,
                    :hint, CAST(:state AS jsonb), now() - interval '1 hour', :result, :status, :expires,
                    50, 7) RETURNING id
                """,
                {"person": person, "title": title, "instruction": instruction,
                 "schedule_id": schedule_id, "tools": tools, "condition": condition,
                 "hint": hint, "state": json.dumps({"last_uid": 42}),
                 "result": f"last result {index}", "status": "paused" if index == 5 else "active",
                 "expires": until if index == 0 else None},
            )]))[0]
            watch_ids.append(watch_id)
            asyncio.run(_run(db_url, [(
                """
                INSERT INTO watch_runs (watch_id, started_at, duration_ms, outcome, summary, changed)
                VALUES (:watch_id, now() - interval '1 hour', 1250.5, 'success', :summary, true)
                """,
                {"watch_id": watch_id, "summary": f"run {index}"},
            )]))

        _alembic(url, name, "upgrade", "head")
        automations = _fetch(db_url, "SELECT * FROM automations ORDER BY legacy_watch_id")
        assert len(automations) == 6
        expected_bee = {
            "Page watch": "scout", "Search watch": "scout", "Parcel": "sentinel",
            "Price": "scout", "Mail": "sentinel", "Custom": "worker",
        }
        for automation, schedule_id, watch_id in zip(automations, schedule_ids, watch_ids):
            assert automation["kind"] == "watch"
            assert automation["legacy_watch_id"] == watch_id
            assert automation["bee_id"] == expected_bee[automation["title"]]
            assert automation["schedule_id"] == schedule_id
            assert automation["rev"] == 1
            assert automation["consecutive_failures"] == 0
            assert automation["runs"] == 7
            assert automation["max_runs"] == 50
            assert automation["title"]
            assert automation["trigger"]["type"] == "schedule"
            assert automation["trigger"]["rrule"] and automation["trigger"]["timezone"]
            assert automation["delivery"] == {"mode": "notify", "channels": None, "quiet_hours": True}
        assert automations[0]["trigger"]["until"] is not None
        assert automations[5]["status"] == "paused"
        assert automations[0]["match_hint"] == "changed lines"

        schedules = _fetch(db_url, "SELECT id, kind FROM schedules ORDER BY id")
        assert {row["kind"] for row in schedules} == {"automation"}
        revisions = _fetch(db_url, """
            SELECT kind, ref, rev, op, author_kind, author_ref, via, reason
            FROM definition_revisions WHERE kind = 'automation' ORDER BY id
        """)
        assert len(revisions) == 6
        assert all(row["op"] == "seed" and row["via"] == "migration" for row in revisions)
        assert {row["ref"] for row in revisions} == {str(item["id"]) for item in automations}
        runs = _fetch(db_url, "SELECT * FROM automation_runs ORDER BY id")
        assert len(runs) == 6
        assert all(row["trigger_kind"] == "schedule" and row["outcome"] == "success" for row in runs)
        assert all(row["automation_rev"] == 1 and row["bee_rev"] == 1 for row in runs)
        assert all("automation_id" in row and "bee_id" in row for row in runs)
        bees = _fetch(db_url, "SELECT id FROM bees ORDER BY id")
        assert [row["id"] for row in bees] == ["scout", "sentinel", "worker"]
        assert len(_fetch(db_url, "SELECT id FROM watches")) == 6
        assert len(_fetch(db_url, "SELECT id FROM watch_runs")) == 6

        _alembic(url, name, "downgrade", "0046_hive_core")
        tables = {row["table_name"] for row in _fetch(
            db_url, "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
        assert not ({"automations", "automation_runs", "run_steps"} & tables)
        assert len(_fetch(db_url, "SELECT id FROM watches")) == 6
        assert len(_fetch(db_url, "SELECT id FROM watch_runs")) == 6
        assert {row["kind"] for row in _fetch(db_url, "SELECT kind FROM schedules")} == {"watch"}
        assert _fetch(db_url, "SELECT id FROM bees") == []
        assert _fetch(db_url, "SELECT id FROM definition_revisions") == []
        _alembic(url, name, "upgrade", "head")
        assert len(_fetch(db_url, "SELECT id FROM automations")) == 6
    finally:
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
