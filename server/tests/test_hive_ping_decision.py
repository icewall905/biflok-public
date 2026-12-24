"""W2-13 ping decision tests: notify.decide levels, probe default, digest and Morning brief.

Every fixture is synthetic. The model is a scripted ``httpx.MockTransport`` and no live
Home Assistant, Matrix, notification, GitHub, registry or web request is made.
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
from types import SimpleNamespace
import uuid
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import auth
from biflok.api import create_app
from biflok.config import Backend, Settings
from biflok.hive import actions, digest as hive_digest, morning_brief, probes, runner
from biflok.hive.bees import seed_bees
from biflok.hive.context import CallContext
from biflok.hive.probes.base import Change, Observation, ProbeContext
from biflok.hive.probes.rate import RateLimit
from biflok.notify import NotificationSettings, notify_pending, save_notifications
from biflok.tools.policy import Approvals

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_w213_ping_[0-9a-f]{12}")
MIGRATION_DATABASE = "bf_w213_migration_"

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


@pytest.fixture(scope="module")
def database():
    url = maintenance_url()
    name = f"bf_w213_ping_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name, "upgrade", "head")
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    asyncio.run(seed_bees(engine))
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


async def _create_person(
    engine, *, timezone_name: str = "Europe/Copenhagen", prefix: str = "ping-fixture",
) -> str:
    key = f"{prefix}-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO people (key, display_name, kind, timezone)
            VALUES (:key, 'Ping fixture', 'adult', :timezone)
        """), {"key": key, "timezone": timezone_name})
    return key


@pytest.fixture
def owner(database):
    key = asyncio.run(_create_person(database))
    yield key

    async def cleanup():
        async with database.begin() as connection:
            await connection.execute(text("""
                DELETE FROM definition_revisions
                WHERE kind = 'automation' AND ref IN (
                    SELECT id::text FROM automations WHERE person_key = :person
                )
            """), {"person": key})
            await connection.execute(text("""
                DELETE FROM jobs WHERE owner = :person OR person_key = :person
            """), {"person": key})
            await connection.execute(text("""
                DELETE FROM automations WHERE person_key = :person
            """), {"person": key})
            await connection.execute(text("""
                DELETE FROM schedules WHERE person_key = :person
            """), {"person": key})
            await connection.execute(text(
                "DELETE FROM people WHERE key = :person"
            ), {"person": key})
            await connection.execute(text(
                "DELETE FROM bees WHERE id LIKE 'ping-bee-%'"
            ))

    asyncio.run(cleanup())


async def _create_bee(engine, *, grants: list[str]) -> str:
    bee_id = f"ping-bee-{uuid4().hex[:8]}"
    async with engine.begin() as connection:
        await connection.execute(text("""
            INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                model_role, tool_grants, budget, enabled, rev)
            VALUES (:id, 'Ping Bee', 'worker', 'worker', 'honey', 'Fixture bee.',
                ARRAY[]::text[], '', 'primary', :grants, '{}'::jsonb, true, 1)
        """), {"id": bee_id, "grants": list(grants)})
    return bee_id


async def _create_automation(
    engine,
    owner: str,
    *,
    bee_id: str = "worker",
    tools: list[str] | None = None,
    condition: str = "change",
    kind: str = "custom",
    slug: str | None = None,
    title: str = "Ping fixture",
    state: dict | None = None,
    probe: dict | None = None,
) -> int:
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                schedule_id, condition, match_hint, delivery, budget, probe, state, status,
                expires_at, max_runs, runs, consecutive_failures, rev
            ) VALUES (
                :slug, :owner, :title, :kind, :bee_id, 'Check the fixture.', :tools,
                '{"type": "manual"}'::jsonb, NULL, :condition, NULL,
                '{"mode": "notify", "channels": null, "quiet_hours": true}'::jsonb,
                NULL, CAST(:probe AS jsonb), CAST(:state AS jsonb), 'active',
                NULL, NULL, 0, 0, 1
            ) RETURNING id
        """), {
            "slug": slug or f"ping-auto-{uuid4().hex[:10]}", "owner": owner,
            "kind": kind, "bee_id": bee_id, "tools": list(tools or []),
            "condition": condition, "probe": json.dumps(probe) if probe is not None else None,
            "state": json.dumps(state or {}), "title": title,
        }))


async def _fetch_jobs(engine, owner: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, kind, message, due_at, status, notify_status, notified_at
            FROM jobs WHERE owner = :owner ORDER BY id
        """), {"owner": owner})
        return [dict(row) for row in rows.mappings()]


