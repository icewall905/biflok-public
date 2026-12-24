"""UP-23 runner tests: ported watch behaviour, step traces, guardrails and bee state.

Pure decisions run without a database. Database tests use a disposable PostgreSQL server
offered by ``tools/fresh_install_db.py`` (``BIFLOK_FRESH_INSTALL_URL``) and create a
fresh database of their own, never the live one.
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
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from biflok import standing_task_settings
from biflok.config import Backend, Settings
from biflok.hive import actions, runner, state
from biflok.hive.runner import Automation
from biflok.schedules import NewSchedule, ScheduleStore, expand_due
from biflok.tools.policy import Approvals
from biflok.tools.registry import Tool, ToolArguments, ToolOutput

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t23_runner_[0-9a-f]{12}")
NOW = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)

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
    name = f"bf_t23_runner_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    _alembic(url, name)
    engine = create_async_engine(url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


async def _cleanup_owner(engine, owner: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM jobs WHERE owner = :owner"), {"owner": owner})
        await connection.execute(text("DELETE FROM people WHERE key = :owner"), {"owner": owner})


@pytest.fixture
def owner(database):
    key = f"runner-fixture-{uuid4().hex[:8]}"
    async def setup():
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO people (key, display_name, kind, timezone)
                VALUES (:key, 'Runner fixture', 'adult', 'Europe/Copenhagen')
            """), {"key": key})
    asyncio.run(setup())
    yield key
    asyncio.run(_cleanup_owner(database, key))


# ---------------------------------------------------------------------------
# Pure tests (ported watch tests and Hive settings defaults).
# ---------------------------------------------------------------------------


def report(text_value: str, outcome: str = "ok") -> dict:
    answer = runner.digest(text_value)
    return {**answer, "outcome": runner.run_outcome(outcome, answer), "trace_id": None}


def answered(status: str = "No Qwen4 release yet.", *, facts: dict | None = None,
             notify: bool = True, message: str | None = None) -> dict:
    return report(json.dumps({
        "status": status, "key_facts": {"release": "none"} if facts is None else facts,
        "notify": notify, "message": status if message is None else message,
    }))


def automation(**overrides) -> Automation:
    values = {
        "id": 1, "person_key": "fixture-owner", "title": "Qwen4 release",
        "instruction": "Check Hugging Face for a Qwen4 27B release", "tools": ["hf.search_models"],
        "condition": "change", "state": {}, "rev": 1,
    }
    values.update(overrides)
    return Automation(**values)


def after(subject: Automation, decision: runner.Decision) -> Automation:
    return Automation(**{**subject.__dict__, "state": decision.state})


def test_facts_hash_and_hint_matching_are_unchanged():
    assert runner.facts_hash({"a": 1, "b": {"c": 2}}) == runner.facts_hash({"b": {"c": 2}, "a": 1})
    assert runner.facts_hash({"a": 1}) != runner.facts_hash({"a": 2})
    assert runner.facts_hash({}) != runner.facts_hash(None)
    assert runner.hint_matches("27B", "Qwen4 27B is out.", {})
    assert runner.hint_matches("27b", "Qwen4", {"model": "Qwen4-27B"})
    assert runner.hint_matches(" sold out ", "", {"status": "Sold Out"})
    assert not runner.hint_matches("27B", "Qwen4 1.5B is out.", {"model": "Qwen4-1.5B"})
    assert not runner.hint_matches(None, "Qwen4 27B is out.", {})


def test_goal_already_reached_is_reported_on_the_first_run():
    decision = runner.decide(automation(), answered("Qwen4 27B was released.", facts={"release": "27B"}))
    assert decision.notify


def test_budget_exhaustion_preserves_previous_facts_and_sends_nothing():
    previous = {"facts_hash": "previous", "facts": {"release": "none"}}
    decision = runner.decide(automation(state=previous, condition="always"), {"outcome": "budget_exceeded"})
    assert not decision.notify
    assert decision.state == previous


def test_a_bee_runtime_records_budget_exhaustion_instead_of_answering_from_reads():
    """A bee that ran out of rounds on reads is BUDGET_EXCEEDED (and a team retries the member),
    so its runtime never answers from its reads the way a chat turn does."""
    from biflok.tools.registry import Registry

    fixture_state = SimpleNamespace(db=None, approvals=Approvals(b"fixture-key"),
                                    settings=SimpleNamespace(tool_rounds=3))
    with patch.object(runner, "registry_for", return_value=Registry([])):
        runtime = runner.runtime_for(fixture_state, SimpleNamespace(), [], None)
    assert runtime.answer_from_reads is False


def test_every_hive_runtime_is_headless():
    import ast

    tree = ast.parse((SERVER / "biflok" / "hive" / "runner.py").read_text())
    built = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == "Runtime"]
    assert len(built) >= 4
    for call in built:
        flags = {keyword.arg: keyword.value for keyword in call.keywords}
        assert isinstance(flags.get("answer_from_reads"), ast.Constant), call.lineno
        assert flags["answer_from_reads"].value is False, call.lineno


def test_first_run_is_baseline_and_unchanged_repeat_is_not_news():
    subject = automation()
    baseline = runner.decide(subject, answered())
    assert not baseline.notify and not baseline.changed and baseline.reason == "baseline"
    assert baseline.state["facts_hash"] == runner.facts_hash({"release": "none"})
    repeat = runner.decide(after(subject, baseline), answered())
    assert not repeat.notify and repeat.reason == "unchanged"


