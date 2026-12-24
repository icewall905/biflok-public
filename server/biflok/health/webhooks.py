"""Health webhook endpoints (HB-24, 06 §6.5) and their admin token routes.

``/hooks/health/{reshuffle,cycle-refresh,meal-autogen,...}`` are secret-authenticated:
each hook has its own random token encrypted in ``settings_store`` (07 §7.4) and compared
with ``hmac.compare_digest`` against ``Authorization: Bearer``. A wrong or missing token
answers 401 without detail; every hook (and client address) is limited to six requests a
minute (429). Handlers only call :func:`biflok.health.routines.run_now`; an unregistered
routine is 503. Reshuffle returns 202 before the routine runs (the re-proposal runs in the
background), cycle-refresh waits up to 120 s for the run and answers 200 ``{"ok": ...}``
or 202 when it is still running. Pebble-trainer (HG-10) calls the configured primary model
with the ``health.routine.pebble_trainer`` prompt, max_tokens 1800, thinking off, and returns
the validated JSON contract of ``irRe3isa63XaSDhp`` (reply, options, workouts, remove_ids,
memory_notes, search_query, history_query). Pebble-briefing answers one OpenAI-style chat
completion, so Pebble Health's nightly briefing and sleep reviews use Biflok's model with only an
address and a key: their own prompts, the primary model, thinking on. Meal-autogen (HG-09, n8n ``jZcrcjDDVwyArGY6``)
answers 202 ``{"status": "generating", ...}`` at once and runs the ``meal_week`` routine (dinner
proposals only) in the background. The LifeHub compatibility hooks (HG-12) live under
``/hooks/health/lifehub/{chat,doctor,analysis,daily-insights}`` and answer with the JSON shapes of
the n8n workflows LifeHub called (Omni, Dr. Bot, Health Analysis, Daily Insights); LifeHub waits
for the reply, so each runs on the request path bounded by a timeout and answers non-2xx on
failure, which LifeHub treats as an error. ``/hooks/health/lifehub/alert`` passes a household alert
(the litter box) on to the adults through their own channels, without a model. Request bodies, tokens and health data are never logged; the admin routes show hook URLs and token status, never a token
except the one returned once by rotate.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import UTC, date, datetime
from hmac import compare_digest
import hmac
import json
import os
import logging
import re
import secrets
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text

from .. import auth, llm, model_settings
from ..hive import prompts as hive_prompts
from ..hive.schema import reject_secrets
from ..jobs import JobConflict, JobQueue, NewJob
from ..settings_store import SecretBox, write_settings_row
from . import routines, store

LOGGER = logging.getLogger("biflok.health.webhooks")
router = APIRouter(prefix="/hooks/health", tags=["health"])
admin_router = APIRouter(prefix="/admin/api/health", tags=["health"])
Admin = Annotated[dict, Depends(auth.require_admin)]
SETTINGS_KEY = "health_webhooks"
SETTINGS_SECTION = "health_webhooks"
RATE_LIMIT, RATE_WINDOW_SECONDS = 6, 60.0
CYCLE_WAIT_SECONDS = 120
HOOKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("reshuffle", ("PUT", "POST")),
    ("cycle-refresh", ("POST",)),
    ("meal-autogen", ("POST",)),
    ("pebble-trainer", ("POST",)),
    ("pebble-briefing", ("POST",)),
    ("lifehub-chat", ("POST",)),
    ("lifehub-doctor", ("POST",)),
    ("lifehub-analysis", ("POST",)),
    ("lifehub-daily-insights", ("POST",)),
    ("lifehub-alert", ("POST",)),
)
HOOK_METHODS = dict(HOOKS)
HOOK_PATHS = {
    # An OpenAI-style client appends /chat/completions to the address it is given.
    "pebble-briefing": "pebble-briefing/chat/completions",
    "lifehub-chat": "lifehub/chat", "lifehub-doctor": "lifehub/doctor",
    "lifehub-analysis": "lifehub/analysis", "lifehub-daily-insights": "lifehub/daily-insights",
    "lifehub-alert": "lifehub/alert",
}
_RATE: dict[tuple[str, str], deque[float]] = {}
_MEALS = ("breakfast", "lunch", "dinner", "snack")

# HG-10: Pebble trainer (irRe3isa63XaSDhp). The n8n workflow forwards the planner's JSON
# body to the model with this prompt, thinking off and max_tokens 1800, and returns the
# parsed model reply. The body and the reply are both JSON; the output is validated below.
PEBBLE_PROMPT_KEY = "health.routine.pebble_trainer"
PEBBLE_MAX_TOKENS = 1800
PEBBLE_TIMEOUT_SECONDS = 43.0
PEBBLE_MAX_BODY_BYTES = 131_072
# A briefing thinks for minutes at night; Pebble itself gives up after 1800 s.
BRIEFING_TIMEOUT_SECONDS = 1500.0
BRIEFING_MAX_TOKENS = 32_000
BRIEFING_MAX_BODY_BYTES = 1_048_576
BRIEFING_BAD_REQUEST = "The request is not a supported chat completion."
BRIEFING_FAILED = "The briefing model could not answer right now."
PEBBLE_INVALID_REPLY = "The trainer model returned an invalid reply."
PEBBLE_MODEL_UNAVAILABLE = "The trainer model is not available right now."
PEBBLE_MODEL_FAILED = "The trainer model could not answer right now."
PEBBLE_BAD_BODY = "The request body must be a JSON object."
PEBBLE_BAD_JSON = "The request body must be valid JSON."
PEBBLE_TOO_LARGE = "The request body is too large."
_START_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"
_THINK = re.compile(r"<think\b[^>]*>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_OPEN = re.compile(r"^```(?:json)?\s*", re.IGNORECASE)
_FENCE_CLOSE = re.compile(r"\s*```$")


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


class PebbleWorkout(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=200)
    start: str = Field(pattern=_START_PATTERN)
    minutes: int = Field(ge=1, le=1440)
    details: str = Field(min_length=1, max_length=6000)

    @field_validator("title", "details")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        return _not_blank(value)

    @field_validator("start")
    @classmethod
    def _real_start(cls, value: str) -> str:
        try:
            datetime.strptime(value, "%Y-%m-%dT%H:%M")
        except ValueError:
            raise ValueError("start must be a local YYYY-MM-DDTHH:MM time") from None
        return value


class PebbleOption(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=2000)
    remove_ids: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        max_length=50)
    workouts: list[PebbleWorkout] = Field(max_length=50)

    @field_validator("title", "summary")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        return _not_blank(value)


class PebbleReply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reply: str = Field(min_length=1, max_length=12_000)
    options: list[PebbleOption] = Field(max_length=10)
    memory_notes: list[Annotated[str, Field(min_length=1, max_length=500)]] | None = Field(
        default=None, max_length=3)
    search_query: str | None = Field(default=None, min_length=1, max_length=500)
    history_query: str | None = Field(default=None, min_length=1, max_length=500)

    @field_validator("reply")
    @classmethod
    def _reply_not_blank(cls, value: str) -> str:
        return _not_blank(value)


def _reject_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant {value}")


def pebble_messages(prompt: str, body: dict[str, Any]) -> list[dict[str, str]]:
    """The two-message request n8n sends: system prompt and the planner body as JSON."""
    return [
        {"role": "system", "content": str(prompt)},
        {"role": "user", "content": json.dumps(body, ensure_ascii=False, separators=(",", ":"))},
    ]


def parse_pebble_reply(raw: Any, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Parse and validate one trainer answer; raises ``ValueError`` on bad output."""
    if not isinstance(raw, str):
        raise ValueError("reply is not text")
    text = _THINK.sub("", raw).strip()
    text = _FENCE_OPEN.sub("", text)
    text = _FENCE_CLOSE.sub("", text).strip()
    try:
        payload = json.loads(text, parse_constant=_reject_constant)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("reply is not JSON") from None
    try:
        reply = PebbleReply.model_validate(payload)
    except ValidationError:
        raise ValueError("reply does not match the schema") from None
    if (isinstance(body, dict) and body.get("operation") == "reschedule_selected_workout"
            and any(len(option.workouts) != 1 for option in reply.options)):
        raise ValueError("reschedule options need exactly one workout")
    try:
        reject_secrets(reply.model_dump(mode="python"), label="trainer reply")
    except ValueError:
        raise ValueError("reply contains a secret-looking string") from None
    return reply.model_dump(mode="json", exclude_none=True)


