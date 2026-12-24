"""Questions that wait for an answer, for days if they have to, and what an answer does.

A question names one exact situation by its fingerprint. When the situation has changed before
somebody answers, the answer is not used and the question is closed. No answer is never a yes.
Three kinds: ``take`` asks the one adult who is free, ``cover`` asks everybody who could do it, and
``write`` asks the person who just took a duty whether to put it in their own calendar.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
import json
import re
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .. import locale_settings
from ..jobs import JobConflict, JobQueue, SystemJob
from . import actions, build, duties, settings as week_settings, words
from .duties import DutyDay

CODE = re.compile(r"^\s*w(\d{1,12})\b[\s:,.\-]*(.*?)[\s.!]*$", re.I | re.S)
YES = {"yes", "me", "ok", "okay", "ja", "mig", "jeg", "i can", "i will", "take it"}
NO = {"no", "nej", "not me", "ikke mig", "i can't", "i cant"}
CHOICES = {"take": ("yes", "no"), "cover": ("yes", "skip"), "write": ("both", "calendar", "reminder", "no")}
FIELDS = """q.id, q.kind, q.duty_id, q.day, q.approvers, q.fingerprint, q.unknown, q.answers, q.status, q.created_at,
    q.expires_at AS start, d.title, d.revision"""
MESSAGE_CHARS = 1000


class NotNow(Exception):
    """The answer could not be used; the message is for the person."""


def parse_code(message: str) -> tuple[int, str] | None:
    """``W12 yes`` as (12, "yes"); None for anything that is not an answer to a question."""
    found = CODE.match(message or "")
    if found is None:
        return None
    word = " ".join(found[2].casefold().replace("’", "'").split())
    choice = "yes" if word in YES else "no" if word in NO else word
    if choice in {"yes", "no", "skip", "both", "calendar", "reminder"}:
        return int(found[1]), choice
    return (int(found[1]), "") if len(word.split()) <= 3 else None


def view(row: Mapping[str, Any], zone) -> dict:
    return {"id": row["id"], "kind": row["kind"], "duty_id": row["duty_id"], "day": row["day"].isoformat(),
            "title": row["title"], "start": row["start"].astimezone(zone).isoformat(),
            "approvers": list(row["approvers"]), "answers": dict(row["answers"]),
            "choices": list(CHOICES[row["kind"]])}


async def say(engine, person: str, key: str, message: str, *, now: datetime | None = None) -> bool:
    """Queue one message to a person's own channels; the same key is never sent twice."""
    body = message if len(message) <= MESSAGE_CHARS else message[:MESSAGE_CHARS - 1].rstrip() + "…"
    try:
        _, created = await JobQueue(engine).create(person, SystemJob(
            kind="intention", message=body, due_at=now or datetime.now(timezone.utc),
            idempotency_key=uuid5(NAMESPACE_URL, f"week:{person}:{key}")))
    except JobConflict:
        return False
    return created


async def ask(engine, item: DutyDay, members: Mapping[str, Any], *, kind: str | None = None,
              now: datetime | None = None) -> int | None:
    """Ask about one day of a duty, once per situation. Returns the open question's number."""
    kind = kind or ("take" if item.state == "proposed" else "cover")
    approvers = [item.person] if kind == "take" else [p for p in item.duty.eligible if p in members]
    approvers = [person for person in approvers if person in members]
    if not approvers:
        return None
    async with engine.begin() as connection:
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                                 {"key": f"week-duty:{item.duty.id}:{item.day}"})
        await connection.execute(text("""
            UPDATE week_questions SET status = 'void', closed_at = now()
            WHERE duty_id = :duty AND day = :day AND status = 'open' AND kind <> 'write' AND fingerprint <> :print
        """), {"duty": item.duty.id, "day": item.day, "print": item.fingerprint})
        refused = await connection.scalar(text("""
            SELECT 1 FROM week_questions WHERE duty_id = :duty AND day = :day AND kind = 'take'
                AND status = 'answered' AND answers ->> :person = 'no'
        """), {"duty": item.duty.id, "day": item.day, "person": approvers[0]}) if kind == "take" else None
    if refused:
        return await ask(engine, item, members, kind="cover", now=now)
    return await _insert(engine, f"{kind}:{item.duty.id}:{item.day}:{item.fingerprint}", kind, item.duty.id,
                         item.day, approvers, item.fingerprint, item.unknown, item.start, now)