def test_changed_facts_notify_only_when_model_asks():
    subject = automation()
    baseline = runner.decide(subject, answered())
    changed = runner.decide(after(subject, baseline), answered(
        "Qwen4 27B is out.", facts={"release": "27B"}, notify=True,
        message="Qwen4 27B was released today.",
    ))
    assert changed.notify and changed.changed and changed.reason == "changed"
    quiet = runner.decide(after(subject, baseline), answered(
        "Still just a rumour.", facts={"release": "rumour"}, notify=False,
    ))
    assert not quiet.notify and quiet.changed and quiet.reason == "not news"


def test_always_and_match_conditions_keep_watch_semantics():
    subject = automation(condition="always")
    first = runner.decide(subject, answered())
    assert first.notify and first.reason == "always"
    second = runner.decide(after(subject, first), answered())
    assert second.notify and not second.changed

    matching = automation(condition="match", match_hint="a 27B checkpoint")
    baseline = runner.decide(matching, answered())
    assert not baseline.notify
    matched = runner.decide(after(matching, baseline), answered(
        "A Qwen4 checkpoint appeared.", facts={"model": "Qwen4-27B", "tag": "checkpoint"},
        message="A 27B checkpoint is on the hub.",
    ))
    assert matched.notify and matched.reason == "matched"
    again = runner.decide(after(matching, matched), answered(
        "A Qwen4 checkpoint appeared.", facts={"model": "Qwen4-27B", "tag": "checkpoint"},
        message="A 27B checkpoint is on the hub.",
    ))
    assert not again.notify and again.reason == "already told"


def test_failed_run_never_announces_and_ignores_other_conditions():
    for condition in ("change", "always", "match"):
        subject = automation(condition=condition, match_hint="27B")
        baseline = runner.decide(subject, answered())
        failed = {"summary": runner.UNAVAILABLE, "status": "", "facts": {}, "changed": False,
                  "notify": True, "message": "", "structured": False, "outcome": "failed",
                  "trace_id": None}
        decision = runner.decide(after(subject, baseline), failed)
        assert not decision.notify and decision.reason == "failed"


def test_malformed_answer_is_a_failed_run_and_unreachable_model_too():
    truncated = report('{"status": "Qwen4 27B is out", "key_facts": {"model": "Qwen4-27B"')
    assert not truncated["structured"]
    assert truncated["outcome"] == "failed"
    assert not truncated["notify"]
    unreachable = report(runner.UNAVAILABLE, outcome="model_error")
    assert (unreachable["structured"], unreachable["outcome"], unreachable["notify"]) == (False, "failed", False)


def test_mail_uid_cursor_and_rebase_semantics():
    subject = automation(state={"facts_hash": "the day before", "facts": {"last_uid": 100}})
    first = runner.decide(subject, answered("One new message.", facts={"last_uid": 101}))
    assert first.notify and first.state["last_uid"] == 101
    repeated = runner.decide(
        after(subject, first),
        answered("The same message still newest.", facts={"last_uid": 101, "subject": "Other words"}),
    )
    assert not repeated.notify and repeated.changed is False
    assert repeated.reason == "already told"
    older = runner.decide(automation(state={"facts_hash": "x", "last_uid": 300}),
                          answered("Older.", facts={"last_uid": 250}))
    assert older.state["last_uid"] == 300
    rebased = runner.decide(automation(state={
        "last_uid": 100, "facts": {"private": "old"}, "facts_hash": "old",
        "notified_hash": "prior", "budget": 3, "mail_scope": "original",
    }), {"outcome": "success", "mail_rebase": {"last_uid": 5, "scope": "replacement"}})
    assert not rebased.notify and rebased.reason == "mail cursor reset"
    assert rebased.state["last_uid"] == 5 and rebased.state["mail_scope"] == "replacement"
    assert rebased.state["budget"] == 3 and "facts" not in rebased.state


def test_notification_message_strips_tool_markup_and_falls_back_to_title():
    markup = "<tool_call>\n<function=collect_subagents>\n</function>\n</tool_call>"
    assert runner.notification_message(automation(), {"message": markup}) == ""
    assert runner.notification_message(automation(), {"summary": markup}) == ""
    assert runner.notification_message(automation(), {"message": markup + "Qwen4 27B is out."}) == "Qwen4 27B is out."
    assert runner.notification_message(automation(), {}) == "Qwen4 release"


def test_goal_words_and_skip_reason():
    for reached in ("Qwen4 27B was released.", "The parcel was delivered.",
                    "Tickets are available.", "Sold out", "All done"):
        assert runner.goal_reached(answer_dict(reached))
    for waiting in ("Qwen4 27B has not been released yet.", "It is not delivered.",
                    "Nothing is available.", "Not sold out", "The paper was never published"):
        assert not runner.goal_reached(answer_dict(waiting))
    maxed = automation(max_runs=2, runs=2)
    assert "2" in runner.skip_reason(maxed, NOW)
    expired = automation(expires_at=NOW - timedelta(minutes=1))
    assert "expiry" in runner.skip_reason(expired, NOW)
    assert runner.skip_reason(automation(), NOW) is None


def answer_dict(status: str) -> dict:
    return {"status": status, "summary": status}


def test_hive_settings_defaults_and_budget_clamping():
    values = runner.HiveSettings()
    assert (values.paused, values.failure_threshold, values.max_runs_per_day,
            values.max_hive_runs_per_day, values.write_cap_per_run, values.write_cap_per_day) == (
        False, 3, 96, 500, 5, 50,
    )
    defaults = asyncio.run(runner.get_hive_settings(None))
    assert defaults == values
    base = standing_task_settings.StandingTaskLimits(
        max_seconds=60, max_output_tokens=1000, max_tool_calls=6,
    )
    merged = runner.effective_limits(
        base, {"max_tool_calls": 3}, {"max_tool_calls": 12, "max_seconds": 9999},
    )
    assert (merged.max_tool_calls, merged.max_seconds, merged.max_output_tokens) == (12, 300, 1000)
    # Secrets and URLs never survive detail redaction or the 8 KB cap.
    detail = runner.redact_detail({
        "url": "https://example.test/path?token=supersecret",
        "token": "supersecret",
        "nested": [{"bearer": "Bearer abcdefghijklmnopqrstuvwxyz123456"}],
    })
    encoded = json.dumps(detail)
    assert "example.test" not in encoded and "supersecret" not in encoded
    capped = runner.detail_json({"blob": "x" * 20_000})
    assert len(capped.encode("utf-8")) <= 8192
    assert json.loads(capped)["truncated"] is True


