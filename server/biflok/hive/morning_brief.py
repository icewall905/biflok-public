"""Seed and run the Morning brief as a Hive digest automation.

Each opted-in person gets one ``kind=digest`` automation owned by the Planner bee
whose schedule trigger fires at the person's preferred local time. The digest branch
in :mod:`biflok.hive.runner` builds the message with the same helpers the old
``proactive.py`` loop used, so the words, sections, order, truncation, due instant
and per-day intention-job idempotency key stay identical.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time, timezone
import hashlib
import json
import logging
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .. import proactive
from ..schedules import first_run_after
from . import digest as hive_digest
from . import prompts as hive_prompts
from . import revisions
from .automations import FIELDS as AUTOMATION_FIELDS, definition_body
from .blueprints import DAILY_DIGEST, get_blueprint

LOGGER = logging.getLogger("biflok.hive.morning_brief")

MORNING_BRIEF = "morning_brief"
MORNING_BRIEF_TITLE = "Morning brief"
MORNING_BRIEF_SEED = "morning_brief"
SEED_AUTHOR = "seed_morning_brief"
SEED_REASON = "Seed Morning brief automation from the daily_digest blueprint"
SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
STATE_MARKER: dict[str, Any] = {
    "seeded_from": MORNING_BRIEF_SEED,
    "blueprint": DAILY_DIGEST,
    "legacy_marker": MORNING_BRIEF_SEED,
}


def _mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, Mapping) else {}
    return {}


def _sections(value: Any) -> list[str]:
    names = proactive.section_names(value)
    if names is None and isinstance(value, str):
        try:
            names = proactive.section_names(json.loads(value))
        except ValueError:
            names = None
    return names or []


def slug_for(person_key: str) -> str:
    """The stable slug for one person's seeded Morning brief."""
    candidate = f"morning-brief-{person_key}"
    if SLUG_PATTERN.fullmatch(candidate):
        return candidate
    digest = hashlib.sha256(person_key.encode()).hexdigest()[:12]
    return f"morning-brief-{digest}"


def instruction_for(sections_value: Any) -> str:
    """The seeded instruction: the daily_digest blueprint plus the person's sections."""
    base = get_blueprint(DAILY_DIGEST).instruction
    sections = list(dict.fromkeys(_sections(sections_value)))
    if sections:
        return f"{base} Morning brief sections: {', '.join(sections)}."
    return base


def state_marker() -> dict[str, Any]:
    return dict(STATE_MARKER)


def _state(automation) -> Mapping[str, Any]:
    if isinstance(automation, Mapping):
        value = automation.get("state")
    else:
        value = getattr(automation, "state", None)
    return _mapping(value)


def is_morning_brief(automation) -> bool:
    """Whether this automation is a seeded Morning brief digest."""
    state = _state(automation)
    return (
        state.get("seeded_from") == MORNING_BRIEF_SEED
        or state.get("legacy_marker") == MORNING_BRIEF_SEED
        or state.get("brief_feature") == MORNING_BRIEF_SEED
    )


def legacy_active(state) -> bool:
    """Whether the one-release old proactive loop path is switched on for this worker."""
    settings = getattr(state, "deployment_settings", None) or getattr(state, "settings", None)
    override = getattr(settings, "proactive_legacy_morning_brief", None) if settings is not None else None
    if isinstance(override, bool):
        return override
    return proactive.legacy_morning_brief_enabled()


def _morning_brief_trigger(parsed_time, timezone_name: str) -> tuple[str, dict[str, Any]]:
    rrule = f"FREQ=DAILY;BYHOUR={parsed_time.hour};BYMINUTE={parsed_time.minute}"
    trigger = {
        "type": "schedule",
        "rrule": rrule,
        "timezone": timezone_name,
        "until": None,
    }
    return rrule, trigger