async def _insert(engine, key: str, kind: str, duty_id: int, day: date, approvers, fingerprint: str, unknown,
                  expires: datetime, now: datetime | None = None) -> int | None:
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            WITH made AS (
                INSERT INTO week_questions (key, kind, duty_id, day, approvers, fingerprint, unknown, expires_at, created_at)
                VALUES (:key, :kind, :duty, :day, :approvers, :print, :unknown, :expires, :now)
                ON CONFLICT (key) DO UPDATE SET status = 'open', answers = '{}', closed_at = NULL
                    WHERE week_questions.status = 'void'
                RETURNING id
            )
            SELECT id FROM made UNION ALL SELECT id FROM week_questions WHERE key = :key AND status = 'open' LIMIT 1
        """), {"key": key, "kind": kind, "duty": duty_id, "day": day, "approvers": list(approvers),
               "print": fingerprint, "unknown": list(unknown), "expires": expires,
               "now": now or datetime.now(timezone.utc)})


async def waiting(engine, person: str, *, now: datetime | None = None) -> list[dict]:
    """The questions this person may answer and has not, the most urgent first."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM week_questions q JOIN week_duties d ON d.id = q.duty_id
            WHERE q.status = 'open' AND q.expires_at > :now AND :person = ANY(q.approvers)
                AND NOT q.answers ? :person
            ORDER BY q.expires_at, q.id
        """), {"person": person, "now": now or datetime.now(timezone.utc)})).mappings().all()
    return [dict(row) for row in rows]


async def asked(engine, person: str, question_id: int) -> bool:
    """Whether this number is a question that waits for this person."""
    return any(row["id"] == question_id for row in await waiting(engine, person))


async def _question(connection, question_id: int, *, lock: bool = False) -> dict | None:
    row = (await connection.execute(text(f"""
        SELECT {FIELDS} FROM week_questions q JOIN week_duties d ON d.id = q.duty_id
        WHERE q.id = :id {'FOR UPDATE OF q' if lock else ''}
    """), {"id": question_id})).mappings().first()
    return dict(row) if row is not None else None


async def _close(connection, question_id: int, status: str = "answered") -> None:
    await connection.execute(text(
        "UPDATE week_questions SET status = :status, closed_at = now() WHERE id = :id"),
        {"id": question_id, "status": status})


def _refusal(question: dict | None, person: str, choice: str, now: datetime) -> str | None:
    # One sentence for both, so nobody learns what somebody else was asked.
    if question is None or person not in question["approvers"]:
        return "I have no open question with that number for you."
    if question["status"] == "answered":
        return "That one is already settled."
    if question["status"] != "open" or question["start"] <= now:
        return "That question is no longer open."
    if choice not in CHOICES[question["kind"]]:
        options = " or ".join(CHOICES[question["kind"]])
        return f"I didn't get that. Reply W{question['id']} {options}."
    return None


async def answer(state: Any, person: str, question_id: int, choice: str, *, now: datetime | None = None) -> str:
    """Use one adult's answer and say what came of it. ``NotNow`` says why it could not be used."""
    engine = state.db
    moment = now or datetime.now(timezone.utc)
    members = await week_settings.members(engine)
    if person not in members or not (await week_settings.get(engine)).enabled:
        raise NotNow("Week Desk is not switched on for you.")
    async with engine.connect() as connection:
        question = await _question(connection, question_id)
    if problem := _refusal(question, person, choice, moment):
        raise NotNow(problem)
    assert question is not None
    if question["kind"] == "write":
        return await _answer_write(state, person, question, choice, moment)
    current = await build.gather(state, question["day"], 1, now=moment, dinners=False)
    item = next((d for d in current.duties if d.duty.id == question["duty_id"]), None)
    if item is not None and set(item.unknown) - set(question["unknown"]):
        raise NotNow("I can't check the calendars right now. Please try again in a moment.")
    when = f"{question['title']} on {words.day_words(question['day'])}"
    followup: DutyDay | None = None
    async with engine.begin() as connection:
        question = await _question(connection, question_id, lock=True)
        if problem := _refusal(question, person, choice, moment):
            raise NotNow(problem)
        assert question is not None
        if item is None or item.fingerprint != question["fingerprint"]:
            await _close(connection, question_id, "void")
            stale = True
        else:
            stale = False
            answers = {**question["answers"], person: choice}
            await connection.execute(text("UPDATE week_questions SET answers = CAST(:answers AS jsonb) WHERE id = :id"),
                                     {"id": question_id, "answers": json.dumps(answers)})
            if choice == "yes":
                await duties.decide(connection, item.duty.id, item.day, person, person=person,
                                    despite=person in item.busy)
                await _close(connection, question_id)
                reply = f"{when} is yours."
            elif choice == "no":
                await _close(connection, question_id)
                followup = item
                reply = f"Okay, not you. {when} is still open."
            elif all(answers.get(other) == "skip" for other in question["approvers"]):
                await duties.decide(connection, item.duty.id, item.day, person)
                await _close(connection, question_id)
                reply = f"{when} is skipped."
            else:
                others = [members[p][0] for p in question["approvers"] if answers.get(p) != "skip" and p in members]
                reply = f"Noted. {when} is skipped when {words.joined(others)} agrees." if others else \
                    f"Noted. {when} is still open."
    if stale:
        if item is not None and item.state in duties.PROBLEMS:
            await notify(engine, item, members, now=moment)
        raise NotNow(f"{when} has changed since I asked, so I haven't used your answer. "
                     "The Week page shows how it is now.")
    if followup is not None:
        await notify(engine, followup, members, kind="cover", but=person, now=moment)
    if choice == "yes":
        await tell_others(engine, question, members, person, moment)
        if (offer := await offer_write(state, question, person, members)) is not None:
            reply += " " + words.question_words(offer)
    return reply