def test_hive_settings_have_no_agent_action_verb():
    assert not any("setting" in name or "pause_all" in name or "paused" in name
                   for name in actions.ACTIONS)


# ---------------------------------------------------------------------------
# Database tests: runner execution, schedule dispatch, traces and guardrails.
# ---------------------------------------------------------------------------


def model_answer(status: str = "No Qwen4 release yet.", *, facts: dict | None = None,
                 notify: bool = False, message: str | None = None, outcome: str = "success") -> dict:
    return {
        "summary": status, "status": status,
        "facts": {"release": "none"} if facts is None else facts,
        "changed": False, "notify": notify, "message": status if message is None else message,
        "structured": outcome == "success", "outcome": outcome, "trace_id": None,
    }


async def create_schedule(engine, owner: str) -> dict:
    store = ScheduleStore(engine)
    schedule = await store.create(NewSchedule(
        person_key=owner, kind="automation", title="Qwen4 release",
        message="Check for a Qwen4 27B release", rrule="FREQ=DAILY",
        dtstart=datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc),
        timezone="Europe/Copenhagen", created_by="agent",
    ))
    return schedule.model_dump()


async def create_automation(engine, owner: str, *, schedule_id: int | None = None,
                            tools: list[str] | None = None, condition: str = "change",
                            state_value: dict | None = None, rev: int = 1,
                            bee_id: str = "worker", **overrides) -> int:
    values = {
        "slug": f"auto-{uuid4().hex[:10]}",
        "person_key": owner,
        "title": "Qwen4 release",
        "kind": "watch",
        "bee_id": bee_id,
        "instruction": "Check Hugging Face for a Qwen4 27B release",
        "tools": tools if tools is not None else ["hf.search_models"],
        "trigger": json.dumps({"type": "schedule", "rrule": "FREQ=DAILY"}) if schedule_id else json.dumps({"type": "manual"}),
        "schedule_id": schedule_id,
        "condition": condition,
        "match_hint": None,
        "delivery": json.dumps({"mode": "notify", "channels": None, "quiet_hours": True}),
        "budget": None,
        "state": json.dumps(state_value or {}),
        "status": "active",
        "expires_at": overrides.get("expires_at"),
        "max_runs": overrides.get("max_runs"),
        "runs": overrides.get("runs", 0),
        "consecutive_failures": overrides.get("consecutive_failures", 0),
        "rev": rev,
    }
    async with engine.begin() as connection:
        return int(await connection.scalar(text("""
            INSERT INTO automations (
                slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                schedule_id, condition, match_hint, delivery, budget, state, status,
                expires_at, max_runs, runs, consecutive_failures, rev
            ) VALUES (
                :slug, :person_key, :title, :kind, :bee_id, :instruction, :tools,
                CAST(:trigger AS jsonb), :schedule_id, :condition, :match_hint,
                CAST(:delivery AS jsonb), NULL, CAST(:state AS jsonb), :status,
                :expires_at, :max_runs, :runs, :consecutive_failures, :rev
            ) RETURNING id
        """), values))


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
            SELECT seq, kind, name, ms, ok, detail FROM run_steps
            WHERE run_id = :id ORDER BY seq
        """), {"id": run_id})
        return [dict(row) for row in rows.mappings()]


def dispatcher(engine) -> runner.RunnerDispatcher:
    return runner.RunnerDispatcher(SimpleNamespace(db=engine), concurrency=runner.CONCURRENT_RUNS)


@requires_database
def test_due_automation_schedule_is_dispatched_by_runner_once(database, owner):
    async def scenario():
        bee_id = f"grant-bee-{uuid4().hex[:8]}"
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES (:id, 'Grant Bee', 'worker', 'worker', 'honey', 'Fixture bee.',
                    ARRAY[]::text[], '', 'primary', ARRAY['hf.search_models']::text[],
                    '{}'::jsonb, true, 1)
            """), {"id": bee_id})
        schedule = await create_schedule(database, owner)
        automation_id = await create_automation(database, owner, schedule_id=schedule["id"],
                                                bee_id=bee_id, tools=["hf.search_models"])
        seen: list[dict] = []

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            seen.append({"person_key": person_key, "instruction": instruction,
                         "tools": list(tool_ids), "budget": budget})
            return model_answer()

        disp = dispatcher(database)
        try:
            with patch.object(runner, "run_instruction", run):
                occurrence = schedule["next_run_at"]
                assert await expand_due(database, occurrence, dispatch=disp) == 1
                await disp.drain()
        finally:
            await disp.stop()
        assert len(seen) == 1
        assert seen[0]["person_key"] == owner
        assert seen[0]["tools"] == ["hf.search_models"]
        async with database.connect() as connection:
            reminders = await connection.scalar(text("""
                SELECT count(*) FROM jobs WHERE owner = :owner AND kind = 'reminder'
            """), {"owner": owner})
        assert reminders == 0
        runs = await fetch_runs(database, automation_id)
        assert [(run["outcome"], run["changed"]) for run in runs] == [("success", False)]
        assert runs[0]["automation_rev"] == 1 and runs[0]["bee_rev"] == 1
        assert runs[0]["duration_ms"] is not None
        assert runs[0]["trigger_kind"] == "schedule"
        counts = await fetch_automation(database, automation_id)
        assert (counts["runs"], counts["status"]) == (1, "active")
        assert counts["last_result"] == "No Qwen4 release yet."
        updated = await ScheduleStore(database).get(schedule["id"])
        assert updated.next_run_at == occurrence + timedelta(days=1)
        steps = await fetch_steps(database, runs[0]["id"])
        assert [step["seq"] for step in steps] == list(range(len(steps)))
        assert {"model", "condition", "delivery"} <= {step["kind"] for step in steps}

        # The same moment twice runs once and never becomes a reminder.
        disp = dispatcher(database)
        try:
            with patch.object(runner, "run_instruction", run):
                assert await expand_due(database, occurrence, dispatch=disp) == 0
                await disp.drain()
        finally:
            await disp.stop()
        assert len(await fetch_runs(database, automation_id)) == 1

    asyncio.run(scenario())