async def _pebble_body(request: Request, limit: int = PEBBLE_MAX_BODY_BYTES,
                       allow_empty: bool = False) -> dict[str, Any]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, PEBBLE_TOO_LARGE)
    raw = await request.body()
    if len(raw) > limit:
        raise HTTPException(413, PEBBLE_TOO_LARGE)
    if not raw.strip():
        if allow_empty:
            return {}
        raise HTTPException(422, PEBBLE_BAD_BODY)
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError, TypeError, ValueError, RecursionError):
        raise HTTPException(422, PEBBLE_BAD_JSON) from None
    if not isinstance(value, dict):
        raise HTTPException(422, PEBBLE_BAD_BODY)
    return value


class BriefingMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)


class BriefingFormat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    type: Literal["json_object"]
    json_schema: dict[str, Any] | None = Field(default=None, alias="schema")


class BriefingBody(BaseModel):
    """The part of a chat completion Pebble uses; model and temperature are Biflok's to choose."""
    model_config = ConfigDict(extra="ignore", strict=True)

    messages: list[BriefingMessage] = Field(min_length=1, max_length=20)
    max_tokens: int = Field(default=BRIEFING_MAX_TOKENS, ge=1)
    response_format: BriefingFormat | None = None
    stream: Literal[False] = False


async def _pebble_complete(state: Any, messages: list[dict[str, str]]) -> str:
    client, settings = getattr(state, "client", None), getattr(state, "settings", None)
    if client is None or settings is None:
        raise HTTPException(503, PEBBLE_MODEL_UNAVAILABLE)
    chosen = model_settings.endpoint_for_role(
        model_settings.PRIMARY_ROLE, settings, getattr(state, "model_overrides", None))
    if chosen is None:
        raise HTTPException(503, PEBBLE_MODEL_UNAVAILABLE)
    backend, _endpoint = chosen
    try:
        return await llm.complete(
            client, backend, messages, PEBBLE_TIMEOUT_SECONDS,
            max_tokens=PEBBLE_MAX_TOKENS, thinking=False)
    except Exception as error:
        LOGGER.warning("Pebble trainer model call failed: %s",
                       getattr(error, "reason", type(error).__name__))
        raise HTTPException(503, PEBBLE_MODEL_FAILED) from None


class ReshuffleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    person: str = Field(min_length=1, max_length=255)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    meal: Literal["breakfast", "lunch", "dinner", "snack"]
    feedback: str | None = Field(default=None, max_length=2000)
    text: str | None = Field(default=None, max_length=2000)
    planned: str | None = Field(default=None, max_length=500)
    agreed: bool | None = None

    @field_validator("date")
    @classmethod
    def _real_day(cls, value: str) -> str:
        date.fromisoformat(value)
        return value


class CycleRefreshBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    trigger: str | None = Field(default=None, max_length=100)
    person: str | None = Field(default=None, max_length=255)


class MealAutogenBody(BaseModel):
    """n8n's meal-autogen took an empty POST; both fields are optional additions."""
    model_config = ConfigDict(extra="ignore")

    person: str | None = Field(default=None, min_length=1, max_length=255)
    week_start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @field_validator("week_start")
    @classmethod
    def _monday(cls, value: str | None) -> str | None:
        if value is not None and date.fromisoformat(value).weekday() != 0:
            raise ValueError("week_start must be a Monday")
        return value


