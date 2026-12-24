"""Administrator routes for the house: settings, timeline, rules, past firings and routines.

Who opened which door when is personal, so every route needs an administrator.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from .. import auth, locale_settings
from ..bridge import EntityID
from ..hive.schema import HaStateTrigger
from . import events, messages, patterns, settings as house_settings, triggers

router = APIRouter(prefix="/admin/api/house", tags=["house"])
Admin = Annotated[dict, Depends(auth.require_admin)]


class Live(BaseModel):
    model_config = ConfigDict(extra="forbid")

    live: bool


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    helpful: bool


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Literal["agree", "not_now", "never"] | None


@router.get("")
async def overview(request: Request, _: Admin):
    engine = request.app.state.db
    async with engine.connect() as connection:
        counts = (await connection.execute(text("""
            SELECT (SELECT count(*) FROM house_events) AS events,
                   (SELECT min(at) FROM house_events) AS first_event_at,
                   (SELECT max(at) FROM house_events) AS last_event_at,
                   (SELECT max(at) FROM house_batches) AS last_contact_at,
                   (SELECT count(*) FROM house_state) AS entities,
                   (SELECT COALESCE(sum(dropped), 0) FROM house_gaps) AS dropped,
                   (SELECT count(*) FROM house_events WHERE NOT handled) AS waiting,
                   (SELECT percentile_cont(0.95) WITHIN GROUP (
                        ORDER BY extract(epoch FROM received_at - at))
                    FROM house_events WHERE received_at > now() - interval '7 days') AS delay_p95_seconds,
                   pg_total_relation_size('house_events') AS bytes
        """))).mappings().one()
    return {"settings": await house_settings.public(engine), **counts}


@router.put("/settings")
async def save_settings(data: house_settings.HouseSettings, request: Request, user: Admin):
    return await house_settings.save(request.app.state.db, user["username"], data)


@router.get("/entities")
async def entities(request: Request, _: Admin):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text(
            "SELECT entity_id, state, since, area_id FROM house_state ORDER BY entity_id"
        ))).mappings().all()
    return {"entities": [dict(row) for row in rows]}


@router.get("/events")
async def timeline(
    request: Request, _: Admin, entity_id: EntityID | None = None,
    cause: Literal["user", "automation", "device"] | None = None,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, entity_id, old_state, new_state, at, cause, area_id FROM house_events
            WHERE (CAST(:entity AS text) IS NULL OR entity_id = :entity)
              AND (CAST(:cause AS text) IS NULL OR cause = :cause)
              AND (CAST(:before AS bigint) IS NULL OR id < :before)
            ORDER BY id DESC LIMIT :limit
        """), {"entity": entity_id, "cause": cause, "before": before, "limit": limit})).mappings().all()
        gaps = (await connection.execute(text(
            "SELECT dropped, at FROM house_gaps ORDER BY id DESC LIMIT 20"))).mappings().all()
    return {"events": [dict(row) for row in rows], "gaps": [dict(row) for row in gaps],
            "next": rows[-1]["id"] if len(rows) == limit else None}


@router.delete("/events")
async def erase(request: Request, _: Admin, entity_id: EntityID | None = None):
    return {"removed": await events.erase(request.app.state.db, entity_id)}


@router.get("/rules")
async def rules(request: Request, _: Admin):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT a.id, a.title, a.person_key, a.status, a.trigger, t.armed_at, t.due_at, t.last_fired_at,
                   t.updated_by, COALESCE(t.live_trigger = a.trigger, false) AS live,
                   t.live_trigger IS NOT NULL AND t.live_trigger <> a.trigger AS changed_since_live,
                   EXISTS (SELECT 1 FROM local_users u JOIN person_identities i
                           ON i.kind = 'console_user' AND i.value = u.username
                           WHERE i.person_key = a.person_key AND u.role = 'admin') AS owner_is_admin
            FROM automations a LEFT JOIN house_trigger_state t ON t.automation_id = a.id
            WHERE a.trigger->>'type' = 'ha_state' ORDER BY a.id
        """))).mappings().all()
    return {"rules": [dict(row) for row in rows]}


@router.put("/rules/{automation_id}/live")
async def set_live(automation_id: int, data: Live, request: Request, user: Admin):
    if not await messages.set_live(request.app.state.db, automation_id, data.live, user["username"]):
        raise HTTPException(404, "No house rule with that number")
    return {"id": automation_id, "live": data.live}


@router.post("/rules/test")
async def test_rule(trigger: HaStateTrigger, request: Request, _: Admin,
                    days: Annotated[int, Query(ge=1, le=28)] = 7):
    """When a rule would have fired over the last days. Nothing is stored or sent."""
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    named = [trigger.entity_id, *(item.entity_id for item in trigger.conditions)]
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT entity_id, old_state, new_state, at FROM house_events
            WHERE entity_id = ANY(:named) ORDER BY id
        """), {"named": named})).mappings().all()
    # A long history takes seconds, and this process also answers people who are talking.
    found = await asyncio.to_thread(triggers.replay, trigger, [
        triggers.Event(row["entity_id"], row["old_state"], row["new_state"], row["at"]) for row in rows
    ], now)
    fired = [item for item in found if item.at >= since]
    return {"days": days, "events": sum(row["at"] >= since for row in rows), "count": len(fired),
            "firings": [{"at": item.at, "state": item.state, "held_seconds": item.held_seconds,
                         "message": messages.render(trigger, item.state, item.held_seconds)}
                        for item in fired[-50:]]}


@router.get("/messages")
async def past_messages(request: Request, _: Admin, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT m.id, m.automation_id, a.title, m.entity_id, m.state, m.held_seconds, m.message, m.outcome,
                   m.helpful, m.fired_at FROM house_messages m JOIN automations a ON a.id = m.automation_id
            ORDER BY m.id DESC LIMIT :limit
        """), {"limit": limit})).mappings().all()
    return {"messages": [dict(row) for row in rows]}


@router.put("/messages/{message_id}/helpful")
async def judge_message(message_id: int, data: Verdict, request: Request, _: Admin):
    kept = await messages.mark(request.app.state.db, message_id, data.helpful)
    if kept is None:
        raise HTTPException(404, "No message with that number")
    return kept


@router.get("/patterns")
async def list_patterns(request: Request, _: Admin):
    async with request.app.state.db.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT id, kind, detail, sentence, hits, chances, answer, answered_at, first_seen, last_seen
            FROM house_patterns ORDER BY answer IS NOT NULL, hits::float / chances DESC, id
        """))).mappings().all()
    return {"patterns": [dict(row) for row in rows], "days_needed": patterns.DAYS}


@router.post("/patterns/refresh")
async def refresh_patterns(request: Request, _: Admin):
    zone = (await locale_settings.get(request.app.state.db)).timezone
    return {"found": await patterns.refresh(request.app.state.db, zone)}


@router.put("/patterns/{pattern_id}/answer")
async def answer_pattern(pattern_id: int, data: Answer, request: Request, user: Admin):
    async with request.app.state.db.begin() as connection:
        found = await connection.scalar(text("""
            UPDATE house_patterns SET answer = :answer, answered_by = :user,
                answered_at = CASE WHEN CAST(:answer AS text) IS NULL THEN NULL ELSE now() END
            WHERE id = :id RETURNING id
        """), {"id": pattern_id, "answer": data.answer, "user": user["username"]})
    if found is None:
        raise HTTPException(404, "No routine with that number")
    return {"id": pattern_id, "answer": data.answer}