@requires_database
def test_changed_facts_deliver_one_intention_keyed_by_automation_and_run(database, owner):
    async def scenario():
        schedule = await create_schedule(database, owner)
        automation_id = await create_automation(database, owner, schedule_id=schedule["id"])
        answers = [
            model_answer(),
            model_answer("A Qwen4 27B checkpoint appeared.", facts={"model": "Qwen4-27B"},
                         notify=True, message="A Qwen4 27B checkpoint is on the hub."),
        ]
        calls = 0

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            nonlocal calls
            result = answers[min(calls, len(answers) - 1)]
            calls += 1
            return result

        disp = dispatcher(database)
        try:
            with patch.object(runner, "run_instruction", run):
                first = (await fetch_automation_schedule(database, automation_id))["next_run_at"]
                assert await expand_due(database, first, dispatch=disp) == 1
                await disp.drain()
                second = (await fetch_automation_schedule(database, automation_id))["next_run_at"]
                assert await expand_due(database, second, dispatch=disp) == 1
                await disp.drain()
        finally:
            await disp.stop()
        runs = await fetch_runs(database, automation_id)
        assert [run["changed"] for run in runs] == [False, True]
        assert [run["outcome"] for run in runs] == ["success", "success"]
        assert runs[0]["delivered"] is False and runs[1]["delivered"] is True
        async with database.connect() as connection:
            jobs = (await connection.execute(text("""
                SELECT id, kind, message FROM jobs WHERE owner = :owner ORDER BY id
            """), {"owner": owner})).mappings().all()
            keys = [row[0] for row in await connection.execute(text("""
                SELECT idempotency_key FROM jobs WHERE owner = :owner AND kind = 'intention'
            """), {"owner": owner})]
        assert len(jobs) == 1
        assert (jobs[0]["kind"], jobs[0]["message"]) == (
            "intention", "A Qwen4 27B checkpoint is on the hub.",
        )
        assert keys == [uuid5(NAMESPACE_URL, f"automation:{automation_id}:{runs[1]['id']}")]
        steps = await fetch_steps(database, runs[1]["id"])
        delivery = [step for step in steps if step["kind"] == "delivery"][-1]
        assert delivery["detail"]["notified"] is True
        assert delivery["ok"] is True

    asyncio.run(scenario())