async def _fetch_digest_rows(engine, owner: str) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, person_key, automation_id, run_id, bee_id, text, created_at, delivered_at
            FROM digest_items WHERE person_key = :owner ORDER BY created_at, id
        """), {"owner": owner})
        return [dict(row) for row in rows.mappings()]


async def _fetch_steps(engine, run_id: int) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT seq, kind, name, ok, detail FROM run_steps
            WHERE run_id = :id ORDER BY seq
        """), {"id": run_id})
        return [dict(row) for row in rows.mappings()]


class DecisionModel:
    """Call notify.decide with each scripted argument set, then return a final answer."""

    def __init__(
        self, decisions: list[dict], *, status: str = "Found something.",
        message: str = "A useful thing happened.", notify: bool = False,
    ) -> None:
        self.decisions = list(decisions)
        self.status = status
        self.message = message
        self.notify = notify
        self.sent = 0
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if self.sent < len(self.decisions):
            arguments = self.decisions[self.sent]
            self.sent += 1
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None,
                "tool_calls": [{
                    "id": f"call-{self.sent}", "type": "function",
                    "function": {
                        "name": "notify.decide",
                        "arguments": json.dumps(arguments),
                    },
                }],
            }, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps({
                "status": self.status, "key_facts": {"fixture": True},
                "notify": self.notify, "message": self.message,
            }),
            "finish_reason": "stop",
        }}]})


class PlainModel:
    """Return one final structured answer without calling any tool."""

    def __init__(self, *, status: str = "Summary.", message: str = "Summary.") -> None:
        self.status = status
        self.message = message

    def __call__(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps({
                "status": self.status, "key_facts": {"fixture": True},
                "notify": False, "message": self.message,
            }),
            "finish_reason": "stop",
        }}]})


def make_state(database, model) -> tuple[SimpleNamespace, httpx.AsyncClient]:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(model), base_url="http://model.test/v1",
    )
    state = SimpleNamespace(
        client=client,
        settings=Settings(
            api_key="fixture",
            primary=Backend(url="http://model.test/v1", model="fixture"),
            tool_rounds=4,
        ),
        approvals=Approvals(b"fixture-key"),
        configured_tools=[],
        db=database,
        bridge=None,
    )
    return state, client


async def _run_decision(
    database, owner: str, decision: dict, *, condition: str = "change",
    decisions: list[dict] | None = None, model: DecisionModel | None = None,
):
    bee_id = await _create_bee(database, grants=["notify.decide"])
    automation_id = await _create_automation(
        database, owner, bee_id=bee_id, tools=[], condition=condition,
    )
    scripted = model or DecisionModel(decisions or [decision])
    state, client = make_state(database, scripted)
    try:
        run = await runner.run_automation(state, automation_id)
    finally:
        await client.aclose()
    return automation_id, bee_id, run, scripted


# ---------------------------------------------------------------------------
# One test per level.
# ---------------------------------------------------------------------------


@requires_database
def test_ping_now_uses_todays_notification_path_and_overrides_decide(database, owner):
    async def scenario():
        decision = {
            "level": "now", "message": "The boiler is leaking.",
            "why": "Needs attention today.",
        }
        automation_id, bee_id, run, _ = await _run_decision(
            database, owner, decision, condition="change",
        )
        assert run is not None and run.outcome == "success"
        assert (run.ping, run.ping_reason) == ("now", "Needs attention today.")
        assert run.delivered is True
        jobs = [job for job in await _fetch_jobs(database, owner) if job["kind"] == "intention"]
        assert [job["message"] for job in jobs] == ["The boiler is leaking."]
        assert await _fetch_digest_rows(database, owner) == []
        steps = await _fetch_steps(database, run.id)
        note = next(
            step for step in steps
            if step["kind"] == "note" and step["name"] == "notify.decide"
        )
        assert note["detail"]["level"] == "now"
        assert note["detail"]["message"] == "The boiler is leaking."
        assert note["detail"]["why"] == "Needs attention today."
        assert note["detail"]["notified"] is True
        detail = await actions.call("hive.run.get", {"id": run.id}, CallContext.for_person(
            owner, is_admin=True, engine=database,
        ))
        assert detail["ping"] == "now" and detail["ping_reason"] == "Needs attention today."

    asyncio.run(scenario())


