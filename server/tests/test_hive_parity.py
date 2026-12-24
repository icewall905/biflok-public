"""UP-25 parity check: 7 days of stubbed-model ticks, old watch path vs Hive runner.

The old pre-UP-24 watch execution decisions are pinned below as a frozen copy of the
legacy ``watch_runs.py``/``watches.py`` logic (commit 8bef838). They are intentionally
not imported from :mod:`biflok.hive.runner`: the reference must not move with the code
it checks. The synthetic scenario, stubbed answers, DB runner harness and comparison
live in ``tools/hive_parity.py`` so the standalone CLI and this test run the same week.

The database test runs the real DB-backed ``run_automation`` over synthetic legacy
watches/watch_runs migrated through ``0047_hive_automations``. It skips cleanly unless
``BIFLOK_FRESH_INSTALL_URL`` points at a disposable PostgreSQL server offered by
``tools/fresh_install_db.py``. No live service, model or notification target is touched.
"""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

TOOLS = Path(__file__).resolve().parents[2] / "tools"


def _load_parity():
    """Load tools/hive_parity.py by path, because tools/ is not a package."""
    spec = importlib.util.spec_from_file_location("biflok_hive_parity", TOOLS / "hive_parity.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


parity = _load_parity()

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
DATABASE_NAME = re.compile(r"bf_t25_parity_[0-9a-f]{12}")
requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)

# ---------------------------------------------------------------------------
# Pinned legacy reference: frozen pre-UP-24 watch decisions, not imported from
# biflok.hive.runner. Copied from the legacy watch_runs.py (commit 8bef838).
# ---------------------------------------------------------------------------

LEGACY_SUCCESS = "success"
LEGACY_FAILED = "failed"
LEGACY_GOAL_WORDS = (
    "released", "delivered", "available", "done", "arrived", "published", "sold out",
)
LEGACY_NEGATION = re.compile(r"\b(?:not|no|never|none|nothing|cannot)\b|n't\b")
LEGACY_NEGATION_WINDOW = 20
LEGACY_MAX_MESSAGE = 1000
LEGACY_LAST_UID = "last_uid"
LEGACY_MAIL_TOOLS = ("mail.search", "mail.read")
LEGACY_FAILURE_OUTCOMES = frozenset({LEGACY_FAILED, "budget_exceeded"})
LEGACY_BLOCK = re.compile(r"<tool_call>(?P<body>.*?)(?:</tool_call>|$)", re.DOTALL)
LEGACY_BARE_FUNCTION = re.compile(r"<function=[^>]*>.*?(?:</function>|$)", re.DOTALL)