async def fetch_automation_schedule(engine, automation_id: int) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT s.id, s.next_run_at FROM schedules s
            JOIN automations a ON a.schedule_id = s.id WHERE a.id = :id
        """), {"id": automation_id})).mappings().one()
        return dict(row)


@requires_database
def test_goal_reached_marks_done_and_disables_schedule(database, owner):
    async def scenario():
        schedule = await create_schedule(database, owner)
        automation_id = await create_automation(database, owner, schedule_id=schedule["id"])
        answers = [
            model_answer(),
            model_answer("Qwen4 27B was released today.", facts={"release": "27B"}, notify=True,
                         message="Qwen4 27B was released today."),
        ]
        calls = 0

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            nonlocal calls
            result = answers[min(calls, len(answers) - 1)]
            calls += 1
            return result

        disp = dispatcher(database)
        try:
            with patch.object(runner, "run_instruction", run):
                assert await expand_due(database, schedule["next_run_at"], dispatch=disp) == 1
                await disp.drain()
                second = (await fetch_automation_schedule(database, automation_id))["next_run_at"]
                assert await expand_due(database, second, dispatch=disp) == 1
                await disp.drain()
                assert await expand_due(database, second + timedelta(days=1), dispatch=disp) == 0
                await disp.drain()
        finally:
            await disp.stop()
        done = await fetch_automation(database, automation_id)
        assert (done["status"], done["last_result"]) == ("done", "Qwen4 27B was released today.")
        updated_schedule = await ScheduleStore(database).get(schedule["id"])
        assert updated_schedule.enabled is False
        async with database.connect() as connection:
            intention = await connection.scalar(text("""
                SELECT message FROM jobs WHERE owner = :owner AND kind = 'intention'
            """), {"owner": owner})
        assert intention == "Qwen4 27B was released today."

    asyncio.run(scenario())


@requires_database
def test_consecutive_failures_auto_pause_after_threshold_and_reset_on_success(database, owner):
    async def scenario():
        await runner.save_hive_settings(database, f"runner-fixture-{uuid4().hex[:8]}",
                                        runner.HiveSettings(failure_threshold=3))
        try:
            schedule = await create_schedule(database, owner)
            automation_id = await create_automation(database, owner, schedule_id=schedule["id"])
            outcome = "failed"

            async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
                return model_answer("Nothing could be checked.", outcome=outcome, notify=True)

            for attempt in range(3):
                with patch.object(runner, "run_instruction", run):
                    result = await runner.run_automation(SimpleNamespace(db=database), automation_id)
                assert result is not None and result.outcome == "failed"
                current = await fetch_automation(database, automation_id)
                assert current["consecutive_failures"] == attempt + 1
                expected = "needs_you" if attempt == 2 else "active"
                assert current["status"] == expected
            assert (await ScheduleStore(database).get(schedule["id"])).enabled is False
            async with database.connect() as connection:
                intentions = await connection.scalar(text("""
                    SELECT count(*) FROM jobs WHERE owner = :owner AND kind = 'intention'
                """), {"owner": owner})
            assert intentions == 0

            # A successful run on a fresh automation resets the failure count.
            second_id = await create_automation(database, owner, schedule_id=None)
            outcome = "failed"
            with patch.object(runner, "run_instruction", run):
                await runner.run_automation(SimpleNamespace(db=database), second_id)
            assert (await fetch_automation(database, second_id))["consecutive_failures"] == 1
            outcome = "success"
            with patch.object(runner, "run_instruction", run):
                await runner.run_automation(SimpleNamespace(db=database), second_id)
            fresh = await fetch_automation(database, second_id)
            assert (fresh["consecutive_failures"], fresh["status"]) == (0, "active")
        finally:
            async with database.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = 'hive'"))
                await connection.execute(text("""
                    DELETE FROM settings_revisions WHERE section = 'hive'
                """))

    asyncio.run(scenario())


@requires_database
def test_pause_all_stops_new_runs_and_unpause_resumes(database, owner):
    async def scenario():
        await runner.save_hive_settings(database, f"runner-fixture-{uuid4().hex[:8]}",
                                        runner.HiveSettings(paused=True))
        try:
            schedule = await create_schedule(database, owner)
            automation_id = await create_automation(database, owner, schedule_id=schedule["id"])
            called = []

            async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
                called.append(instruction)
                return model_answer()

            with patch.object(runner, "run_instruction", run):
                result = await runner.run_automation(SimpleNamespace(db=database), automation_id)
            assert result is not None and result.outcome == "skipped"
            assert "paused" in (result.summary or "").casefold()
            assert called == []
            skipped_state = await fetch_automation(database, automation_id)
            assert (skipped_state["status"], skipped_state["runs"], skipped_state["last_result"]) == (
                "active", 0, None,
            )
            skipped_runs = await fetch_runs(database, automation_id)
            assert len(skipped_runs) == 1 and skipped_runs[0]["outcome"] == "skipped"

            await runner.save_hive_settings(database, f"runner-fixture-{uuid4().hex[:8]}",
                                            runner.HiveSettings(paused=False))
            with patch.object(runner, "run_instruction", run):
                result = await runner.run_automation(SimpleNamespace(db=database), automation_id)
            assert result is not None and result.outcome == "success"
            assert len(called) == 1
            after = await fetch_automation(database, automation_id)
            assert after["runs"] == 1 and after["last_result"] == "No Qwen4 release yet."
        finally:
            async with database.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = 'hive'"))
                await connection.execute(text("DELETE FROM settings_revisions WHERE section = 'hive'"))

    asyncio.run(scenario())


@requires_database
def test_daily_caps_skip_runs_per_automation_and_hive(database, owner):
    async def scenario():
        await runner.save_hive_settings(database, f"runner-fixture-{uuid4().hex[:8]}",
                                        runner.HiveSettings(max_runs_per_day=1,
                                                            max_hive_runs_per_day=2))
        try:
            first = await create_automation(database, owner)
            second = await create_automation(database, owner)
            called = []

            async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
                called.append(person_key)
                return model_answer()

            with patch.object(runner, "run_instruction", run):
                assert (await runner.run_automation(SimpleNamespace(db=database), first)).outcome == "success"
                first_before = await fetch_automation(database, first)
                skipped = await runner.run_automation(SimpleNamespace(db=database), first)
                assert skipped.outcome == "skipped"
                assert "daily limit" in (skipped.summary or "")
                first_after = await fetch_automation(database, first)
                assert first_after["runs"] == first_before["runs"] == 1
                assert first_after["last_result"] == first_before["last_result"]
                assert first_after["status"] == "active"
                assert (await runner.run_automation(SimpleNamespace(db=database), second)).outcome == "success"
                # The hive cap (2) is now reached for a third automation.
                third = await create_automation(database, owner)
                skipped = await runner.run_automation(SimpleNamespace(db=database), third)
                assert skipped.outcome == "skipped"
                assert "Hive reached its daily limit" in (skipped.summary or "")
                third_after = await fetch_automation(database, third)
                assert (third_after["runs"], third_after["last_result"], third_after["status"]) == (
                    0, None, "active",
                )
                assert len(await fetch_runs(database, third)) == 1
            assert len(called) == 2
        finally:
            async with database.begin() as connection:
                await connection.execute(text("DELETE FROM settings WHERE key = 'hive'"))
                await connection.execute(text("DELETE FROM settings_revisions WHERE section = 'hive'"))

    asyncio.run(scenario())


@requires_database
def test_expiry_and_max_runs_are_skipped_and_marked_done(database, owner):
    async def scenario():
        maxed = await create_automation(database, owner, max_runs=1, runs=1)
        expired = await create_automation(
            database, owner, expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        called = []

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            called.append(instruction)
            return model_answer()

        with patch.object(runner, "run_instruction", run):
            skipped_max = await runner.run_automation(SimpleNamespace(db=database), maxed)
            skipped_expired = await runner.run_automation(SimpleNamespace(db=database), expired)
        assert called == []
        assert skipped_max.outcome == "skipped" and "1" in (skipped_max.summary or "")
        assert skipped_expired.outcome == "skipped"
        maxed_after = await fetch_automation(database, maxed)
        expired_after = await fetch_automation(database, expired)
        assert maxed_after["status"] == "done" and maxed_after["runs"] == 2
        assert maxed_after["last_result"] == skipped_max.summary
        assert expired_after["status"] == "done" and expired_after["runs"] == 1
        assert expired_after["last_result"] == skipped_expired.summary

    asyncio.run(scenario())


@requires_database
def test_budget_exceeded_outcome_and_budget_step(database, owner):
    async def scenario():
        automation_id = await create_automation(database, owner)

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            return model_answer("The task reached its tool budget.", outcome="budget_exceeded")

        with patch.object(runner, "run_instruction", run):
            result = await runner.run_automation(SimpleNamespace(db=database), automation_id)
        assert result is not None and result.outcome == "budget_exceeded"
        runs = await fetch_runs(database, automation_id)
        assert runs[0]["outcome"] == "budget_exceeded"
        steps = await fetch_steps(database, runs[0]["id"])
        condition = [step for step in steps if step["kind"] == "condition"][-1]
        assert condition["ok"] is False
        assert condition["detail"]["outcome"] == "budget_exceeded"

    asyncio.run(scenario())


@requires_database
def test_automation_and_bee_revisions_are_recorded(database, owner):
    async def scenario():
        bee_id = f"rev-bee-{uuid4().hex[:8]}"
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES (:id, 'Rev Bee', 'worker', 'worker', 'honey', 'Fixture bee.',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 7)
            """), {"id": bee_id})
        try:
            automation_id = await create_automation(database, owner, bee_id=bee_id, rev=4)

            async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
                return model_answer()

            with patch.object(runner, "run_instruction", run):
                result = await runner.run_automation(SimpleNamespace(db=database), automation_id)
            assert result is not None
            assert (result.automation_rev, result.bee_rev) == (4, 7)
            assert (result.bee_id, result.automation_id) == (bee_id, automation_id)
        finally:
            async with database.begin() as connection:
                await connection.execute(text("DELETE FROM automations WHERE person_key = :owner"),
                                         {"owner": owner})
                await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": bee_id})

    asyncio.run(scenario())