async def _seed_person(engine: AsyncEngine, row: Mapping[str, Any], stamp: datetime) -> bool:
    person = str(row["key"])
    timezone_name = str(row["timezone"])
    schedule = _mapping(row["schedule"])
    time_text = str(schedule.get("time") or "07:00")
    parsed_time = time.fromisoformat(time_text)
    local, due = proactive.local_due(stamp, timezone_name, time_text)
    rrule, trigger = _morning_brief_trigger(parsed_time, timezone_name)
    instruction = instruction_for(row["sections"])
    slug = slug_for(person)
    state_value = state_marker()
    schedule_next = first_run_after(rrule, due, timezone_name, stamp)
    created = False
    need_revision = False
    body_row: Mapping[str, Any] | None = None
    async with engine.begin() as connection:
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"morning-brief-seed:{person}"},
        )
        existing = await connection.scalar(text("""
            SELECT id FROM automations
            WHERE person_key = :person
              AND (slug = :slug
                   OR state->>'seeded_from' = :marker
                   OR state->>'legacy_marker' = :marker)
            ORDER BY id LIMIT 1
        """), {"person": person, "slug": slug, "marker": MORNING_BRIEF_SEED})
        if existing is not None:
            automation_id = int(existing)
        else:
            schedule_id = int(await connection.scalar(text("""
                INSERT INTO schedules (
                    person_key, kind, title, message, rrule, dtstart, timezone, next_run_at,
                    enabled, created_by
                ) VALUES (
                    :person_key, 'automation', :title, :message, :rrule, :dtstart, :timezone,
                    :next_run_at, true, 'agent'
                ) RETURNING id
            """), {
                "person_key": person, "title": MORNING_BRIEF_TITLE,
                "message": instruction[:1000], "rrule": rrule, "dtstart": due,
                "timezone": timezone_name, "next_run_at": schedule_next,
            }))
            automation_id = int(await connection.scalar(text("""
                INSERT INTO automations (
                    slug, person_key, title, kind, bee_id, instruction, tools, trigger,
                    schedule_id, condition, match_hint, delivery, budget, state, status,
                    expires_at, max_runs, runs, last_run_at, last_result, legacy_watch_id,
                    created_by_run, consecutive_failures, rev
                ) VALUES (
                    :slug, :person_key, :title, 'digest', 'planner', :instruction, :tools,
                    CAST(:trigger AS jsonb), :schedule_id, 'always', NULL,
                    CAST(:delivery AS jsonb), NULL, CAST(:state AS jsonb), 'active',
                    NULL, NULL, 0, NULL, NULL, NULL, NULL, 0, 1
                ) RETURNING id
            """), {
                "slug": slug, "person_key": person, "title": MORNING_BRIEF_TITLE,
                "instruction": instruction, "tools": [],
                "trigger": json.dumps(trigger), "schedule_id": schedule_id,
                "delivery": json.dumps({"mode": "notify", "channels": None, "quiet_hours": True}),
                "state": json.dumps(state_value),
            }))
            created = True
        body_row = (await connection.execute(
            text(f"SELECT {AUTOMATION_FIELDS} FROM automations WHERE id = :id"),
            {"id": automation_id},
        )).mappings().first()
        if body_row is not None:
            has_revision = await connection.scalar(text("""
                SELECT 1 FROM definition_revisions
                WHERE kind = 'automation' AND ref = :ref LIMIT 1
            """), {"ref": str(automation_id)})
            need_revision = not bool(has_revision)
    if need_revision and body_row is not None:
        body = definition_body(body_row)
        body["seeded_from"] = MORNING_BRIEF_SEED
        body["blueprint"] = DAILY_DIGEST
        saved = await revisions.save(
            engine, "automation", str(body_row["id"]), body, 0,
            revisions.Author("system", SEED_AUTHOR), "migration", SEED_REASON,
            op="seed",
        )
        if isinstance(saved, revisions.Conflict):
            LOGGER.info("Morning brief %s already has a revision while seeding", body_row["id"])
    return created


