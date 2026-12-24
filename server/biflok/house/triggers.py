"""Decide which automations a house event starts. Code only: no model is ever asked.

A rule is an active automation with an ``ha_state`` trigger owned by an administrator. The first
half of this module is pure and is shared by the worker and by "test on the last days"; the
second half runs it over ``house_events`` in one transaction per batch, so an event is consumed
together with everything it started.

When a rule has ``for_seconds`` it is *armed* by the change and becomes *due* later. From then on
it fires as soon as its time window and conditions hold too, for as long as the entity stays in
that state: a door opened at 21:55 and still open at 22:00 counts for a rule that starts at 22:00.
A cooldown only delays it, so a door that is opened again and left open is still reported. What is
armed belongs to the trigger as it was written then: edit the trigger and the wait is forgotten.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import text

from ..hive.schema import HaStateTrigger
from .events import UNSEEN

LOGGER = logging.getLogger("biflok.house.triggers")
BATCH = 200
# News this old when it is finally read (the worker was down) is no longer worth starting on.
STALE = timedelta(minutes=5)


@dataclass(frozen=True)
class Waiting:
    armed_at: datetime | None = None
    due_at: datetime | None = None
    last_fired_at: datetime | None = None


@dataclass(frozen=True)
class Event:
    entity_id: str
    old: str
    new: str
    at: datetime


@dataclass(frozen=True)
class Known:
    """The latest state of one entity, and since when it has had its last known state."""

    state: str
    known: str | None
    since: datetime


@dataclass(frozen=True)
class Firing:
    entity_id: str
    state: str
    at: datetime
    held_seconds: int


def in_state(spec: HaStateTrigger, value: str | None) -> bool:
    if value is None:
        return False
    if spec.to is not None:
        return value == spec.to
    try:
        number = float(value)
    except ValueError:
        return False
    return math.isfinite(number) and (spec.above is None or number > spec.above) \
        and (spec.below is None or number < spec.below)


def in_window(spec: HaStateTrigger, now: datetime) -> bool:
    if spec.between is None:
        return True
    clock = now.astimezone(ZoneInfo(spec.timezone)).strftime("%H:%M")
    start, end = spec.between
    return start <= clock < end if start < end else clock >= start or clock < end


def conditions_hold(spec: HaStateTrigger, states: Mapping[str, Known]) -> bool:
    return all(
        (known := states.get(condition.entity_id)) is not None and known.state == condition.state
        for condition in spec.conditions
    )


def cooled(spec: HaStateTrigger, waiting: Waiting, now: datetime) -> bool:
    return waiting.last_fired_at is None \
        or now - waiting.last_fired_at >= timedelta(seconds=spec.cooldown_seconds)


def on_event(spec: HaStateTrigger, waiting: Waiting, event: Event, states: Mapping[str, Known],
             now: datetime) -> tuple[Waiting, Firing | None]:
    """What one change of the rule's own entity does to it."""
    if event.entity_id != spec.entity_id:
        return waiting, None
    named = {spec.to, spec.from_state}
    if event.new in UNSEEN and event.new not in named:
        return waiting, None  # A sensor that drops out has not changed its mind.
    if not in_state(spec, event.new):
        return replace(waiting, armed_at=None, due_at=None), None
    if event.old in UNSEEN and event.old not in named:
        return waiting, None  # Coming back is not a change, but what was armed stays armed.
    if in_state(spec, event.old) or (spec.from_state is not None and event.old != spec.from_state):
        return waiting, None
    if spec.for_seconds:
        due = event.at + timedelta(seconds=spec.for_seconds)
        return replace(waiting, armed_at=event.at, due_at=due), None
    if now - event.at > STALE or not in_window(spec, event.at) \
            or not cooled(spec, waiting, event.at) or not conditions_hold(spec, states):
        return waiting, None
    return replace(waiting, last_fired_at=event.at), Firing(event.entity_id, event.new, event.at, 0)


def on_time(spec: HaStateTrigger, waiting: Waiting, states: Mapping[str, Known],
            now: datetime) -> tuple[Waiting, Firing | None]:
    """What the passing of time does to an armed rule."""
    if waiting.armed_at is None or waiting.due_at is None or waiting.due_at > now:
        return waiting, None
    known = states.get(spec.entity_id)
    settled = replace(waiting, armed_at=None, due_at=None)
    if known is None:
        return settled, None
    # A rule about ``unavailable`` itself looks at the state as it is; ``since`` says nothing about it.
    unseen = spec.to in UNSEEN
    value = known.state if unseen else known.known
    # The state left while nobody was watching, or was left and entered again.
    if value is None or not in_state(spec, value) \
            or (spec.to is not None and not unseen and known.since > waiting.armed_at):
        return settled, None
    if known.state in UNSEEN and not unseen:
        return waiting, None
    if not in_window(spec, now) or not conditions_hold(spec, states) or not cooled(spec, waiting, now):
        return waiting, None
    held = int((now - waiting.armed_at).total_seconds())
    return replace(settled, last_fired_at=now), Firing(spec.entity_id, value, now, held)


def advance(states: dict[str, Known], event: Event) -> None:
    """Apply one event to a state table, the way ``events.UPSERT_STATE`` does it in SQL."""
    before = states.get(event.entity_id)
    if event.new in UNSEEN:
        states[event.entity_id] = Known(event.new, before.known if before else None,
                                        before.since if before else event.at)
    else:
        same = before is not None and before.known == event.new
        states[event.entity_id] = Known(event.new, event.new, before.since if before and same else event.at)