@requires_database
def test_ping_digest_queues_a_digest_item_and_does_not_notify(database, owner):
    async def scenario():
        decision = {
            "level": "digest", "message": "A new firmware version appeared.",
            "why": "Worth mentioning tomorrow.",
        }
        automation_id, bee_id, run, _ = await _run_decision(
            database, owner, decision, condition="change",
        )
        assert run is not None and run.outcome == "success"
        assert (run.ping, run.ping_reason) == ("digest", "Worth mentioning tomorrow.")
        assert run.delivered is False
        assert await _fetch_jobs(database, owner) == []
        rows = await _fetch_digest_rows(database, owner)
        assert len(rows) == 1
        row = rows[0]
        assert row["text"] == "A new firmware version appeared."
        assert row["bee_id"] == bee_id
        assert row["automation_id"] == automation_id
        assert row["run_id"] == run.id
        assert row["delivered_at"] is None
        steps = await _fetch_steps(database, run.id)
        note = next(
            step for step in steps
            if step["kind"] == "note" and step["name"] == "notify.decide"
        )
        assert note["detail"]["level"] == "digest"
        assert note["detail"]["digest_item_id"] == row["id"]
        listed = await actions.call(
            "hive.digest.list", {}, CallContext.for_person(owner, engine=database),
        )
        assert [item["id"] for item in listed["items"]] == [row["id"]]

    asyncio.run(scenario())


@requires_database
def test_ping_log_does_nothing_and_notifies_nobody(database, owner):
    async def scenario():
        decision = {
            "level": "log", "message": "A disk filled up but was cleaned.",
            "why": "No action needed.",
        }
        automation_id, bee_id, run, _ = await _run_decision(
            database, owner, decision, condition="change",
        )
        assert run is not None and run.outcome == "success"
        assert (run.ping, run.ping_reason) == ("log", "No action needed.")
        assert run.delivered is False
        assert await _fetch_jobs(database, owner) == []
        assert await _fetch_digest_rows(database, owner) == []
        steps = await _fetch_steps(database, run.id)
        note = next(
            step for step in steps
            if step["kind"] == "note" and step["name"] == "notify.decide"
        )
        assert note["detail"]["level"] == "log"
        assert note["detail"]["message"] == "A disk filled up but was cleaned."

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Tool contract: second call refused, availability, not an action.
# ---------------------------------------------------------------------------


def test_second_notify_decide_call_is_refused_and_the_first_stands():
    holder = runner.PingDecision()
    tool = runner.notify_decide_tool(holder)
    first = runner.NotifyDecideArguments(
        level="digest", message="  A thing happened.  ", why="  Later.  ",
    )
    result = asyncio.run(tool.handler(first))
    assert result.data == {"ok": True, "level": "digest"}
    assert holder.decision == {
        "level": "digest", "message": "A thing happened.", "why": "Later.",
    }
    second = runner.NotifyDecideArguments(
        level="now", message="A louder thing.", why="Now.",
    )
    with pytest.raises(ValueError, match="already called"):
        asyncio.run(tool.handler(second))
    assert holder.decision["level"] == "digest"
    assert holder.decision["message"] == "A thing happened."
    with pytest.raises(Exception):
        runner.NotifyDecideArguments(level="digest", message="x", why="y", extra=1)
    with pytest.raises(Exception):
        runner.NotifyDecideArguments(level="digest", message="   ", why="y")


