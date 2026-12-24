"""Find routines in the house's own history. Counting only; a person judges what is found.

Two shapes: something that happens around the same time of day, and something that follows
something else. Changes made by automations are never counted, and neither is an entity a live
house rule already watches. Days with a reported gap are left out, because silence there says
nothing. The numbers below are first guesses to be set from what people agree with.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .messages import spoken_name

DAYS = 28
MIN_HITS = 8
WINDOW_MINUTES = 45
TIME_SHARE = 0.6
FOLLOW = timedelta(minutes=5)
FOLLOW_SHARE = 0.7
FOLLOW_LIFT = 3.0
# What people do with their hands. Sensors only ever start a sequence, they are not a routine.
DOES = ("light.", "switch.", "media_player.", "fan.", "cover.", "scene.", "input_boolean.")
STARTS = (*DOES, "binary_sensor.")
STATES = {"light": {"on", "off"}, "switch": {"on", "off"}, "fan": {"on", "off"},
          "input_boolean": {"on", "off"}, "cover": {"open", "closed"}, "media_player": {"playing"},
          "binary_sensor": {"on", "off"}}
# An answer of "not now" is asked again after this long.
NOT_NOW = timedelta(days=30)


@dataclass(frozen=True)
class Change:
    entity_id: str
    state: str
    at: datetime


@dataclass(frozen=True)
class Pattern:
    kind: str
    detail: dict
    sentence: str
    hits: int
    chances: int

    @property
    def signature(self) -> str:
        if self.kind == "time":
            keys = ("entity", "state", "days")
        else:
            keys = ("entity", "state", "then_entity", "then_state")
        return ":".join([self.kind, *(str(self.detail[key]) for key in keys)])


def worth(change: Change, domains: Sequence[str]) -> bool:
    domain = change.entity_id.partition(".")[0]
    return change.entity_id.startswith(tuple(domains)) and change.state in STATES.get(domain, set())


def verb(state: str) -> str:
    return {"on": "goes on", "off": "goes off", "open": "opens", "closed": "closes",
            "playing": "starts playing"}.get(state, f"becomes {state}")


def did(entity_id: str, state: str) -> str:
    if entity_id.startswith("binary_sensor."):
        words = {"on": "is triggered", "off": "clears"}
        if any(part in entity_id for part in ("door", "window", "opening")):
            words = {"on": "opens", "off": "closes"}
        return f"{spoken_name(entity_id)} {words[state]}"
    return f"{spoken_name(entity_id)} {verb(state)}"


def by_time(changes: Iterable[Change], days: Sequence[date], zone: ZoneInfo) -> list[Pattern]:
    seen: dict[tuple[str, str], dict[date, list[int]]] = defaultdict(lambda: defaultdict(list))
    counted = set(days)
    for change in changes:
        local = change.at.astimezone(zone)
        if worth(change, DOES) and local.date() in counted:
            seen[change.entity_id, change.state][local.date()].append(local.hour * 60 + local.minute)
    found = []
    for (entity, state), minutes in seen.items():
        for name, chosen in (("weekdays", [day for day in days if day.weekday() < 5]),
                             ("weekends", [day for day in days if day.weekday() >= 5])):
            if len(chosen) < MIN_HITS:
                continue
            # The window that holds the most days starts at one of the times it happened.
            starts = {minute for day in chosen for minute in minutes.get(day, ())}
            best, hits = 0, 0
            for start in sorted(starts):
                # A window that crosses midnight belongs to the evening it started.
                held = sum(
                    any(start <= minute < start + WINDOW_MINUTES for minute in minutes.get(day, ()))
                    or any(minute + 1440 < start + WINDOW_MINUTES
                           for minute in minutes.get(day + timedelta(days=1), ()))
                    for day in chosen)
                if held > hits:
                    best, hits = start, held
            if hits < MIN_HITS or hits / len(chosen) < TIME_SHARE:
                continue
            # A light that changes all day long is in every window; that is not a routine.
            per_day = sum(len(minutes.get(day, ())) for day in chosen) / len(chosen)
            if per_day * WINDOW_MINUTES / 1440 * FOLLOW_LIFT > hits / len(chosen):
                continue
            middle = (best + WINDOW_MINUTES // 2) // 15 * 15 % 1440
            around = f"{middle // 60:02d}:{middle % 60:02d}"
            found.append(Pattern("time", {
                "entity": entity, "state": state, "days": name, "around": around,
            }, f"{did(entity, state).capitalize()} around {around} on most {name}.", hits, len(chosen)))
    return found


def by_sequence(changes: Iterable[Change], days: Sequence[date], zone: ZoneInfo) -> list[Pattern]:
    counted = set(days)
    ordered = sorted((change for change in changes if worth(change, STARTS)
                      and change.at.astimezone(zone).date() in counted), key=lambda change: change.at)
    total: dict[tuple[str, str], int] = defaultdict(int)
    chances: dict[tuple[str, str], int] = defaultdict(int)
    followed: dict[tuple[tuple[str, str], tuple[str, str]], int] = defaultdict(int)
    last: dict[tuple[str, str], datetime] = {}
    for index, change in enumerate(ordered):
        first = (change.entity_id, change.state)
        total[first] += 1
        # A sensor that triggers again within the window is still the same occasion.
        if first in last and change.at - last[first] < FOLLOW:
            continue
        last[first] = change.at
        chances[first] += 1
        after = set()
        for later in ordered[index + 1:]:
            if later.at - change.at > FOLLOW:
                break
            if later.entity_id != change.entity_id and later.entity_id.startswith(DOES):
                after.add((later.entity_id, later.state))
        for second in after:
            followed[first, second] += 1
    span = max(1.0, len(days) * 86_400 / FOLLOW.total_seconds())
    found = []
    for (first, second), hits in followed.items():
        share = hits / chances[first]
        usual = total[second] / span
        if hits < MIN_HITS or share < FOLLOW_SHARE or share < FOLLOW_LIFT * usual:
            continue
        found.append(Pattern("sequence", {
            "entity": first[0], "state": first[1], "then_entity": second[0], "then_state": second[1],
        }, f"When {did(*first)}, {did(*second)} within five minutes.", hits, chances[first]))
    return found


def find(changes: Sequence[Change], days: Sequence[date], zone: ZoneInfo) -> list[Pattern]:
    return sorted([*by_time(changes, days, zone), *by_sequence(changes, days, zone)],
                  key=lambda pattern: (-pattern.hits / pattern.chances, -pattern.hits, pattern.signature))


async def refresh(engine, zone_name: str, *, now: datetime | None = None) -> int:
    """Look through the last weeks once more and keep what is found; returns how many patterns."""
    moment = now or datetime.now(timezone.utc)
    zone = ZoneInfo(zone_name)
    today = moment.astimezone(zone).date()
    async with engine.begin() as connection:
        rows = (await connection.execute(text("""
            SELECT entity_id, new_state, at FROM house_events
            WHERE at >= :since AND cause IN ('user', 'device')
              AND old_state NOT IN ('unavailable', 'unknown') AND new_state NOT IN ('unavailable', 'unknown')
              AND entity_id NOT LIKE 'person.%' AND entity_id NOT LIKE 'device\\_tracker.%'
              AND entity_id NOT IN (
                SELECT a.trigger->>'entity_id' FROM automations a
                JOIN house_trigger_state t ON t.automation_id = a.id AND t.live_trigger = a.trigger
                WHERE a.status = 'active' AND a.trigger->>'type' = 'ha_state')
            ORDER BY at
        """), {"since": moment - timedelta(days=DAYS + 1)})).mappings().all()
        first = await connection.scalar(text("SELECT min(at) FROM house_events"))
        gaps = {stamp.astimezone(zone).date() for stamp in (await connection.execute(text(
            "SELECT at FROM house_gaps WHERE at >= :since"
        ), {"since": moment - timedelta(days=DAYS + 1)})).scalars()}
        if first is None:
            return 0
        began = first.astimezone(zone).date()
        # Whole days only: not today, and not the day the recording started.
        days = [day for back in range(DAYS, 0, -1)
                if (day := today - timedelta(days=back)) > began and day not in gaps]
        found = find([Change(row["entity_id"], row["new_state"], row["at"]) for row in rows], days, zone)
        for pattern in found:
            await connection.execute(text("""
                INSERT INTO house_patterns (signature, kind, detail, sentence, hits, chances, first_seen, last_seen)
                VALUES (:signature, :kind, CAST(:detail AS jsonb), :sentence, :hits, :chances, :now, :now)
                ON CONFLICT (signature) DO UPDATE SET detail = EXCLUDED.detail, sentence = EXCLUDED.sentence,
                    hits = EXCLUDED.hits, chances = EXCLUDED.chances, last_seen = EXCLUDED.last_seen,
                    answer = CASE WHEN house_patterns.answer = 'not_now'
                        AND house_patterns.answered_at < :ask_again THEN NULL ELSE house_patterns.answer END
            """), {"signature": pattern.signature, "kind": pattern.kind, "detail": json.dumps(pattern.detail),
                   "sentence": pattern.sentence, "hits": pattern.hits, "chances": pattern.chances,
                   "now": moment, "ask_again": moment - NOT_NOW})
        # What nobody answered and nobody does any more is not worth showing.
        await connection.execute(text("""
            DELETE FROM house_patterns WHERE answer IS NULL AND last_seen < :old
        """), {"old": moment - timedelta(days=14)})
    return len(found)