MEAL_AUTOGEN_DEDUPE_MINUTES = 10
MEAL_AUTOGEN_MESSAGE = ("Meal plan generation started. Dinner proposals will appear as they "
                        "are added. This may take 5-10 minutes.")


def reset_rate_limits() -> None:
    """Forget the in-process webhook rate-limit windows (tests)."""
    _RATE.clear()


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, presented = header.partition(" ")
    if scheme.casefold() != "bearer":
        return None
    return presented.strip() or None


def _box(request: Request) -> SecretBox:
    box = getattr(request.app.state, "secret_box", None)
    return box if isinstance(box, SecretBox) else SecretBox(None)


def _url(request: Request, name: str) -> str:
    state = request.app.state
    flag = getattr(getattr(state, "settings", None), "console_url", None)
    base = str(flag or request.base_url).rstrip("/")
    return f"{base}{_path(name)}"


def _path(name: str) -> str:
    return f"/hooks/health/{HOOK_PATHS.get(name, name)}"


async def _stored(engine, *, lock: bool = False) -> dict[str, Any]:
    async with engine.connect() as connection:
        row = (await connection.execute(text(f"""
            SELECT value FROM settings WHERE key = :key {'FOR UPDATE' if lock else ''}
        """), {"key": SETTINGS_KEY})).mappings().one_or_none()
    value = row["value"] if row is not None else None
    return dict(value) if isinstance(value, dict) else {}


async def _stored_for_update(connection) -> dict[str, Any]:
    row = (await connection.execute(text(
        "SELECT value FROM settings WHERE key = :key FOR UPDATE"), {"key": SETTINGS_KEY})
    ).mappings().one_or_none()
    value = row["value"] if row is not None else None
    return dict(value) if isinstance(value, dict) else {}


async def _read_token(engine, box: SecretBox, name: str) -> str | None:
    if engine is None or name not in HOOK_METHODS:
        return None
    value = await _stored(engine)
    entry = value.get(name)
    encrypted = entry.get("token") if isinstance(entry, dict) else None
    if not encrypted:
        return None
    try:
        return box.decrypt(str(encrypted))
    except Exception:
        LOGGER.warning("Health webhook %s token could not be decrypted", name)
        return None


def _rate_limit(request: Request, name: str) -> None:
    host = request.client.host if request.client else "-"
    key = (name, host)
    now = monotonic()
    bucket = _RATE.setdefault(key, deque())
    while bucket and now - bucket[0] >= RATE_WINDOW_SECONDS:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT:
        raise HTTPException(429, "Too many webhook requests. Try again in a minute.")
    bucket.append(now)


async def _authenticate(request: Request, name: str, *, limited: bool = True) -> None:
    engine = getattr(request.app.state, "db", None)
    stored = await _read_token(engine, _box(request), name)
    presented = _bearer(request)
    if not stored or presented is None or not hmac.compare_digest(
        stored.encode("utf-8"), presented.encode("utf-8")
    ):
        raise HTTPException(401, "Invalid webhook token.",
                            headers={"WWW-Authenticate": "Bearer"})
    if limited:
        _rate_limit(request, name)


async def _person_by_subject(engine, subject: str) -> str | None:
    if engine is None:
        return None
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT person_key FROM health_profiles WHERE healthhub_subject = :subject
            ORDER BY person_key LIMIT 1
        """), {"subject": subject})


def _require_routine(name: str) -> None:
    if name not in routines.ROUTINE_SPECS or routines.handler_for(name) is None:
        raise HTTPException(503, f"Routine {name} is not available.")


def _spawn(state: Any, coro) -> asyncio.Task:
    tasks = getattr(state, "health_webhook_tasks", None)
    if not isinstance(tasks, set):
        tasks = set()
        try:
            state.health_webhook_tasks = tasks
        except AttributeError:
            pass
    task = asyncio.create_task(coro)
    tasks.add(task)

    def done(finished: asyncio.Task) -> None:
        tasks.discard(finished)
        if not finished.cancelled():
            finished.exception()

    task.add_done_callback(done)
    return task


async def _run_logged(person: str, routine: str, extra: dict[str, Any] | None,
                      state: Any) -> dict[str, Any]:
    try:
        return await routines.run_now(person, routine, extra, state=state)
    except Exception as error:
        LOGGER.warning("Health webhook routine %s failed (%s)", routine,
                       type(error).__name__)
        raise


@router.api_route("/reshuffle", methods=["PUT", "POST"], status_code=202)
async def reshuffle(request: Request, body: ReshuffleBody):
    """Re-propose one meal slot; answers 202 before the dinner routine runs."""
    await _authenticate(request, "reshuffle")
    state = request.app.state
    person = await _person_by_subject(getattr(state, "db", None), body.person)
    if person is None:
        raise HTTPException(404, "Person not found")
    _require_routine("dinner")
    slot = f"{body.date}@reshuffle:{uuid4()}"
    extra = {**body.model_dump(mode="json"), "slot": slot, "trigger": "reshuffle"}
    _spawn(state, _run_logged(person, "dinner", extra, state))
    return JSONResponse(status_code=202, content={"status": "accepted", "slot": slot})


@router.post("/cycle-refresh")
async def cycle_refresh(request: Request, body: CycleRefreshBody | None = None):
    """Run the cycle routine now for the connected people; 200 when done, 202 if slow."""
    await _authenticate(request, "cycle-refresh")
    state = request.app.state
    engine = getattr(state, "db", None)
    _require_routine("cycle")
    body = body or CycleRefreshBody()
    if body.person is not None:
        person = await _person_by_subject(engine, body.person)
        if person is None:
            raise HTTPException(404, "Person not found")
        people = [person]
    else:
        if engine is None:
            raise HTTPException(503, "A database is required to run a cycle routine.")
        async with engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT person_key FROM health_profiles
                WHERE enabled AND (healthhub_account_id IS NOT NULL
                    OR healthhub_subject IS NOT NULL)
                ORDER BY person_key
            """))
            people = [str(row[0]) for row in rows]
    if not people:
        return JSONResponse(status_code=200, content={"ok": True})
    extra = {"trigger": body.trigger} if body.trigger is not None else None
    tasks = [
        _spawn(state, _run_logged(person, "cycle", extra, state)) for person in people
    ]
    done, pending = await asyncio.wait(tasks, timeout=CYCLE_WAIT_SECONDS)
    if pending:
        return JSONResponse(status_code=202, content={"ok": False})
    ok = True
    for task in done:
        try:
            result = task.result()
        except routines.RoutineUnavailable as error:
            raise HTTPException(503, str(error)) from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except Exception:
            ok = False
        else:
            if isinstance(result, dict) and result.get("status") == "failed":
                ok = False
    return JSONResponse(status_code=200, content={"ok": ok})