@requires_database
def test_second_call_through_the_model_is_an_error_and_keeps_the_first(database, owner):
    async def scenario():
        decisions = [
            {"level": "digest", "message": "First choice.", "why": "Once."},
            {"level": "now", "message": "Second choice.", "why": "Twice."},
        ]
        automation_id, _, run, scripted = await _run_decision(
            database, owner, decisions[0], decisions=decisions,
        )
        assert run is not None and run.outcome == "success"
        assert run.ping == "digest"
        assert len(scripted.decisions) == 2 and scripted.sent == 2
        rows = await _fetch_digest_rows(database, owner)
        assert [row["text"] for row in rows] == ["First choice."]
        assert await _fetch_jobs(database, owner) == []

    asyncio.run(scenario())


@requires_database
def test_notify_decide_is_only_available_when_the_bee_is_granted(database, owner):
    async def scenario():
        decision = {
            "level": "digest", "message": "Granted agent note.", "why": "Has the tool.",
        }
        granted_bee = await _create_bee(database, grants=["notify.decide"])
        granted_auto = await _create_automation(
            database, owner, bee_id=granted_bee, tools=[], condition="change",
        )
        state, client = make_state(database, DecisionModel([decision]))
        try:
            granted = await runner.run_automation(state, granted_auto)
        finally:
            await client.aclose()
        assert granted is not None and granted.ping == "digest"
        granted_steps = await _fetch_steps(database, granted.id)
        tools_step = next(step for step in granted_steps if step["name"] == "tools")
        assert "notify.decide" in tools_step["detail"]["effective"]

        ungranted_bee = await _create_bee(database, grants=["web_search"])
        ungranted_auto = await _create_automation(
            database, owner, bee_id=ungranted_bee, tools=[], condition="change",
        )
        state, client = make_state(database, DecisionModel([decision]))
        try:
            ungranted = await runner.run_automation(state, ungranted_auto)
        finally:
            await client.aclose()
        assert ungranted is not None and ungranted.ping is None
        u_steps = await _fetch_steps(database, ungranted.id)
        u_tools = next(step for step in u_steps if step["name"] == "tools")
        assert "notify.decide" not in u_tools["detail"]["effective"]
        # Only the bee's own journal tool remains for a bee granted nothing.
        assert u_tools["detail"]["effective"] == ["life.note"]

    asyncio.run(scenario())


def test_notify_decide_is_not_an_action_chat_tool_or_mcp_tool():
    assert "notify.decide" not in actions.ACTIONS
    assert "notify.decide" not in actions.VIRTUAL_TOOL_IDS
    context = CallContext.for_person("fixture", is_admin=True)
    known, access, _ = actions._tool_catalog(context)
    assert "notify.decide" not in known
    assert "hive.digest.list" in actions.ACTIONS
    assert actions.ACTIONS["hive.digest.list"].access == "read"


# ---------------------------------------------------------------------------
# Probe default, Morning brief, daily digest carry and quiet hours.
# ---------------------------------------------------------------------------


class FakeProbeKind:
    name = "fixture_default_ping"
    spec = object
    rate = RateLimit(calls=100, per_seconds=60)

    def __init__(self) -> None:
        self.calls = 0

    async def fetch(self, spec, http, ctx: ProbeContext) -> Observation:
        self.calls += 1
        return Observation(value={"version": "1.0"}, display="v1.0")

    def compare(self, before, after, spec) -> Change | None:
        return None


@requires_database
def test_probe_without_a_decision_defaults_to_digest(database, owner):
    async def scenario():
        kind = FakeProbeKind()
        probes.KINDS[kind.name] = kind
        probes.reset(kind.name)
        try:
            automation_id = await _create_automation(
                database, owner, bee_id="worker", tools=[], condition="change",
                probe={"kind": kind.name},
            )

            async def boom(*args, **kwargs):
                raise AssertionError("a baseline probe must not call the model")

            with pytest.MonkeyPatch.context() as monkeypatch:
                monkeypatch.setattr(runner, "run_instruction", boom)
                run = await runner.run_automation(SimpleNamespace(db=database), automation_id)
            assert run is not None and run.outcome == "unchanged"
            assert run.ping == "digest"
            assert run.ping_reason == "no decision; defaulted to digest"
            assert run.delivered is False
            assert await _fetch_jobs(database, owner) == []
            rows = await _fetch_digest_rows(database, owner)
            assert len(rows) == 1
            assert rows[0]["text"] == "First look: v1.0"
            assert rows[0]["run_id"] == run.id
            steps = await _fetch_steps(database, run.id)
            note = next(
                step for step in steps
                if step["kind"] == "note" and step["name"] == "notify.decide"
            )
            assert note["detail"]["level"] == "digest"
            assert note["detail"]["why"] == "no decision; defaulted to digest"
        finally:
            probes.KINDS.pop(kind.name, None)
            probes.reset(kind.name)

    asyncio.run(scenario())