class ReadArguments(ToolArguments):
    query: str


class ScriptedModel:
    """Call one tool when no tool result is present, then answer in the JSON shape."""

    def __init__(self, answer: str, tool: str = "fixture.read", arguments: dict | None = None) -> None:
        self.answer = answer
        self.tool = tool
        self.arguments = {"query": "Qwen4"} if arguments is None else arguments
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if not any(message.get("role") == "tool" for message in body["messages"]):
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "tool_calls": [{
                    "id": "call-1", "type": "function",
                    "function": {"name": self.tool, "arguments": json.dumps(self.arguments)},
                }],
            }, "finish_reason": "tool_calls"}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "content": self.answer,
        }, "finish_reason": "stop"}]})


@requires_database
def test_real_run_writes_redacted_step_trace_with_observable_tool(database, owner):
    async def scenario():
        secret = "sk-fixture-" + "A" * 30
        url = "https://fixture.example/path?token=supersecret"
        seen: list[str] = []

        async def handler(arguments: ReadArguments) -> ToolOutput:
            seen.append(arguments.query)
            return ToolOutput({
                "fixture": "Qwen4 27B-Instruct",
                "source": url,
                "token": secret,
                "blob": "x" * 20_000,
            })

        tool = Tool("fixture.read", "Read the fixture catalogue", ReadArguments, handler, "read")
        bee_id = f"grant-bee-{uuid4().hex[:8]}"
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES (:id, 'Grant Bee', 'worker', 'worker', 'honey', 'Fixture bee.',
                    ARRAY[]::text[], '', 'primary', ARRAY['fixture.read']::text[],
                    '{}'::jsonb, true, 1)
            """), {"id": bee_id})
        automation_id = await create_automation(
            database, owner, bee_id=bee_id, tools=["fixture.read"],
        )
        model = ScriptedModel(json.dumps({
            "status": "Qwen4 27B is out.", "key_facts": {"model": "Qwen4-27B"},
            "notify": False, "message": "Qwen4 27B is out.",
        }))
        client = httpx.AsyncClient(transport=httpx.MockTransport(model), base_url="http://fixture.test")
        try:
            fixture_state = SimpleNamespace(
                client=client,
                settings=Settings(
                    api_key="fixture",
                    primary=Backend(url="http://model.test/v1", model="fixture"),
                    tool_rounds=2,
                ),
                approvals=Approvals(b"fixture-key"),
                configured_tools=[tool],
                db=database,
                bridge=None,
            )
            run = await runner.run_automation(fixture_state, automation_id)
        finally:
            await client.aclose()
        assert run is not None and run.outcome == "success"
        assert seen == ["Qwen4"]
        steps = await fetch_steps(database, run.id)
        assert [step["seq"] for step in steps] == list(range(len(steps)))
        kinds = [step["kind"] for step in steps]
        assert "model" in kinds and "tool" in kinds and "condition" in kinds and "delivery" in kinds
        tool_step = next(step for step in steps if step["kind"] == "tool")
        assert tool_step["name"] == "fixture.read" and tool_step["ok"] is True
        encoded = json.dumps(tool_step["detail"])
        assert url not in encoded and "fixture.example" not in encoded
        assert secret not in encoded and "supersecret" not in encoded
        assert len(json.dumps(tool_step["detail"]).encode("utf-8")) <= 8192
        # Every stored detail is JSON and within the cap.
        for step in steps:
            assert len(json.dumps(step["detail"], ensure_ascii=False).encode("utf-8")) <= 8192

    asyncio.run(scenario())


@requires_database
def test_mail_watch_cursor_is_passed_and_kept(database, owner):
    async def scenario():
        automation_id = await create_automation(
            database, owner, tools=["mail.search", "mail.read"],
            state_value={"facts_hash": "the run before", "last_uid": 100},
        )
        async with database.begin() as connection:
            await connection.execute(text(
                "UPDATE automations SET last_run_at = :moment WHERE id = :id"
            ), {"id": automation_id, "moment": NOW - timedelta(hours=1)})
        seen: list[dict] = []

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            seen.append({"instruction": instruction, "mail_after_uid": kwargs.get("mail_after_uid")})
            return model_answer("One new message.", facts={"last_uid": 101}, notify=False)

        with patch.object(runner, "run_instruction", run):
            result = await runner.run_automation(SimpleNamespace(db=database), automation_id)
        assert result is not None and result.outcome == "success"
        told = seen[0]
        assert "since 2026-01-01" in told["instruction"]
        assert "newer than UID 100" in told["instruction"]
        assert told["mail_after_uid"] == 100
        current = await fetch_automation(database, automation_id)
        assert current["state"]["last_uid"] == 101

    asyncio.run(scenario())


@requires_database
def test_concurrency_limit_and_a_broken_dispatch_do_not_stop_others(database, owner):
    async def scenario():
        schedules = [await create_schedule(database, owner) for _ in range(4)]
        automation_ids = [
            await create_automation(database, owner, schedule_id=schedule["id"])
            for schedule in schedules
        ]
        release = asyncio.Event()
        both_started = asyncio.Event()
        running = 0
        peak = 0

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            if running == 2:
                both_started.set()
            await release.wait()
            running -= 1
            return model_answer()

        disp = dispatcher(database)
        try:
            with patch.object(runner, "run_instruction", run):
                occurrence = schedules[0]["next_run_at"]
                assert await expand_due(database, occurrence, dispatch=disp) == 4
                await asyncio.wait_for(both_started.wait(), 10)
                assert len(disp.running) == 2
                assert (running, peak) == (2, 2)
                release.set()
                await asyncio.wait_for(disp.drain(), 20)
        finally:
            await disp.stop()
        assert (running, peak) == (0, 2)
        assert disp.running == set()
        assert len(await fetch_runs(database, automation_ids[0])) == 1

        # An occurrence that raises outside its run does not stop the rest.
        schedules2 = [await create_schedule(database, owner) for _ in range(2)]
        for schedule in schedules2:
            await create_automation(database, owner, schedule_id=schedule["id"])

        async def broken(*args, **kwargs):
            raise RuntimeError("a bug in the dispatcher path")

        disp = dispatcher(database)
        try:
            with patch.object(runner, "run_automation", broken):
                assert await expand_due(database, schedules2[0]["next_run_at"], dispatch=disp) == 2
                await asyncio.wait_for(disp.drain(), 20)
        finally:
            await disp.stop()
        assert disp.running == set()

    asyncio.run(scenario())


@requires_database
def test_worker_runner_dispatcher_wiring(database):
    async def scenario():
        from biflok import jobs

        with patch.object(Settings, "from_env", side_effect=KeyError("BIFLOK_PRIMARY_URL")):
            disp, client = await jobs.runner_dispatcher(database)
        assert disp is None and client is None

        settings = Settings(api_key="fixture",
                            primary=Backend(url="http://model.test/v1", model="fixture"))
        with patch.object(Settings, "from_env", return_value=settings):
            disp, client = await jobs.runner_dispatcher(database)
        try:
            assert isinstance(disp, runner.RunnerDispatcher)
            assert disp.concurrency == runner.CONCURRENT_RUNS
            assert (disp.state.db, disp.state.settings, disp.state.client) == (database, settings, client)
        finally:
            await disp.stop()
            await client.aclose()

    asyncio.run(scenario())


@requires_database
def test_reconcile_unfinished_runs_closes_stale_placeholders(database, owner):
    async def scenario():
        bee_id = f"reconcile-bee-{uuid4().hex[:8]}"
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES (:id, 'Reconcile Bee', 'worker', 'worker', 'honey', 'Fixture bee.',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 1)
            """), {"id": bee_id})
        try:
            automation_id = await create_automation(
                database, owner, bee_id=bee_id, tools=[],
            )
            old = datetime.now(timezone.utc) - timedelta(hours=1)
            async with database.begin() as connection:
                stale_id = await connection.scalar(text("""
                    INSERT INTO automation_runs (
                        automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                        started_at, finished_at, outcome, error
                    ) VALUES (
                        :automation, 1, :bee, 1, 'schedule', :started, NULL, 'cancelled',
                        'stale token sk-fixture-AAAA token=supersecret'
                    ) RETURNING id
                """), {"automation": automation_id, "bee": bee_id, "started": old})
            running = await state.bee_state(database, bee_id)
            assert running is not None and running["state"] == "running"
            assert running["run_id"] == stale_id

            closed = await runner.reconcile_unfinished_runs(database)
            assert closed == 1
            runs = await fetch_runs(database, automation_id)
            row = next(item for item in runs if item["id"] == stale_id)
            assert row["finished_at"] is not None
            assert row["duration_ms"] is not None and row["duration_ms"] > 0
            assert row["outcome"] == "cancelled"
            assert row["error"] and "supersecret" not in row["error"]
            assert "sk" not in row["error"]
            steps = await fetch_steps(database, stale_id)
            assert any(
                step["kind"] == "note" and step["name"] == "cancelled"
                and step["detail"]["outcome"] == "cancelled"
                for step in steps
            )
            done = await state.bee_state(database, bee_id)
            assert done is not None and done["state"] != "running"

            # Reconciled cancelled rows do not consume the daily cap.
            settings = runner.HiveSettings(max_runs_per_day=1, max_hive_runs_per_day=10)
            assert await runner.daily_cap_reason(
                database, await runner.load_automation(database, automation_id), settings,
            ) is None

            # A fresh unfinished placeholder is left alone.
            async with database.begin() as connection:
                fresh_id = await connection.scalar(text("""
                    INSERT INTO automation_runs (
                        automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                        started_at, finished_at, outcome
                    ) VALUES (
                        :automation, 1, :bee, 1, 'schedule', now(), NULL, 'cancelled'
                    ) RETURNING id
                """), {"automation": automation_id, "bee": bee_id})
            assert await runner.reconcile_unfinished_runs(database) == 0
            fresh = next(item for item in await fetch_runs(database, automation_id)
                         if item["id"] == fresh_id)
            assert fresh["finished_at"] is None
        finally:
            async with database.begin() as connection:
                await connection.execute(text("DELETE FROM automations WHERE person_key = :owner"),
                                         {"owner": owner})
                await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": bee_id})

    asyncio.run(scenario())