@router.post("/pebble-trainer")
async def pebble_trainer(request: Request):
    """Plan workouts for the Pebble app; same JSON contract as irRe3isa63XaSDhp."""
    await _authenticate(request, "pebble-trainer")
    body = await _pebble_body(request)
    state = request.app.state
    prompt = await hive_prompts.get(PEBBLE_PROMPT_KEY, getattr(state, "db", None))
    raw = await _pebble_complete(state, pebble_messages(prompt, body))
    try:
        return parse_pebble_reply(raw, body)
    except ValueError:
        LOGGER.warning("Pebble trainer returned an invalid reply")
        raise HTTPException(422, PEBBLE_INVALID_REPLY) from None


@router.post("/pebble-briefing/chat/completions")
async def pebble_briefing(request: Request) -> dict[str, Any]:
    """One chat completion for Pebble's briefing and sleep reviews, on the primary model."""
    await _authenticate(request, "pebble-briefing")
    raw = await _pebble_body(request, BRIEFING_MAX_BODY_BYTES)
    try:
        body = BriefingBody.model_validate(raw)
    except ValidationError:
        raise HTTPException(422, BRIEFING_BAD_REQUEST) from None
    state = request.app.state
    client, settings = getattr(state, "client", None), getattr(state, "settings", None)
    chosen = None if client is None or settings is None else model_settings.endpoint_for_role(
        model_settings.PRIMARY_ROLE, settings, getattr(state, "model_overrides", None))
    if chosen is None:
        raise HTTPException(503, PEBBLE_MODEL_UNAVAILABLE)
    backend, _endpoint = chosen
    shape = body.response_format
    try:
        # Minutes of thinking must not hold up a voice turn, so this takes background's share.
        with llm.in_background():
            content = await llm.complete(
                client, backend, [message.model_dump() for message in body.messages],
                BRIEFING_TIMEOUT_SECONDS, max_tokens=min(body.max_tokens, BRIEFING_MAX_TOKENS),
                response_format=shape.model_dump(by_alias=True, exclude_none=True) if shape else None,
                thinking=True)
    except llm.ModelError as error:
        LOGGER.warning("Pebble briefing model call failed: %s", error.reason)
        if error.reason != "empty_response":
            raise HTTPException(503, BRIEFING_FAILED) from None
        content = ""  # Pebble asks once more when an answer has no content.
    except Exception as error:
        LOGGER.warning("Pebble briefing model call failed: %s", type(error).__name__)
        raise HTTPException(503, BRIEFING_FAILED) from None
    return {"object": "chat.completion", "model": backend.model, "choices": [
        {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}


async def _meal_week_people(engine, subject: str | None) -> tuple[str | None, list[str]]:
    """(named person or None, people whose meal_week routine is enabled)."""
    async with engine.connect() as connection:
        named = None
        if subject is not None:
            named = await connection.scalar(text("""
                SELECT person_key FROM health_profiles WHERE healthhub_subject = :subject
                ORDER BY person_key LIMIT 1
            """), {"subject": subject})
        rows = await connection.execute(text("""
            SELECT p.person_key FROM health_profiles p
            JOIN health_routines r ON r.person_key = p.person_key AND r.routine = 'meal_week'
            WHERE p.enabled AND r.enabled AND (p.healthhub_account_id IS NOT NULL
                OR p.healthhub_subject IS NOT NULL)
            ORDER BY p.person_key
        """))
        return (str(named) if named is not None else None), [str(row[0]) for row in rows]


async def _recent_meal_week_run(engine, person: str, week: str) -> dict[str, Any] | None:
    """A meal-autogen run for this week still running, or finished in the last 10 minutes."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT u.slot, u.status FROM health_routine_runs u
            JOIN health_routines r ON r.id = u.routine_id
            WHERE r.person_key = :person AND r.routine = 'meal_week'
              AND starts_with(u.slot, :prefix)
              AND ((u.status = 'running' AND u.started_at >= now() - make_interval(mins => :stale))
                   OR (u.status <> 'running' AND coalesce(u.finished_at, u.started_at)
                       >= now() - make_interval(mins => :minutes)))
            ORDER BY u.started_at DESC, u.id DESC LIMIT 1
        """), {"person": person, "prefix": f"{week}@meal-autogen:",
               "stale": store.STALE_CLAIM_MINUTES,
               "minutes": MEAL_AUTOGEN_DEDUPE_MINUTES})).mappings().one_or_none()
    return dict(row) if row is not None else None