def replay(spec: HaStateTrigger, events: Iterable[Event], until: datetime) -> list[Firing]:
    """When this rule would have fired over past events, oldest first."""
    states: dict[str, Known] = {}
    waiting = Waiting()
    fired: list[Firing] = []
    minute = timedelta(minutes=1)

    def wait_until(moment: datetime) -> None:
        nonlocal waiting
        if waiting.due_at is None:
            return
        # A due rule may still wait for its window, so look again every minute while it does,
        # going on from the last event: starting over at each one takes minutes on a long history.
        look = waiting.due_at + max(0, -((waiting.due_at - clock) // minute)) * minute
        while waiting.due_at is not None and look <= moment:
            waiting, firing = on_time(spec, waiting, states, look)
            if firing:
                fired.append(firing)
            look += minute

    clock = datetime.min.replace(tzinfo=timezone.utc)
    for event in events:
        wait_until(event.at)
        clock = event.at
        advance(states, event)
        waiting, firing = on_event(spec, waiting, event, states, event.at)
        if firing:
            fired.append(firing)
    wait_until(until)
    return fired


# ---------------------------------------------------------------------------
# The worker's half: the same decisions over the stored events.
# ---------------------------------------------------------------------------

RULES = text("""
    SELECT a.id, a.person_key, a.trigger, t.last_fired_at,
           CASE WHEN t.armed_trigger = a.trigger - 'message' THEN t.armed_at END AS armed_at,
           CASE WHEN t.armed_trigger = a.trigger - 'message' THEN t.due_at END AS due_at
    FROM automations a LEFT JOIN house_trigger_state t ON t.automation_id = a.id
    WHERE a.status = 'active' AND a.trigger->>'type' = 'ha_state'
      AND (a.expires_at IS NULL OR a.expires_at > :now)
      AND EXISTS (
        SELECT 1 FROM local_users u
        JOIN person_identities i ON i.kind = 'console_user' AND i.value = u.username
        WHERE i.person_key = a.person_key AND u.role = 'admin')
    ORDER BY a.id
""")


def spec_of(trigger) -> HaStateTrigger | None:
    try:
        return HaStateTrigger.model_validate(json.loads(trigger) if isinstance(trigger, str) else trigger)
    except ValidationError:
        return None


def stored(trigger) -> str:
    return trigger if isinstance(trigger, str) else json.dumps(trigger)


async def run_once(engine, *, now: datetime | None = None) -> int:
    """Consume waiting events and due rules; returns how many rules fired."""
    moment = now or datetime.now(timezone.utc)
    fired = 0
    async with engine.begin() as connection:
        # One worker at a time: a second one leaves this pass to the first.
        if not await connection.scalar(text(
                "SELECT pg_try_advisory_xact_lock(hashtext('house_triggers'))")):
            return 0
        events = (await connection.execute(text("""
            SELECT id, entity_id, old_state, new_state, at FROM house_events
            WHERE NOT handled ORDER BY id LIMIT :limit
        """), {"limit": BATCH})).mappings().all()
        rows = (await connection.execute(RULES, {"now": moment})).mappings().all()
        rules: list[tuple[Mapping, HaStateTrigger]] = []
        for row in rows:
            spec = spec_of(row["trigger"])
            if spec is not None:
                rules.append((row, spec))
        if rules and (events or any(row["due_at"] and row["due_at"] <= moment for row, _ in rules)):
            states = {row["entity_id"]: Known(row["state"], row["known_state"], row["since"]) for row in (
                await connection.execute(text("SELECT entity_id, state, known_state, since FROM house_state"))
            ).mappings()}
            for row, spec in rules:
                before = waiting = Waiting(row["armed_at"], row["due_at"], row["last_fired_at"])
                firings: list[Firing] = []
                for item in events:
                    waiting, firing = on_event(
                        spec, waiting, Event(item["entity_id"], item["old_state"], item["new_state"], item["at"]),
                        states, moment)
                    if firing:
                        firings.append(firing)
                waiting, firing = on_time(spec, waiting, states, moment)
                if firing:
                    firings.append(firing)
                if waiting != before:
                    await connection.execute(text("""
                        INSERT INTO house_trigger_state (automation_id, armed_at, due_at, last_fired_at, armed_trigger)
                        VALUES (:id, :armed, :due, :fired, CAST(:trigger AS jsonb) - 'message')
                        ON CONFLICT (automation_id) DO UPDATE SET armed_at = EXCLUDED.armed_at,
                            due_at = EXCLUDED.due_at, last_fired_at = EXCLUDED.last_fired_at,
                            armed_trigger = EXCLUDED.armed_trigger, updated_at = now()
                    """), {"id": row["id"], "armed": waiting.armed_at, "due": waiting.due_at,
                           "fired": waiting.last_fired_at,
                           "trigger": None if waiting.armed_at is None else stored(row["trigger"])})
                for firing in firings:
                    await connection.execute(text("""
                        INSERT INTO house_messages
                            (automation_id, person_key, entity_id, state, held_seconds, fired_at)
                        VALUES (:id, :person, :entity, :state, :held, :at)
                    """), {"id": row["id"], "person": row["person_key"], "entity": firing.entity_id,
                           "state": firing.state, "held": firing.held_seconds, "at": firing.at})
                    fired += 1
        if events:
            await connection.execute(text("UPDATE house_events SET handled = true WHERE id = ANY(:ids)"),
                                     {"ids": [item["id"] for item in events]})
    return fired
