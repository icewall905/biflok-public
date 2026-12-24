"""How a pet spends its own time: what it feels like doing, and when it stirs next.

Pure functions. Every draw is derived from the pet and the run, so a turn can be replayed
and tested, while one turn to the next looks as irregular as anybody's day:

- :func:`plan` weighs the activity menu by mood, time of day and what the pet did lately.
  Either the pet rests, or the model picks from three things the pet might feel like. Left to
  choose from the whole menu it worked on its goals in 104 of 119 turns (Dec 2026).
- :func:`next_stir` turns the even grid of a schedule into bursts, ordinary gaps and quiet
  spells, with early birds and night owls.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import math
import random
from typing import Any

RESTS: tuple[str, ...] = ("nap", "daydream", "idle")
MENU_SIZE = 3
# How many of its latest activities a pet's next one is weighed against.
RECENT_LIMIT = 8
# Turns that must pass before an activity comes up again: goals are at most one in four.
COOLDOWN: dict[str, int] = {
    "pursue_goal": 3, "own_idea": 2, "nap": 4, "weather_remark": 8, "daydream": 2,
}
WEIGHTS: dict[str, float] = {
    "chat": 1.5, "comment": 1.5, "lurk": 1.2, "read_about": 1.0, "share_find": 0.8,
    "own_idea": 0.8, "pursue_goal": 1.2, "weather_remark": 0.4,
    "daydream": 0.8, "nap": 0.4, "idle": 0.9,
}
MOOD_WEIGHTS: dict[str, dict[str, float]] = {
    "curious": {"read_about": 1.8, "pursue_goal": 1.3, "lurk": 1.3},
    "busy": {"pursue_goal": 1.6, "own_idea": 1.4, "idle": 0.4, "nap": 0.3},
    "proud": {"share_find": 1.6, "chat": 1.3},
    "puzzled": {"read_about": 1.5, "chat": 1.4},
    "sleepy": {"nap": 3.0, "idle": 2.0, "daydream": 1.6, "pursue_goal": 0.4},
    "cheerful": {"chat": 1.6, "comment": 1.5},
    "playful": {"chat": 2.0, "comment": 1.8, "pursue_goal": 0.5},
    "touched": {"chat": 1.5, "comment": 1.4, "daydream": 1.4},
    "lonely": {"chat": 2.2, "comment": 2.0, "pursue_goal": 0.5, "daydream": 1.3},
    "grumpy": {"lurk": 1.7, "idle": 1.7, "comment": 0.8, "share_find": 0.5},
}
# The hour each kind of pet is at its liveliest, local time.
PEAK_HOURS: tuple[int, ...] = (9, 14, 20)


@dataclass(frozen=True)
class Plan:
    """A rest the pet takes without being asked, or the menu it picks from."""

    rest: str | None
    menu: tuple[str, ...]


def _random(*parts: Any) -> random.Random:
    seed = hashlib.sha256("\x1f".join(str(part) for part in parts).encode("utf-8")).digest()
    return random.Random(int.from_bytes(seed[:8], "big"))


def peak_hour(bee_id: str) -> int:
    """When this pet is wide awake: an early bird, a daytime bee or a night owl."""
    return _random("peak", bee_id).choice(PEAK_HOURS)


def energy(bee_id: str, local: datetime) -> float:
    """How lively the pet is now, from 0.3 far from its best hour to 1.0 at it."""
    distance = abs(local.hour + local.minute / 60 - peak_hour(bee_id))
    distance = min(distance, 24 - distance)
    return 0.3 + 0.7 * (1 + math.cos(math.pi * distance / 12)) / 2


def weights(
    bee_id: str, local: datetime, *, mood: str = "content", recent: Iterable[str] = (),
    people_news: bool = False, agent_news: bool = False, goals: bool = True,
) -> dict[str, float]:
    """How much the pet feels like each activity right now; ``recent`` is newest first."""
    lately = list(recent)[:RECENT_LIMIT]
    lively = energy(bee_id, local)
    result: dict[str, float] = {}
    for activity, base in WEIGHTS.items():
        weight = base * MOOD_WEIGHTS.get(mood, {}).get(activity, 1.0)
        if activity in RESTS:
            weight *= 1.8 - lively
        if activity in lately[:COOLDOWN.get(activity, 0)]:
            weight = 0.0
        elif lately[:1] == [activity]:
            weight *= 0.2
        elif activity in lately[:3]:
            weight *= 0.6
        result[activity] = weight
    if not goals:
        result["pursue_goal"] = 0.0
    if agent_news:
        result["comment"] *= 1.6
        result["lurk"] *= 1.5
    if people_news:
        # Somebody in the house wrote something: nobody sleeps through that.
        result["comment"] *= 2.5
        for activity in RESTS:
            result[activity] = 0.0
    return result


def plan(
    bee_id: str, local: datetime, *, seed: Any, mood: str = "content",
    recent: Iterable[str] = (), people_news: bool = False, agent_news: bool = False,
    goals: bool = True,
) -> Plan:
    """What the pet does with this turn: a rest, or three things it might feel like."""
    left = weights(bee_id, local, mood=mood, recent=recent, people_news=people_news,
                   agent_news=agent_news, goals=goals)
    draw = _random("plan", bee_id, seed)

    def pick() -> str:
        names = [name for name, weight in left.items() if weight > 0]
        return draw.choices(names, [left[name] for name in names])[0]

    first = pick()
    if first in RESTS:
        return Plan(first, ())
    for name in RESTS:
        left[name] = 0.0
    menu = [first]
    while len(menu) < MENU_SIZE:
        left[menu[-1]] = 0.0
        if not any(weight > 0 for weight in left.values()):
            break
        menu.append(pick())
    draw.shuffle(menu)
    return Plan(None, tuple(menu))


def gap_factor(draw: random.Random) -> float:
    """One gap as a share of the usual one: a burst, an ordinary gap or a quiet spell."""
    kind = draw.random()
    if kind < 0.2:
        return draw.uniform(0.15, 0.4)
    if kind < 0.75:
        return draw.uniform(0.6, 1.3)
    return draw.uniform(1.5, 2.6)


def next_stir(
    bee_id: str, *, now: datetime, local: datetime, seed: Any, cadence: Mapping[str, Any],
    grid_next: datetime,
) -> datetime:
    """When the pet acts next, instead of at the same minute of every hour.

    An hourly pet gets a drawn gap, shorter in its best hours. A pet with a few turns a day
    keeps those turns and drifts up to 40 minutes late, so none is added or lost.
    """
    draw = _random("stir", bee_id, seed)
    if cadence.get("per") != "hour":
        return grid_next + timedelta(minutes=draw.randint(0, 40))
    usual = 60 / max(1, int(cadence.get("turns") or 1))
    minutes = usual * gap_factor(draw) * (1.5 - 0.6 * energy(bee_id, local))
    return now + timedelta(minutes=max(5.0, minutes))