@router.post("/meal-autogen", status_code=202)
async def meal_autogen(request: Request, body: MealAutogenBody | None = None):
    """Propose a week's dinners (meal_week routine) in the background; answers 202.

    Runs for the one person whose meal_week routine is enabled (or the named person, who
    must have it enabled). A second call for the same person and week while a run is in
    flight, or within ten minutes of one, answers 202 with that run instead of a new one.
    """
    await _authenticate(request, "meal-autogen")
    state = request.app.state
    engine = getattr(state, "db", None)
    _require_routine("meal_week")
    if engine is None:
        raise HTTPException(503, "A database is required to run the meal week routine.")
    body = body or MealAutogenBody()
    named, enabled = await _meal_week_people(engine, body.person)
    if body.person is not None:
        if named is None:
            raise HTTPException(404, "Person not found")
        if named not in enabled:
            raise HTTPException(409, "The meal week routine is turned off for that person.")
        person = named
    elif not enabled:
        raise HTTPException(409, "No connected person has the meal week routine turned on.")
    elif len(enabled) > 1:
        raise HTTPException(409, "More than one person has the meal week routine turned on; "
                                 "name the person in the request.")
    else:
        person = enabled[0]
    # The 202 must stay fast: never fall back to a HealthHub profile read here.
    today = datetime.now(ZoneInfo(await _stored_zone(engine, person))).date()
    try:
        week = (routines.check_week_start(date.fromisoformat(body.week_start), today)
                if body.week_start is not None else routines.next_monday(today)).isoformat()
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    running = getattr(state, "health_meal_autogen", None)
    if not isinstance(running, dict):
        running = {}
        try:
            state.health_meal_autogen = running
        except AttributeError:
            pass
    inflight = running.get((person, week))
    if inflight is not None and (inflight[0] is None or not inflight[0].done()):
        return JSONResponse(status_code=202, content={
            "status": "generating", "message": MEAL_AUTOGEN_MESSAGE, "duplicate": True,
            "run_status": "running", "week_start": week, "slot": inflight[1]})
    slot = f"{week}@meal-autogen:{uuid4()}"
    # Reserve (person, week) before the next await, so concurrent calls cannot both pass.
    running[(person, week)] = (None, slot)
    try:
        recent = await _recent_meal_week_run(engine, person, week)
    except BaseException:
        running.pop((person, week), None)
        raise
    if recent is not None:
        running.pop((person, week), None)
        return JSONResponse(status_code=202, content={
            "status": "generating" if recent["status"] == "running" else "done",
            "message": MEAL_AUTOGEN_MESSAGE, "duplicate": True, "run_status": recent["status"],
            "week_start": week, "slot": recent["slot"]})
    extra: dict[str, Any] = {"trigger": "meal-autogen", "week_start": week, "slot": slot}
    task = _spawn(state, _run_logged(person, "meal_week", extra, state))
    running[(person, week)] = (task, slot)
    task.add_done_callback(lambda _: running.pop((person, week), None))
    return JSONResponse(status_code=202, content={
        "status": "generating", "message": MEAL_AUTOGEN_MESSAGE, "week_start": week,
        "slot": slot})


async def _stored_zone(engine: Any, person: str) -> str:
    """The person's stored time zone, else the deployment zone, else UTC (no HealthHub call)."""
    candidates: list[str] = []
    if engine is not None:
        try:
            async with engine.connect() as connection:
                zone = await connection.scalar(
                    text("SELECT timezone FROM people WHERE key = :key"), {"key": person})
            if zone:
                candidates.append(str(zone))
        except Exception:
            pass
    candidates += [os.environ.get("BIFLOK_TIMEZONE") or "", os.environ.get("TZ") or "", "UTC"]
    for zone in candidates:
        try:
            ZoneInfo(zone)
            return zone
        except Exception:
            continue
    return "UTC"


# --- LifeHub compatibility (HG-12, 11 §11.6) ---------------------------------------------------
# LifeHub (~/git/life/healthhub) waits for each reply: the chat proxy for up to 300 s
# (server/index.js /api/proxy/n8n), the daily-insight cron without a limit. Every hook runs on
# the request path, bounded below that, and answers non-2xx on failure (LifeHub's error path).
LIFEHUB_CHAT_TIMEOUT_SECONDS = 240.0
LIFEHUB_RUN_TIMEOUT_SECONDS = 120.0
LIFEHUB_CHAT_MAX_BYTES = 131_072
LIFEHUB_DATA_MAX_BYTES = 4_194_304
LIFEHUB_CHAT_MAX_CHARS = 8000
LIFEHUB_TIMED_OUT = "Hale took too long to answer. Try again in a moment."
LIFEHUB_CHAT_FAILED = "Hale could not answer just now. Try again in a moment."
LIFEHUB_INSIGHT_SAVED = "Daily insight generated and persisted successfully."
LIFEHUB_INSIGHT_FAILED = "The daily insight could not be generated right now."
LIFEHUB_REPORT_FAILED = "The health analysis could not be generated right now."
LIFEHUB_PAGE_NOTES = {
    "shopping": "Written on the shopping list page: adding, checking off or removing something means the "
                "shopping list (health.shopping), not a food log or a meal plan. When they ask for deals, "
                "look the foods up in the offers.",
}
LIFEHUB_LIST_NOTE = (
    " Here health.shopping changes any item, whoever added it, and has no gap action: read the list, then use the "
    "ids it gives. Change only what they named, at once. When it answers needs_confirmation, ask, and make the "
    "same call again only when their next message says yes. This page has only the shopping, offers, pantry and "
    "recipe tools: for food logs, plans, training or health numbers, say to ask in the main chat.")
LIFEHUB_LIST_TOOLS = frozenset({
    "health.offers", "health.pantry_notes", "health.preferences", "pantry.inventory", "pantry.low_stock",
    "pantry.expiring", "pantry.recipes", "pantry.recipe", "pantry.cook", "pantry.meal_plan"})
