"""Week Desk's place in the jobs worker: the Sunday message, and noticing when something stops fitting."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .. import locale_settings
from . import actions, build, duties, questions, settings as week_settings, words
from .duties import PROBLEMS

LOGGER = logging.getLogger("biflok.week")
TICK_SECONDS = 60.0
CHECK_SECONDS = 900.0
PRUNE_SECONDS = 21_600.0
# A draft is still sent this long after its time, when the worker was down.
GRACE = timedelta(hours=4)
DAILY_CHANGES = 3


def draft_due(settings: week_settings.WeekSettings, local: datetime) -> bool:
    if local.weekday() != settings.draft_weekday:
        return False
    hour, minute = week_settings.minutes_of(settings.draft_time)
    at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return at <= local < at + GRACE


async def write_draft(state: Any, week: build.Week, person: str, asked: list[dict]) -> str | None:
    """One adult's message about the week, from what that adult may see."""
    seen = week.seen_by(person)
    if words.draft(seen, asked, person) is None:
        return None
    return words.draft(seen, asked, person, await words.summary(state, seen))


async def open_questions(engine, week: build.Week, members, now: datetime) -> None:
    for item in duties.problems(week.duties, now):
        await questions.ask(engine, item, members, now=now)


async def asked_of(engine, person: str, week: build.Week, now: datetime) -> list[dict]:
    last = week.first + timedelta(days=week.days)
    return [questions.view(row, week.zone) for row in await questions.waiting(engine, person, now=now)
            if row["kind"] != "write" and week.first <= row["day"] < last]


async def send_drafts(state: Any, members, zone: ZoneInfo, now: datetime) -> int:
    first = build.monday_after(now.astimezone(zone).date())
    key = f"draft:{first}"
    async with state.db.connect() as connection:
        done = set((await connection.execute(text("SELECT key FROM week_snapshots WHERE key LIKE :keys"),
                                             {"keys": f"{key}:%"})).scalars())
    wanted = [person for person, (_, share) in members.items() if share.messages and f"{key}:{person}" not in done]
    if not wanted:
        return 0
    week = await build.gather(state, first, 7, now=now)
    await open_questions(state.db, week, members, now)
    sent = 0
    for person in wanted:
        message = await write_draft(state, week, person, await asked_of(state.db, person, week, now))
        if message:
            sent += await questions.say(state.db, person, key, message, now=now)
        await remember(state.db, {f"{key}:{person}": "sent" if message else "empty"}, now)
    return sent


async def remember(engine, states: dict[str, str], now: datetime) -> None:
    async with engine.begin() as connection:
        for key, value in states.items():
            await connection.execute(text("""
                INSERT INTO week_snapshots (key, state, at) VALUES (:key, :state, :now)
                ON CONFLICT (key) DO UPDATE SET state = EXCLUDED.state, at = EXCLUDED.at
            """), {"key": key, "state": value, "now": now})


async def look(state: Any, members, now: datetime) -> int:
    """Compare the next seven days with the last look, and say only what stopped working."""
    engine = state.db
    week = await build.gather(state, None, 7, now=now)
    async with engine.connect() as connection:
        before = dict((await connection.execute(text("SELECT key, state FROM week_snapshots"))).tuples().all())
    after: dict[str, str] = {}
    lines: dict[str, list[str]] = {}
    for item in week.duties:
        key = f"duty:{item.duty.id}:{item.day}"
        # Not knowing is not a change: the last known state stands until the calendar answers again.
        if item.start <= now or item.state == "unknown" or (item.state == "unconfirmed" and key in before):
            continue
        after[key] = item.state
        # A day seen for the first time is left to the weekly message.
        if item.state in PROBLEMS and before.get(key) not in (None, item.state):
            number = await questions.ask(engine, item, members, now=now)
            for person in members:
                asked = [q for q in await questions.waiting(engine, person, now=now) if q["id"] == number]
                view = build.duty_view(item)
                lines.setdefault(person, []).append(
                    f"{words.day_words(item.day)}, {words.duty_words(view, week.people, person)}."
                    + (f" {words.question_words(questions.view(asked[0], week.zone), person)}" if asked else ""))
    for day, dinner in (week.dinners or {}).items():
        if not dinner.chosen:
            continue
        key = f"dinner:{day}"
        after[key] = "away" if dinner.nobody_home else "home"
        if dinner.nobody_home and before.get(key) == "home":
            for person in members:
                lines.setdefault(person, []).append(
                    f"{words.day_words(day)}: {dinner.chosen} is chosen, but now nobody is home to make it.")
    sent = 0
    today = now.astimezone(week.zone).date()
    for person, said in lines.items():
        count_key = f"changes:{person}:{today}"
        count = int(before.get(count_key) or 0)
        if not members[person][1].messages or count >= DAILY_CHANGES:
            continue
        mark = duties.digest([*said, str(today)])
        if await questions.say(engine, person, f"change:{mark}", "The week changed. " + "\n".join(said), now=now):
            after[count_key] = str(count + 1)
            sent += 1
    await remember(engine, after, now)
    return sent


async def prune(engine, now: datetime) -> None:
    async with engine.begin() as connection:
        for statement, days in (
            ("DELETE FROM week_assignments WHERE day < CAST(:before AS timestamptz)::date", 90),
            ("DELETE FROM week_questions WHERE status <> 'open' AND created_at < :before", 90),
            ("DELETE FROM week_actions WHERE created_at < :before", 180),
            ("DELETE FROM week_snapshots WHERE at < :before", 14),
        ):
            await connection.execute(text(statement), {"before": now - timedelta(days=days)})


async def tick(state: Any, *, now: datetime | None = None, check: bool = True) -> None:
    engine = state.db
    moment = now or datetime.now(timezone.utc)
    settings = await week_settings.get(engine)
    await questions.expire(engine, moment)
    if not settings.enabled:
        return
    members = await week_settings.members(engine)
    if not members:
        return
    zone = ZoneInfo((await locale_settings.get(engine)).timezone)
    await questions.remind(engine, members, zone, moment)
    if draft_due(settings, moment.astimezone(zone)):
        await send_drafts(state, members, zone, moment)
    if check:
        await actions.settle_unclear(state, moment)
        await look(state, members, moment)


async def run(engine, stopping: asyncio.Event, *, state: Any) -> None:
    next_check = next_prune = 0.0
    while not stopping.is_set():
        started = time.monotonic()
        try:
            if started >= next_prune:
                next_prune = started + PRUNE_SECONDS
                await prune(engine, datetime.now(timezone.utc))
            check = started >= next_check
            if check:
                next_check = started + CHECK_SECONDS
            await tick(state, check=check)
        except SQLAlchemyError:
            LOGGER.warning("Week Desk could not reach the database; retrying")
        except Exception:  # noqa: BLE001 - one bad pass must not stop the loop
            LOGGER.warning("Week Desk pass failed; retrying", exc_info=True)
        try:
            await asyncio.wait_for(stopping.wait(), TICK_SECONDS)
        except TimeoutError:
            pass
