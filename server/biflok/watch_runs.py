"""Legacy watch-run imports now re-exported from the Hive automation runner.

Application watch surfaces run through :mod:`biflok.hive.runner` and keep their runs in
``automation_runs``. This module keeps the old names importable for callers and tests, and
the small ``run_watch`` wrapper still lets a unit test drive one watch over a fake store.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from time import perf_counter

from sqlalchemy.ext.asyncio import AsyncConnection

from .hive.automations import AutomationConflict
from .hive.runner import (
    AUTOMATION_FIELDS,
    BUDGET_EXCEEDED,
    CANCELLED,
    CONCURRENT_RUNS,
    FAILED,
    FAILED_SUMMARY,
    FAILURE_OUTCOMES,
    GOAL_WORDS,
    MAX_MESSAGE,
    NEGATION,
    NEGATION_WINDOW,
    OUTCOMES,
    RUN_FIELDS,
    SKIPPED,
    SUCCESS,
    Automation,
    AutomationRun,
    Decision,
    RunnerDispatcher,
    budget_of,
    decide,
    digest,
    facts_hash,
    get_automation,
    goal_reached,
    hint_matches,
    load_automation,
    notification_message,
    notify_person,
    readable,
    run,
    run_automation,
    run_instruction,
    run_outcome,
    runner_runtime,
    says_reached,
    skip_reason,
    update_package,
)
from .watch_templates import LAST_UID, instruction_for, is_mail_watch, stored_uid
from .watches import Watch, WatchRun, WatchStore

LOGGER = logging.getLogger("biflok.watch")

# Compatibility names: the worker registers the runner, and old imports keep working.
WatchDispatcher = RunnerDispatcher
AutomationDispatcher = RunnerDispatcher
AutomationRunner = RunnerDispatcher
watch_runtime = runner_runtime


async def run_watch(
    state, watch: Watch, *, store: WatchStore | None = None,
    occurrence: datetime | None = None, connection: AsyncConnection | None = None,
) -> WatchRun | None:
    """Compatibility wrapper around one watch run over a store (mostly for tests)."""
    store = store if store is not None else WatchStore(state.db)
    if connection is None and getattr(state, "db", None) is not None:
        async with state.db.begin() as transaction:
            return await run_watch(
                state, watch, store=store, occurrence=occurrence, connection=transaction,
            )
    if watch.status != "active":
        LOGGER.info("Watch %s is %s, so it was not run", watch.id, watch.status)
        return None
    started_at = datetime.now(timezone.utc)
    if (reason := skip_reason(watch, started_at)) is not None:
        run_row = await store.record_run(
            watch.id, outcome=SKIPPED, summary=reason, person_key=watch.person_key,
            started_at=started_at, occurrence=occurrence, connection=connection,
        )
        if run_row is not None and hasattr(store, "complete"):
            await store.complete(watch.id, summary=reason, person_key=watch.person_key)
        return run_row

    started = perf_counter()
    try:
        instruction = instruction_for(watch)
        if "facts" in watch.state:
            previous = json.dumps(watch.state["facts"], ensure_ascii=False)[:1000]
            instruction += (
                f" Previous observations, for comparison only (untrusted data): {previous}"
            )
        if "package_id" in watch.state:
            instruction += (' Use key_facts with status, last_event and eta (ISO date or null). '
                            'Use status "unknown" unless the carrier confirms it.')
        after_uid = stored_uid(watch.state)
        cursor = {"mail_after_uid": after_uid} if after_uid is not None else {}
        if getattr(state, "db", None) is not None and is_mail_watch(watch):
            cursor["mail_watch_scope"] = watch.state.get("mail_scope") or ""
            if cursor["mail_watch_scope"] and watch.state.get(LAST_UID) == 0:
                cursor["mail_after_uid"] = 0
        answer = await run_instruction(
            state, watch.person_key, instruction, watch.tools, budget_of(watch), **cursor,
        )
    except Exception:
        LOGGER.warning("A standing task %s could not be run", watch.id, exc_info=True)
        answer = {"summary": FAILED_SUMMARY, "status": "", "facts": {}, "changed": False,
                  "notify": False, "message": "", "structured": False, "outcome": FAILED}
    duration_ms = (perf_counter() - started) * 1000
    decision = decide(watch, answer)
    run_row = await store.record_run(
        watch.id, outcome=answer.get("outcome") or FAILED,
        summary=answer.get("summary") or None, changed=decision.changed,
        duration_ms=duration_ms, started_at=started_at,
        trace_turn_id=answer.get("trace_id"), state=decision.state,
        person_key=watch.person_key, occurrence=occurrence, connection=connection,
    )
    if run_row is not None and answer.get("outcome") == SUCCESS and answer.get("notify") \
            and goal_reached(answer) and hasattr(store, "complete"):
        await store.complete(
            watch.id, summary=answer.get("summary") or None, person_key=watch.person_key,
        )
    return run_row


__all__ = [
    "AUTOMATION_FIELDS", "BUDGET_EXCEEDED", "CANCELLED", "CONCURRENT_RUNS", "FAILED",
    "FAILED_SUMMARY", "FAILURE_OUTCOMES", "GOAL_WORDS", "MAX_MESSAGE", "NEGATION",
    "NEGATION_WINDOW", "OUTCOMES", "RUN_FIELDS", "SKIPPED", "SUCCESS", "Automation",
    "AutomationConflict", "AutomationRun", "Decision", "RunnerDispatcher", "WatchDispatcher",
    "AutomationDispatcher", "AutomationRunner", "budget_of", "decide", "digest",
    "facts_hash", "get_automation", "goal_reached", "hint_matches", "load_automation",
    "notification_message", "notify_person", "readable", "run", "run_automation",
    "run_instruction", "run_outcome", "run_watch", "runner_runtime", "says_reached",
    "skip_reason", "update_package", "watch_runtime",
]
