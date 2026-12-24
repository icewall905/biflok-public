"""Live bee state for the Hive page.

The page asks a small question of each bee: is it idle, running, done or waiting on a
person (``needs_you``), and what did it last say or when will it next run? The state is
derived from the rows the runner already writes: ``bees``, ``automations``,
``automation_runs`` and the linked ``schedules``. It is deliberately defensive so the
API can call it before a deployment has the Hive tables or without a database.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from . import events as hive_events
from .schema import HOME_ASSISTANT_BEE

IDLE = "idle"
RUNNING = "running"
DONE = "done"
NEEDS_YOU = "needs_you"
STATES = frozenset({IDLE, RUNNING, DONE, NEEDS_YOU})

# Last published live state per (engine, bee), so bee.state events fire on changes only.
_last_published: dict[tuple[int, str], tuple[str, str, str, str | None]] = {}


def reset_state_tracking() -> None:
    """Forget published bee states (tests and a fresh process)."""
    _last_published.clear()


async def _publish_if_changed(engine, item: dict[str, Any], *,
                              person_key: str | None = None) -> None:
    key = (id(engine), str(item["id"]))
    current = (
        str(item.get("state") or IDLE),
        str(item.get("text") or ""),
        str(item.get("mood") or "content"),
        person_key,
    )
    if _last_published.get(key) == current:
        return
    _last_published[key] = current
    await hive_events.publish(engine, "bee.state", {
        "bee_id": item["id"],
        "state": current[0],
        "text": current[1],
        "mood": current[2],
    }, person_key=person_key)


def derive_state(*, unfinished: bool = False, needs_you: bool = False,
                 failed_last: bool = False, done_last: bool = False,
                 done_automation: bool = False) -> str:
    """The bee's state from the facts the queries found, in priority order.

    A run in flight is ``running``; anything waiting on the person (an automation marked
    ``needs_you`` or a last run that failed) is ``needs_you``; a successful last run or a
    finished automation is ``done``; otherwise the bee is ``idle``.
    """
    if unfinished:
        return RUNNING
    if needs_you or failed_last:
        return NEEDS_YOU
    if done_last or done_automation:
        return DONE
    return IDLE


def _row_state(latest_run: dict | None, automations: list[dict],
               unfinished_run: dict | None, next_run_at: datetime | None,
               next_title: str | None = None) -> dict[str, Any]:
    latest = latest_run or {}
    unfinished = unfinished_run or {}
    unfinished_flag = unfinished_run is not None
    needs_you_automation = next(
        (item for item in automations if item.get("status") == "needs_you"), None
    )
    done_automation = next(
        (item for item in automations if item.get("status") == "done"), None
    )
    outcome = latest.get("outcome")
    state = derive_state(
        unfinished=unfinished_flag,
        needs_you=needs_you_automation is not None,
        failed_last=outcome in {"failed", "budget_exceeded"},
        done_last=outcome == "success",
        done_automation=done_automation is not None,
    )
    if unfinished_flag:
        text_value = unfinished.get("summary") or latest.get("summary") or ""
        automation_id = unfinished.get("automation_id")
        run_id = unfinished.get("id")
        updated_at = unfinished.get("started_at")
    else:
        text_value = latest.get("summary") or ""
        if not text_value:
            text_value = next(
                (item.get("last_result") for item in automations
                 if item.get("last_result")), ""
            ) or ""
        automation_id = latest.get("automation_id")
        if automation_id is None and needs_you_automation is not None:
            automation_id = needs_you_automation.get("id")
        run_id = latest.get("id")
        updated_at = latest.get("finished_at") or latest.get("started_at")
    title = next((item.get("title") for item in automations
                  if automation_id is not None and item.get("id") == automation_id), None)
    return {
        "state": state,
        "status": state,
        "text": text_value,
        "summary": text_value,
        "current_text": text_value,
        "next_run_summary": (
            f"Next run at {next_run_at.isoformat()}" if next_run_at is not None else None
        ),
        "automation_id": automation_id,
        # What the bee is running, or ran last. While it runs, ``text`` may still be the
        # previous run's summary, so the title is the honest answer to "doing what?".
        "automation_title": title,
        "run_id": run_id,
        "next_run_at": next_run_at,
        "next_title": next_title,
        "updated_at": updated_at or datetime.now(timezone.utc),
    }


async def _latest_turn(engine: AsyncEngine) -> dict[str, Any] | None:
    """The newest conversation turn, which is the Home Assistant bee's latest work."""
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT id, outcome, created_at, left(messages->>'output', 160) AS output
                FROM turns ORDER BY id DESC LIMIT 1
            """))).mappings().first()
    except (SQLAlchemyError, OSError, AttributeError, TypeError):
        return None
    return dict(row) if row is not None else None


def _conversation_state(derived: dict[str, Any], turn: dict[str, Any] | None) -> dict[str, Any]:
    """Show the latest turn on the Home Assistant bee when it is newer than its last run.

    A running or waiting automation keeps priority; otherwise the bee reads ``done`` with
    the start of its latest reply, so the comb shows it answering the household.
    """
    at = (turn or {}).get("created_at")
    if at is None or derived["state"] in (RUNNING, NEEDS_YOU):
        return derived
    if derived.get("run_id") is not None and derived["updated_at"] >= at:
        return derived
    reply = " ".join(str(turn.get("output") or "").split())
    text_value = "Reply failed" if turn.get("outcome") == "failed" else (reply or "Replied")
    return {**derived, "state": DONE, "status": DONE, "text": text_value,
            "automation_title": None,
            "summary": text_value, "current_text": text_value, "updated_at": at}


async def bee_states(engine: AsyncEngine | None) -> list[dict[str, Any]]:
    """One live state entry per bee, ordered by bee id; safe with no DB or tables."""
    if engine is None:
        return []
    try:
        async with engine.connect() as connection:
            bees = (await connection.execute(text("""
                SELECT id, name, role, enabled, rev FROM bees ORDER BY id
            """))).mappings().all()
            automations = (await connection.execute(text("""
                SELECT id, title, bee_id, person_key, status, last_result, last_run_at,
                       consecutive_failures, schedule_id
                FROM automations ORDER BY id
            """))).mappings().all()
            latest_runs = (await connection.execute(text("""
                SELECT DISTINCT ON (a.bee_id)
                    a.bee_id, a.person_key, r.id, r.automation_id, r.outcome, r.summary,
                    r.started_at, r.finished_at
                FROM automation_runs r
                JOIN automations a ON a.id = r.automation_id
                ORDER BY a.bee_id, r.started_at DESC, r.id DESC
            """))).mappings().all()
            unfinished = (await connection.execute(text("""
                SELECT DISTINCT ON (a.bee_id)
                    a.bee_id, a.person_key, r.id, r.automation_id, r.summary, r.started_at
                FROM automation_runs r
                JOIN automations a ON a.id = r.automation_id
                WHERE r.finished_at IS NULL
                ORDER BY a.bee_id, r.started_at DESC, r.id DESC
            """))).mappings().all()
            next_runs = (await connection.execute(text("""
                SELECT DISTINCT ON (a.bee_id) a.bee_id, a.title, s.next_run_at
                FROM automations a
                JOIN schedules s ON s.id = a.schedule_id
                WHERE s.enabled AND a.status = 'active'
                ORDER BY a.bee_id, s.next_run_at ASC
            """))).mappings().all()
    except (SQLAlchemyError, OSError, AttributeError, TypeError):
        return []
    try:
        async with engine.connect() as connection:
            life_rows = (await connection.execute(text(
                "SELECT bee_id, mood FROM bee_life"
            ))).mappings().all()
        moods = {row["bee_id"]: str(row["mood"] or "content") for row in life_rows}
    except (SQLAlchemyError, OSError, AttributeError, TypeError):
        # A database before migration 0055 has no bee_life table yet; every bee reads
        # as its default mood rather than losing the whole live snapshot.
        moods = {}

    conversation = await _latest_turn(engine)

    by_bee_automations: dict[str, list[dict]] = {}
    for row in automations:
        by_bee_automations.setdefault(row["bee_id"], []).append(dict(row))
    latest_by_bee = {row["bee_id"]: dict(row) for row in latest_runs}
    unfinished_by_bee = {row["bee_id"]: dict(row) for row in unfinished}
    next_by_bee = {row["bee_id"]: dict(row) for row in next_runs}

    states: list[dict[str, Any]] = []
    for bee in bees:
        bee_id = bee["id"]
        derived = _row_state(
            latest_by_bee.get(bee_id),
            by_bee_automations.get(bee_id, []),
            unfinished_by_bee.get(bee_id),
            next_by_bee.get(bee_id, {}).get("next_run_at"),
            next_by_bee.get(bee_id, {}).get("title"),
        )
        if bee_id == HOME_ASSISTANT_BEE:
            derived = _conversation_state(derived, conversation)
        states.append({
            "id": bee_id,
            "name": bee["name"],
            "role": bee["role"],
            "enabled": bool(bee["enabled"]),
            "rev": int(bee["rev"] or 1),
            "mood": moods.get(bee_id, "content"),
            **derived,
        })
    for item in states:
        bee_id = item["id"]
        unfinished_row = unfinished_by_bee.get(bee_id)
        latest_row = latest_by_bee.get(bee_id)
        owner_key = (unfinished_row or {}).get("person_key") or (latest_row or {}).get("person_key")
        if item.get("text"):
            if not unfinished_row and not latest_row:
                owner_key = next(
                    (auto.get("person_key") for auto in by_bee_automations.get(bee_id, [])
                     if auto.get("last_result")),
                    owner_key,
                )
        else:
            owner_key = None
        await _publish_if_changed(engine, item, person_key=owner_key)
    return states


async def bee_state(engine: AsyncEngine | None, bee_id: str) -> dict[str, Any] | None:
    """One bee's live state, or None when the bee or Hive tables are absent."""
    for item in await bee_states(engine):
        if item["id"] == bee_id:
            return item
    return None


# Convenience aliases for callers that name the plural or live view directly.
all_bee_states = bee_states
live_states = bee_states