LIFEHUB_LIST_SECTIONS = ("profile", "food_prefs", "plan", "family_dinners", "shopping_gap", "shopping_open",
                         "recent_turns", "convo_summary")
_CHAT_ERROR_STATUS = {"empty": 422, "not_identified": 409, "not_connected": 409}


async def _lifehub_person(engine: Any, body: dict[str, Any], routine: str | None) -> str:
    """The one connected person this LifeHub call acts as (never "the first profile").

    ``person`` (a HealthHub subject) may name them; otherwise exactly one enabled, connected
    profile (with ``routine`` enabled, when given) must exist: none or several answer 409.
    """
    if engine is None:
        raise HTTPException(503, "A database is required for LifeHub requests.")
    subject = body.get("person")
    if subject is not None and (not isinstance(subject, str) or not subject.strip()
                                or len(subject) > 255):
        raise HTTPException(422, "person must be a HealthHub subject.")
    join = ("JOIN health_routines r ON r.person_key = p.person_key AND r.routine = :routine "
            "AND r.enabled" if routine else "")
    async with engine.connect() as connection:
        named = None
        if subject is not None:
            named = await connection.scalar(text("""
                SELECT person_key FROM health_profiles WHERE healthhub_subject = :subject
                ORDER BY person_key LIMIT 1
            """), {"subject": subject})
        rows = await connection.execute(text(f"""
            SELECT p.person_key FROM health_profiles p {join}
            WHERE p.enabled AND (p.healthhub_account_id IS NOT NULL
                OR p.healthhub_subject IS NOT NULL)
            ORDER BY p.person_key
        """), {"routine": routine} if routine else {})
        eligible = [str(row[0]) for row in rows]
    what = f"the {routine} routine turned on" if routine else "a HealthHub connection"
    if subject is not None:
        if named is None:
            raise HTTPException(404, "Person not found")
        if str(named) not in eligible:
            raise HTTPException(409, f"That person does not have {what}.")
        return str(named)
    if not eligible:
        raise HTTPException(409, f"No connected person has {what}.")
    if len(eligible) > 1:
        raise HTTPException(409, f"More than one person has {what}; name the person "
                                 "in the request.")
    return eligible[0]


def _transport(state: Any) -> Any:
    return getattr(state, "health_transport", None) or getattr(state, "account_transport", None)


async def _bounded(state: Any, coro: Any, timeout: float) -> Any:
    """Await ``coro`` for at most ``timeout`` s; a slow run finishes in the background."""
    task = _spawn(state, coro)
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done:
        raise TimeoutError
    return task.result()


def _chat_error(status: int, message: str, kind: str) -> JSONResponse:
    # Dr. Bot's "Privacy Error Response" shape, sent with a non-2xx status so LifeHub's
    # ChatInterface (``if (!response.ok) throw``) shows it as a failed turn.
    return JSONResponse(status_code=status,
                        content={"output": message, "error": True, "errorType": kind})


async def _lifehub_turn(request: Request, name: str) -> tuple[str, JSONResponse | None]:
    """Parse ``{chatInput, sessionId, ...}`` and run one Hale chat turn; the caller authenticated."""
    body = await _pebble_body(request, LIFEHUB_CHAT_MAX_BYTES)
    chat_input = body.get("chatInput", "")
    if not isinstance(chat_input, str) or len(chat_input) > LIFEHUB_CHAT_MAX_CHARS:
        raise HTTPException(422, f"chatInput must be text of at most {LIFEHUB_CHAT_MAX_CHARS} "
                                 "characters.")
    state = request.app.state
    person = await _lifehub_person(getattr(state, "db", None), body, None)
    from . import chat as health_chat

    kwargs: dict[str, Any] = {"state": state, "note_later": True}
    if isinstance(page := body.get("page"), str) and page in LIFEHUB_PAGE_NOTES:
        kwargs["page"] = health_chat.ChatPage(LIFEHUB_PAGE_NOTES[page])
        if page == "shopping" and (url := getattr(getattr(state, "settings", None), "lifehub_url", None)):
            # The n8n shopping agent could change every item; HealthHub only removes Hale's own.
            from ..tools.lifehub_shopping import shopping_tool

            pending = getattr(state, "lifehub_shopping_pending", None)
            if pending is None:
                pending = state.lifehub_shopping_pending = {}
            kwargs["page"] = health_chat.ChatPage(
                LIFEHUB_PAGE_NOTES[page] + LIFEHUB_LIST_NOTE,
                tools=(shopping_tool(
                    person, str(url), pending, transport=getattr(state, "lifehub_transport", None)),),
                only=LIFEHUB_LIST_TOOLS, sections=LIFEHUB_LIST_SECTIONS)
    transport = _transport(state)
    if transport is not None:
        kwargs["transport"] = transport
    try:
        result = await _bounded(state, health_chat.turn(person, chat_input, **kwargs),
                                LIFEHUB_CHAT_TIMEOUT_SECONDS)
    except TimeoutError:
        return "", _chat_error(504, LIFEHUB_TIMED_OUT, "timeout")
    except health_chat.HealthChatError as error:
        return "", _chat_error(_CHAT_ERROR_STATUS.get(error.outcome, 503), error.message,
                               error.outcome)
    except Exception as error:  # noqa: BLE001 - safe sentence out, class name in the log
        LOGGER.warning("LifeHub %s turn failed (%s)", name, type(error).__name__)
        return "", _chat_error(503, LIFEHUB_CHAT_FAILED, "model_unavailable")
    return str(result.text or ""), None


@router.post("/lifehub/chat")
async def lifehub_chat(request: Request):
    """Omni (dH_hyyHZEgkhH7Mv_ilT-): ``{chatInput, sessionId}`` → ``{output, thinking}``."""
    await _authenticate(request, "lifehub-chat")
    if (await _pebble_body(request, LIFEHUB_CHAT_MAX_BYTES)).get("background") is True:
        return _start_chat_job(request)
    reply, error = await _lifehub_turn(request, "lifehub-chat")
    return error or {"output": reply, "thinking": ""}


