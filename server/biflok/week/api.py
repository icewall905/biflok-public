"""Console routes for Week Desk. An adult who has not joined sees only the switches."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from .. import auth, calendar_sources
from ..admin import User
from ..mailsend.api import own_person
from . import actions, build, duties, questions, settings as week_settings, worker

router = APIRouter(prefix="/admin/api/week", tags=["week"])
Admin = Annotated[dict, Depends(auth.require_admin)]


class WeekAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: Literal["yes", "no", "skip", "both", "calendar", "reminder"]


class WeekDayChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["take", "release"]


async def adult(request: Request, user: dict) -> str:
    person = await own_person(request, user)
    async with request.app.state.db.connect() as connection:
        if not await connection.scalar(text("SELECT kind = 'adult' FROM people WHERE key = :key"), {"key": person}):
            raise HTTPException(403, "The household's week is for its adults.")
    return person


async def member(request: Request, user: dict) -> str:
    person = await adult(request, user)
    if not (await week_settings.get(request.app.state.db)).enabled:
        raise HTTPException(409, "Week Desk is switched off.")
    if not (await week_settings.sharing(request.app.state.db, person)).enabled:
        raise HTTPException(403, "Join Week Desk first.")
    return person


def duty_row(duty: duties.Duty) -> dict:
    return {"id": duty.id, "title": duty.title, "rrule": duty.rrule, "starts_on": duty.starts_on.isoformat(),
            "start_time": f"{duty.start_time:%H:%M}", "minutes": duty.minutes, "eligible": list(duty.eligible),
            "usual": duty.usual, "enabled": duty.enabled}


@router.get("")
async def overview(request: Request, user: User) -> dict:
    """The switches, the duties and who can have them. The week itself is ``/week/days``."""
    person = await adult(request, user)
    engine = request.app.state.db
    settings, share = await week_settings.get(engine), await week_settings.sharing(engine, person)
    async with engine.connect() as connection:
        adults = (await connection.execute(text(
            "SELECT key, display_name FROM people WHERE enabled AND kind = 'adult' ORDER BY display_name"))).all()
    joined = settings.enabled and share.enabled
    return {"person": person, "admin": user.get("role") == "admin", "settings": settings.model_dump(),
            "sharing": share.model_dump(), "adults": [{"key": key, "name": name} for key, name in adults],
            "duties": [duty_row(duty) for duty in await duties.every(engine)] if joined or user.get("role") == "admin"
            else [], "joined": joined}


@router.get("/days")
async def week_days(request: Request, user: User, first: Annotated[date | None, Query()] = None) -> dict:
    """Seven days, with what this adult may see of them, and what waits for this adult."""
    person = await member(request, user)
    state = request.app.state
    now = datetime.now(timezone.utc)
    if first is not None and abs((first - now.date()).days) > 60:
        raise HTTPException(422, "Choose a week within the next two months.")
    week = await build.gather(state, first, 7, now=now)
    return {**week.seen_by(person), "actions": await actions.recent(state.db, person),
            "questions": [questions.view(row, week.zone) for row in await questions.waiting(state.db, person, now=now)]}


@router.put("/settings")
async def put_settings(data: week_settings.WeekSettings, request: Request, user: Admin) -> dict:
    return await week_settings.save(request.app.state.db, user["username"], data)


@router.get("/calendars")
async def calendars(request: Request, user: User) -> dict:
    """The calendars this adult shows in Biflok, to choose what each one shares."""
    person = await adult(request, user)
    state = request.app.state
    try:
        found = await calendar_sources.calendars_of(state, person)
        client = await calendar_sources.raw_client(state, person)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    listed = calendar_sources.listing(found, await calendar_sources.saved_selection(state.db, person), client.url)
    return {"calendars": [{"url": item["url"], "name": item["name"]} for item in listed["calendars"] if item["shown"]]}


@router.put("/sharing")
async def put_sharing(data: week_settings.Sharing, request: Request, user: User) -> dict:
    person = await adult(request, user)
    return (await week_settings.save_sharing(request.app.state.db, person, data)).model_dump()


@router.post("/duties", status_code=201)
async def add_duty(data: duties.DutyIn, request: Request, user: Admin) -> dict:
    return await _save_duty(request, user, data, None)


@router.put("/duties/{duty_id}")
async def change_duty(duty_id: int, data: duties.DutyIn, request: Request, user: Admin) -> dict:
    return await _save_duty(request, user, data, duty_id)


async def _save_duty(request: Request, user: dict, data: duties.DutyIn, duty_id: int | None) -> dict:
    try:
        saved = await duties.save(request.app.state.db, user["username"], data, duty_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if saved is None:
        raise HTTPException(404, "No duty with that number")
    return duty_row(saved)


@router.delete("/duties/{duty_id}")
async def remove_duty(duty_id: int, request: Request, _: Admin) -> dict:
    if not await duties.delete(request.app.state.db, duty_id):
        raise HTTPException(404, "No duty with that number")
    return {"id": duty_id, "removed": True}


@router.put("/duties/{duty_id}/days/{day}")
async def change_day(duty_id: int, day: date, data: WeekDayChange, request: Request, user: User) -> dict:
    """Take one day of a duty yourself, or give back what you took. Nobody is signed up by somebody else."""
    person = await member(request, user)
    state = request.app.state
    week = await build.gather(state, day, 1, dinners=False)
    item = next((found for found in week.duties if found.duty.id == duty_id), None)
    if item is None or person not in item.duty.eligible or item.start <= datetime.now(timezone.utc):
        raise HTTPException(404, "You can't change that duty on that day")
    async with state.db.begin() as connection:
        if data.action == "take":
            await duties.decide(connection, duty_id, day, person, person=person, despite=person in item.busy)
        else:
            mine = await connection.scalar(text("""
                SELECT 1 FROM week_assignments WHERE duty_id = :duty AND day = :day
                    AND (person_key = :person OR skipped)
            """), {"duty": duty_id, "day": day, "person": person})
            if not mine:
                raise HTTPException(409, "Only what you took yourself can be given back")
            await duties.undecide(connection, duty_id, day)
        await connection.execute(text("""
            UPDATE week_questions SET status = 'void', closed_at = now()
            WHERE duty_id = :duty AND day = :day AND status = 'open'
        """), {"duty": duty_id, "day": day})
    if data.action == "take":
        await questions.offer_write(state, {
            "duty_id": duty_id, "revision": item.duty.revision, "start": item.start, "day": day,
        }, person, await week_settings.members(state.db))
        return {"message": f"{item.duty.title} is yours."}
    async with state.db.connect() as connection:
        added = await connection.scalar(text("""
            SELECT 1 FROM week_actions a JOIN week_questions q ON q.id = a.question_id
            WHERE q.duty_id = :duty AND q.day = :day AND a.person_key = :person AND a.status = 'done' LIMIT 1
        """), {"duty": duty_id, "day": day, "person": person})
    kept = " What was added for you is still there; you can undo it under Added for you." if added else ""
    return {"message": f"{item.duty.title} is open again.{kept}"}


@router.post("/questions/{question_id}/answer")
async def answer(question_id: int, data: WeekAnswer, request: Request, user: User) -> dict:
    person = await member(request, user)
    try:
        return {"message": await questions.answer(request.app.state, person, question_id, data.choice)}
    except questions.NotNow as error:
        raise HTTPException(409, str(error)) from None


@router.post("/actions/{action_id}/undo")
async def undo(action_id: UUID, request: Request, user: User) -> dict:
    # Taking something back stays possible after leaving or switching Week Desk off.
    person = await adult(request, user)
    done, message = await actions.undo(request.app.state, person, action_id)
    if not done:
        raise HTTPException(409, message)
    return {"message": message}


@router.post("/draft")
async def preview_draft(request: Request, user: User) -> dict:
    """The next weekly message as it would read now. Nothing is sent or asked."""
    person = await member(request, user)
    state = request.app.state
    now = datetime.now(timezone.utc)
    here = await build.gather(state, None, 1, now=now, dinners=False)
    week = await build.gather(state, build.monday_after(here.first), 7, now=now)
    message = await worker.write_draft(state, week, person, await worker.asked_of(state.db, person, week, now))
    return {"message": message, "first": week.first.isoformat(),
            "last": (week.first + timedelta(days=6)).isoformat()}
