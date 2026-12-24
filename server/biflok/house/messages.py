"""What becomes of a firing: recorded only, told to the person, or handed to the bee.

A rule only records until an administrator switches it on, and switching on approves the exact
trigger: change the trigger and it is back to recording. All house rules of one person share a
daily limit, and two messages about the same entity within ten minutes are one message.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from ..hive.runner import get_hive_settings, local_midnight_utc
from ..hive.schema import HaStateTrigger
from ..jobs import JobQueue, NewJob
from . import settings as house_settings
from .triggers import spec_of

LOGGER = logging.getLogger("biflok.house.messages")
MERGE = timedelta(minutes=10)
UNHELPFUL_LIMIT = 3
BATCH = 50


def spoken_name(entity_id: str) -> str:
    """"main door" for ``binary_sensor.main_door_sensor_opening``."""
    words = entity_id.partition(".")[2].split("_")
    while len(words) > 1 and words[-1] in {"opening", "sensor", "contact", "power", "motion"}:
        words.pop()
    return " ".join(words)


def render(spec: HaStateTrigger, state: str, held_seconds: int) -> str | None:
    if spec.message is None:
        return None
    minutes = max(1, held_seconds // 60)
    message = spec.message
    if minutes == 1:
        message = message.replace("{minutes} minutes", "{minutes} minute")
    for key, value in (("name", spoken_name(spec.entity_id)), ("state", state), ("minutes", str(minutes))):
        message = message.replace("{" + key + "}", value)
    return message[:1000]


async def recover(engine) -> int:
    """Offer again what was handed to the bee shortly before the worker stopped, and never ran."""
    async with engine.begin() as connection:
        found = await connection.execute(text("""
            UPDATE house_messages m SET outcome = 'pending', settled_at = NULL
            WHERE m.outcome = 'run' AND m.settled_at > now() - interval '10 minutes' AND NOT EXISTS (
                SELECT 1 FROM automation_runs r WHERE r.automation_id = m.automation_id
                    AND r.trigger_kind = 'ha_state' AND r.started_at >= m.settled_at)
        """))
    return found.rowcount


async def settle(engine, dispatcher=None, *, now: datetime | None = None) -> dict[str, int]:
    """Decide every waiting firing; returns how many had each outcome."""
    moment = now or datetime.now(timezone.utc)
    saved = await house_settings.get(engine)
    hive = await get_hive_settings(engine)
    counts: dict[str, int] = {}
    runs: list[tuple[int, dict]] = []
    async with engine.begin() as connection:
        rows = (await connection.execute(text("""
            SELECT m.id, m.automation_id, m.person_key, m.entity_id, m.state, m.held_seconds, m.fired_at,
                   a.trigger, a.status, a.bee_id, a.delivery, p.timezone,
                   COALESCE(t.live_trigger = a.trigger, false) AS live
            FROM house_messages m JOIN automations a ON a.id = m.automation_id
            JOIN people p ON p.key = m.person_key
            LEFT JOIN house_trigger_state t ON t.automation_id = a.id
            WHERE m.outcome = 'pending' ORDER BY m.id LIMIT :limit FOR UPDATE OF m SKIP LOCKED
        """), {"limit": BATCH})).mappings().all()
        for row in rows:
            spec = spec_of(row["trigger"])
            message = render(spec, row["state"], row["held_seconds"]) if spec else None
            outcome = "shadow"
            if spec is not None and row["live"] and row["status"] == "active" and not hive.paused:
                outcome = await self_restraint(connection, row, saved.daily_messages, moment) \
                    or ("sent" if message else "run")
                if outcome == "sent" and (row["delivery"] or {}).get("mode") == "silent":
                    outcome = "shadow"  # Its owner asked not to be told.
            if outcome == "run" and dispatcher is None:
                continue  # No model here: leave it for a worker that has one.
            if outcome == "sent":
                job, _ = await JobQueue(engine).create(row["person_key"], NewJob(
                    kind="intention", message=message, due_at=moment,
                    idempotency_key=uuid5(NAMESPACE_URL, f"house:{row['id']}"),
                ), connection=connection)
                await connection.execute(text("UPDATE jobs SET bee_id = :bee WHERE id = :id"),
                                         {"bee": row["bee_id"], "id": job.id})
            if outcome == "run":
                runs.append((row["automation_id"], {
                    "format": "probe", "kind": "ha_state",
                    "summary": f"{row['entity_id']} is {row['state']}, for {row['held_seconds']} seconds",
                    "before": None, "after": {"state": row["state"], "at": row["fired_at"].isoformat()},
                }))
            await connection.execute(text("""
                UPDATE house_messages SET outcome = :outcome, message = :message, settled_at = :now
                WHERE id = :id
            """), {"id": row["id"], "outcome": outcome, "message": message, "now": moment})
            counts[outcome] = counts.get(outcome, 0) + 1
    # Only what is committed is handed over, so a failed pass starts nothing.
    for automation_id, evidence in runs:
        dispatcher.attach_evidence(automation_id, evidence)
        dispatcher.submit_automation(automation_id, trigger_kind="ha_state")
    if runs:
        dispatcher.pump()
    return counts


async def self_restraint(connection, row, daily: int, now: datetime) -> str | None:
    """Why the person should not hear about this one, if there is a reason."""
    said = (await connection.execute(text("""
        SELECT count(*) FILTER (WHERE settled_at >= :midnight) AS today,
               count(*) FILTER (WHERE entity_id = :entity AND settled_at > :recent) AS same
        FROM house_messages WHERE person_key = :person AND outcome IN ('sent', 'run')
    """), {"person": row["person_key"], "entity": row["entity_id"], "recent": now - MERGE,
           "midnight": local_midnight_utc(now, row["timezone"])})).mappings().one()
    if said["same"]:
        return "merged"
    return "limited" if said["today"] >= daily else None


async def set_live(engine, automation_id: int, live: bool, author: str) -> bool:
    """Switch one rule on as it is written now, or back to only recording."""
    async with engine.begin() as connection:
        trigger = await connection.scalar(text("""
            SELECT trigger FROM automations WHERE id = :id AND trigger->>'type' = 'ha_state' FOR SHARE
        """), {"id": automation_id})
        if trigger is None:
            return False
        await connection.execute(text("""
            INSERT INTO house_trigger_state (automation_id, live_trigger, updated_by)
            VALUES (:id, CAST(:trigger AS jsonb), :author)
            ON CONFLICT (automation_id) DO UPDATE SET live_trigger = EXCLUDED.live_trigger,
                updated_by = EXCLUDED.updated_by, updated_at = now()
        """), {"id": automation_id, "author": author,
               "trigger": json.dumps(trigger) if live else None})
    return True


async def mark(engine, message_id: int, helpful: bool) -> dict | None:
    """Keep the person's verdict. Three unhelpful ones in a row switch the rule back to recording."""
    async with engine.begin() as connection:
        automation_id = await connection.scalar(text("""
            UPDATE house_messages SET helpful = :helpful WHERE id = :id AND outcome <> 'pending'
            RETURNING automation_id
        """), {"id": message_id, "helpful": helpful})
        if automation_id is None:
            return None
        last = (await connection.execute(text("""
            SELECT helpful FROM house_messages WHERE automation_id = :id AND helpful IS NOT NULL
                AND outcome IN ('sent', 'run') ORDER BY id DESC LIMIT :limit
        """), {"id": automation_id, "limit": UNHELPFUL_LIMIT})).scalars().all()
        stopped = len(last) == UNHELPFUL_LIMIT and not any(last)
        if stopped:
            stopped = bool((await connection.execute(text("""
                UPDATE house_trigger_state SET live_trigger = NULL, updated_by = 'unhelpful', updated_at = now()
                WHERE automation_id = :id AND live_trigger IS NOT NULL
            """), {"id": automation_id})).rowcount)
    return {"id": message_id, "helpful": helpful, "switched_off": stopped}
