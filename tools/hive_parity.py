#!/usr/bin/env python3
"""UP-25 parity check: run a deterministic 7-day watch simulation against the runner.

The old pre-UP-24 watch path is frozen below as a pinned reference (copied from the
legacy ``watch_runs.py``/``watches.py`` logic). The new path calls the real
:mod:`biflok.hive.runner` pure decisions in the standalone CLI, or the real DB-backed
``run_automation`` when imported by the test and given a disposable PostgreSQL engine.

Everything here is synthetic: no model, network, Home Assistant, Matrix notification or
live database is contacted. The CLI defaults to the in-memory simulation so it can be run
without any service:

    uv run --project server python tools/hive_parity.py

Exit codes: 0 parity holds, 1 a mismatch was found, 2 the simulation could not run.
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

START = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
DAYS = 7
TICKS = tuple(START + timedelta(days=index) for index in range(DAYS))
PERSON_KEY = "fixture-parity"
MAIL_TOOLS = ("mail.search", "mail.read")
LAST_UID = "last_uid"
SUCCESS = "success"
FAILED = "failed"
BUDGET_EXCEEDED = "budget_exceeded"
SKIPPED = "skipped"
FAILURE_OUTCOMES = frozenset({FAILED, BUDGET_EXCEEDED})
GOAL_WORDS = ("released", "delivered", "available", "done", "arrived", "published", "sold out")
NEGATION = re.compile(r"\b(?:not|no|never|none|nothing|cannot)\b|n't\b")
NEGATION_WINDOW = 20
MAX_MESSAGE = 1000
FAILED_SUMMARY = "This run did not manage to check anything."


@dataclass(frozen=True)
class WatchSpec:
    """One synthetic legacy watch, with the fields the migration backfills."""

    key: str
    legacy_id: int
    title: str
    instruction: str
    tools: tuple[str, ...]
    condition: str
    match_hint: str | None
    state: dict[str, Any]
    rrule: str
    timezone: str = "UTC"
    expires_at: datetime | None = None
    max_runs: int | None = None


def synthetic_watches(package_id: int = 1) -> tuple[WatchSpec, ...]:
    """All five backfilled templates plus a custom watch, with varied conditions."""
    expiry = TICKS[6] - timedelta(hours=1)
    return (
        WatchSpec(
            key="page", legacy_id=1, title="Page changes",
            instruction=("Read https://example.test/page and tell me what changed there "
                         "since the last run."),
            tools=("web_search", "web.fetch"), condition="change", match_hint=None,
            state={}, rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        ),
        WatchSpec(
            key="search", legacy_id=2, title="Search for new releases",
            instruction=("Search for new qwen checkpoints and tell me what appeared since "
                         "the last run."),
            tools=("web_search", "web.fetch"), condition="match",
            match_hint="qwen4 27b", state={}, rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        ),
        WatchSpec(
            key="parcel", legacy_id=3, title="Parcel tracking",
            instruction=("Track parcel 123 at https://example.test/track and tell me where "
                         "the parcel is."),
            tools=("web_search", "web.fetch"), condition="change", match_hint=None,
            state={"package_id": package_id}, rrule="FREQ=HOURLY;INTERVAL=2",
        ),
        WatchSpec(
            key="price", legacy_id=4, title="Tea price",
            instruction=("Read the price of tea at https://example.test/tea and tell me "
                         "what it costs now."),
            tools=("web_search", "web.fetch"), condition="always", match_hint=None,
            state={}, rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0", expires_at=expiry,
        ),
        WatchSpec(
            key="mail", legacy_id=5, title="Mail from Boss",
            instruction=("Search my mail for new messages from Boss about the budget and "
                         "read the ones that match."),
            tools=MAIL_TOOLS, condition="change", match_hint=None, state={},
            rrule="FREQ=MINUTELY;INTERVAL=15",
        ),
        WatchSpec(
            key="custom", legacy_id=6, title="Bespoke note",
            instruction="Do something bespoke with the fixture note.",
            tools=(), condition="change", match_hint=None,
            state={"budget": 2}, rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0", max_runs=2,
        ),
    )


def _success(status: str, facts: dict[str, Any], notify: bool,
             message: str | None = None, *, mail_scope: str | None = None) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "summary": status,
        "status": status,
        "facts": facts,
        "changed": False,
        "notify": notify,
        "message": status if message is None else message,
        "structured": True,
        "outcome": SUCCESS,
        "trace_id": None,
    }
    if mail_scope is not None:
        answer["mail_scope"] = mail_scope
    return answer


def _failure(summary: str, *, outcome: str = FAILED, notify: bool = True) -> dict[str, Any]:
    return {
        "summary": summary,
        "status": "",
        "facts": {},
        "changed": False,
        "notify": notify,
        "message": "This failed run must never be delivered.",
        "structured": False,
        "outcome": outcome,
        "trace_id": None,
    }


def scripted_answer(key: str, day: int) -> dict[str, Any]:
    """The deterministic stubbed model answer for one watch and one day (0..6)."""
    if key == "page":
        page = {
            0: _success("The page is unchanged.",
                        {"title": "Fixture page", "changed": "none"}, True,
                        "The fixture page is ready."),
            1: _success("The page is unchanged.",
                        {"title": "Fixture page", "changed": "none"}, True,
                        "The fixture page is ready."),
            2: _success("The page has a new paragraph.",
                        {"title": "Fixture page", "changed": "New paragraph"}, True,
                        "The page now has a new paragraph."),
            3: _failure("The page check did not finish."),
            4: _failure("The page check did not finish again."),
            5: _success("A minor edit appeared.",
                        {"title": "Fixture page", "changed": "Minor wording edit"}, False,
                        "A minor wording edit appeared."),
            6: _success("A new section was published on the page.",
                        {"title": "Fixture page", "changed": "New section"}, True,
                        "The new section is published."),
        }
        return copy.deepcopy(page[day])
    if key == "search":
        search = {
            0: _success("Nothing new yet.", {"found": "none", "source": "none"}, True),
            1: _success("A Qwen4 27B checkpoint appeared.",
                        {"found": "Qwen4 27B", "source": "fixture-hub"}, True,
                        "A Qwen4 27B checkpoint is on the fixture hub."),
            2: _success("A Qwen4 27B checkpoint appeared.",
                        {"found": "Qwen4 27B", "source": "fixture-hub"}, True,
                        "A Qwen4 27B checkpoint is on the fixture hub."),
            3: _success("Another Qwen4 27B checkpoint appeared.",
                        {"found": "Qwen4-27B-awq", "source": "fixture-hub"}, True,
                        "Another Qwen4 27B checkpoint is here."),
            4: _success("A different small model appeared.",
                        {"found": "Qwen3 1.5B", "source": "fixture-hub"}, True,
                        "A Qwen3 1.5B model is here."),
            5: _failure("The run used all of its tool budget.", outcome=BUDGET_EXCEEDED),
            6: _success("A fresh Qwen4 27B checkpoint appeared.",
                        {"found": "Qwen4-27B-gguf", "source": "fixture-hub"}, True,
                        "A Qwen4 27B checkpoint is back."),
        }
        return copy.deepcopy(search[day])
    if key == "parcel":
        parcel = {
            0: _success("The parcel is in transit.",
                        {"status": "in_transit", "last_event": "Picked up at depot",
                         "eta": "2026-01-07"}, True),
            1: _success("The parcel is in transit.",
                        {"status": "in_transit", "last_event": "Picked up at depot",
                         "eta": "2026-01-07"}, True),
            2: _success("The parcel is out for delivery.",
                        {"status": "out_for_delivery", "last_event": "Out for delivery",
                         "eta": "2026-01-03"}, True, "Your parcel is out for delivery."),
            3: _failure("The carrier page did not answer."),
            4: _success("The parcel is out for delivery.",
                        {"status": "out_for_delivery", "last_event": "Out for delivery",
                         "eta": "2026-01-03"}, True, "Your parcel is out for delivery."),
            5: _success("Your parcel was delivered.",
                        {"status": "delivered", "last_event": "Delivered to the door",
                         "eta": None}, True, "Your parcel was delivered."),
            6: _success("Your parcel was delivered.",
                        {"status": "delivered", "last_event": "Delivered to the door",
                         "eta": None}, True, "Your parcel was delivered."),
        }
        return copy.deepcopy(parcel[day])
    if key == "price":
        price = {
            0: _success("Tea costs 10 DKK.", {"price": 10, "currency": "DKK"}, False,
                        "Tea costs 10 DKK."),
            1: _success("Tea costs 10 DKK.", {"price": 10, "currency": "DKK"}, False,
                        "Tea costs 10 DKK."),
            2: _failure("The price page did not load."),
            3: _success("Tea costs 9 DKK.", {"price": 9, "currency": "DKK"}, True,
                        "Tea dropped to 9 DKK."),
            4: _success("Tea costs 9 DKK.", {"price": 9, "currency": "DKK"}, False, ""),
            5: _success("Tea costs 8 DKK.", {"price": 8, "currency": "DKK"}, False,
                        "<tool_call>\n<function=fixture>\n</function>\n</tool_call>"
                        "Tea costs 8 DKK."),
            6: _success("Tea costs 8 DKK.", {"price": 8, "currency": "DKK"}, False),
        }
        return copy.deepcopy(price[day])
    if key == "mail":
        inbox = {
            0: _success("One message from Boss about the budget.",
                        {"last_uid": 100, "from": "Boss", "subject": "Budget"}, True,
                        "Boss sent a message about the budget.", mail_scope="INBOX"),
            1: _success("One new message from Boss about the budget.",
                        {"last_uid": 101, "from": "Boss", "subject": "Budget update"}, True,
                        "Boss sent a new budget update.", mail_scope="INBOX"),
            2: _success("Boss sent a note about the budget.",
                        {"last_uid": 101, "from": "Boss", "subject": "Different wording"},
                        True, "Boss sent another note about the budget.",
                        mail_scope="INBOX"),
            3: _success("Boss sent an older note.",
                        {"last_uid": 99, "from": "Boss", "subject": "Older budget note"},
                        True, "Boss sent an older budget note.", mail_scope="INBOX"),
            4: {
                "summary": "Mail watch cursor refreshed. Future checks will look for new arrivals.",
                "status": "",
                "facts": {},
                "changed": False,
                "notify": False,
                "message": "",
                "structured": True,
                "outcome": SUCCESS,
                "trace_id": None,
                "mail_rebase": {"last_uid": 5, "scope": "Archive"},
            },
            5: _success("One new message from Boss.",
                        {"last_uid": 6, "from": "Boss", "subject": "Archive budget"},
                        True, "Boss sent an archived budget note.", mail_scope="Archive"),
            6: _success("One new message from Boss.",
                        {"last_uid": 6, "from": "Boss", "subject": "Archive budget"},
                        True, "Boss sent an archived budget note.", mail_scope="Archive"),
        }
        return copy.deepcopy(inbox[day])
    if key == "custom":
        custom = {
            0: _success("Note alpha.", {"note": "alpha"}, True, "The note says alpha."),
            1: _success("Note beta.", {"note": "beta"}, True, "The note says beta."),
            2: _success("Note gamma.", {"note": "gamma"}, True, "The note says gamma."),
            3: _success("Note delta.", {"note": "delta"}, True, "The note says delta."),
            4: _success("Note epsilon.", {"note": "epsilon"}, True, "The note says epsilon."),
            5: _success("Note zeta.", {"note": "zeta"}, True, "The note says zeta."),
            6: _success("Note eta.", {"note": "eta"}, True, "The note says eta."),
        }
        return copy.deepcopy(custom[day])
    raise KeyError(key)


# ---------------------------------------------------------------------------
# Pinned legacy reference (frozen copy of pre-UP-24 watch_runs.py, commit 8bef838).
# The same frozen reference lives inside server/tests/test_hive_parity.py so the test
# never reads the new runner for the old path.
# ---------------------------------------------------------------------------


def legacy_facts_hash(facts: Any) -> str:
    canonical = json.dumps(facts, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def legacy_readable(facts: Any) -> str:
    return json.dumps(facts, sort_keys=True, ensure_ascii=False, default=str).casefold()


def legacy_hint_matches(hint: str | None, message: str | None, facts: Any) -> bool:
    needle = (hint or "").strip().casefold()
    if not needle:
        return False
    return needle in (message or "").casefold() or needle in legacy_readable(facts)


def legacy_uid_of(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    return value if isinstance(value, int) and value > 0 else None


def legacy_stored_uid(state: Any) -> int | None:
    return legacy_uid_of(state.get(LAST_UID)) if isinstance(state, dict) else None


def legacy_says_reached(text: str) -> bool:
    folded = (text or "").casefold()
    for word in GOAL_WORDS:
        start = folded.find(word)
        while start != -1:
            if not NEGATION.search(folded[max(0, start - NEGATION_WINDOW):start]):
                return True
            start = folded.find(word, start + 1)
    return False


def legacy_goal_reached(answer: dict[str, Any]) -> bool:
    return (legacy_says_reached(str(answer.get("status") or ""))
            or legacy_says_reached(str(answer.get("summary") or "")))


legacy_BLOCK = re.compile(r"<tool_call>(?P<body>.*?)(?:</tool_call>|$)", re.DOTALL)
legacy_BARE_FUNCTION = re.compile(r"<function=[^>]*>.*?(?:</function>|$)", re.DOTALL)


def legacy_strip_markup(text: str) -> str:
    cleaned = legacy_BARE_FUNCTION.sub("", legacy_BLOCK.sub("", text))
    cleaned = re.sub(r"</?(?:tool_call|function|parameter)[^>]*>", "", cleaned)
    return re.sub(r"[ \t]+\n", "\n", cleaned).strip()


def legacy_notification_message(watch: Any, answer: dict[str, Any]) -> str:
    value = str(answer.get("message") or answer.get("summary") or watch.title)
    return " ".join(legacy_strip_markup(value).split())[:MAX_MESSAGE]


@dataclass(frozen=True)
class LegacyDecision:
    notify: bool
    changed: bool
    state: dict[str, Any]
    reason: str = "unchanged"


def legacy_decide(watch: Any, answer: dict[str, Any]) -> LegacyDecision:
    facts = answer.get("facts") or {}
    current = legacy_facts_hash(facts)
    previous = watch.state or {}
    if answer.get("outcome") == SUCCESS and (rebase := answer.get("mail_rebase")):
        state = {
            key: value for key, value in previous.items()
            if key not in {"facts", "facts_hash", "notified_hash", "last_status", LAST_UID}
        }
        state.update({
            LAST_UID: rebase["last_uid"],
            "mail_scope": rebase["scope"],
            "facts_hash": legacy_facts_hash({}),
        })
        return LegacyDecision(False, False, state, "mail cursor reset")
    stored = previous.get("facts_hash")
    baseline = not stored
    failed = answer.get("outcome") != SUCCESS
    uid = legacy_uid_of(facts.get("last_uid")) if isinstance(facts, dict) else None
    previous_uid = legacy_stored_uid(previous)
    repeated = uid is not None and previous_uid is not None and uid <= previous_uid
    changed = not baseline and not failed and not repeated and current != stored
    status = str(answer.get("status") or "")
    reason = "unchanged"
    if failed:
        return LegacyDecision(False, False, dict(previous), "failed")
    elif repeated:
        notify, reason = False, "already told"
    elif watch.condition == "always":
        notify, reason = True, "always"
    elif baseline:
        notify = bool(answer.get("notify") and legacy_goal_reached(answer))
        reason = "goal reached" if notify else "baseline"
    elif watch.condition == "change":
        notify = bool(changed and answer.get("notify"))
        reason = "changed" if notify else ("not news" if changed else "unchanged")
    else:
        already = previous.get("notified_hash") == current
        notify = not already and legacy_hint_matches(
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
        reported = legacy_stored_uid(previous)
        state[LAST_UID] = uid if reported is None else max(reported, uid)
    return LegacyDecision(notify, changed, state, reason)


def legacy_budget_of(watch: Any) -> int | None:
    value = (watch.state or {}).get("budget")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def legacy_skip_reason(watch: Any, now: datetime) -> str | None:
    if watch.expires_at is not None and now >= watch.expires_at:
        return f"This watch reached its expiry on {watch.expires_at.date().isoformat()}."
    if watch.max_runs is not None and watch.runs >= watch.max_runs:
        return f"This watch has used all {watch.max_runs} of its runs."
    return None


@dataclass
class LegacyWatch:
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
    consecutive_failures: int = 0  # derived for comparison; old watches had no column


def _legacy_update_package(package: dict[str, Any], watch: LegacyWatch,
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


def _package_snapshot(package: dict[str, Any] | None) -> dict[str, Any] | None:
    return copy.deepcopy(package) if package is not None else None


def run_legacy_week(specs: tuple[WatchSpec, ...] | list[WatchSpec],
                    person_key: str = PERSON_KEY) -> list[dict[str, Any]]:
    """The pinned old path over in-memory legacy-shaped watch rows."""
    watches = {
        spec.key: LegacyWatch(
            id=spec.legacy_id, person_key=person_key, title=spec.title,
            instruction=spec.instruction, tools=list(spec.tools), condition=spec.condition,
            match_hint=spec.match_hint, state=copy.deepcopy(spec.state),
            expires_at=spec.expires_at, max_runs=spec.max_runs,
        )
        for spec in specs
    }
    packages: dict[int, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for day, now in enumerate(TICKS):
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
                "package": _package_snapshot(package),
                "budget": None, "mail_after_uid": None, "mail_watch_scope": None,
                "notifications": [],
            }
            if watch.status != "active":
                base["state"] = copy.deepcopy(watch.state)
                records.append(base)
                continue
            skip = legacy_skip_reason(watch, now)
            if skip is not None:
                watch.runs += 1
                watch.last_run_at = now
                watch.last_result = skip
                watch.status = "done"
                watch.schedule_enabled = False
                base.update({
                    "ran": True, "outcome": SKIPPED, "changed": False, "summary": skip,
                    "delivered": False, "notify": False, "reason": "skipped",
                    "state": copy.deepcopy(watch.state), "status": watch.status,
                    "runs": watch.runs, "last_result": watch.last_result,
                    "consecutive_failures": watch.consecutive_failures,
                    "last_run_at": watch.last_run_at,
                    "schedule_enabled": watch.schedule_enabled,
                    "package": _package_snapshot(package),
                })
                records.append(base)
                continue

            after_uid = legacy_stored_uid(watch.state)
            cursor: dict[str, Any] = (
                {"mail_after_uid": after_uid} if after_uid is not None else {}
            )
            if any(tool in MAIL_TOOLS for tool in watch.tools):
                cursor["mail_watch_scope"] = watch.state.get("mail_scope") or ""
                if cursor["mail_watch_scope"] and watch.state.get(LAST_UID) == 0:
                    cursor["mail_after_uid"] = 0
            budget = legacy_budget_of(watch)
            answer = scripted_answer(spec.key, day)
            if answer.get("outcome") == SUCCESS:
                _legacy_update_package(package if package is not None else {}, watch,
                                       answer, now)
            decision = legacy_decide(watch, answer)
            outcome = answer.get("outcome") or FAILED
            summary = answer.get("summary") or None
            watch.runs += 1
            watch.last_run_at = now
            if summary is not None:
                watch.last_result = summary
            watch.state = copy.deepcopy(decision.state)
            notifications: list[str] = []
            delivered = False
            if decision.notify:
                message = legacy_notification_message(watch, answer)
                if message:
                    delivered = True
                    notifications.append(message)
            if answer.get("outcome") == SUCCESS and answer.get("notify") \
                    and legacy_goal_reached(answer):
                if watch.status == "active":
                    watch.status = "done"
                watch.schedule_enabled = False
            if outcome == SUCCESS:
                watch.consecutive_failures = 0
            elif outcome in FAILURE_OUTCOMES:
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
                "package": _package_snapshot(package),
                "budget": budget,
                "mail_after_uid": cursor.get("mail_after_uid"),
                "mail_watch_scope": cursor.get("mail_watch_scope"),
                "notifications": notifications,
            })
            records.append(base)
    return records


# ---------------------------------------------------------------------------
# New runner path: standalone pure decisions using the real runner helpers.
# ---------------------------------------------------------------------------


def run_new_pure_week(specs: tuple[WatchSpec, ...] | list[WatchSpec],
                      person_key: str = PERSON_KEY) -> list[dict[str, Any]]:
    """The new runner's pure decisions over in-memory automation rows (no DB)."""
    from biflok.hive import runner as hive_runner
    from biflok.watch_templates import is_mail_watch, stored_uid

    failure_threshold = hive_runner.HiveSettings().failure_threshold
    automations: dict[str, dict[str, Any]] = {
        spec.key: {
            "id": spec.legacy_id, "person_key": person_key, "title": spec.title,
            "instruction": spec.instruction, "tools": list(spec.tools),
            "condition": spec.condition, "match_hint": spec.match_hint,
            "state": copy.deepcopy(spec.state), "status": "active",
            "expires_at": spec.expires_at, "max_runs": spec.max_runs, "runs": 0,
            "last_run_at": None, "last_result": None, "consecutive_failures": 0,
        }
        for spec in specs
    }
    packages: dict[int, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for day, now in enumerate(TICKS):
        for spec in specs:
            automation = automations[spec.key]
            package_id = automation["state"].get("package_id")
            package = None
            if isinstance(package_id, int):
                package = packages.setdefault(package_id, {
                    "status": "unknown", "last_event": None, "eta": None, "delivered_at": None,
                })
            base: dict[str, Any] = {
                "key": spec.key, "day": day, "ran": False, "outcome": None, "changed": None,
                "summary": None, "delivered": None, "notify": None, "reason": None,
                "state": copy.deepcopy(automation["state"]),
                "status": automation["status"], "runs": automation["runs"],
                "last_result": automation["last_result"],
                "consecutive_failures": automation["consecutive_failures"],
                "last_run_at": automation["last_run_at"],
                "schedule_enabled": not (
                    automation["status"] == "done" or automation["status"] == "needs_you"
                ),
                "package": _package_snapshot(package),
                "budget": None, "mail_after_uid": None, "mail_watch_scope": None,
                "notifications": [],
            }
            if automation["status"] != "active":
                records.append(base)
                continue
            skip = hive_runner.skip_reason(automation, now)
            if skip is not None:
                automation["runs"] += 1
                automation["last_run_at"] = now
                automation["last_result"] = skip
                automation["status"] = "done"
                base.update({
                    "ran": True, "outcome": SKIPPED, "changed": False, "summary": skip,
                    "delivered": False, "notify": False, "reason": "skipped",
                    "state": copy.deepcopy(automation["state"]),
                    "status": automation["status"], "runs": automation["runs"],
                    "last_result": automation["last_result"],
                    "consecutive_failures": automation["consecutive_failures"],
                    "last_run_at": automation["last_run_at"], "schedule_enabled": False,
                    "package": _package_snapshot(package),
                })
                records.append(base)
                continue

            after_uid = stored_uid(automation["state"])
            cursor: dict[str, Any] = (
                {"mail_after_uid": after_uid} if after_uid is not None else {}
            )
            if is_mail_watch(_RunnerView(spec.tools)):
                cursor["mail_watch_scope"] = automation["state"].get("mail_scope") or ""
                if cursor["mail_watch_scope"] and automation["state"].get(LAST_UID) == 0:
                    cursor["mail_after_uid"] = 0
            budget = hive_runner.budget_of(automation)
            answer = scripted_answer(spec.key, day)
            outcome = str(answer.get("outcome") or FAILED)
            if outcome not in hive_runner.OUTCOMES:
                outcome = FAILED
            decision = hive_runner.decide(automation, answer)
            previous_status = automation["status"]
            previous_failures = automation["consecutive_failures"]
            summary = answer.get("summary") or None
            runs = automation["runs"] + 1
            last_run_at = now
            last_result = summary if summary is not None else automation["last_result"]
            state = copy.deepcopy(automation["state"] if outcome in {SKIPPED, "cancelled"}
                                  else decision.state)
            if outcome == SUCCESS:
                failures = 0
                status = "done" if (
                    bool(answer.get("notify")) and hive_runner.goal_reached(answer)
                    and previous_status == "active"
                ) else previous_status
            elif outcome in hive_runner.FAILURE_OUTCOMES:
                failures = previous_failures + 1
                status = "needs_you" if (
                    failures >= failure_threshold and previous_status == "active"
                ) else previous_status
            else:
                failures = previous_failures
                status = previous_status
            if outcome == SUCCESS:
                _legacy_update_package(package if package is not None else {}, LegacyWatch(
                    id=spec.legacy_id, person_key=person_key, title=spec.title,
                    instruction=spec.instruction, tools=list(spec.tools),
                    condition=spec.condition, match_hint=spec.match_hint,
                    state=automation["state"],
                ), answer, now)
            notifications: list[str] = []
            delivered = False
            if decision.notify:
                message = hive_runner.notification_message(automation, answer)
                if message:
                    delivered = True
                    notifications.append(message)
            # A fresh done/needs_you disables the schedule, as the runner's finish does.
            disabled = status in {"done", "needs_you"}
            automation.update({
                "runs": runs, "last_run_at": last_run_at, "last_result": last_result,
                "state": state, "consecutive_failures": failures, "status": status,
            })
            base.update({
                "ran": True, "outcome": outcome, "changed": bool(decision.changed),
                "summary": summary, "delivered": delivered, "notify": decision.notify,
                "reason": decision.reason, "state": copy.deepcopy(state),
                "status": status, "runs": runs, "last_result": last_result,
                "consecutive_failures": failures, "last_run_at": last_run_at,
                "schedule_enabled": not disabled,
                "package": _package_snapshot(package),
                "budget": budget,
                "mail_after_uid": cursor.get("mail_after_uid"),
                "mail_watch_scope": cursor.get("mail_watch_scope"),
                "notifications": notifications,
            })
            records.append(base)
    return records


class _RunnerView:
    def __init__(self, tools: tuple[str, ...]) -> None:
        self.tools = tools


# ---------------------------------------------------------------------------
# DB-backed runner simulation (used by the disposable-database test).
# ---------------------------------------------------------------------------


class FrozenDateTime(datetime):
    """A datetime whose ``now()`` is the simulated tick; other constructors stay real."""

    frozen: datetime = START

    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        value = cls.frozen
        if tz is None:
            return value.replace(tzinfo=None)
        return value.astimezone(tz)

    @classmethod
    def fromisoformat(cls, value: str) -> datetime:
        return datetime.fromisoformat(value)


def _frozen(now: datetime) -> type[FrozenDateTime]:
    return type("FrozenAt", (FrozenDateTime,), {"frozen": now})


async def run_new_db_week(engine: Any, specs: tuple[WatchSpec, ...] | list[WatchSpec],
                          automation_ids: dict[str, int],
                          person_key: str = PERSON_KEY) -> list[dict[str, Any]]:
    """Run the real DB-backed ``run_automation`` for the 7-day synthetic week."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from sqlalchemy import text

    from biflok.hive import runner as hive_runner

    records: list[dict[str, Any]] = []
    async with engine.connect() as connection:
        last_job_id = int(await connection.scalar(text(
            "SELECT COALESCE(max(id), 0) FROM jobs WHERE owner = :owner"
        ), {"owner": person_key}) or 0)
    for day, now in enumerate(TICKS):
        for spec in specs:
            automation_id = automation_ids[spec.key]
            captured: list[dict[str, Any]] = []

            async def stub(state, owner, instruction, tool_ids, budget=None, **kwargs):
                captured.append({
                    "tool_ids": list(tool_ids), "budget": budget,
                    "mail_after_uid": kwargs.get("mail_after_uid"),
                    "mail_watch_scope": kwargs.get("mail_watch_scope"),
                    "instruction": instruction,
                    "user_context": kwargs.get("user_context"),
                })
                return scripted_answer(spec.key, day)

            with patch.object(hive_runner, "run_instruction", stub), \
                    patch.object(hive_runner, "datetime", _frozen(now)):
                result = await hive_runner.run_automation(
                    SimpleNamespace(db=engine), automation_id,
                    trigger_kind="schedule", occurrence=now,
                )

            async with engine.connect() as connection:
                row = dict((await connection.execute(text(
                    f"SELECT {hive_runner.AUTOMATION_FIELDS} FROM automations WHERE id = :id"
                ), {"id": automation_id})).mappings().one())
                new_jobs = [dict(item) for item in (await connection.execute(text("""
                    SELECT id, owner, kind, message FROM jobs
                    WHERE owner = :owner AND id > :last_id ORDER BY id
                """), {"owner": person_key, "last_id": last_job_id})).mappings()]
                schedule_enabled = True
                if row["schedule_id"] is not None:
                    schedule_enabled = bool(await connection.scalar(text(
                        "SELECT enabled FROM schedules WHERE id = :id"
                    ), {"id": row["schedule_id"]}))
                package = None
                package_id = row["state"].get("package_id")
                if isinstance(package_id, int):
                    package_row = (await connection.execute(text("""
                        SELECT status, last_event, eta, delivered_at FROM packages WHERE id = :id
                    """), {"id": package_id})).mappings().first()
                    if package_row is not None:
                        package = {
                            "status": package_row["status"],
                            "last_event": package_row["last_event"],
                            "eta": package_row["eta"],
                            "delivered_at": package_row["delivered_at"],
                        }
                steps: list[dict[str, Any]] = []
                if result is not None and result.outcome != SKIPPED:
                    steps = [dict(item) for item in (await connection.execute(text("""
                        SELECT seq, kind, name, ms, ok, detail FROM run_steps
                        WHERE run_id = :run_id ORDER BY seq
                    """), {"run_id": result.id})).mappings()]
                if new_jobs:
                    last_job_id = max(int(item["id"]) for item in new_jobs)

            notifications = [str(item["message"]) for item in new_jobs]
            notify: bool | None = None
            reason: str | None = None
            if result is not None:
                if result.outcome == SKIPPED:
                    notify, reason = False, "skipped"
                else:
                    condition_steps = [step for step in steps if step["kind"] == "condition"]
                    if condition_steps:
                        detail = condition_steps[-1]["detail"]
                        notify = bool(detail.get("notify"))
                        reason = detail.get("reason")
            called = captured[0] if captured else None
            records.append({
                "key": spec.key, "day": day, "ran": result is not None,
                "outcome": result.outcome if result is not None else None,
                "changed": bool(result.changed) if result is not None else None,
                "summary": result.summary if result is not None else None,
                "delivered": bool(result.delivered) if result is not None else None,
                "notify": notify,
                "reason": reason,
                "state": copy.deepcopy(row["state"]),
                "status": row["status"], "runs": int(row["runs"]),
                "last_result": row["last_result"],
                "consecutive_failures": int(row["consecutive_failures"]),
                "last_run_at": row["last_run_at"],
                "schedule_enabled": schedule_enabled,
                "package": package,
                "budget": called["budget"] if called else None,
                "mail_after_uid": called["mail_after_uid"] if called else None,
                "mail_watch_scope": called["mail_watch_scope"] if called else None,
                "notifications": notifications,
            })
    return records


# ---------------------------------------------------------------------------
# Comparison and compact report.
# ---------------------------------------------------------------------------


COMPARED_FIELDS = (
    "ran", "outcome", "changed", "summary", "delivered", "notify", "reason", "state",
    "status", "runs", "last_result", "consecutive_failures", "last_run_at",
    "schedule_enabled", "package", "budget", "mail_after_uid", "mail_watch_scope",
    "notifications",
)


def normalise_skip_text(value: Any, outcome: Any = None) -> Any:
    """Ignore the intentional watch -> automation noun change in skip summaries.

    The new runner words expiry/max-run skips for generic automations; the old watch
    path said "This watch ...". That wording is not a delivery decision or a state change,
    so the comparison aligns the noun while keeping the sentinel/state literals intact.
    """
    if not isinstance(value, str):
        return value
    if value.startswith("This automation "):
        return "This watch " + value[len("This automation "):]
    return value


def _index(records: list[dict[str, Any]]) -> dict[tuple[int, str], dict[str, Any]]:
    return {(int(record["day"]), str(record["key"])): record for record in records}


def compare_weeks(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[str]:
    """Compare two 7-day record sets field by field and return readable differences."""
    old_index, new_index = _index(old), _index(new)
    mismatches: list[str] = []
    missing = sorted(set(old_index) - set(new_index))
    extra = sorted(set(new_index) - set(old_index))
    for day, key in missing:
        mismatches.append(f"day {day} {key}: missing from new path")
    for day, key in extra:
        mismatches.append(f"day {day} {key}: unexpected in new path")
    for day, key in sorted(set(old_index) & set(new_index)):
        left, right = old_index[(day, key)], new_index[(day, key)]
        for field in COMPARED_FIELDS:
            a, b = left.get(field), right.get(field)
            if field in {"summary", "last_result"}:
                a = normalise_skip_text(a, left.get("outcome"))
                b = normalise_skip_text(b, right.get("outcome"))
            if a != b:
                mismatches.append(
                    f"day {day} {key}.{field}: old={a!r} new={b!r}"
                )
    return mismatches


def _state_token(record: dict[str, Any]) -> str:
    state = record.get("state") or {}
    token = f"{record['key']}={record['status']}/{record['runs']}"
    if "facts_hash" in state:
        token += f"/facts:{str(state['facts_hash'])[:8]}"
    if "last_uid" in state:
        token += f"/uid:{state['last_uid']}"
    if "mail_scope" in state:
        token += f"/scope:{state['mail_scope']}"
    if "budget" in state:
        token += f"/budget:{state['budget']}"
    return token


def day_report(records: list[dict[str, Any]]) -> list[str]:
    """One compact line per simulated day: run count, notifications and states."""
    lines: list[str] = []
    for day in range(DAYS):
        subset = [record for record in records if record["day"] == day]
        runs = sum(1 for record in subset if record["ran"])
        notifications = sum(len(record.get("notifications") or []) for record in subset)
        states = "; ".join(_state_token(record) for record in subset)
        stamp = TICKS[day].isoformat()
        lines.append(
            f"day {day + 1} {stamp} runs={runs} notifications={notifications} states=[{states}]"
        )
    return lines


def format_report(old: list[dict[str, Any]], new: list[dict[str, Any]],
                  mismatches: list[str]) -> str:
    lines = [
        f"UP-25 Hive parity: {len(TICKS)} days x {len({r['key'] for r in new})} synthetic watches",
    ]
    lines.extend(day_report(new))
    if mismatches:
        lines.append(f"FAIL: {len(mismatches)} mismatch(es)")
        lines.extend(f"  {item}" for item in mismatches)
    else:
        lines.append("PASS: delivery decisions, notifications, state, runs and status agree")
    return "\n".join(lines)


def run_pure_parity() -> tuple[int, str]:
    specs = synthetic_watches()
    old = run_legacy_week(specs)
    new = run_new_pure_week(specs)
    mismatches = compare_weeks(old, new)
    return (1 if mismatches else 0), format_report(old, new, mismatches)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the compact report as JSON")
    arguments = parser.parse_args(argv)
    try:
        code, report = run_pure_parity()
    except Exception as error:  # pragma: no cover - CLI guard for a broken environment
        print(f"UP-25 parity could not run: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    if arguments.json:
        print(json.dumps({"exit_code": code, "report": report.splitlines()}, indent=2))
    else:
        print(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