# A long answer (two minutes happens) need not hold one request open: a caller that sends
# ``"background": true`` gets a job id at once and asks for the answer until it is there.
CHAT_JOB_SECONDS = 900.0
CHAT_JOBS_KEPT = 50


def _chat_jobs(state: Any) -> dict[str, dict[str, Any]]:
    jobs = getattr(state, "lifehub_chat_jobs", None)
    if jobs is None:
        jobs = state.lifehub_chat_jobs = {}
    for key in [key for key, job in jobs.items() if monotonic() - job["started"] > CHAT_JOB_SECONDS]:
        del jobs[key]
    return jobs


def _start_chat_job(request: Request) -> JSONResponse:
    jobs = _chat_jobs(request.app.state)
    if len(jobs) >= CHAT_JOBS_KEPT:
        raise HTTPException(429, "Too many answers are being written. Try again in a minute.")
    key = secrets.token_urlsafe(18)
    job = jobs[key] = {"started": monotonic(), "status": "working", "code": 200, "body": {}}

    async def work() -> None:
        try:
            reply, error = await _lifehub_turn(request, "lifehub-chat")
        except HTTPException as refused:
            reply, error = "", _chat_error(refused.status_code, str(refused.detail), "invalid")
        if error is None:
            job.update(status="done", body={"output": reply, "thinking": ""})
        else:
            job.update(status="failed", code=error.status_code, body=json.loads(bytes(error.body)))

    _spawn(request.app.state, work())
    return JSONResponse({"job": key, "status": "working"}, status_code=202)


@router.get("/lifehub/chat/{job_id}")
async def lifehub_chat_job(job_id: str, request: Request):
    """``{status: working|done|failed, seconds, ...}``; a finished job also carries the reply."""
    await _authenticate(request, "lifehub-chat", limited=False)
    job = _chat_jobs(request.app.state).get(job_id)
    if job is None:
        raise HTTPException(404, "That answer is not here any more. Ask again.")
    return {"status": job["status"], "seconds": round(monotonic() - job["started"]), **job["body"]}


@router.post("/lifehub/doctor")
async def lifehub_doctor(request: Request):
    """Dr. Bot (8xffD9FYKSuV4FQF): ``{chatInput, sessionId}`` → ``{output}``.

    The Hale turn maps names and other PII to placeholders itself whenever the model is
    external (health/chat.py, health/pii.py), which replaces Dr. Bot's anonymizer agents.
    """
    await _authenticate(request, "lifehub-doctor")
    reply, error = await _lifehub_turn(request, "lifehub-doctor")
    return error or {"output": reply}