async def seed_opted_in(engine: AsyncEngine, *, now: datetime | None = None) -> int:
    """Idempotently seed one Morning brief automation per opted-in enabled person.

    Existing automations (matched by marker or slug) are never rewritten, so a person's
    or agent's edits survive every worker tick. Returns the number of automations created.
    """
    if engine is None:
        return 0
    stamp = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, p.timezone, pref.value AS schedule,
                (SELECT value FROM person_preferences
                    WHERE person_key = p.key AND key = 'brief_sections') AS sections
            FROM people p
            JOIN person_preferences pref ON pref.person_key = p.key
            WHERE p.enabled AND pref.key = 'morning_brief'
                AND pref.value->>'enabled' = 'true'
            ORDER BY p.key
        """))).mappings().all()
    created = 0
    for row in rows:
        try:
            if await _seed_person(engine, row, stamp):
                created += 1
        except (KeyError, ValueError, SQLAlchemyError) as error:
            LOGGER.warning("Could not seed the Morning brief for %s: %s", row.get("key"), error)
    return created


# Short aliases for callers/tests that name the seed pass.
seed_morning_briefs = seed_opted_in
seed = seed_opted_in


async def _preference(engine: AsyncEngine, person: str) -> Mapping[str, Any] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.timezone, pref.value AS schedule,
                (SELECT value FROM person_preferences
                    WHERE person_key = p.key AND key = 'brief_sections') AS sections
            FROM people p
            JOIN person_preferences pref ON pref.person_key = p.key
                AND pref.key = 'morning_brief'
            WHERE p.key = :person AND p.enabled
                AND pref.value->>'enabled' = 'true'
        """), {"person": person})).mappings().first()
    return row


async def opted_in(engine: AsyncEngine, person: str) -> bool:
    """Whether the person still has the Morning brief enabled."""
    if engine is None:
        return False
    return await _preference(engine, person) is not None


async def build_answer(state, automation, *, occurrence: datetime | None = None,
                       started_at: datetime | None = None) -> dict[str, Any]:
    """Build the deterministic morning brief answer the runner records and delivers."""
    engine = getattr(state, "db", None)
    if engine is None:
        raise RuntimeError("A database is required to build a Morning brief")
    person = automation.person_key
    pref = await _preference(engine, person)
    if pref is None:
        raise LookupError(f"Morning brief is not enabled for {person}")
    moment = occurrence or started_at or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    timezone_name = str(pref["timezone"])
    schedule = _mapping(pref["schedule"])
    time_text = str(schedule.get("time") or "07:00")
    local, due = proactive.local_due(moment, timezone_name, time_text)
    day = local.date().isoformat()
    morning_line = await hive_prompts.get("proactive.morning", engine)
    morning_sections_line = await hive_prompts.get("proactive.morning_sections", engine)
    async with engine.connect() as connection:
        message = await proactive.compose_morning_brief(
            connection, engine, state, person, local, timezone_name, pref["sections"],
            morning_line=morning_line, morning_sections_line=morning_sections_line,
        )
        message, digest_item_ids = await hive_digest.attach_to_message(
            connection, person, message,
        )
    return {
        "summary": message,
        "status": message,
        "facts": {"day": day},
        "changed": False,
        "notify": True,
        "message": message,
        "structured": True,
        "outcome": "success",
        "trace_id": None,
        "digest_day": day,
        "digest_due": due,
        "digest_item_ids": digest_item_ids,
    }


async def queue_delivery(connection, automation, answer: Mapping[str, Any]) -> bool:
    """Queue the same intention job the old proactive loop queued, keyed per person/day."""
    message = str(answer.get("message") or "")
    day = answer.get("digest_day")
    due = answer.get("digest_due")
    if not message or not isinstance(day, str) or not isinstance(due, datetime):
        return False
    person = automation.person_key
    idempotency = proactive.brief_idempotency(person, MORNING_BRIEF, day)
    queued = await connection.scalar(text("""
        INSERT INTO jobs (owner, person_key, due_at, kind, message, idempotency_key, request_hash)
        SELECT :person, :person, :due, 'intention', :message, :idempotency, :digest
        WHERE EXISTS (SELECT 1 FROM people WHERE key = :person AND enabled)
        ON CONFLICT (owner, idempotency_key) DO NOTHING RETURNING id
    """), {
        "person": person, "due": due, "message": message, "idempotency": idempotency,
        "digest": hashlib.sha256(message.encode()).digest(),
    })
    if queued is not None:
        # The queued brief carries this message, so its shown items are delivered now in
        # the same transaction. An idempotency conflict means an earlier brief was already
        # queued without necessarily carrying these new items, so they stay pending.
        item_ids = answer.get("digest_item_ids") or []
        if item_ids:
            await hive_digest.mark_delivered(connection, item_ids)
    return queued is not None