@requires_database
def test_morning_brief_includes_agent_items_and_marks_them_delivered(database, owner):
    async def scenario():
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'morning_brief', '{"enabled": true, "time": "07:00"}'::jsonb,
                        'explicit', 1)
            """), {"person": owner})
            await connection.execute(text("""
                INSERT INTO person_preferences (person_key, key, value, source, confidence)
                VALUES (:person, 'brief_sections', '["reminders"]'::jsonb, 'explicit', 1)
            """), {"person": owner})
            for index in range(1, 13):
                await hive_digest.enqueue(
                    connection, person_key=owner, automation_id=None, run_id=None,
                    bee_id="sentinel", text_value=f"Agent item {index:02d}",
                )
        automation_id = await _create_automation(
            database, owner, bee_id="planner", kind="digest",
            slug=f"morning-brief-{uuid4().hex[:8]}",
            title="Morning brief", condition="always",
            state={"seeded_from": "morning_brief", "blueprint": "daily_digest",
                   "legacy_marker": "morning_brief"},
        )
        run = await runner.run_automation(SimpleNamespace(db=database), automation_id)
        assert run is not None and run.outcome == "success"
        assert run.delivered is True
        jobs = [job for job in await _fetch_jobs(database, owner) if job["kind"] == "intention"]
        assert len(jobs) == 1
        message = jobs[0]["message"]
        assert "From your agents" in message
        assert "Agent item 01" in message and "Agent item 10" in message
        assert "Agent item 11" not in message and "Agent item 12" not in message
        assert "and 2 more" in message
        assert message.index("Agent item 01") < message.index("Agent item 02")
        rows = await _fetch_digest_rows(database, owner)
        delivered = [row for row in rows if row["delivered_at"] is not None]
        pending = [row for row in rows if row["delivered_at"] is None]
        assert len(delivered) == 10 and len(pending) == 2
        assert [row["text"] for row in pending] == ["Agent item 11", "Agent item 12"]
        listed = await actions.call(
            "hive.digest.list", {}, CallContext.for_person(owner, engine=database),
        )
        assert [item["text"] for item in listed["items"]] == [
            "Agent item 11", "Agent item 12",
        ]

    asyncio.run(scenario())


@requires_database
def test_daily_digest_carries_items_when_there_is_no_morning_brief(database, owner):
    async def scenario():
        async with database.begin() as connection:
            await hive_digest.enqueue(
                connection, person_key=owner, automation_id=None, run_id=None,
                bee_id="sentinel", text_value="Carry this to the daily digest.",
            )
            await connection.execute(text("""
                INSERT INTO definition_revisions
                    (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
                VALUES ('automation', :ref, 1, '{}'::jsonb, 'update', 'token', 'token:1',
                        'console', 'Fixture recent change')
            """), {"ref": f"fixture-{uuid4().hex[:8]}"})
        automation_id = await _create_automation(
            database, owner, bee_id="sentinel", kind="digest",
            slug="daily-what-changed", title="Daily what changed", condition="always",
        )
        state, client = make_state(database, PlainModel(
            status="Nothing much changed.", message="Nothing much changed.",
        ))
        try:
            run = await runner.run_automation(state, automation_id)
        finally:
            await client.aclose()
        assert run is not None and run.outcome == "success"
        assert run.delivered is True
        jobs = [job for job in await _fetch_jobs(database, owner) if job["kind"] == "intention"]
        assert len(jobs) == 1
        assert "From your agents" in jobs[0]["message"]
        assert "Carry this to the daily digest." in jobs[0]["message"]
        rows = await _fetch_digest_rows(database, owner)
        assert len(rows) == 1 and rows[0]["delivered_at"] is not None

    asyncio.run(scenario())


def _clock(local: datetime, minutes: int) -> str:
    from datetime import timedelta

    return (local + timedelta(minutes=minutes)).strftime("%H:%M")


@requires_database
def test_quiet_hours_hold_for_now(database, owner):
    async def scenario():
        author = f"ping-notify-{uuid4().hex[:8]}"
        local_now = datetime.now(ZoneInfo("Europe/Copenhagen"))
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO person_channels
                    (person_key, kind, target, priority, quiet_hours, presence_entity)
                VALUES (:person, 'ha_notify', 'notify_ping_fixture', 1,
                        CAST(:quiet AS jsonb), NULL)
            """), {
                "person": owner,
                "quiet": json.dumps({
                    "start": _clock(local_now, -1), "end": _clock(local_now, 2),
                }),
            })
        await save_notifications(
            database, author, NotificationSettings(enabled=True),
        )
        try:
            decision = {
                "level": "now", "message": "Quiet hours should hold this.",
                "why": "Urgent-ish.",
            }
            automation_id, _, run, _ = await _run_decision(database, owner, decision)
            assert run is not None and run.ping == "now" and run.delivered is True
            jobs = [job for job in await _fetch_jobs(database, owner)
                    if job["kind"] == "intention"]
            assert len(jobs) == 1 and jobs[0]["message"] == "Quiet hours should hold this."
            seen: list[str] = []

            def answer(request: httpx.Request) -> httpx.Response:
                seen.append(request.url.path)
                return httpx.Response(200)

            client = httpx.AsyncClient(
                transport=httpx.MockTransport(answer), base_url="http://ha.test",
            )
            try:
                counts = await notify_pending(database, lambda: client)
            finally:
                await client.aclose()
            assert counts == {"sent": 0, "failed": 0, "uncertain": 0, "skipped": 0}
            assert seen == []
            rows = await _fetch_jobs(database, owner)
            job = next(row for row in rows if row["kind"] == "intention")
            assert job["notify_status"] is None
            assert job["notified_at"] is None
        finally:
            async with database.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM settings WHERE key = 'notifications'"
                ))
                await connection.execute(text(
                    "DELETE FROM settings_revisions WHERE author = :author"
                ), {"author": author})

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Console contract and migration 0052.
# ---------------------------------------------------------------------------