def pinned_facts_hash(facts: Any) -> str:
    canonical = json.dumps(facts, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def pinned_readable(facts: Any) -> str:
    return json.dumps(facts, sort_keys=True, ensure_ascii=False, default=str).casefold()


def pinned_hint_matches(hint: str | None, message: str | None, facts: Any) -> bool:
    needle = (hint or "").strip().casefold()
    if not needle:
        return False
    return needle in (message or "").casefold() or needle in pinned_readable(facts)


def pinned_uid_of(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    return value if isinstance(value, int) and value > 0 else None


def pinned_stored_uid(state: Any) -> int | None:
    return pinned_uid_of(state.get(LEGACY_LAST_UID)) if isinstance(state, dict) else None


def pinned_says_reached(value: str) -> bool:
    folded = (value or "").casefold()
    for word in LEGACY_GOAL_WORDS:
        start = folded.find(word)
        while start != -1:
            if not LEGACY_NEGATION.search(folded[max(0, start - LEGACY_NEGATION_WINDOW):start]):
                return True
            start = folded.find(word, start + 1)
    return False


def pinned_goal_reached(answer: dict[str, Any]) -> bool:
    return (pinned_says_reached(str(answer.get("status") or ""))
            or pinned_says_reached(str(answer.get("summary") or "")))


def pinned_strip_markup(value: str) -> str:
    cleaned = LEGACY_BARE_FUNCTION.sub("", LEGACY_BLOCK.sub("", value))
    cleaned = re.sub(r"</?(?:tool_call|function|parameter)[^>]*>", "", cleaned)
    return re.sub(r"[ \t]+\n", "\n", cleaned).strip()


def pinned_notification_message(watch: Any, answer: dict[str, Any]) -> str:
    value = str(answer.get("message") or answer.get("summary") or watch.title)
    return " ".join(pinned_strip_markup(value).split())[:LEGACY_MAX_MESSAGE]


@dataclass(frozen=True)
class PinnedDecision:
    notify: bool
    changed: bool
    state: dict[str, Any]
    reason: str = "unchanged"


@dataclass
class PinnedWatch:
    id: int
    person_key: str
    title: str
    instruction: str
    tools: list[str]
    condition: str
    match_hint: str | None
    state: dict[str, Any]
    last_run_at: datetime | None = None
    last_result: str | None = None
    status: str = "active"
    expires_at: datetime | None = None
    max_runs: int | None = None
    runs: int = 0
    schedule_enabled: bool = True
    consecutive_failures: int = 0  # derived only for parity comparison; old row had no column


def pinned_decide(watch: PinnedWatch, answer: dict[str, Any]) -> PinnedDecision:
    facts = answer.get("facts") or {}
    current = pinned_facts_hash(facts)
    previous = watch.state or {}
    if answer.get("outcome") == LEGACY_SUCCESS and (rebase := answer.get("mail_rebase")):
        state = {
            key: value for key, value in previous.items()
            if key not in {"facts", "facts_hash", "notified_hash", "last_status",
                           LEGACY_LAST_UID}
        }
        state.update({
            LEGACY_LAST_UID: rebase["last_uid"],
            "mail_scope": rebase["scope"],
            "facts_hash": pinned_facts_hash({}),
        })
        return PinnedDecision(False, False, state, "mail cursor reset")
    stored = previous.get("facts_hash")
    baseline = not stored
    failed = answer.get("outcome") != LEGACY_SUCCESS
    uid = pinned_uid_of(facts.get("last_uid")) if isinstance(facts, dict) else None
    previous_uid = pinned_stored_uid(previous)
    repeated = uid is not None and previous_uid is not None and uid <= previous_uid
    changed = not baseline and not failed and not repeated and current != stored
    status = str(answer.get("status") or "")
    reason = "unchanged"
    if failed:
        return PinnedDecision(False, False, dict(previous), "failed")
    elif repeated:
        notify, reason = False, "already told"
    elif watch.condition == "always":
        notify, reason = True, "always"
    elif baseline:
        notify = bool(answer.get("notify") and pinned_goal_reached(answer))
        reason = "goal reached" if notify else "baseline"
    elif watch.condition == "change":
        notify = bool(changed and answer.get("notify"))
        reason = "changed" if notify else ("not news" if changed else "unchanged")
    else:
        already = previous.get("notified_hash") == current
        notify = not already and pinned_hint_matches(
            watch.match_hint, answer.get("message"), facts,
        )
        reason = "matched" if notify else ("already told" if already else "no match")
    state = {
        **previous,
        "facts_hash": current,
        "facts": facts,
        "last_status": status,
        "notified_hash": current if notify else previous.get("notified_hash"),
    }
    if answer.get("mail_scope"):
        state["mail_scope"] = answer["mail_scope"]
    if uid is not None:
        reported = pinned_stored_uid(previous)
        state[LEGACY_LAST_UID] = uid if reported is None else max(reported, uid)
    return PinnedDecision(notify, changed, state, reason)


def pinned_budget_of(watch: PinnedWatch) -> int | None:
    value = (watch.state or {}).get("budget")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def pinned_skip_reason(watch: PinnedWatch, now: datetime) -> str | None:
    if watch.expires_at is not None and now >= watch.expires_at:
        return f"This watch reached its expiry on {watch.expires_at.date().isoformat()}."
    if watch.max_runs is not None and watch.runs >= watch.max_runs:
        return f"This watch has used all {watch.max_runs} of its runs."
    return None


def _pinned_update_package(package: dict[str, Any], watch: PinnedWatch,
                           answer: dict[str, Any], now: datetime) -> None:
    package_id = watch.state.get("package_id")
    facts = answer.get("facts")
    if type(package_id) is not int or not isinstance(facts, dict):
        return
    status = facts.get("status")
    if not isinstance(status, str):
        return
    status = status.strip().lower()
    if not status or status == "unknown":
        return
    last_event = facts.get("last_event")
    eta = facts.get("eta")
    try:
        expected = datetime.fromisoformat(eta) if isinstance(eta, str) else None
    except ValueError:
        expected = None
    if expected is not None and expected.tzinfo is None:
        expected = expected.replace(tzinfo=timezone.utc)
    package["status"] = status[:40]
    if isinstance(last_event, str):
        package["last_event"] = last_event.strip()[:1000]
    if expected is not None:
        package["eta"] = expected
    if package["delivered_at"] is None and status == "delivered":
        package["delivered_at"] = now


def pinned_run_week(specs: tuple[Any, ...] | list[Any],
                    person_key: str = "fixture-parity") -> list[dict[str, Any]]:
    """The pinned old watch path over in-memory legacy-shaped rows for 7 days."""
    watches = {
        spec.key: PinnedWatch(
            id=spec.legacy_id, person_key=person_key, title=spec.title,
            instruction=spec.instruction, tools=list(spec.tools), condition=spec.condition,
            match_hint=spec.match_hint, state=copy.deepcopy(spec.state),
            expires_at=spec.expires_at, max_runs=spec.max_runs,
        )
        for spec in specs
    }
    packages: dict[int, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for day, now in enumerate(parity.TICKS):
        for spec in specs:
            watch = watches[spec.key]
            package_id = watch.state.get("package_id")
            package = None
            if isinstance(package_id, int):
                package = packages.setdefault(package_id, {
                    "status": "unknown", "last_event": None, "eta": None, "delivered_at": None,
                })
            base: dict[str, Any] = {
                "key": spec.key, "day": day, "ran": False, "outcome": None, "changed": None,
                "summary": None, "delivered": None, "notify": None, "reason": None,
                "state": None, "status": watch.status, "runs": watch.runs,
                "last_result": watch.last_result,
                "consecutive_failures": watch.consecutive_failures,
                "last_run_at": watch.last_run_at,
                "schedule_enabled": watch.schedule_enabled,
                "package": copy.deepcopy(package) if package is not None else None,
                "budget": None, "mail_after_uid": None, "mail_watch_scope": None,
                "notifications": [],
            }
            if watch.status != "active":
                base["state"] = copy.deepcopy(watch.state)
                records.append(base)
                continue
            skip = pinned_skip_reason(watch, now)
            if skip is not None:
                watch.runs += 1
                watch.last_run_at = now
                watch.last_result = skip
                watch.status = "done"
                watch.schedule_enabled = False
                base.update({
                    "ran": True, "outcome": "skipped", "changed": False, "summary": skip,
                    "delivered": False, "notify": False, "reason": "skipped",
                    "state": copy.deepcopy(watch.state), "status": watch.status,
                    "runs": watch.runs, "last_result": watch.last_result,
                    "consecutive_failures": watch.consecutive_failures,
                    "last_run_at": watch.last_run_at,
                    "schedule_enabled": watch.schedule_enabled,
                    "package": copy.deepcopy(package) if package is not None else None,
                })
                records.append(base)
                continue

            after_uid = pinned_stored_uid(watch.state)
            cursor: dict[str, Any] = (
                {"mail_after_uid": after_uid} if after_uid is not None else {}
            )
            if any(tool in LEGACY_MAIL_TOOLS for tool in watch.tools):
                cursor["mail_watch_scope"] = watch.state.get("mail_scope") or ""
                if cursor["mail_watch_scope"] and watch.state.get(LEGACY_LAST_UID) == 0:
                    cursor["mail_after_uid"] = 0
            budget = pinned_budget_of(watch)
            answer = parity.scripted_answer(spec.key, day)
            if answer.get("outcome") == LEGACY_SUCCESS:
                _pinned_update_package(package if package is not None else {}, watch,
                                       answer, now)
            decision = pinned_decide(watch, answer)
            outcome = answer.get("outcome") or LEGACY_FAILED
            summary = answer.get("summary") or None
            watch.runs += 1
            watch.last_run_at = now
            if summary is not None:
                watch.last_result = summary
            watch.state = copy.deepcopy(decision.state)
            notifications: list[str] = []
            delivered = False
            if decision.notify:
                message = pinned_notification_message(watch, answer)
                if message:
                    delivered = True
                    notifications.append(message)
            if answer.get("outcome") == LEGACY_SUCCESS and answer.get("notify") \
                    and pinned_goal_reached(answer):
                if watch.status == "active":
                    watch.status = "done"
                watch.schedule_enabled = False
            if outcome == LEGACY_SUCCESS:
                watch.consecutive_failures = 0
            elif outcome in LEGACY_FAILURE_OUTCOMES:
                watch.consecutive_failures += 1
            base.update({
                "ran": True, "outcome": outcome, "changed": decision.changed,
                "summary": summary, "delivered": delivered, "notify": decision.notify,
                "reason": decision.reason, "state": copy.deepcopy(watch.state),
                "status": watch.status, "runs": watch.runs,
                "last_result": watch.last_result,
                "consecutive_failures": watch.consecutive_failures,
                "last_run_at": watch.last_run_at,
                "schedule_enabled": watch.schedule_enabled,
                "package": copy.deepcopy(package) if package is not None else None,
                "budget": budget,
                "mail_after_uid": cursor.get("mail_after_uid"),
                "mail_watch_scope": cursor.get("mail_watch_scope"),
                "notifications": notifications,
            })
            records.append(base)
    return records


def _assert_scenario_coverage(records: list[dict[str, Any]]) -> None:
    """Make sure the week really exercised every required watch behaviour."""
    assert {record["key"] for record in records} == {
        "page", "search", "parcel", "price", "mail", "custom",
    }
    outcomes = {record["outcome"] for record in records if record["ran"]}
    assert {"success", "failed", "budget_exceeded", "skipped"} <= outcomes
    assert any(record["notify"] and record["delivered"] for record in records)
    assert any(record["notify"] is False for record in records if record["ran"])
    skipped = [record for record in records if record["outcome"] == "skipped"]
    assert any("expiry" in (record["last_result"] or "") for record in skipped)
    assert any("used all 2" in (record["last_result"] or "") for record in skipped)
    assert any(record["status"] == "done" for record in records)
    # Conditions change/match/always all ran and made decisions.
    assert any(record["reason"] == "changed" for record in records)
    assert any(record["reason"] == "matched" for record in records)
    assert any(record["reason"] == "always" for record in records)
    assert any(record["reason"] == "already told" for record in records)
    # Failure counts reach two in a row and reset after a success.
    page = {record["day"]: record for record in records if record["key"] == "page"}
    assert (page[3]["consecutive_failures"], page[4]["consecutive_failures"],
            page[5]["consecutive_failures"]) == (1, 2, 0)
    # Mail uid cursor, repeated uid, rebase and new scope.
    mail = {record["day"]: record for record in records if record["key"] == "mail"}
    assert mail[0]["mail_watch_scope"] == ""
    assert mail[1]["mail_after_uid"] == 100 and mail[1]["mail_watch_scope"] == "INBOX"
    assert mail[2]["notify"] is False and mail[2]["reason"] == "already told"
    assert mail[3]["state"]["last_uid"] == 101
    assert mail[4]["reason"] == "mail cursor reset"
    assert mail[4]["state"]["last_uid"] == 5 and mail[4]["state"]["mail_scope"] == "Archive"
    assert mail[5]["mail_after_uid"] == 5 and mail[5]["delivered"] is True
    # Package status and delivered_at moved with the carrier facts.
    parcel = {record["day"]: record for record in records if record["key"] == "parcel"}
    assert parcel[2]["package"]["status"] == "out_for_delivery"
    assert parcel[5]["package"]["status"] == "delivered"
    assert parcel[5]["package"]["delivered_at"] == parity.TICKS[5]
    # The tool-call markup was stripped from the price notification.
    price = {record["day"]: record for record in records if record["key"] == "price"}
    assert price[5]["notifications"] == ["Tea costs 8 DKK."]
    assert "tool_call" not in json.dumps(price[5]["notifications"])
    # Custom watch keeps its budget state through max_runs completion.
    custom = {record["day"]: record for record in records if record["key"] == "custom"}
    assert custom[0]["budget"] == 2 and custom[1]["budget"] == 2
    assert custom[1]["state"]["budget"] == 2
    assert custom[2]["outcome"] == "skipped" and custom[2]["status"] == "done"


def test_pinned_legacy_and_runner_pure_decisions_agree_over_seven_days():
    specs = parity.synthetic_watches()
    old = pinned_run_week(specs)
    new = parity.run_new_pure_week(specs)
    mismatches = parity.compare_weeks(old, new)
    assert not mismatches, parity.format_report(old, new, mismatches)
    _assert_scenario_coverage(old)


# ---------------------------------------------------------------------------
# Disposable PostgreSQL fixture: migrate to 0046, seed legacy watches/watch_runs,
# upgrade through 0047 backfill, then run the real DB-backed runner.
# ---------------------------------------------------------------------------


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
def backfilled_database():
    url = maintenance_url()
    name = f"bf_t25_parity_{uuid.uuid4().hex[:12]}"
    assert DATABASE_NAME.fullmatch(name)
    asyncio.run(_admin(url, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    db_url = url.set(database=name)
    engine = None
    try:
        _alembic(url, name, "upgrade", "0046_hive_core")

        async def seed():
            seed_engine = create_async_engine(db_url, poolclass=NullPool)
            try:
                async with seed_engine.begin() as connection:
                    await connection.execute(text("""
                        INSERT INTO people (key, display_name, kind, timezone)
                        VALUES (:key, 'Parity fixture', 'adult', 'UTC')
                    """), {"key": parity.PERSON_KEY})
                    package_id = int(await connection.scalar(text("""
                        INSERT INTO packages (person_key, carrier, number, label, source)
                        VALUES (:key, 'fixture', 'PARITY123', 'Fixture parcel', 'watch')
                        RETURNING id
                    """), {"key": parity.PERSON_KEY}))
                    specs = parity.synthetic_watches(package_id=package_id)
                    watch_ids: dict[str, int] = {}
                    schedule_ids: dict[str, int] = {}
                    for spec in specs:
                        schedule_id = int(await connection.scalar(text("""
                            INSERT INTO schedules (
                                person_key, kind, title, message, rrule, dtstart, timezone,
                                next_run_at, enabled, created_by
                            ) VALUES (
                                :person, 'watch', :title, :message, :rrule, :dtstart, :timezone,
                                :next_run_at, true, 'agent'
                            ) RETURNING id
                        """), {
                            "person": parity.PERSON_KEY, "title": spec.title,
                            "message": spec.instruction, "rrule": spec.rrule,
                            "dtstart": parity.TICKS[0], "timezone": spec.timezone,
                            "next_run_at": parity.TICKS[0],
                        }))
                        watch_id = int(await connection.scalar(text("""
                            INSERT INTO watches (
                                person_key, title, instruction, schedule_id, tools, condition,
                                match_hint, state, status, expires_at, max_runs, runs
                            ) VALUES (
                                :person, :title, :instruction, :schedule_id,
                                CAST(:tools AS text[]), :condition, :match_hint,
                                CAST(:state AS jsonb), 'active', :expires_at, :max_runs, 0
                            ) RETURNING id
                        """), {
                            "person": parity.PERSON_KEY, "title": spec.title,
                            "instruction": spec.instruction, "schedule_id": schedule_id,
                            "tools": list(spec.tools), "condition": spec.condition,
                            "match_hint": spec.match_hint,
                            "state": json.dumps(spec.state),
                            "expires_at": spec.expires_at, "max_runs": spec.max_runs,
                        }))
                        watch_ids[spec.key] = watch_id
                        schedule_ids[spec.key] = schedule_id
                    return specs, package_id, watch_ids, schedule_ids
            finally:
                await seed_engine.dispose()

        specs, package_id, watch_ids, schedule_ids = asyncio.run(seed())
        # The 0047 upgrade backfills automations, revisions and automation_runs.
        _alembic(url, name, "upgrade", "head")
        engine = create_async_engine(db_url, poolclass=NullPool)

        async def automation_mapping():
            async with engine.connect() as connection:
                rows = (await connection.execute(text("""
                    SELECT id, legacy_watch_id FROM automations
                    WHERE person_key = :person AND legacy_watch_id IS NOT NULL
                    ORDER BY legacy_watch_id
                """), {"person": parity.PERSON_KEY})).mappings().all()
            return {int(row["legacy_watch_id"]): int(row["id"]) for row in rows}

        by_legacy = asyncio.run(automation_mapping())
        assert set(by_legacy) == {spec.legacy_id for spec in specs}
        automation_ids = {spec.key: by_legacy[spec.legacy_id] for spec in specs}
        yield {
            "engine": engine, "specs": specs, "automation_ids": automation_ids,
            "package_id": package_id, "watch_ids": watch_ids, "schedule_ids": schedule_ids,
        }
    finally:
        if engine is not None:
            asyncio.run(engine.dispose())
        asyncio.run(_admin(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@requires_database
def test_parity_over_backfilled_watches_on_database(backfilled_database):
    engine = backfilled_database["engine"]
    specs = backfilled_database["specs"]
    automation_ids = backfilled_database["automation_ids"]
    old = pinned_run_week(specs)
    new = asyncio.run(parity.run_new_db_week(
        engine, specs, automation_ids, parity.PERSON_KEY,
    ))
    mismatches = parity.compare_weeks(old, new)
    assert not mismatches, parity.format_report(old, new, mismatches)
    _assert_scenario_coverage(old)
    _assert_scenario_coverage(new)

    async def stored_side_effects():
        async with engine.connect() as connection:
            jobs = (await connection.execute(text("""
                SELECT message FROM jobs
                WHERE owner = :owner AND kind = 'intention' ORDER BY id
            """), {"owner": parity.PERSON_KEY})).mappings().all()
            automations = await connection.scalar(text("""
                SELECT count(*) FROM automations
                WHERE person_key = :owner AND kind = 'watch' AND legacy_watch_id IS NOT NULL
            """), {"owner": parity.PERSON_KEY})
            package = (await connection.execute(text("""
                SELECT status, last_event, eta, delivered_at FROM packages WHERE id = :id
            """), {"id": backfilled_database["package_id"]})).mappings().one()
        return [row["message"] for row in jobs], int(automations), dict(package)
    job_messages, automation_count, package = asyncio.run(stored_side_effects())
    expected_messages = [
        message for record in old for message in record["notifications"]
    ]
    assert job_messages == expected_messages
    assert automation_count == 6
    assert package["status"] == "delivered"
    assert package["last_event"] == "Delivered to the door"
    assert package["delivered_at"] == parity.TICKS[5]