async def notify(engine, item: DutyDay, members, *, kind: str | None = None, but: str | None = None,
                 now: datetime | None = None) -> None:
    """Ask now, outside the Sunday message, everybody who may answer."""
    number = await ask(engine, item, members, kind=kind, now=now)
    if number is None:
        return
    async with engine.connect() as connection:
        question = await _question(connection, number)
    assert question is not None
    shown = view(question, item.start.tzinfo)
    for person in question["approvers"]:
        if person != but and members[person][1].messages:
            await say(engine, person, f"question:{number}", words.question_words(shown, person), now=now)


async def tell_others(engine, question: dict, members, person: str, now: datetime) -> None:
    """The others who were asked hear that it is settled."""
    if question["kind"] != "cover":
        return
    for other in question["approvers"]:
        if other != person and other in members and members[other][1].messages:
            await say(engine, other, f"settled:{question['id']}",
                      f"{members[person][0]} takes {question['title']} on {words.day_words(question['day'])}.", now=now)


async def offer_write(state: Any, question: dict, person: str, members) -> dict | None:
    """Ask whether to write the duty down, when both the household and the person allow writing."""
    if not (await week_settings.get(state.db)).writes or not members[person][1].writes:
        return None
    mark = duties.digest(["write", question["duty_id"], question["revision"], question["start"].astimezone(timezone.utc).isoformat(), person])
    number = await _insert(state.db, f"write:{mark}", "write", question["duty_id"], question["day"], [person], mark,
                           [], question["start"])
    if number is None:
        return None
    async with state.db.connect() as connection:
        row = await _question(connection, number)
    return view(row, ZoneInfo((await locale_settings.get(state.db)).timezone)) if row else None


async def _answer_write(state: Any, person: str, question: dict, choice: str, now: datetime) -> str:
    engine = state.db
    saved = await week_settings.get(engine)
    if choice != "no" and not (saved.writes and (await week_settings.sharing(engine, person)).writes):
        raise NotNow("Writing to your calendar is switched off, so I haven't added anything.")
    kinds = {"both": ("calendar", "reminder"), "no": ()}.get(choice, (choice,))
    mark = duties.digest(["write", question["duty_id"], question["revision"], question["start"].astimezone(timezone.utc).isoformat(), person])
    async with engine.begin() as connection:
        locked = await _question(connection, question["id"], lock=True)
        if problem := _refusal(locked, person, choice, now):
            raise NotNow(problem)
        assert locked is not None
        owner = await connection.scalar(text(
            "SELECT person_key FROM week_assignments WHERE duty_id = :duty AND day = :day FOR SHARE"),
            {"duty": locked["duty_id"], "day": locked["day"]})
        stale = kinds and (owner != person or mark != locked["fingerprint"])
        await connection.execute(text("UPDATE week_questions SET answers = CAST(:answers AS jsonb) WHERE id = :id"),
                                 {"id": question["id"], "answers": json.dumps({person: choice})})
        await _close(connection, question["id"], "void" if stale else "answered")
        planned = [] if stale else [await actions.plan(connection, locked, person, kind) for kind in kinds]
    if stale:
        raise NotNow("That duty has changed since I asked, so I haven't added anything.")
    if not planned:
        return "Okay, I haven't added anything."
    return " ".join([await actions.perform(state, action_id, now=now) for action_id in planned])


async def expire(engine, now: datetime) -> int:
    async with engine.begin() as connection:
        return (await connection.execute(text("""
            UPDATE week_questions SET status = 'expired', closed_at = :now WHERE status = 'open' AND expires_at <= :now
        """), {"now": now})).rowcount


async def remind(engine, members, zone, now: datetime) -> int:
    """One reminder, on the last day, for a question that has waited a day."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM week_questions q JOIN week_duties d ON d.id = q.duty_id
            WHERE q.status = 'open' AND q.kind <> 'write' AND q.reminded_at IS NULL AND q.created_at < :asked
                AND q.expires_at > :now AND q.expires_at < :soon ORDER BY q.id
        """), {"now": now, "asked": now - timedelta(days=1), "soon": now + timedelta(days=1)})).mappings().all()
    for row in rows:
        for person in row["approvers"]:
            if person in members and members[person][1].messages and person not in row["answers"]:
                await say(engine, person, f"reminder:{row['id']}",
                          "Still open: " + words.question_words(view(row, zone), person), now=now)
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE week_questions SET reminded_at = :now WHERE id = :id"),
                                     {"id": row["id"], "now": now})
    return len(rows)