@requires_database
def test_finalize_failure_or_cancel_still_closes_placeholder(database, owner):
    async def scenario():
        automation_id = await create_automation(database, owner)

        async def run(state, person_key, instruction, tool_ids, budget=None, **kwargs):
            return model_answer()

        with patch.object(runner, "run_instruction", run), patch.object(
            runner, "_finalize_run", side_effect=RuntimeError("fixture finalize failure"),
        ):
            with pytest.raises(RuntimeError):
                await runner.run_automation(SimpleNamespace(db=database), automation_id)
        runs = await fetch_runs(database, automation_id)
        assert len(runs) == 1
        assert runs[0]["finished_at"] is not None
        assert runs[0]["outcome"] == "cancelled"
        assert runs[0]["error"] and "fixture finalize failure" in runs[0]["error"]
        steps = await fetch_steps(database, runs[0]["id"])
        assert any(
            step["kind"] == "note" and step["name"] == "cancelled"
            for step in steps
        )

        second_id = await create_automation(database, owner)
        with patch.object(runner, "run_instruction", run), patch.object(
            runner, "_finalize_run", side_effect=asyncio.CancelledError(),
        ):
            with pytest.raises(asyncio.CancelledError):
                await runner.run_automation(SimpleNamespace(db=database), second_id)
        second_runs = await fetch_runs(database, second_id)
        assert len(second_runs) == 1
        assert second_runs[0]["finished_at"] is not None
        assert second_runs[0]["outcome"] == "cancelled"
        assert (await state.bee_states(database)) is not None

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Live bee state.
# ---------------------------------------------------------------------------