def _md_section(markdown: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n\n(.*?)(?=\n## |\n\n---|\Z)", markdown,
                      re.DOTALL | re.MULTILINE)
    return match.group(1).strip() if match else ""


def _report_days(body: dict[str, Any]) -> int:
    from . import reports as health_reports

    period = body.get("period")
    if isinstance(period, str):
        digits = re.match(r"\s*(\d{1,3})", period)
        period = int(digits.group(1)) if digits else None
    if isinstance(period, int) and not isinstance(period, bool) and \
            1 <= period <= health_reports.MAX_DAYS:
        return period
    return health_reports.DEFAULT_DAYS


async def _detailed_report(state: Any, person: str, days: int) -> dict[str, Any]:
    from . import accounts as health_accounts, reports as health_reports
    from .client import HealthHubClient

    try:
        account = await health_accounts.account_for(
            state.db, getattr(state, "secret_box", None), person, "healthhub")
    except health_accounts.Unavailable as error:
        raise HTTPException(409, str(error)) from None
    if account is None:
        raise HTTPException(409, "Connect HealthHub under Accounts first.")
    try:
        client = HealthHubClient(account.url, account.secret, transport=_transport(state))
    except ValueError:
        raise HTTPException(409, "The HealthHub account URL is not usable.") from None
    async with client:
        return await health_reports.generate_report(client, days=days)


@router.post("/lifehub/analysis")
async def lifehub_analysis(request: Request):
    """Health Analysis (azwPSkzLvVtZESxo3ocQF): any body (``period`` honoured) →
    ``{success, insight, trend_analysis, recommendations}`` from the detailed report."""
    await _authenticate(request, "lifehub-analysis")
    body = await _pebble_body(request, LIFEHUB_DATA_MAX_BYTES, allow_empty=True)
    state = request.app.state
    person = await _lifehub_person(getattr(state, "db", None), body, None)
    try:
        report = await _bounded(state, _detailed_report(state, person, _report_days(body)),
                                LIFEHUB_RUN_TIMEOUT_SECONDS)
    except HTTPException:
        raise
    except TimeoutError:
        return JSONResponse(status_code=504, content={"success": False,
                                                      "error": LIFEHUB_TIMED_OUT})
    except Exception as error:  # noqa: BLE001
        LOGGER.warning("LifeHub analysis failed (%s)", type(error).__name__)
        return JSONResponse(status_code=503, content={"success": False,
                                                      "error": LIFEHUB_REPORT_FAILED})
    markdown = str(report.get("report_md") or "")
    return {
        "success": True,
        "insight": _md_section(markdown, "Executive Summary") or markdown,
        "trend_analysis": {key: report.get(key) for key in (
            "days", "date_from", "date_to", "days_with_data")},
        "recommendations": _md_section(markdown, "Recommendations"),
        "report_md": markdown,
    }


@router.post("/lifehub/daily-insights")
async def lifehub_daily_insights(request: Request):
    """Life Hub Daily Insights (WhggNoNGzmxCPysm): any body → the ``lifehub_insights`` routine.

    n8n answered ``{status, message}`` after saving; LifeHub's cron and Data Hub read
    ``insight`` / ``trend_analysis`` / ``recommendations`` from the reply, so both are sent.
    """
    await _authenticate(request, "lifehub-daily-insights")
    body = await _pebble_body(request, LIFEHUB_DATA_MAX_BYTES, allow_empty=True)
    state = request.app.state
    _require_routine("lifehub_insights")
    person = await _lifehub_person(getattr(state, "db", None), body, "lifehub_insights")
    failed = {"status": "error", "success": False, "message": LIFEHUB_INSIGHT_FAILED}
    try:
        result = await _bounded(
            state, _run_logged(person, "lifehub_insights", {"trigger": "lifehub"}, state),
            LIFEHUB_RUN_TIMEOUT_SECONDS)
    except TimeoutError:
        return JSONResponse(status_code=504, content={**failed, "message": LIFEHUB_TIMED_OUT})
    except routines.RoutineUnavailable as error:
        raise HTTPException(503, str(error)) from None
    except Exception:
        return JSONResponse(status_code=502, content=failed)
    insight = result.get("message_md") if isinstance(result, dict) else None
    if not isinstance(result, dict) or result.get("status") != "ok" or not insight:
        reason = result.get("reason") if isinstance(result, dict) else None
        return JSONResponse(status_code=502, content={**failed, "reason": reason})
    return {"status": "success", "success": True, "message": LIFEHUB_INSIGHT_SAVED,
            "insight": insight, "trend_analysis": {}, "recommendations": "See insight.",
            "date": datetime.now(ZoneInfo(await _stored_zone(getattr(state, "db", None), person)))
            .date().isoformat()}



class AlertBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(min_length=1, max_length=300)
    # Names the event, so a retry after a lost answer is not a second message.
    key: str = Field(min_length=1, max_length=200)

    @field_validator("message")
    @classmethod
    def _one_line(cls, value: str) -> str:
        if not (line := " ".join(value.split())):
            raise ValueError("message must not be blank")
        return line


@router.post("/lifehub/alert", status_code=202)
async def lifehub_alert(request: Request):
    """Tell every adult who has a channel, once per ``key``; answers 202 with how many were queued.

    Each person's quiet hours apply. While the same text still waits for someone, it is not
    queued again, so a night of cat visits is one message in the morning.
    """
    await _authenticate(request, "lifehub-alert")
    try:
        body = AlertBody.model_validate(await _pebble_body(request, 4096))
    except ValidationError:
        raise HTTPException(422, "An alert needs a message and a key.") from None
    engine = getattr(request.app.state, "db", None)
    if engine is None:
        raise HTTPException(503, "A database is required for alerts.")
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, EXISTS (
                SELECT 1 FROM jobs j WHERE j.person_key = p.key AND j.kind = 'intention'
                    AND j.message = :message AND j.acknowledged_at IS NULL
                    AND (j.status IN ('queued', 'leased')
                         OR (j.status = 'delivered' AND COALESCE(j.notify_status, 'pending') = 'pending'))
            ) AS waiting
            FROM people p WHERE p.enabled AND p.kind = 'adult' AND EXISTS (
                SELECT 1 FROM person_channels c WHERE c.person_key = p.key AND c.enabled)
            ORDER BY p.key
        """), {"message": body.message})).mappings().all()
    if not rows:
        raise HTTPException(409, "No adult has a channel to be reached on.")
    queued = 0
    for row in rows:
        if row["waiting"]:
            continue
        try:
            _, created = await JobQueue(engine).create(row["key"], NewJob(
                kind="intention", message=body.message, due_at=datetime.now(UTC),
                idempotency_key=uuid5(NAMESPACE_URL, f"lifehub-alert:{row['key']}:{body.key}")))
        except JobConflict:
            continue  # This event was already passed on; only its due time differs.
        queued += bool(created)
    return {"status": "queued", "queued": queued}


@admin_router.get("/webhooks")
async def list_webhooks(request: Request, user: Admin) -> dict[str, Any]:
    """Webhook URLs and token status for the Connections tab; never a token."""
    engine = request.app.state.db
    stored = await _stored(engine)
    hooks = []
    for name, methods in HOOKS:
        entry = stored.get(name) if isinstance(stored.get(name), dict) else {}
        hooks.append({
            "name": name,
            "methods": list(methods),
            "path": _path(name),
            "url": _url(request, name),
            "configured": bool(entry.get("token")),
            "rotated_at": entry.get("rotated_at"),
        })
    return {"webhooks": hooks}


@admin_router.post("/webhooks/{name}/rotate")
async def rotate_webhook(name: str, request: Request, user: Admin) -> dict[str, Any]:
    """Create a fresh token for one hook and return it once."""
    if name not in HOOK_METHODS:
        raise HTTPException(404, "Unknown webhook")
    box = _box(request)
    if not box.available:
        raise HTTPException(503, "Set BIFLOK_SECRET_KEY before storing a webhook token.")
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC).isoformat()
    try:
        encrypted = box.encrypt(token)
        async with request.app.state.db.begin() as connection:
            value = await _stored_for_update(connection)
            entry = value.get(name) if isinstance(value.get(name), dict) else {}
            value[name] = {**entry, "token": encrypted, "rotated_at": now}
            await write_settings_row(
                connection, str(user.get("username") or "admin"),
                SETTINGS_KEY, SETTINGS_SECTION, value)
    except Exception:
        LOGGER.warning("Health webhook %s token could not be stored", name)
        raise HTTPException(503, "The webhook token could not be stored.") from None
    return {"name": name, "token": token, "url": _url(request, name),
            "path": _path(name), "rotated_at": now}


__all__ = ["HOOKS", "admin_router", "reset_rate_limits", "router"]