@requires_database
def test_digest_list_action_scopes_people_and_console_route_serves_it(database, owner):
    async def scenario():
        other = await _create_person(database, prefix="ping-other")
        username = f"ping-admin-{uuid4().hex[:8]}"
        try:
            async with database.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO local_users (username, password_hash, role)
                    VALUES (:username, 'x', 'admin')
                """), {"username": username})
                await connection.execute(text("""
                    INSERT INTO person_identities (person_key, kind, value, trust)
                    VALUES (:person, 'console_user', :username, 'verified')
                """), {"person": owner, "username": username})
                await hive_digest.enqueue(
                    connection, person_key=owner, automation_id=None, run_id=None,
                    bee_id="sentinel", text_value="Owner item.",
                )
                await hive_digest.enqueue(
                    connection, person_key=other, automation_id=None, run_id=None,
                    bee_id="sentinel", text_value="Other item.",
                )
            with pytest.raises(actions.ActionError) as error:
                await actions.call(
                    "hive.digest.list", {"person": other},
                    CallContext.for_person(owner, is_admin=False, engine=database),
                )
            assert error.value.code == "forbidden"
            own = await actions.call(
                "hive.digest.list", {},
                CallContext.for_person(owner, is_admin=False, engine=database),
            )
            assert [item["text"] for item in own["items"]] == ["Owner item."]
            assert set(own["items"][0]) == {
                "id", "bee_id", "automation_id", "text", "created_at",
            }
            app = create_app()
            app.state.db = database

            async def admin():
                return {"username": username, "role": "admin"}

            app.dependency_overrides[auth.require_admin] = admin
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://biflok.test",
            ) as client:
                own_response = await client.get("/admin/api/hive/digest")
                assert own_response.status_code == 200, own_response.text
                assert [item["text"] for item in own_response.json()["items"]] == [
                    "Owner item.",
                ]
                other_response = await client.get(
                    "/admin/api/hive/digest", params={"person": other},
                )
                assert other_response.status_code == 200, other_response.text
                assert [item["text"] for item in other_response.json()["items"]] == [
                    "Other item.",
                ]
        finally:
            async with database.begin() as connection:
                await connection.execute(text(
                    "DELETE FROM local_users WHERE username = :username"
                ), {"username": username})
                await connection.execute(text(
                    "DELETE FROM person_identities WHERE value = :username"
                ), {"username": username})
                await connection.execute(text(
                    "DELETE FROM digest_items WHERE person_key = :person"
                ), {"person": other})
                await connection.execute(text(
                    "DELETE FROM people WHERE key = :person"
                ), {"person": other})

    asyncio.run(scenario())


@requires_database
def test_migration_0052_upgrade_downgrade_upgrade():
    url = maintenance_url()
    name = f"bf_w213_migration_{uuid.uuid4().hex[:12]}"
    db_url = url.set(database=name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))

    async def columns(table: str) -> set[str]:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                rows = await connection.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = :table
                """), {"table": table})
                return {str(row[0]) for row in rows}
        finally:
            await engine.dispose()

    async def tables() -> set[str]:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                rows = await connection.execute(text("""
                    SELECT table_name FROM information_schema.tables
                    WHERE table_schema = 'public'
                """))
                return {str(row[0]) for row in rows}
        finally:
            await engine.dispose()

    async def scenario() -> None:
        _alembic(url, name, "upgrade", "0051_revision_reset")
        assert "digest_items" not in await tables()
        assert not ({"ping", "ping_reason"} & await columns("automation_runs"))
        _alembic(url, name, "upgrade", "head")
        assert "digest_items" in await tables()
        assert {"ping", "ping_reason"} <= await columns("automation_runs")
        assert {
            "id", "person_key", "automation_id", "run_id", "bee_id", "text",
            "created_at", "delivered_at",
        } <= await columns("digest_items")

        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO people (key, display_name, kind)
                    VALUES ('migration-person', 'Migration fixture', 'adult')
                """))
                automation_id = int(await connection.scalar(text("""
                    INSERT INTO automations (
                        slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                        condition, delivery, status, rev
                    ) VALUES (
                        'migration-auto', 'migration-person', 'Migration fixture', 'custom',
                        'worker', 'Check.', '{}', '{"type": "manual"}'::jsonb, 'change',
                        '{"mode": "notify", "channels": null, "quiet_hours": true}'::jsonb,
                        'active', 1
                    ) RETURNING id
                """)))
                run_id = int(await connection.scalar(text("""
                    INSERT INTO automation_runs (
                        automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                        started_at, finished_at, outcome, ping, ping_reason
                    ) VALUES (
                        :automation, 1, 'worker', 1, 'manual', now(), now(), 'success',
                        'digest', 'Migration fixture'
                    ) RETURNING id
                """), {"automation": automation_id}))
                await connection.execute(text("""
                    INSERT INTO digest_items (
                        person_key, automation_id, run_id, bee_id, text
                    ) VALUES (
                        'migration-person', :automation, :run, 'worker', 'Pending item.'
                    )
                """), {"automation": automation_id, "run": run_id})
        finally:
            await engine.dispose()

        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            with pytest.raises(SQLAlchemyError):
                async with engine.begin() as connection:
                    await connection.execute(text("""
                        UPDATE automation_runs SET ping = 'later' WHERE id = :id
                    """), {"id": run_id})
        finally:
            await engine.dispose()

        _alembic(url, name, "downgrade", "0051_revision_reset")
        assert "digest_items" not in await tables()
        assert not ({"ping", "ping_reason"} & await columns("automation_runs"))
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                assert await connection.scalar(text(
                    "SELECT count(*) FROM automation_runs WHERE id = :id"
                ), {"id": run_id}) == 1
        finally:
            await engine.dispose()
        _alembic(url, name, "upgrade", "head")
        assert "digest_items" in await tables()
        assert {"ping", "ping_reason"} <= await columns("automation_runs")

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