@requires_database
def test_bee_state_transition_sequence_idle_running_done_needs_you(database, owner):
    async def scenario():
        bee_id = f"state-bee-{uuid4().hex[:8]}"
        async with database.begin() as connection:
            await connection.execute(text("""
                INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                    model_role, tool_grants, budget, enabled, rev)
                VALUES (:id, 'State Bee', 'worker', 'worker', 'honey', 'Fixture state bee.',
                    ARRAY[]::text[], '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, 1)
            """), {"id": bee_id})
        try:
            automation_id = await create_automation(
                database, owner, bee_id=bee_id, tools=[],
            )
            states = {item["id"]: item for item in await state.bee_states(database)}
            assert states[bee_id]["state"] == "idle"

            async with database.begin() as connection:
                run_id = await connection.scalar(text("""
                    INSERT INTO automation_runs (
                        automation_id, automation_rev, bee_id, bee_rev, trigger_kind,
                        started_at, finished_at, outcome
                    ) VALUES (
                        :automation, 1, :bee, 1, 'schedule', now(), NULL, 'cancelled'
                    ) RETURNING id
                """), {"automation": automation_id, "bee": bee_id})
            running = await state.bee_state(database, bee_id)
            assert running["state"] == "running" and running["run_id"] == run_id
            assert running["automation_title"]

            async with database.begin() as connection:
                await connection.execute(text("""
                    UPDATE automation_runs SET finished_at = now(), outcome = 'success',
                        summary = 'Checked the page.'
                    WHERE id = :id
                """), {"id": run_id})
            done = await state.bee_state(database, bee_id)
            assert done["state"] == "done" and done["text"] == "Checked the page."
            assert done["summary"] == "Checked the page."

            async with database.begin() as connection:
                await connection.execute(text("""
                    UPDATE automation_runs SET outcome = 'failed', summary = 'Could not check.'
                    WHERE id = :id
                """), {"id": run_id})
                await connection.execute(text("""
                    UPDATE automations SET status = 'needs_you', consecutive_failures = 3
                    WHERE id = :id
                """), {"id": automation_id})
            needs = await state.bee_state(database, bee_id)
            assert needs["state"] == "needs_you" and needs["text"] == "Could not check."
            assert needs["automation_id"] == automation_id
        finally:
            async with database.begin() as connection:
                await connection.execute(text("DELETE FROM automations WHERE person_key = :owner"),
                                         {"owner": owner})
                await connection.execute(text("DELETE FROM bees WHERE id = :id"), {"id": bee_id})

    asyncio.run(scenario())


def test_bee_states_are_safe_without_a_database_or_tables():
    async def scenario():
        assert await state.bee_states(None) == []
        assert await state.bee_state(None, "worker") is None

        class MissingTables:
            def connect(self):
                raise OperationalError("SELECT 1", {}, Exception("relation does not exist"))

        assert await state.bee_states(MissingTables()) == []
        assert await state.bee_state(MissingTables(), "worker") is None
        assert state.derive_state() == "idle"
        assert state.derive_state(unfinished=True) == "running"
        assert state.derive_state(done_last=True) == "done"
        assert state.derive_state(needs_you=True) == "needs_you"

    asyncio.run(scenario())
