"""Health routine specs, due logic, allowlists and the model run wrapper (HB-21, 05 §5.1).
``HANDLERS`` starts empty: due routines without a handler are recorded ``skipped`` without
``build_context``. Later tickets ``@handler(name)``; handlers get :class:`RoutineContext`,
call ``await ctx.run_model()`` for the runner wrapper, and return a :class:`RoutineResult`
(or str/mapping/None). ``run_now`` is the manual/webhook path and raises
:class:`RoutineUnavailable` for unknown/unregistered routines (HB-24 -> 503).
Allowlists validate against the ids actually built by ``tools/health.py`` (and pantry,
recipes, web, weather); mixed read/write health ids remain shadowed upstream by
``pipeline.turn_registry`` for agent principals (reported, not fixable here). Store
bookkeeping clears ``last_error`` on ``skipped`` while keeping the failure streak; HB-21
follows the store. Weekday 6 is Sunday (Python ``date.weekday``).
"""
from __future__ import annotations
import json
import math
import re
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator
from sqlalchemy import text
from ..config import Settings
from ..db import database_url
from ..identity import Principal
from ..jobs import JobConflict, JobQueue, SystemJob
from . import accounts as health_accounts
from . import agenda as health_agenda
from . import context as health_context
from . import delivery, models, pii, store
from . import track_guard as track_rules
from .client import NOT_APPLICABLE, HealthHubClient, HealthHubError
from .models import RoutineUpdate
CONDITIONAL_ROUTINES = ("morning", "evening", "cycle", "lifehub_insights", "journal_summary")
MORNING_TOOLS = ("health.day_log", "health.meal_plan", "health.weight_trend", "health.wellness",
                 "health.training_load", "health.memory", "health.experiments",
                 "health.knowledge_search", "weather")
EVENING_TOOLS = ("health.day_log", "health.daily_summaries", "health.weight_trend",
                 "health.micronutrients", "health.wellness", "health.training_load",
                 "health.workouts", "health.workout_plan_set", "health.meal_plan",
                 "health.meal_plan_set", "health.memory", "health.experiments",
                 "health.reports", "health.knowledge_search", "health.thought")
DINNER_TOOLS = ("health.dinners", "health.board", "health.preferences", "health.repertoire",
                "health.dinner_proposal")
INSIGHTS_TOOLS = ("health.context", "health.profile_get", "health.day_log",
                  "health.daily_summaries", "health.weight_trend", "health.micronutrients",
                  "health.wellness", "health.workouts", "health.training_load",
                  "health.meal_plan", "health.dinners", "health.board", "health.shopping",
                  "health.pantry_notes", "health.preferences", "health.repertoire",
                  "health.memory", "health.experiments", "health.reports", "health.cycle",
                  "health.facts", "health.goals", "health.lifehub", "health.knowledge_search")
REMINDERS_TOOLS = ("health.day_log", "health.meal_plan", "weather")
WEEKLY_TOOLS = ("health.day_log", "health.daily_summaries", "health.weight_trend",
                "health.wellness", "health.training_load", "health.experiments",
                "health.reports", "health.goals", "health.knowledge_search")
MEAL_WEEK_TOOLS = ("health.board", "health.meal_plan", "health.dinners", "health.repertoire",
                   "health.preferences", "health.shopping", "health.pantry_notes",
                   "health.facts", "health.goals", "pantry.recipes", "pantry.recipe",
                   "pantry.inventory", "pantry.low_stock", "pantry.expiring", "pantry.cook",
                   "recipes.scale", "web_search", "web.fetch", "health.dinner_proposal")
ABOUT_REFLECTION_TOOLS = ("health.memory", "health.reports", "health.facts", "health.goals")
# Routines whose context has a CALENDAR section (context.RUN_SECTIONS).
CALENDAR_RUNS = frozenset({"morning", "evening", "dinner", "meal_week"})
UNSUPPORTED_CONTEXT_RUNS = frozenset({"pebble_trainer"})
# HG-04: run types the context builder has no section set for. They assemble on a base run
# without rule modules (core, principles, facts — the ED and partner filters — then the
# routine prompt) over these HealthHub sections; journal data rides in extra_context.
JOURNAL_CONTEXT = {"lifehub_insights": ("profile", "wellness"),  # Life Hub rows: extra_context
                   "journal_summary": ("profile",),
                   "about_reflection": ("profile", "goals", "reports")}
EXTERNAL_TOOL_IDS = frozenset({"weather", "web_search", "web.fetch", "notify.decide"})
_SLOT = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}))?(?:@[A-Za-z0-9][A-Za-z0-9_.-]*(?::[A-Za-z0-9][A-Za-z0-9_.-]*)?)?$")
def _slot_value(value: Any) -> str:
    match = _SLOT.fullmatch(value) if isinstance(value, str) and len(value) <= 200 else None
    try:
        if match is None: raise ValueError
        date.fromisoformat(match.group(1))
        if match.group(2) and (int(match.group(2)[:2]) > 23 or int(match.group(2)[3:]) > 59): raise ValueError
        return value
    except ValueError:
        raise ValueError("Invalid routine slot") from None

class RoutineUnavailable(LookupError):
    """Unknown or unregistered routine; HB-24 maps this to 503."""

class AllowlistError(ValueError):
    """A routine allowlist names an unknown id or widens past its allowlist."""

@dataclass
class RoutineResult:
    status: str = "ok"  # ok | skipped | failed
    text: str | None = None
    reason: str | None = None
    trace_id: int | None = None

@dataclass(frozen=True)
class RoutineSpec:
    name: str
    kind: str  # daily | twice | weekly | monthly | interval | morning | evening | dinner
    allowlist: tuple[str, ...] = ()
    read_only: bool = True
    uses_model: bool = True
    interval: int = 0
    retry_at: time = time(21, 45)
    def at_time(self, row: models.HealthRoutine) -> time:
        return row.at_time or models.ROUTINE_DEFAULTS[self.name].at_time or time(0, 0)
    def weekday(self, row: models.HealthRoutine) -> int | None:
        return row.weekday if row.weekday is not None else models.ROUTINE_DEFAULTS[self.name].weekday
    def due(self, now_local: datetime, row: models.HealthRoutine,
            runs: Sequence[Any] = ()) -> str | None:
        day, at = now_local.date().isoformat(), self.at_time(row)
        if self.kind == "interval":
            epoch = int(now_local.timestamp())
            return datetime.fromtimestamp(epoch - epoch % self.interval,
                                          tz=now_local.tzinfo).strftime("%Y-%m-%dT%H:%M")
        if self.kind == "twice":
            second = ((at.hour + 12) % 24, at.minute)
            if _past(now_local, second):
                return f"{day}@{second[0]:02d}:{second[1]:02d}"
            return f"{day}@{at.hour:02d}:{at.minute:02d}" if _past(now_local, _hm(at)) else None
        if self.kind == "weekly":
            return day if now_local.weekday() == self.weekday(row) and _past(now_local, _hm(at)) else None
        if self.kind == "monthly":
            return day if now_local.day == 1 and _past(now_local, _hm(at)) else None
        if self.kind == "morning":
            today = _runs_today(runs, self.name, day)
            brief_ok = any(_status(r) == "ok" for r in today)
            fallback_ran = any(_slot(r) == f"{day}@fallback" for r in today)
            if not brief_ok and not fallback_ran and _past(now_local, _hm(at)):
                return f"{day}@fallback"
            if time(5, 0) <= now_local.time() < time(11, 0):
                if (brief_ok or fallback_ran) and (now_local.hour, now_local.minute) == _hm(at):
                    return None  # keeps HB-21a's 09:00 pin; polls resume in the same minute
                minute = now_local.minute - now_local.minute % 2
                return f"{day}T{now_local.hour:02d}:{minute:02d}@weighin"
            return None
        if self.kind == "evening":
            today = _runs_today(runs, self.name, day)
            primary = next((r for r in today if _slot(r) == day), None)
            if primary is not None:
                started = getattr(getattr(primary, "run", None), "started_at", None)
                if _status(primary) == "running" and isinstance(started, datetime) and (
                        now_local.astimezone(UTC) - started.astimezone(UTC)
                        > timedelta(minutes=store.STALE_CLAIM_MINUTES)):
                    return day
                if _status(primary) != "failed" or any(_slot(r) == f"{day}@retry" for r in today):
                    return None
                return f"{day}@retry" if _past(now_local, _hm(self.retry_at)) else None
            return day if _past(now_local, _hm(at)) else None
        if self.kind == "dinner":
            evening_ok = any(_status(r) == "ok" for r in _runs_today(runs, "evening", day))
            dinner_ran = any(_slot(r) == day for r in _runs_today(runs, self.name, day))
            return day if evening_ok and not dinner_ran else None
        return day if _past(now_local, _hm(at)) else None

def _hm(at: time) -> tuple[int, int]:
    return (at.hour, at.minute)

def _past(now_local: datetime, hm: tuple[int, int]) -> bool:
    return (now_local.hour, now_local.minute) >= hm

def _runs_today(runs: Sequence[Any], name: str, day: str) -> list[Any]:
    return [r for r in runs if getattr(r, "routine", None) == name
            and _slot(r).startswith(day)]

def _slot(run: Any) -> str:
    return str(getattr(getattr(run, "run", None), "slot", "") or "")

def _status(run: Any) -> str:
    return str(getattr(getattr(run, "run", None), "status", "") or "")
ROUTINE_SPECS: dict[str, RoutineSpec] = {
    "morning": RoutineSpec("morning", "morning", MORNING_TOOLS),
    "evening": RoutineSpec("evening", "evening", EVENING_TOOLS, read_only=False),
    "dinner": RoutineSpec("dinner", "dinner", DINNER_TOOLS, read_only=False),
    "insights": RoutineSpec("insights", "daily", INSIGHTS_TOOLS),
    "reminders": RoutineSpec("reminders", "interval", REMINDERS_TOOLS, interval=120),
    "cycle": RoutineSpec("cycle", "twice", ("health.cycle",)),
    "track_guard": RoutineSpec("track_guard", "daily", ()),
    "weekly": RoutineSpec("weekly", "weekly", WEEKLY_TOOLS),
    "sync_garmin": RoutineSpec("sync_garmin", "interval", (), uses_model=False, interval=300),
    "sync_pebble": RoutineSpec("sync_pebble", "interval", (), uses_model=False, interval=300),
    "finalise": RoutineSpec("finalise", "daily", (), uses_model=False),
    "lifehub_insights": RoutineSpec("lifehub_insights", "twice", ("health.lifehub",)),
    "journal_summary": RoutineSpec("journal_summary", "weekly", ()),
    "about_reflection": RoutineSpec("about_reflection", "monthly", ABOUT_REFLECTION_TOOLS),
    "meal_week": RoutineSpec("meal_week", "weekly", MEAL_WEEK_TOOLS, read_only=False),
}
Handler = Callable[["RoutineContext"], Awaitable[RoutineResult | str | Mapping[str, Any] | None]]
HANDLERS: dict[str, Handler] = {}

def handler(name: str) -> Callable[[Handler], Handler]:
    def register(function: Handler) -> Handler:
        return register_handler(name, function)
    return register

def register_handler(name: str, function: Handler) -> Handler:
    if name not in ROUTINE_SPECS:
        raise ValueError(f"Unknown routine: {name}")
    HANDLERS[name] = function
    return function

def unregister_handler(name: str) -> None:
    HANDLERS.pop(name, None)

def handler_for(name: str) -> Handler | None:
    return HANDLERS.get(name)

@lru_cache(maxsize=None)
def _health_ids(writes: bool) -> frozenset[str]:
    from ..tools.health import health_tools
    async def none():
        return None
    probe = Principal("probe", "verified", "test", kind="adult")
    return frozenset(t.id for t in health_tools(
        object(), None, probe, open_account=none, open_lifehub=none, writes=writes))

@lru_cache(maxsize=None)
def _pantry_ids() -> frozenset[str]:
    from ..tools.pantrynanny import pantry_tools
    async def none():
        return None
    return frozenset(t.id for t in pantry_tools(none))

@lru_cache(maxsize=None)
def _recipe_ids() -> frozenset[str]:
    from ..tools.recipes import recipe_scale
    return frozenset({recipe_scale().id})

def read_only_external_ids() -> frozenset[str]:
    return _pantry_ids() | _recipe_ids() | EXTERNAL_TOOL_IDS

def validate_allowlists(specs: Mapping[str, RoutineSpec] | None = None) -> None:
    """Raise :class:`AllowlistError` if any allowlist id is missing or too wide."""
    specs = ROUTINE_SPECS if specs is None else specs
    if set(specs) != set(models.ROUTINE_DEFAULTS):
        raise AllowlistError("Every routine in ROUTINE_DEFAULTS needs a routine spec")
    for name, spec in specs.items():
        if len(set(spec.allowlist)) != len(spec.allowlist):
            raise AllowlistError(f"{name} has a duplicate tool id")
        health = _health_ids(not spec.read_only)
        for tool_id in spec.allowlist:
            ok = (tool_id in health if tool_id.startswith("health.") else
                  tool_id in _pantry_ids() if tool_id.startswith("pantry.") else
                  tool_id in _recipe_ids() if tool_id.startswith("recipes.") else
                  tool_id in EXTERNAL_TOOL_IDS)
            if not ok:
                raise AllowlistError(f"{name} names {tool_id}, which is not available here")

def validate_tool_ids(tool_ids: Sequence[str] | None, *, routine: str | None = None,
                      dry_run: bool = False) -> tuple[str, ...]:
    """Validate and narrow a tool list to the routine allowlist and known ids."""
    if routine is not None:
        if routine not in ROUTINE_SPECS:
            raise AllowlistError(f"Unknown routine: {routine}")
        spec = ROUTINE_SPECS[routine]
        wanted = tuple(spec.allowlist) if tool_ids is None else tuple(str(t) for t in tool_ids)
        extra = set(wanted) - set(spec.allowlist)
        if extra:
            raise AllowlistError(f"Routine {routine} cannot widen its allowlist: {sorted(extra)}")
        health = _health_ids(not spec.read_only)
    else:
        wanted = tuple(str(t) for t in (tool_ids or ()))
        health = _health_ids(True)
    known = health | _pantry_ids() | _recipe_ids() | EXTERNAL_TOOL_IDS
    missing = [t for t in wanted if t not in known]
    if missing:
        raise AllowlistError(f"Unknown tool ids: {missing}")
    if dry_run:
        reads = _health_ids(False) | read_only_external_ids()
        wanted = tuple(t for t in wanted if t in reads)
    return tuple(dict.fromkeys(wanted))
async def resolve_conditions(
    state: Any, person_key: str, *, wanted: Collection[str] = CONDITIONAL_ROUTINES,
) -> dict[str, bool | None]:
    """The five condition defaults (deviation #11): True, False, or None for "not known".

    None means nobody answered: HealthHub was unreachable or refused, the account could not
    be opened, nothing here can check it, or it was not ``wanted``. As a new row's default
    that counts as False, but it must never switch off a routine somebody enabled.
    """
    wants_profile, wants_cycle = not {"morning", "evening"}.isdisjoint(wanted), "cycle" in wanted
    conditions: dict[str, bool | None] = {name: None for name in CONDITIONAL_ROUTINES}
    engine = getattr(state, "db", None)
    account = None
    if wants_profile or wants_cycle:
        try:
            account = await health_accounts.account_for(
                engine, getattr(state, "secret_box", None), person_key, "healthhub")
            if account is None:  # no HealthHub account: a known no
                conditions.update({"morning": False, "evening": False, "cycle": False})
        except Exception:
            account = None
    if account is not None:
        try:
            client = HealthHubClient(account.url, account.secret,
                                     transport=getattr(state, "health_transport", None))
            async with client:
                if wants_profile:
                    try:
                        profile = await client.get_profile()
                        for name, key in (("morning", "want_morning_brief"),
                                          ("evening", "want_evening_review")):
                            if key in profile:
                                conditions[name] = bool(profile[key])
                    except Exception:
                        pass
                if wants_cycle:
                    try:
                        cycle = await client.get_cycle_settings()
                        if "period_tracking_active" in cycle:
                            # HealthHub answers only the tracker's owner. The value says
                            # whether a period is running now, not whether to give advice.
                            conditions["cycle"] = True
                    except HealthHubError as error:
                        if error.code == NOT_APPLICABLE:
                            conditions["cycle"] = False
                    except Exception:
                        pass
        except Exception:
            pass
    for name, attr in (("lifehub_insights", "lifehub_has_data"),
                       ("journal_summary", "journal_has_entries")):
        value = getattr(state, attr, None)
        if callable(value):
            try:
                value = value(person_key)
                if hasattr(value, "__await__"):
                    value = await value
            except Exception:
                value = None
        conditions[name] = None if value is None else bool(value)
    return conditions
async def person_zone(state: Any, person_key: str) -> str:
    """``people.timezone``, falling back to the HealthHub profile timezone, else UTC."""
    engine = getattr(state, "db", None)
    zone: str | None = None
    if engine is not None:
        try:
            async with engine.connect() as connection:
                zone = await connection.scalar(
                    text("SELECT timezone FROM people WHERE key = :key"), {"key": person_key})
        except Exception:
            zone = None
    if zone:
        try:
            ZoneInfo(str(zone))
            return str(zone)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        account = await health_accounts.account_for(
            engine, getattr(state, "secret_box", None), person_key, "healthhub")
        if account is not None:
            client = HealthHubClient(account.url, account.secret,
                                     transport=getattr(state, "health_transport", None))
            async with client:
                zone = (await client.get_profile()).get("timezone") or zone
            ZoneInfo(str(zone))
            return str(zone)
    except Exception:
        pass
    return "UTC"

# Replaces the Hive's own "answer with one JSON object" rule, which would reach people as raw JSON.
ANSWER_AS_ASKED = ("\n\nAnswer with exactly what your routine instructions ask for, in the format they give, and "
                   "nothing else. No status object, no code fences.")
LOOKUPS_DONE = ("LOOK-UPS ARE FINISHED: no tools are available now. Write the complete final answer from the "
                "context above. Say what is unknown instead of guessing.")


class RoutineContext:
    """What one routine handler receives."""
    def __init__(self, *, state: Any, person_key: str, profile: models.HealthProfile,
                 routine: models.HealthRoutine, slot: str, now: datetime, now_local: datetime,
                 zone: str, extra: Mapping[str, Any] | None = None, dry_run: bool = False,
                 trigger_kind: str = "schedule", bee: Mapping[str, Any] | None = None):
        self.state, self.person_key, self.profile, self.routine = state, person_key, profile, routine
        self.slot, self.now, self.now_local, self.zone = slot, now, now_local, zone
        self.extra, self.dry_run, self.trigger_kind, self.bee = dict(extra or {}), dry_run, trigger_kind, bee
        self._client: HealthHubClient | None = None
    async def healthhub(self) -> HealthHubClient:
        if self._client is None:
            account = await health_accounts.account_for(
                getattr(self.state, "db", None), getattr(self.state, "secret_box", None),
                self.person_key, "healthhub")
            if account is None:
                raise RoutineUnavailable("HealthHub account is not connected")
            self._client = HealthHubClient(
                account.url, account.secret, transport=getattr(self.state, "health_transport", None))
            await self._client.__aenter__()
        return self._client
    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.__aexit__(None, None, None)
            finally:
                self._client = None
    async def run_model(self, *, instruction: str | None = None,
                        tool_ids: Sequence[str] | None = None, insight_tab: str | None = None,
                        sections: Sequence[str] | None = None,
                        payload: Mapping[str, Any] | None = None,
                        extra_context: str | None = None) -> RoutineResult:
        run_type = self.routine.routine
        if run_type in UNSUPPORTED_CONTEXT_RUNS:
            return RoutineResult("skipped", reason=f"run type {run_type} is not available yet")
        if run_type == "insights" and insight_tab is None:
            return RoutineResult("skipped", reason="insight tab is required")
        try:
            if payload is None:
                client = await self.healthhub()
                payload = await client.context(day=self.now_local.date().isoformat())
        except Exception:
            return RoutineResult("failed", reason="context_unavailable")
        engine, pairs, facts = getattr(self.state, "db", None), [], []
        calendar = None
        if run_type in CALENDAR_RUNS and engine is not None and isinstance(payload, Mapping):
            calendar = await health_agenda.next_days(self.state, self.person_key, self.now, self.zone)
            payload = {**payload, "blocks": {**_payload_blocks(payload), "calendar": calendar}}
        if engine is not None:
            try:
                library, active = await store.list_principles(engine, self.person_key)
                by_id = {p.id: p for p in library}
                pairs = [(i, by_id[i.principle_id]) for i in active if i.principle_id in by_id]
                facts = list(await store.list_facts(engine, self.person_key, confirmed_only=True))
                if self.profile.partner_person_key:
                    try:
                        facts.extend(await store.list_facts(
                            engine, self.profile.partner_person_key,
                            viewer_key=self.person_key, confirmed_only=True))
                    except store.NotFound:
                        pass
            except Exception:
                pass
        prompts: dict[str, str] = {}
        if engine is not None:
            try:
                from ..hive import prompts as hive_prompts
                keys = list(health_context.RULE_DEFAULTS)
                routine_key = f"health.routine.{run_type}"
                if routine_key in health_context.ROUTINE_DEFAULTS:
                    keys.append(routine_key)
                for key in keys:
                    prompts[key] = await hive_prompts.get(key, engine)
            except Exception:
                prompts = {}
        base_run, routine_text = run_type, None
        if run_type in JOURNAL_CONTEXT:
            key = f"health.routine.{run_type}"
            base_run = "track_guard"
            routine_text = prompts.get(key) or health_context.ROUTINE_DEFAULTS[key]
            sections = JOURNAL_CONTEXT[run_type] if sections is None else sections
        try:
            assembled = health_context.build_context(
                run_type=base_run, payload=payload, prompts=prompts or None,
                routine_instruction=routine_text,
                active_principles=pairs, facts=facts, subject_key=self.person_key,
                partner_key=self.profile.partner_person_key, today=self.now_local.date().isoformat(),
                timezone=self.zone, insight_tab=insight_tab, sections=sections)
        except Exception:
            return RoutineResult("failed", reason="context_build_failed")
        body = assembled.runner_instruction + (f"\n\n{instruction}" if instruction else "")
        user_context = assembled.user_context
        if extra_context:
            user_context = (f"{user_context}\n\n" if user_context else "") + extra_context
        pii_mapping = None
        if pii.requires_mapping(getattr(self.state, "settings", None)):
            blocks = payload.get("blocks") if isinstance(payload, Mapping) else None
            pii_mapping = pii.mapping_from_context(
                blocks, names=await pii.household_names(getattr(self.state, "db", None)),
                text="\n".join(part for part in (extra_context, calendar) if part) or None)
        result = await run_instruction(
            self.state, self.person_key, body, tool_ids, routine=run_type, bee=self.bee,
            user_context=user_context, trigger_kind=self.trigger_kind, dry_run=self.dry_run,
            pii_mapping=pii_mapping)
        if (result.get("outcome") == "budget_exceeded"
                and validate_tool_ids(tool_ids, routine=run_type, dry_run=self.dry_run)):
            # The model spent its budget on look-ups. The context already carries the day, so
            # let it write once without tools instead of losing the routine.
            result = await run_instruction(
                self.state, self.person_key, body, (), routine=run_type, bee=self.bee,
                user_context=f"{user_context}\n\n{LOOKUPS_DONE}" if user_context else LOOKUPS_DONE,
                trigger_kind=self.trigger_kind, dry_run=self.dry_run, pii_mapping=pii_mapping)
        if result.get("outcome") == "budget_exceeded":
            return RoutineResult("failed", reason="budget_exceeded", trace_id=result.get("trace_id"))
        if (result.get("error") is not None or not isinstance(result.get("raw"), str)
                or (result.get("outcome") == "failed" and result.get("trace_id") is None)):
            return RoutineResult("failed", reason="model_did_not_answer", trace_id=result.get("trace_id"))
        text_value = result.get("raw") or result.get("message") or result.get("summary") or ""
        if (not isinstance(text_value, str) or not text_value.strip()
                or text_value in _runner_failures()):
            return RoutineResult("failed", reason="model_did_not_answer", trace_id=result.get("trace_id"))
        return RoutineResult("ok", text=text_value, trace_id=result.get("trace_id"))

def _runner_failures() -> tuple[str, ...]:
    from ..agent_runs import TIMED_OUT, TOKEN_LIMIT, UNAVAILABLE
    from ..pipeline import EXHAUSTED
    return (TIMED_OUT, UNAVAILABLE, TOKEN_LIMIT, EXHAUSTED)
async def _run_state(state: Any, person_key: str, routine: str | None, dry_run: bool) -> Any:
    from ..hive import runner
    from ..tools.health import health_tools
    from ..tools.media import opener as open_media_account
    from ..tools.pantrynanny import pantry_tools
    principal = await runner.agent_principal(state, person_key)
    spec = ROUTINE_SPECS.get(routine) if routine else None
    reads_only = dry_run or spec is None or spec.read_only
    engine, box = getattr(state, "db", None), getattr(state, "secret_box", None)
    extras: list[Any] = []
    if engine is not None:
        extras.extend(health_tools(engine, box, principal, writes=not reads_only,
                                   transport=getattr(state, "health_transport", None)))
        if spec is not None and any(t.startswith("pantry.") for t in spec.allowlist):
            extras.extend(pantry_tools(open_media_account(engine, box, person_key, "pantrynanny")))
    extras.extend(await _weather_tools(state))
    existing = list(getattr(state, "configured_tools", ()) or ())
    seen = {tool.id for tool in existing}
    for tool in extras:
        if tool.id not in seen:
            existing.append(tool)
            seen.add(tool.id)
    return _StateView(state, existing)

class _StateView:
    def __init__(self, base: Any, configured_tools: list[Any]):
        self._base, self.configured_tools = base, configured_tools
    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)
async def _weather_tools(state: Any) -> list[Any]:
    try:
        from .. import conversation_settings
        from ..tools.weather import weather_tool
        client, box = getattr(state, "client", None), getattr(state, "secret_box", None)
        if client is None or box is None:
            return []
        prefs, encrypted = await conversation_settings.get(getattr(state, "db", None))
        if not prefs.weather_city or not encrypted:
            return []
        return [weather_tool(client, prefs.weather_city, prefs.weather_language,
                             prefs.weather_units, box.decrypt(encrypted))]
    except Exception:
        return []
async def run_instruction(state: Any, person: str, instruction: str,
                          tool_ids: Sequence[str] | None = None, *,
                          routine: str | None = None, bee: Mapping[str, Any] | None = None,
                          user_context: str | None = None, trigger_kind: str = "schedule",
                          dry_run: bool = False, pii_mapping: pii.PiiMapping | None = None) -> dict[str, Any]:
    """05 §5.1 wrapper: build/scope tools, then run the Hive standing-instruction runner."""
    from ..hive import runner
    allowed = validate_tool_ids(tool_ids, routine=routine, dry_run=dry_run)
    engine = getattr(state, "db", None)
    if bee is None:
        bee = getattr(state, "health_bee", None) or await runner._load_bee(engine, "health")
    if len(instruction) > 8192 and bee:
        # runner.Turn caps its text at 8192; move long routine prompts into the bee prompt.
        bee = {**bee, "prompt": (str(bee.get("prompt") or "") + "\n\n" + instruction).strip()}
        instruction = f"Run the scheduled {routine or 'health'} routine."
    if dry_run and bee:
        bee = {**bee, "id": ""}
    if not allowed and bee:
        # An empty allowlist means no tools (05 §5.9). The Hive runner reads an empty
        # automation_tools as "use the bee's grants", so drop the grants themselves.
        bee = {**bee, "pack": None, "tool_grants": []}
    view = await _run_state(state, person, routine, dry_run)
    if pii.requires_mapping(getattr(state, "settings", None)):
        if pii_mapping is None:
            pii_mapping = pii.mapping_from_context(
                names=await pii.household_names(engine))
        view.client = pii.wrap_client(view.client, pii_mapping)
    # Both lists: runner selects a bee's tools from automation_tools; the positional list
    # keeps the 05 signature.
    return await runner.run_instruction(
        view, person, instruction, list(allowed), bee=bee, automation_tools=list(allowed),
        user_context=user_context, trigger_kind=trigger_kind, output_format={"type": "text"},
        output_rule=ANSWER_AS_ASKED,
        raw_text=True)
async def _standalone_state() -> tuple[Any, Any, Any]:
    import httpx
    from sqlalchemy.ext.asyncio import create_async_engine
    from ..hive.runner import runner_runtime
    settings = Settings.from_env()
    engine = create_async_engine(database_url(), pool_pre_ping=True, hide_parameters=True)
    client = httpx.AsyncClient(timeout=None, trust_env=False)
    state = await runner_runtime(engine, settings, client)
    state.deployment_settings = settings
    try:
        from .. import model_settings
        saved = await model_settings.read(engine)
        state.model_overrides = saved
        model_settings.activate(state, model_settings.resolve(settings, saved, state.secret_box), saved)
    except Exception:
        pass
    return state, engine, client
async def run_now(person: str, name: str, extra: Mapping[str, Any] | None = None, *,
                  state: Any = None, now: datetime | None = None, dry_run: bool = False,
                  slot: str | None = None) -> dict[str, Any]:
    """Run one routine immediately (manual/webhook, 05 §5.1, 06 §6.5)."""
    if name not in ROUTINE_SPECS or name not in models.ROUTINE_DEFAULTS:
        raise RoutineUnavailable(f"Unknown routine: {name}")
    function = handler_for(name)
    if function is None:
        raise RoutineUnavailable(f"Routine {name} is not available")
    owned = await _standalone_state() if state is None else None
    if owned is not None:
        state = owned[0]
    try:
        engine = state.db
        profile = await store.get_profile(engine, person)
        if profile is None:
            raise RoutineUnavailable(f"No health profile for {person}")
        row = next((r for r in await store.list_routines(engine, person) if r.routine == name), None)
        if row is None:
            raise RoutineUnavailable(f"No routine row {name} for {person}")
        moment = now or datetime.now(UTC)
        zone = await person_zone(state, person)
        now_local = moment.astimezone(ZoneInfo(zone))
        extra = dict(extra or {})
        chosen = slot if slot is not None else extra.get("slot")
        if chosen is not None: slot = _slot_value(chosen)
        else:
            trigger = str(extra.get("trigger") or extra.get("via") or extra.get("source") or "run")
            day = now_local.date().isoformat() if extra.get("date") in (None, "") else _slot_value(str(extra["date"]))
            if len(day) != 10: raise ValueError("Invalid routine date")
            slot = _slot_value(f"{day}@{trigger}:{uuid4()}")
        if dry_run:
            ctx = RoutineContext(state=state, person_key=person, profile=profile, routine=row,
                                 slot=slot, now=moment, now_local=now_local, zone=zone,
                                 extra=extra, dry_run=True)
            try:
                result = _normalise(await function(ctx))
            except Exception as error:
                result = RoutineResult("failed", reason=_safe_reason(error))
            finally:
                await ctx.close()
            return {"run_id": None, "status": result.status, "message_md": result.text,
                    "preview_md": result.text, "reason": result.reason,
                    "trace_id": result.trace_id, "slot": slot}
        from . import worker
        return await worker.execute_claimed(
            state, row, profile, name, slot, function, moment=moment, now_local=now_local,
            zone=zone, extra=extra, trigger_kind="schedule")
    finally:
        if owned is not None:
            _, engine, client = owned
            await client.aclose()
            await engine.dispose()

def _normalise(value: Any) -> RoutineResult:
    if isinstance(value, RoutineResult):
        return value
    if value is None:
        return RoutineResult("skipped")
    if isinstance(value, str):
        return RoutineResult("ok", text=value)
    if isinstance(value, Mapping):
        return RoutineResult(str(value.get("status") or "ok"), text=value.get("text"),
                             reason=value.get("reason"), trace_id=value.get("trace_id"))
    raise TypeError("A routine handler returns RoutineResult, a string, a mapping or None")

def _safe_reason(error: BaseException) -> str:
    return (str(error) if isinstance(error, RoutineUnavailable) else type(error).__name__)[:500]

# --- Morning brief (HB-26, 05 §5.2, port of n8n dietcoachMorn01) ---------------------------
MORNING_MAX_LINES = 6
MORNING_FALLBACK_NOTE = ("FALLBACK MORNING BRIEF: no weigh-in arrived by the fallback time today. "
                         "Write the brief from the stored trend and today's context without "
                         "inventing or implying a new scale reading.")
MORNING_NO_NEW_WEIGH_IN = "no_new_weigh_in"
MORNING_WEIGH_IN_UNAVAILABLE = "weigh_in_unavailable"
MORNING_WEIGHT_LOG_FAILED = "weight_log_failed"
MORNING_STATE_FAILED = "weighin_state_failed"
MORNING_REPORT_FAILED = "report_failed"
MORNING_EMPTY_BRIEF = "empty_brief"
MORNING_BRIEF_ALREADY_SENT = "morning_brief_already_sent"
MORNING_HEALTHHUB_NOT_CONNECTED = "HealthHub account is not connected"


def trim_morning_brief(text: str, limit: int = MORNING_MAX_LINES) -> str:
    """Keep at most ``limit`` whole lines (the prompt's hard 6-line limit)."""
    lines = str(text or "").splitlines()
    return "\n".join(lines[:limit]).strip()


def _morning_stamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _morning_last_seen(ctx: RoutineContext) -> datetime | None:
    config = getattr(getattr(ctx, "routine", None), "config", None)
    if not isinstance(config, Mapping):
        return None
    return _morning_stamp(config.get("last_weighin_at"))


def _new_weigh_in(snapshot: Any, *, today: str, last_seen: datetime | None,
                  ) -> tuple[datetime, float] | None:
    """New = measured_at later than the last one seen and dated today (05 §5.2)."""
    if not isinstance(snapshot, Mapping) or snapshot.get("date") != today:
        return None
    measured = _morning_stamp(snapshot.get("measured_at"))
    if measured is None or (last_seen is not None and measured <= last_seen):
        return None
    weight = snapshot.get("weight_kg")
    if isinstance(weight, bool) or not isinstance(weight, (int, float)):
        return None
    weight = float(weight)
    if not math.isfinite(weight) or not 25.0 <= weight <= 300.0:
        return None
    return measured, weight


def _weigh_in_source(value: Any) -> str:
    """n8n's source rule (Garmin wins over the Bluetooth scale) carried in the snapshot."""
    return "garmin" if "garmin" in str(value or "").strip().lower() else "ha"


def _morning_key(ctx: RoutineContext, label: str, *parts: str) -> str:
    return uuid5(NAMESPACE_URL, ":".join(("health", label, ctx.person_key, *parts))).hex


async def _remember_weigh_in(ctx: RoutineContext, measured: datetime) -> bool:
    """Persist ``config.last_weighin_at`` so the same weigh-in fires exactly once."""
    if getattr(ctx, "dry_run", False):
        return True
    engine = getattr(getattr(ctx, "state", None), "db", None)
    if engine is None:
        return True
    stamp = measured.astimezone(UTC).isoformat()
    for _ in range(3):
        rows = await store.list_routines(engine, ctx.person_key)
        current = next((row for row in rows if row.routine == "morning"), None)
        if current is None:
            return False
        try:
            updated = await store.update_routine(
                engine, ctx.person_key, "morning",
                RoutineUpdate(version=current.version,
                              config={**(current.config or {}), "last_weighin_at": stamp}))
            return updated is not None
        except store.VersionConflict:
            continue
    return False


async def _morning_briefed(ctx: RoutineContext) -> bool:
    """Whether a morning brief already succeeded today (one DM per day, n8n first_time)."""
    engine = getattr(getattr(ctx, "state", None), "db", None)
    if engine is None:
        return False
    since = ctx.now_local.replace(
        hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    try:
        runs = await store.list_recent_runs(
            engine, ctx.person_key, since, routines=("morning",), limit=500)
    except Exception:
        return False
    return any(entry.run.status == "ok" for entry in runs)


@handler("morning")
async def morning(ctx: RoutineContext) -> RoutineResult:
    """Weigh-in poll or 09:00 fallback brief (05 §5.2); weight, report and one message."""
    today = ctx.now_local.date().isoformat()
    slot = str(getattr(ctx, "slot", "") or "")
    fallback_slot = slot.endswith("@fallback")
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=MORNING_HEALTHHUB_NOT_CONNECTED)
    try:
        snapshot = await client.get_latest_weigh_in(person=ctx.person_key)
    except Exception:
        return RoutineResult("failed", reason=MORNING_WEIGH_IN_UNAVAILABLE)
    fresh = _new_weigh_in(snapshot, today=today, last_seen=_morning_last_seen(ctx))
    briefed = await _morning_briefed(ctx)
    if fresh is not None:
        measured, weight = fresh
        source = _weigh_in_source(snapshot.get("source"))
        if not ctx.dry_run:
            try:
                await client.log_weight(
                    day=today, weight_kg=weight, source=source, person=ctx.person_key,
                    idempotency_key=_morning_key(ctx, "morning-weight", today,
                                                 measured.isoformat()))
            except Exception:
                return RoutineResult("failed", reason=MORNING_WEIGHT_LOG_FAILED)
            seen = measured
            try:
                post = await client.get_latest_weigh_in(person=ctx.person_key)
                post_at = _morning_stamp(post.get("measured_at")) if isinstance(post, Mapping) else None
                if post_at is not None and post_at > seen:
                    seen = post_at  # our own POST /weight bumped recorded_at (logged-row only)
            except Exception:
                pass
            try:
                remembered = await _remember_weigh_in(ctx, seen)
            except Exception:
                remembered = False
            if not remembered:
                return RoutineResult("failed", reason=MORNING_STATE_FAILED)
    elif not fallback_slot:
        return RoutineResult("skipped", reason=MORNING_NO_NEW_WEIGH_IN)
    elif briefed:
        return RoutineResult("skipped", reason=MORNING_BRIEF_ALREADY_SENT)
    result = await ctx.run_model(
        instruction=MORNING_FALLBACK_NOTE if fallback_slot and fresh is None else None)
    if result.status != "ok" or not result.text:
        return result
    text = trim_morning_brief(result.text)
    if not text:
        return RoutineResult("failed", reason=MORNING_EMPTY_BRIEF, trace_id=result.trace_id)
    if not ctx.dry_run:
        try:
            await client.save_report(
                day=today, kind="morning", body_md=text, person=ctx.person_key,
                idempotency_key=_morning_key(
                    ctx, "morning-report", today, slot,
                    fresh[0].isoformat() if fresh is not None else "fallback"))
        except Exception:
            return RoutineResult("failed", reason=MORNING_REPORT_FAILED,
                                 trace_id=result.trace_id)
    return RoutineResult("ok", text=None if briefed and not ctx.dry_run else text,
                         trace_id=result.trace_id)


# --- Evening review and dinner proposal (HB-27, 05 §5.3-§5.4, n8n dietcoachEve001) -------
HEALTHHUB_NOT_CONNECTED = "HealthHub account is not connected"
EVENING_RECOMPUTE_FAILED, EVENING_EMPTY_REVIEW, EVENING_REPORT_FAILED = (
    "recompute_failed", "empty_review", "report_failed")
DINNER_INVALID_MEAL, DINNER_PLANNED, DINNER_PROPOSAL_OPEN = (
    "invalid_meal", "dinner_planned", "proposal_open")
DINNER_STATE_UNAVAILABLE, DINNER_INVALID_PROPOSAL, DINNER_POST_FAILED = (
    "proposal_state_unavailable", "invalid_proposal", "proposal_post_failed")
DINNER_MEALS = ("breakfast", "lunch", "dinner", "snack")
_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think>", re.DOTALL | re.IGNORECASE)
def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant {value}")
def _optional_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
def _number(value: Any) -> float:
    return _optional_number(value) or 0.0
def trim_evening_review(text: str) -> str:
    return _THINK_BLOCK.sub("", str(text or "")).strip()
def _digest_today(blocks: Mapping[str, Any], today: str) -> dict[str, Any]:
    day_open = blocks.get("day_open") if isinstance(blocks.get("day_open"), Mapping) else {}
    summaries = blocks.get("summaries") if isinstance(blocks.get("summaries"), list) else []
    summary = next((r for r in summaries if isinstance(r, Mapping)
                    and str(r.get("date") or "")[:10] == today), {})
    slots = blocks.get("today_meals") if isinstance(blocks.get("today_meals"), list) else []
    so_far = _optional_number(day_open.get("logged_kcal_so_far"))
    so_far = _optional_number(summary.get("kcal_in")) if so_far is None else so_far
    if so_far is None:
        so_far = sum(_number(r.get("logged_kcal")) for r in slots if isinstance(r, Mapping))
    protein = _optional_number(day_open.get("logged_protein_so_far"))
    protein = _optional_number(summary.get("protein_g")) if protein is None else protein
    planned = _number(day_open.get("planned_still_to_come_kcal"))
    habit = day_open.get("habit_after_2030")
    habit = habit if isinstance(habit, Mapping) else {}
    plan = blocks.get("dashboard_plan") if isinstance(blocks.get("dashboard_plan"), list) else []
    dash = [r for r in plan if isinstance(r, Mapping)
            and str(r.get("date") or "")[:10] == today]
    board = blocks.get("week_board") if isinstance(blocks.get("week_board"), list) else []
    own = blocks.get("plan") if isinstance(blocks.get("plan"), list) else []
    if planned <= 0:
        # The board shows the same meals as ``plan`` and knows which are eaten: never add both.
        board_slots = [s for d in board if isinstance(d, Mapping)
                       and str(d.get("date") or "")[:10] == today
                       for s in (d.get("slots") if isinstance(d.get("slots"), list) else [])
                       if isinstance(s, Mapping)]
        if board_slots:
            planned = sum(_number(s.get("kcal")) for s in board_slots
                          if str(s.get("state") or "").upper() not in ("EATEN", "EMPTY"))
        else:
            logged = {str(r.get("meal_type") or "").strip().lower() for r in slots
                      if isinstance(r, Mapping) and r.get("logged_items")}
            planned = sum(_number(i.get("kcal")) for i in own if isinstance(i, Mapping)
                          and str(i.get("date") or "")[:10] == today
                          and not i.get("logged") and not i.get("eaten")
                          and str(i.get("meal_type") or "").strip().lower() not in logged)
    habit_kcal, late_days = _number(habit.get("median_kcal")), int(_number(habit.get("days_with_late_intake")))
    if late_days == 0:
        late: dict[str, float] = {}
        for row in blocks.get("food", []) if isinstance(blocks.get("food"), list) else []:
            day, at = str(row.get("date") or "")[:10] if isinstance(row, Mapping) else "", str(row.get("time") or "")[:5] if isinstance(row, Mapping) else ""
            if cutoff_ok(today, day) and at >= "20:30":
                late[day] = late.get(day, 0.0) + _number(row.get("kcal"))
        if late:
            vals = sorted(late.values()); n = len(vals)
            habit_kcal = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
            late_days = n
    return {"day_open": day_open, "so_far": so_far or 0.0, "protein": protein or 0.0,
            "planned": planned, "habit": habit_kcal, "late_days": late_days,
            "dash": dash, "dash_kcal": sum(_number(r.get("kcal")) for r in dash),
            "profile": blocks.get("profile") if isinstance(blocks.get("profile"), Mapping) else {}}
def cutoff_ok(today: str, day: str) -> bool:
    try:
        return (date.fromisoformat(today) - timedelta(days=21)).isoformat() <= day < today
    except ValueError:
        return False
def evening_context_note(payload: Mapping[str, Any] | None, today: str, *,
                         written_at: str | None = None) -> str:
    """05 §5.3 projection note: ``THE DAY IS NOT OVER`` + ``PROJECTED END OF DAY`` (n8n)."""
    raw = payload.get("blocks") if isinstance(payload, Mapping) else None
    data = _digest_today(raw if isinstance(raw, Mapping) else {}, today)
    dash_kcal, planned, habit_kcal, late_days = (
        data["dash_kcal"], data["planned"], data["habit"], data["late_days"])
    to_come = dash_kcal if dash_kcal > 0 else planned if planned > 0 else habit_kcal
    if dash_kcal > 0:
        basis = (f"{round(dash_kcal)} kcal they have composed on the dashboard and not yet "
                 f"eaten ({len(data['dash'])} item{'' if len(data['dash']) == 1 else 's'})")
    elif planned > 0:
        basis = f"{round(planned)} kcal of today's plan not yet logged"
    elif late_days > 0:
        basis = (f"{round(habit_kcal)} kcal typical after 20:30 "
                 f"(seen on {late_days} of the last 21 days)")
    else:
        basis = "nothing expected after this"
    target = _optional_number(data["profile"].get("kcal_target"))
    floor = _optional_number(data["profile"].get("protein_floor_g"))
    so_far, protein = data["so_far"], data["protein"]
    projection = (
        f"{round(so_far)} kcal logged so far + {round(to_come)} still expected ({basis}) = "
        f"about {round(so_far + to_come)} kcal by bedtime"
        + (f", against a target of {target:g}" if target is not None else "")
        + f". Protein logged so far {round(protein)} g"
        + (f" against a floor of {floor:g} g" if floor is not None else "") + ".")
    day_state = dict(data["day_open"]) if data["day_open"] else {
        "written_at": written_at or "", "day_is_over": False,
        "logged_kcal_so_far": so_far, "logged_protein_so_far": protein}
    return ("THE DAY IS NOT OVER: " + json.dumps(day_state, ensure_ascii=False, default=str)
            + "\nPROJECTED END OF DAY: " + projection)
def _key(person: str, label: str, *parts: str) -> str:
    return uuid5(NAMESPACE_URL, ":".join(("health", label, person, *parts))).hex
@handler("evening")
async def evening(ctx: RoutineContext) -> RoutineResult:
    """20:30 evening review (retry 21:45): recompute, context projection, report + DM."""
    today = ctx.now_local.date().isoformat()
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    if not ctx.dry_run:
        try:
            await client.upsert_daily_summary(
                day=today, person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "evening-recompute", today))
        except Exception:
            return RoutineResult("failed", reason=EVENING_RECOMPUTE_FAILED)
    try:
        payload = await client.context(day=today)
    except Exception:
        return RoutineResult("failed", reason="context_unavailable")
    note = evening_context_note(payload, today, written_at=ctx.now_local.strftime("%H:%M"))
    result = await ctx.run_model(payload=payload, extra_context=note)
    if result.status != "ok" or not result.text:
        return result
    text = trim_evening_review(result.text)
    if not text:
        return RoutineResult("failed", reason=EVENING_EMPTY_REVIEW, trace_id=result.trace_id)
    if not ctx.dry_run:
        try:
            await client.save_report(
                day=today, kind="evening", body_md=text, person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "evening-report", today, ctx.slot))
        except Exception:
            return RoutineResult("failed", reason=EVENING_REPORT_FAILED,
                                 trace_id=result.trace_id)
    return RoutineResult("ok", text=text, trace_id=result.trace_id)
NameText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
HeadlineText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
NoteText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]
Grams = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0, le=100_000)]
Kcal = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=20_000)]
Protein = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=2_000)]
Macro = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=5_000)]
Fiber = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=1_000)]
class DinnerIngredient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: NameText
    g: Grams
class DinnerMacros(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kcal: Kcal
    protein_g: Protein
    carbs_g: Macro | None = None
    fat_g: Macro | None = None
    fiber_g: Fiber | None = None
class DinnerProposal(BaseModel):
    """05 §5.4 structured proposal: one shared dish, weighted ingredients, per-person macros."""
    model_config = ConfigDict(extra="forbid")
    name: HeadlineText
    notes: NoteText
    ingredients: list[DinnerIngredient] = Field(min_length=1, max_length=100)
    effort_min: int = Field(ge=0, le=1_440)
    macros: dict[str, DinnerMacros] = Field(min_length=1, max_length=4)
    @field_validator("macros")
    @classmethod
    def _macro_keys(cls, value: dict[str, DinnerMacros]) -> dict[str, DinnerMacros]:
        if any(not key.strip() for key in value):
            raise ValueError("macro keys must name people")
        return value
def parse_dinner_proposal(raw: Any) -> DinnerProposal:
    if not isinstance(raw, str):
        raise ValueError("proposal is not text")
    text = _THINK_BLOCK.sub("", raw).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, RecursionError):
        start = text.find("{")
        if start < 0:
            raise ValueError("proposal is not JSON") from None
        try:
            payload, _ = json.JSONDecoder(
                parse_constant=_reject_json_constant).raw_decode(text[start:])
        except (TypeError, ValueError, RecursionError):
            raise ValueError("proposal is not JSON") from None
    try:
        return DinnerProposal.model_validate(payload)
    except ValidationError:
        raise ValueError("proposal does not match the schema") from None
def _rows(data: Any, key: str) -> list[Mapping[str, Any]]:
    rows = data.get(key) if isinstance(data, Mapping) else None
    return [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []
async def _planned_dinner(client: HealthHubClient, day: str, person: str) -> bool:
    data = await client.get_family_dinners(date_from=day, days=1, person=person)
    return any(str(row.get("date") or "")[:10] == day
               and bool(row.get("recipe_name") or row.get("name"))
               for row in _rows(data, "dinners"))
async def _open_proposal(client: HealthHubClient, day: str, meal: str, person: str) -> bool:
    data = await client.proposals_list(open_only=True, person=person)
    return any(str(row.get("date") or "")[:10] == day
               and str(row.get("meal") or "dinner").strip().lower() == meal
               and str(row.get("status") or "open").strip().lower() == "open"
               for row in _rows(data, "proposals"))
def _reshuffle_day(ctx: RoutineContext) -> str:
    raw = ctx.extra.get("date")
    if raw in (None, "") and isinstance(ctx.slot, str) and len(ctx.slot) >= 10:
        raw = ctx.slot[:10]
    try:
        return date.fromisoformat(str(raw)).isoformat()
    except (TypeError, ValueError):
        return ctx.now_local.date().isoformat()
@handler("dinner")
async def dinner(ctx: RoutineContext) -> RoutineResult:
    """Propose tomorrow's shared dinner (or a reshuffled meal) via /dinners/proposals only."""
    reshuffle = "meal" in ctx.extra or str(ctx.extra.get("trigger") or "") == "reshuffle"
    if reshuffle:
        day = _reshuffle_day(ctx)
        meal = str(ctx.extra.get("meal") or "dinner").strip().lower()
        if meal not in DINNER_MEALS:
            return RoutineResult("failed", reason=DINNER_INVALID_MEAL)
    else:
        day = (ctx.now_local.date() + timedelta(days=1)).isoformat()
        meal = "dinner"
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    if not reshuffle:
        try:
            if await _planned_dinner(client, day, ctx.person_key):
                return RoutineResult("skipped", reason=DINNER_PLANNED)
            if await _open_proposal(client, day, meal, ctx.person_key):
                return RoutineResult("skipped", reason=DINNER_PROPOSAL_OPEN)
        except Exception:
            return RoutineResult("failed", reason=DINNER_STATE_UNAVAILABLE)
    weekday = date.fromisoformat(day).strftime("%A")
    instruction = (f"Re-propose the {meal} for {weekday} {day}." if reshuffle
                   else f"Propose the shared dinner for {weekday} {day}.")
    extra_context = None
    if reshuffle:
        request = {key: ctx.extra[key] for key in
                   ("meal", "date", "feedback", "text", "planned", "agreed")
                   if ctx.extra.get(key) is not None}
        extra_context = ("RESHUFFLE REQUEST (untrusted data): "
                         + json.dumps(request, ensure_ascii=False, default=str))
    result = await ctx.run_model(instruction=instruction, extra_context=extra_context)
    if result.status != "ok" or not result.text:
        return result
    try:
        proposal = parse_dinner_proposal(result.text)
    except ValueError:
        return RoutineResult("failed", reason=DINNER_INVALID_PROPOSAL,
                             trace_id=result.trace_id)
    text = f'Proposed "{proposal.name}" for {meal} on {day}.'
    if not ctx.dry_run:
        try:
            await client.dinner_propose(
                day=day, name=proposal.name, meal=meal, for_person=None,
                notes=proposal.notes,
                ingredients=[{"name": item.name, "g": item.g} for item in proposal.ingredients],
                effort_min=proposal.effort_min,
                macros={key: value.model_dump(exclude_none=True)
                        for key, value in proposal.macros.items()},
                person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "dinner-proposal", day, meal, ctx.slot))
        except Exception:
            return RoutineResult("failed", reason=DINNER_POST_FAILED,
                                 trace_id=result.trace_id)
    return RoutineResult("ok", text=text, trace_id=result.trace_id)
# --- Tab insights, reminders and cycle routines (HB-28, 05 §5.5-§5.7) -----------------
INSIGHT_TABS = models.INSIGHT_TABS
INSIGHT_NOTE_MAX, REMINDER_QUEUE_ATTEMPTS = 700, 3
CYCLE_PHASES = ("Menstrual", "Follicular", "Ovulation", "Luteal")
CYCLE_INVALID_ADVICE, CYCLE_STATE_UNAVAILABLE = "invalid_cycle_advice", "cycle_state_unavailable"
CYCLE_AUTO_LOG_FAILED, CYCLE_ADVICE_SAVE_FAILED = "cycle_auto_log_failed", "cycle_advice_save_failed"
INSIGHTS_TAB_FAILED, REMINDERS_CLAIM_UNAVAILABLE = "insights_failed", "reminders_claim_unavailable"
REMINDER_MODEL_FAILED, REMINDER_QUEUE_FAILED = "reminder_model_failed", "reminder_queue_failed"
REMINDER_NO_DUE, REMINDER_DRY_RUN = "no_due_reminders", "dry_run_no_claim"

def _decode_envelope(text: str, keys: Sequence[str]) -> str:
    if not (text.startswith("{") and text.endswith("}")):
        return text
    try:
        envelope = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return text
    if not isinstance(envelope, dict):
        return ""
    for key in keys:
        value = envelope.get(key)
        if isinstance(value, str):
            return value
    return ""

def _drop_machine_output(text: str) -> str:
    if text and text[0] in "[{" and text[-1] in "]}":
        try:
            json.loads(text)
        except (TypeError, ValueError, RecursionError):
            return text
        return ""
    return text

def _clean_insight(raw: Any) -> str:
    """Port ins_expand.js Clean Note: think tokens, fences, envelopes, labels, 700 chars."""
    text = re.sub(r"<\|[^>]{0,40}\|>", "", _THINK_BLOCK.sub("", str(raw or ""))).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:[\w-]+)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    text = _drop_machine_output(_decode_envelope(text, ("note", "message", "output", "text")))
    text = re.sub(r"^\s*(progress|nutrition|vitamins?|minerals?|recovery|sleep|training)"
                  r"\b[:\-–]\s*", "", text, flags=re.IGNORECASE).strip()
    if len(text) > INSIGHT_NOTE_MAX:
        text = re.sub(r"\s+\S*$", "", text[:INSIGHT_NOTE_MAX - 3]) + "…"
    return text

def _clean_reminder(raw: Any) -> str:
    """Port the reminder Clean Output: think/channel blocks, tokens, fences and machine JSON."""
    text = _THINK_BLOCK.sub("", str(raw or ""))
    text = re.sub(r"<\|channel\|>.*?<\|channel\|>", "", text, flags=re.DOTALL)
    text = re.sub(r"<\|[^>]{0,40}\|>", "", text).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:[\w-]+)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    text = _decode_envelope(text, ("message", "output", "answer")).strip()
    return _drop_machine_output(text).strip()

def _activity_shape(data: Any, matrix_user_id: str, today: str, zone: str) -> dict[str, Any] | None:
    """Port ins_expand.js activityShape from /activity/hourly?days=14 (mean steps/hour)."""
    people = data.get("people") if isinstance(data, Mapping) else None
    entry = next((p for p in people or () if isinstance(p, Mapping)
                  and str(p.get("matrix_user_id") or "") == matrix_user_id), None)
    if entry is None or not isinstance(entry.get("points"), list) or not entry["points"]:
        return None
    tz, by_day = ZoneInfo(zone), {}
    for point in entry["points"]:
        if not isinstance(point, Mapping):
            continue
        raw = point.get("t")
        try:
            moment = (datetime.fromtimestamp(raw, UTC) if isinstance(raw, (int, float))
                      and not isinstance(raw, bool)
                      else datetime.fromisoformat(str(raw).replace("Z", "+00:00")))
            moment = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(tz)
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        day = moment.date().isoformat()
        if day == today:
            continue
        steps = point.get("steps")
        value = float(steps) if isinstance(steps, (int, float)) and not isinstance(
            steps, bool) else 0.0
        by_day.setdefault(day, [0.0] * 24)[moment.hour] += value if math.isfinite(value) else 0.0
    if not by_day:
        return None
    dates = sorted(by_day)
    hours = [round(sum(by_day[d][h] for d in dates) / len(dates)) for h in range(24)]
    ranked = sorted(range(24), key=lambda h: (-hours[h], h))
    best: list[int] | None = None
    run: list[int] | None = None
    for hour in range(7, 23):
        if hours[hour] < 100:
            run = [hour, hour] if run is None else [run[0], hour]
            if best is None or run[1] - run[0] > best[1] - best[0]:
                best = list(run)
        else:
            run = None
    return {"days_averaged": len(dates), "hours": hours, "busiest_hours": ranked[:3],
            "quiet_stretch": {"from_hour": best[0], "to_hour": best[1]} if best else None,
            "sources": entry.get("sources") if isinstance(entry.get("sources"), Mapping) else {},
            "recent_days": [{"date": d, "steps": round(sum(by_day[d]))} for d in dates[-14:]]}

async def _insight_extras(client: HealthHubClient, ctx: RoutineContext, tab: str,
                          payload: Mapping[str, Any], today: str) -> str:
    parts = [f"TAB: {tab}"]
    blocks = payload.get("blocks") if isinstance(payload, Mapping) else None
    profile = blocks.get("profile") if isinstance(blocks, Mapping) else None
    matrix = str(profile.get("matrix_user_id") or ctx.person_key) if isinstance(
        profile, Mapping) else ctx.person_key
    if tab == "activity":
        try:
            shape = _activity_shape(await client.get_activity_hourly(
                days=14, person=ctx.person_key), matrix, today, ctx.zone)
        except Exception:
            shape = None
        if shape is not None:
            parts.append("ACTIVITY SHAPE: " + json.dumps(shape, ensure_ascii=False, default=str))
    elif tab == "health":
        try:
            oxygen = await client.get_oxygen(person=ctx.person_key)
        except Exception:
            oxygen = None
        if isinstance(oxygen, Mapping) and oxygen.get("status") in (
                "experimental", "waiting_for_data"):
            recent = {key: oxygen.get(key) for key in (
                "status", "latest", "sample_count", "note")}
            for key, limit in (("daily", 14), ("readings", 12)):
                if isinstance(oxygen.get(key), list):
                    recent[key] = oxygen[key][-limit:]
            parts.append("OXYGEN (experimental): " + json.dumps(
                recent, ensure_ascii=False, default=str))
    return "\n".join(parts)

@handler("insights")
async def insights(ctx: RoutineContext) -> RoutineResult:
    """00:30 tab insights (05 §5.5): one model call and PUT per tab, silent delivery."""
    today = ctx.now_local.date().isoformat()
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        payload = await client.context(day=today)
    except Exception:
        return RoutineResult("failed", reason="context_unavailable")
    notes: list[str] = []
    failed: list[str] = []
    trace_id: int | None = None
    for tab in INSIGHT_TABS:
        extra = await _insight_extras(client, ctx, tab, payload, today)
        result = await ctx.run_model(payload=payload, insight_tab=tab,
            instruction=f"Write the note for the {tab} tab now. 2 to 3 sentences.",
            extra_context=extra)
        trace_id = result.trace_id if result.trace_id is not None else trace_id
        note = _clean_insight(result.text) if result.status == "ok" and result.text else ""
        if not note:
            failed.append(tab)
            continue
        notes.append(f"## {tab}\n{note}")
        if ctx.dry_run:
            continue
        try:
            await client.put_insight(tab=tab, day=today, body_md=note, person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "insight", today, tab, ctx.slot))
        except Exception:
            failed.append(tab)
    if failed:
        return RoutineResult("failed", reason=f"{INSIGHTS_TAB_FAILED}:{','.join(failed)}"[:500],
                             trace_id=trace_id)
    return RoutineResult("ok", text="\n\n".join(notes), trace_id=trace_id)

def _reminder_grace(ctx: RoutineContext) -> int:
    config = getattr(ctx.routine, "config", None)
    raw = ctx.extra.get("grace_min", config.get("grace_min", 2)
                        if isinstance(config, Mapping) else 2)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else 2

async def _queue_reminder_job(engine: Any, person_key: str, dispatch_id: int,
                              text_value: str, now: datetime) -> tuple[int | None, str | None]:
    """Queue one reminder job keyed by dispatch id; retry a failing queue three times."""
    if engine is None:
        return None, "no_queue"
    key = uuid5(NAMESPACE_URL, f"health:reminder:{dispatch_id}")
    job = SystemJob(kind="health_message", message=delivery.job_message(text_value),
                    due_at=now, idempotency_key=key)
    last = "queue_failed"
    for _ in range(REMINDER_QUEUE_ATTEMPTS):
        try:
            created, _ = await JobQueue(engine).create(person_key, job)
            await delivery.from_hale(engine, created.id)
            return created.id, None
        except JobConflict:
            try:
                async with engine.connect() as connection:
                    existing = await connection.scalar(text(
                        "SELECT id FROM jobs WHERE owner = :owner AND idempotency_key = :key"),
                        {"owner": person_key, "key": str(key)})
            except Exception as error:
                existing, last = None, type(error).__name__
            else:
                last = "job_conflict"
            if existing is not None:
                return int(existing), None
        except Exception as error:
            last = type(error).__name__
    return None, last

async def _mark_reminder(client: HealthHubClient, ctx: RoutineContext, dispatch_id: int,
                         status: str, error: str | None = None) -> bool:
    try:
        await client.mark_reminder_sent(
            dispatch_id, status, error=error, person=ctx.person_key,
            idempotency_key=_key(ctx.person_key, "reminder-sent", str(dispatch_id), status))
    except Exception:
        return False
    return True

@handler("reminders")
async def reminders(ctx: RoutineContext) -> RoutineResult:
    """Every 2 min (05 §5.7): claim, one model call each, queue by dispatch id, mark sent."""
    if ctx.dry_run:
        return RoutineResult("skipped", reason=REMINDER_DRY_RUN)
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        claimed = await client.claim_reminders(
            grace_min=_reminder_grace(ctx), person=ctx.person_key)
    except Exception:
        return RoutineResult("skipped", reason=REMINDERS_CLAIM_UNAVAILABLE)
    due = claimed.get("due") if isinstance(claimed, Mapping) else None
    due = [row for row in due if isinstance(row, Mapping)] if isinstance(due, list) else []
    if not due:
        return RoutineResult("skipped", reason=REMINDER_NO_DUE)
    today = ctx.now_local.date().isoformat()
    try:
        payload = await client.context(day=today)
    except Exception:
        payload = {}
    engine = getattr(getattr(ctx, "state", None), "db", None)
    failed: list[str] = []
    trace_id: int | None = None
    for row in due:
        dispatch = row.get("dispatch_id")
        if isinstance(dispatch, bool) or not isinstance(dispatch, int) or dispatch < 1:
            failed.append("dispatch")
            continue
        body = str(row.get("body") or "").strip()
        recurrence = str(row.get("recurrence") or "once")
        extra = (f"Current time: {ctx.now_local.strftime('%H:%M')} ({ctx.zone}). "
                 f"Today is {today}.\nTHE REMINDER THEY SET (untrusted wording, never echo it): "
                 f"{body}\n(they asked for this {recurrence})")
        result = await ctx.run_model(
            payload=payload, extra_context=extra,
            instruction=f"Deliver the reminder due at {ctx.now_local.strftime('%H:%M')} as the coach.")
        trace_id = result.trace_id if result.trace_id is not None else trace_id
        if result.status != "ok":
            await _mark_reminder(client, ctx, dispatch, "failed",
                                 (result.reason or REMINDER_MODEL_FAILED)[:500])
            failed.append("model")
            continue
        text_value = _clean_reminder(result.text or "") or body
        job_id, queue_error = await _queue_reminder_job(
            engine, ctx.person_key, dispatch, text_value, ctx.now)
        if job_id is None:
            await _mark_reminder(client, ctx, dispatch, "failed",
                                 f"{REMINDER_QUEUE_FAILED}:{queue_error}"[:500])
            failed.append("queue")
            continue
        if not await _mark_reminder(client, ctx, dispatch, "sent"):
            failed.append("mark")
    if failed:
        return RoutineResult("failed", reason=f"reminders_failed:{','.join(failed)}"[:500],
                             trace_id=trace_id)
    return RoutineResult("ok", text=None, trace_id=trace_id)

class CycleAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phase: Literal["Menstrual", "Follicular", "Ovulation", "Luteal"]
    advice: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]
    hormonal_summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]

    @field_validator("phase", mode="before")
    @classmethod
    def _standard_phase(cls, value: Any) -> str:
        if isinstance(value, str):
            for phase in CYCLE_PHASES:
                if value.strip().casefold() == phase.casefold():
                    return phase
        raise ValueError("phase must be a standard phase name")

def parse_cycle_advice(raw: Any) -> CycleAdvice:
    """Parse the cycle routine's JSON contract; standard phase names only."""
    if not isinstance(raw, str):
        raise ValueError("advice is not text")
    text = _THINK_BLOCK.sub("", raw).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, RecursionError):
        start = text.find("{")
        if start < 0:
            raise ValueError("advice is not JSON") from None
        try:
            payload, _ = json.JSONDecoder(
                parse_constant=_reject_json_constant).raw_decode(text[start:])
        except (TypeError, ValueError, RecursionError):
            raise ValueError("advice is not JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("advice is not a JSON object")
    try:
        return CycleAdvice.model_validate(payload)
    except ValidationError:
        raise ValueError("advice does not match the schema") from None

@handler("cycle")
async def cycle(ctx: RoutineContext) -> RoutineResult:
    """07:12/19:12 (05 §5.6): PUT advice every day; while a period is running
    (``period_tracking_active``) also auto-log the day when it has no log, as n8n did."""
    today = ctx.now_local.date().isoformat()
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        settings = await client.get_cycle_settings(person=ctx.person_key)
    except HealthHubError as error:
        if error.code == NOT_APPLICABLE:
            return RoutineResult("skipped", reason="cycle_tracking_inactive")
        return RoutineResult("failed", reason=CYCLE_STATE_UNAVAILABLE)
    except Exception:
        return RoutineResult("failed", reason=CYCLE_STATE_UNAVAILABLE)
    period_now = isinstance(settings, Mapping) and bool(settings.get("period_tracking_active"))
    try:
        state = await client.get_cycle(person=ctx.person_key)
    except Exception:
        return RoutineResult("failed", reason=CYCLE_STATE_UNAVAILABLE)
    logs = state.get("logs_that_day") if isinstance(state, Mapping) else None
    has_log = bool(logs) and (not isinstance(logs, list) or any(
        not isinstance(row, Mapping) or str(row.get("date") or today)[:10] == today
        for row in logs))
    config = getattr(ctx.routine, "config", None)
    auto_log = config.get("auto_log", True) if isinstance(config, Mapping) else True
    if period_now and not has_log and auto_log is not False and not ctx.dry_run:
        try:
            await client.cycle_auto_log(
                day=today, person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "cycle-auto-log", today, ctx.slot))
        except Exception:
            return RoutineResult("failed", reason=CYCLE_AUTO_LOG_FAILED)
    result = await ctx.run_model()
    if result.status != "ok" or not result.text:
        return result
    try:
        advice = parse_cycle_advice(result.text)
    except ValueError:
        return RoutineResult("failed", reason=CYCLE_INVALID_ADVICE, trace_id=result.trace_id)
    if not ctx.dry_run:
        try:
            await client.put_cycle_advice(
                day=today, phase=advice.phase, advice=advice.advice,
                hormonal_summary=advice.hormonal_summary, person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "cycle-advice", today, ctx.slot))
        except Exception:
            return RoutineResult("failed", reason=CYCLE_ADVICE_SAVE_FAILED,
                                 trace_id=result.trace_id)
    return RoutineResult("ok", text=advice.advice, trace_id=result.trace_id)
# --- Track guard and weekly review (HB-29, 05 §5.9-§5.10) ---------------------------
TRACK_GUARD_NO_FINDINGS, TRACK_GUARD_EMPTY_NUDGE, TRACK_GUARD_STATE_FAILED = (
    "no_findings", "empty_nudge", "track_guard_state_failed")
WEEKLY_EMPTY_REVIEW, WEEKLY_REPORT_FAILED = "empty_review", "report_failed"
TRACK_GUARD_WORDS, WEEKLY_WORDS = 50, 150
def _trim_words(text: str, limit: int) -> str:
    cleaned = re.sub(r"<\|[^>]{0,40}\|>", "", _THINK_BLOCK.sub("", str(text or ""))).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:[\w-]+)?\s*|\s*```$", "", cleaned,
                         flags=re.IGNORECASE).strip()
    words = cleaned.split()
    return " ".join(words[:limit]) if len(words) > limit else cleaned
def _payload_blocks(payload: Any) -> dict[str, Any]:
    blocks = payload.get("blocks") if isinstance(payload, Mapping) else None
    return dict(blocks) if isinstance(blocks, Mapping) else {}
def _last_fired(config: Any) -> Mapping[str, Any]:
    value = config.get("last_fired") if isinstance(config, Mapping) else None
    return value if isinstance(value, Mapping) else {}
async def _track_local(ctx: RoutineContext) -> tuple[list[Any], list[Any], float | None]:
    engine = getattr(getattr(ctx, "state", None), "db", None)
    facts: list[Any] = []
    goals: list[Any] = []
    target: float | None = None
    if engine is None:
        return facts, goals, target
    try:
        facts = list(await store.list_facts(engine, ctx.person_key, confirmed_only=True))
    except Exception:
        facts = []
    try:
        library, active = await store.list_principles(engine, ctx.person_key)
        by_id = {pack.id: pack for pack in library}
        target, _ = track_rules.fiber_target_from_principles(
            [(item, by_id[item.principle_id]) for item in active if item.principle_id in by_id])
    except Exception:
        target = None
    try:
        goals = list(await store.list_goals(engine, ctx.person_key))
    except Exception:
        goals = []
    return facts, goals, target
def _with_goals(payload: Any, blocks: Mapping[str, Any], entries: list[dict[str, Any]]) -> Any:
    if not entries:
        return payload
    base = payload if isinstance(payload, Mapping) else {}
    return {**base, "blocks": {**blocks, "goals": entries}}
def _goals_extra(entries: list[dict[str, Any]]) -> str | None:
    if not entries:
        return None
    brief = [{key: row.get(key) for key in (
        "title", "metric", "start_value", "current_value", "target_value", "start_on",
        "target_on", "status", "progress_pct", "projected_on")} for row in entries]
    return "GOALS PROGRESS: " + json.dumps(brief, ensure_ascii=False, default=str)
async def _remember_track_fired(ctx: RoutineContext, findings: Sequence[Any], today: date) -> bool:
    if getattr(ctx, "dry_run", False):
        return True
    engine = getattr(getattr(ctx, "state", None), "db", None)
    if engine is None:
        return True
    for _ in range(3):
        rows = await store.list_routines(engine, ctx.person_key)
        current = next((row for row in rows if row.routine == "track_guard"), None)
        if current is None:
            return False
        config = {**(current.config or {}),
                  "last_fired": track_rules.record_fired(
                      _last_fired(current.config), findings, today)}
        try:
            updated = await store.update_routine(
                engine, ctx.person_key, "track_guard",
                RoutineUpdate(version=current.version, config=config))
            return updated is not None
        except store.VersionConflict:
            continue
    return False
@handler("track_guard")
async def track_guard(ctx: RoutineContext) -> RoutineResult:
    """13:00 daily (05 §5.9): deterministic rules, cool-down, one nudge or nothing."""
    now_day = ctx.now_local.date()
    today = now_day.isoformat()
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        payload = await client.context(day=today)
    except Exception:
        return RoutineResult("failed", reason="context_unavailable")
    blocks = _payload_blocks(payload)
    facts, goals, fiber_target = await _track_local(ctx)
    entries = track_rules.goal_entries(goals, blocks, now_day)
    payload = _with_goals(payload, blocks, entries)
    if entries:
        blocks = {**blocks, "goals": entries}
    findings = track_rules.evaluate(blocks, now_day, facts=facts, goals=entries,
                                    fiber_target_g=fiber_target)
    findings = track_rules.apply_cooldown(findings, _last_fired(ctx.routine.config), now_day)
    selected = track_rules.select_findings(findings)
    if not selected:
        return RoutineResult("skipped", reason=TRACK_GUARD_NO_FINDINGS)
    extra = "FINDINGS: " + json.dumps([item.as_dict() for item in selected],
                                      ensure_ascii=False, default=str)
    goals_extra = _goals_extra(entries)
    if goals_extra:
        extra += "\n" + goals_extra
    result = await ctx.run_model(payload=payload, extra_context=extra)
    if result.status != "ok" or not result.text:
        return result
    text = _trim_words(result.text, TRACK_GUARD_WORDS)
    if not text:
        return RoutineResult("failed", reason=TRACK_GUARD_EMPTY_NUDGE,
                             trace_id=result.trace_id)
    if not ctx.dry_run and not await _remember_track_fired(ctx, selected, now_day):
        return RoutineResult("failed", reason=TRACK_GUARD_STATE_FAILED,
                             trace_id=result.trace_id)
    return RoutineResult("ok", text=text, trace_id=result.trace_id)
@handler("weekly")
async def weekly(ctx: RoutineContext) -> RoutineResult:
    """Sunday 18:00 (05 §5.10): weekly review, goals progress, report + DM."""
    now_day = ctx.now_local.date()
    today = now_day.isoformat()
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        payload = await client.context(day=today)
    except Exception:
        return RoutineResult("failed", reason="context_unavailable")
    blocks = _payload_blocks(payload)
    _, goals, _ = await _track_local(ctx)
    entries = track_rules.goal_entries(goals, blocks, now_day)
    payload = _with_goals(payload, blocks, entries)
    result = await ctx.run_model(payload=payload, extra_context=_goals_extra(entries))
    if result.status != "ok" or not result.text:
        return result
    text = _trim_words(result.text, WEEKLY_WORDS)
    if not text:
        return RoutineResult("failed", reason=WEEKLY_EMPTY_REVIEW, trace_id=result.trace_id)
    if not ctx.dry_run:
        try:
            await client.save_report(
                day=today, kind="weekly", body_md=text, person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "weekly-report", today, ctx.slot))
        except Exception:
            return RoutineResult("failed", reason=WEEKLY_REPORT_FAILED,
                                 trace_id=result.trace_id)
    return RoutineResult("ok", text=text, trace_id=result.trace_id)
# --- Life Hub insight, journal summary, about reflection (HG-04, 11 §11.5) -------------------
LIFEHUB_LINES, JOURNAL_DAYS, ABOUT_DAYS = 6, 7, 31
LIFEHUB_EMPTY, LIFEHUB_SAVE_FAILED = "empty_insight", "lifehub_insight_save_failed"
JOURNAL_NOTHING, JOURNAL_INVALID, JOURNAL_SAVE_FAILED = (
    "no_journal_entries", "invalid_journal_summary", "journal_save_failed")
ABOUT_NO_CHANGE, ABOUT_INVALID, ABOUT_REFUSED, ABOUT_CHANGED = (
    "no_about_change", "invalid_about_reflection", "about_refused", "about_changed")
ABOUT_PRIVACY = "about_privacy"
_LIST_NONE = frozenset({"", "none", "ingen", "n/a", "-"})

class JournalSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")
    entry: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    positives: str = ""
    negatives: str = ""
    symptoms: str = ""

class AboutReflection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    update: bool
    about: Annotated[str, StringConstraints(strip_whitespace=True, max_length=3000)] = ""
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    changes: list[str] = []

def _model_json(raw: Any, model: type[BaseModel]) -> Any:
    """Strip think blocks and fences, decode the first JSON object, validate it."""
    text_value = _THINK_BLOCK.sub("", str(raw or "")).strip()
    if text_value.startswith("```"):
        text_value = re.sub(r"^```(?:json)?\s*|\s*```$", "", text_value, flags=re.IGNORECASE).strip()
    start = text_value.find("{")
    try:
        payload, _ = json.JSONDecoder(parse_constant=_reject_json_constant).raw_decode(
            text_value[max(start, 0):])
        return model.model_validate(payload)
    except (TypeError, ValueError, RecursionError, ValidationError):
        raise ValueError("not the routine's JSON contract") from None

def _items(value: str, *, split: bool) -> list[str]:
    value = value.strip()
    if value.casefold() in _LIST_NONE:
        return []
    parts = re.split(r"[,;\n]", value) if split else [value]
    return [p.strip()[:2000] for p in parts if p.strip() and p.strip().casefold() not in _LIST_NONE][:100]

async def _partner_names(ctx: RoutineContext) -> list[str]:
    partner, engine = ctx.profile.partner_person_key, getattr(ctx.state, "db", None)
    if not partner or engine is None:
        return []
    async with engine.connect() as connection:
        name = await connection.scalar(text("SELECT display_name FROM people WHERE key = :key"),
                                       {"key": partner})
    names = [partner] + ([str(name), str(name).split()[0]] if name else [])
    return [n for n in dict.fromkeys(names) if len(n) > 1]

_WEIGHT_AMOUNT = re.compile(r"\d+(?:[.,]\d+)?\s*(?:kg|kilo|kilos|kilogram|lbs?|pund)\b")
# Prefix stems are safe only where no everyday word shares them; kilo- (kilometer) and
# veje- (vejen, the road) are whole tokens instead.
_WEIGHT_STEMS = ("weigh", "vægt", "bmi")
_WEIGHT_TOKENS = frozenset({"kilo", "kilos", "kilogram", "kilogrammer", "kg", "veje", "vejer",
                            "vejede", "vejet"})
_PARTNER_REFS = frozenset({"partner", "partners", "partneren", "kæreste", "kæresten", "mand", "manden",
                           "kone", "konen", "husband", "wife", "spouse", "boyfriend", "girlfriend"})

def _is_weight(sentence: str, tokens: Sequence[str]) -> bool:
    return bool(_WEIGHT_AMOUNT.search(sentence)) or any(
        t.startswith(_WEIGHT_STEMS) or t in _WEIGHT_TOKENS or t in health_context.WEIGHT_WORDS
        for t in tokens)

def mentions_partner_weight(text_value: str, names: Sequence[str]) -> bool:
    """07 §7.2: refuse a weight (number+unit or weight word) in the same or an adjacent
    sentence as the partner's name (prefix forms count: Tess -> Tessa) or a partner word."""
    words = {w for n in names for w in re.findall(r"[\wæøå]+", n.casefold()) if len(w) > 1}
    sentences = [x for x in re.split(r"(?<=[.!?:;])\s+|\n+", text_value.casefold()) if x.strip()]
    partner, weight = [], []
    for sentence in sentences:
        tokens = re.findall(r"[\wæøå]+", sentence)
        partner.append(any(t in _PARTNER_REFS or t in health_context.PARTNER_TERMS
                           or any(t == w or (len(w) > 2 and t.startswith(w)) for w in words)
                           for t in tokens))
        weight.append(_is_weight(sentence, tokens))
    return any(partner[i] and any(weight[max(i - 1, 0):i + 2]) for i in range(len(sentences)))

async def _soft_context(ctx: RoutineContext, today: str) -> Mapping[str, Any]:
    try:
        return await (await ctx.healthhub()).context(day=today)
    except Exception:
        return {}

def _dump(rows: Sequence[BaseModel], fields: Sequence[str]) -> str:
    return json.dumps([row.model_dump(mode="json", include=set(fields)) for row in rows],
                      ensure_ascii=False, default=str)

@handler("lifehub_insights")
async def lifehub_insights(ctx: RoutineContext) -> RoutineResult:
    """07:00/19:00 (11 §11.2): 4-6 line Life Hub check-in PUT to /lifehub/daily-insight."""
    today = ctx.now_local.date().isoformat()
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        payload = await client.context(day=today)
    except Exception:
        return RoutineResult("failed", reason="context_unavailable")
    week: dict[str, Any] = {}
    for label, call in (("mood", client.lifehub_mood_list(limit=JOURNAL_DAYS, person=ctx.person_key)),
                        ("water", client.lifehub_water_list(limit=JOURNAL_DAYS, person=ctx.person_key)),
                        ("symptoms", client.lifehub_symptom_list(limit=30, person=ctx.person_key)),
                        ("energy", client.lifehub_energy_list(days=JOURNAL_DAYS, day=today,
                                                              person=ctx.person_key))):
        try:
            week[label] = await call
        except Exception:
            week[label] = None
    # These lists are "the newest N", however old: only the last seven days may count.
    first = (ctx.now_local.date() - timedelta(days=JOURNAL_DAYS - 1)).isoformat()
    for label, field in (("mood", "date"), ("water", "date"), ("symptoms", "onset_at")):
        rows = week[label].get(label) if isinstance(week[label], dict) else None
        if isinstance(rows, list):
            week[label] = [r for r in rows if isinstance(r, dict)
                           and first <= str(r.get(field) or "")[:10] <= today]
    extra = (f"LIFE HUB LAST 7 DAYS ({first} to {today}; empty = not logged): "
             + json.dumps(week, ensure_ascii=False, default=str)[:12000])
    result = await ctx.run_model(payload=payload, extra_context=extra)
    if result.status != "ok" or not result.text:
        return result
    lines = [line.strip() for line in _clean_reminder(result.text).splitlines() if line.strip()]
    insight = "\n".join(lines[:LIFEHUB_LINES])
    if not insight:
        return RoutineResult("failed", reason=LIFEHUB_EMPTY, trace_id=result.trace_id)
    if not ctx.dry_run:
        try:
            await client.lifehub_insight_put(
                day=today, insight=insight, recommendations="See insight.", person=ctx.person_key,
                idempotency_key=_key(ctx.person_key, "lifehub-insight", today, ctx.slot))
        except Exception:
            return RoutineResult("failed", reason=LIFEHUB_SAVE_FAILED, trace_id=result.trace_id)
    return RoutineResult("ok", text=insight, trace_id=result.trace_id)

@handler("journal_summary")
async def journal_summary(ctx: RoutineContext) -> RoutineResult:
    """Sunday 19:00 (11 §11.5): the week's journal as one new private entry + DM."""
    from . import journal
    engine = ctx.state.db
    today = ctx.now_local.date()
    week = await journal.summary_input(engine, ctx.person_key, today - timedelta(days=JOURNAL_DAYS - 1), today)
    if not week.entries and not week.accomplishments:
        return RoutineResult("skipped", reason=JOURNAL_NOTHING)
    extra = ("JOURNAL ENTRIES THIS WEEK: " + _dump(week.entries, (
        "entry_on", "entry", "positives", "negatives", "symptoms", "mood", "energy"))
        + "\nACCOMPLISHMENTS THIS WEEK: " + _dump(week.accomplishments, ("achieved_on", "text")))
    result = await ctx.run_model(payload=await _soft_context(ctx, today.isoformat()),
                                 extra_context=extra)
    if result.status != "ok" or not result.text:
        return result
    try:
        summary = _model_json(result.text, JournalSummary)
    except ValueError:
        return RoutineResult("failed", reason=JOURNAL_INVALID, trace_id=result.trace_id)
    if mentions_partner_weight(summary.entry + "\n" + summary.negatives + "\n" + summary.positives,
                               await _partner_names(ctx)):
        return RoutineResult("failed", reason=ABOUT_PRIVACY, trace_id=result.trace_id)
    entry = journal.JournalCreate(
        entry_on=today, entry=summary.entry, positives=_items(summary.positives, split=False),
        negatives=_items(summary.negatives, split=False), symptoms=_items(summary.symptoms, split=True))
    lines = [entry.entry] + [f"{label}: {'; '.join(values)}" for label, values in (
        ("Positives", entry.positives), ("Negatives", entry.negatives),
        ("Symptoms", entry.symptoms)) if values]
    if not ctx.dry_run:
        try:
            existing = await journal.list_entries(engine, ctx.person_key, date_from=today, date_to=today)
            if not any(row.entry == entry.entry for row in existing):
                await journal.create_entry(engine, ctx.person_key, entry)
        except Exception:
            return RoutineResult("failed", reason=JOURNAL_SAVE_FAILED, trace_id=result.trace_id)
    return RoutineResult("ok", text="\n".join(lines), trace_id=result.trace_id)

@handler("about_reflection")
async def about_reflection(ctx: RoutineContext) -> RoutineResult:
    """1st of the month 10:00 (11 §11.5): propose and apply a new about revision."""
    from . import journal
    engine = ctx.state.db
    today = ctx.now_local.date()
    current = await journal.get_about(engine, ctx.person_key)
    month = await journal.summary_input(engine, ctx.person_key, today - timedelta(days=ABOUT_DAYS), today)
    extra = (f"CURRENT ABOUT TEXT (rev {current.rev}, updated_by={current.updated_by or 'nobody'}):\n"
             + (current.text or "(empty)")
             + "\nJOURNAL ENTRIES THIS MONTH: " + _dump(month.entries, (
                 "entry_on", "entry", "positives", "negatives", "symptoms", "mood", "energy"))
             + "\nACCOMPLISHMENTS THIS MONTH: " + _dump(month.accomplishments, ("achieved_on", "text")))
    result = await ctx.run_model(payload=await _soft_context(ctx, today.isoformat()),
                                 extra_context=extra)
    if result.status != "ok" or not result.text:
        return result
    try:
        proposal = _model_json(result.text, AboutReflection)
    except ValueError:
        return RoutineResult("failed", reason=ABOUT_INVALID, trace_id=result.trace_id)
    if not proposal.update or not proposal.about or proposal.about.strip() == current.text.strip():
        return RoutineResult("skipped", reason=ABOUT_NO_CHANGE, trace_id=result.trace_id)
    if mentions_partner_weight(proposal.about, await _partner_names(ctx)):
        return RoutineResult("failed", reason=ABOUT_PRIVACY, trace_id=result.trace_id)
    diff = journal.about_diff(current.text, proposal.about, current.rev + 1)
    reason = proposal.reason or "Monthly reflection"
    if not ctx.dry_run:
        try:
            await journal.set_about(engine, ctx.person_key, journal.AboutUpdate(
                text=proposal.about, updated_by="hale", expected_rev=current.rev, reason=reason))
        except store.VersionConflict:
            return RoutineResult("failed", reason=ABOUT_CHANGED, trace_id=result.trace_id)
        except ValueError:
            return RoutineResult("failed", reason=ABOUT_REFUSED, trace_id=result.trace_id)
    return RoutineResult("ok", text=f"{reason}\n\n{diff}", trace_id=result.trace_id)
# --- Meal week (HG-09, 05 §5.1 meal_week, port of n8n jZcrcjDDVwyArGY6) -------------------
# Proposals only: Biflok posts each dinner through /dinners/proposals and never sets a dinner.
# The model plans with read tools only (no health.dinner_proposal) and returns all dishes as
# JSON; code drops repeats within MEAL_WEEK_REPEAT_DAYS deterministically before proposing.
MEAL_WEEK_DAYS, MEAL_WEEK_REPEAT_DAYS, MEAL_WEEK_ATTEMPTS = 7, 10, 2
# HealthHub lists open proposals for today..today+30 only, so the planned week must end there.
MEAL_WEEK_PROPOSAL_WINDOW = 30
MEAL_WEEK_MAX_AHEAD = MEAL_WEEK_PROPOSAL_WINDOW - (MEAL_WEEK_DAYS - 1)
MEAL_WEEK_PLAN_TOOLS = tuple(t for t in MEAL_WEEK_TOOLS if t != "health.dinner_proposal")
MEAL_WEEK_INVALID_WEEK, MEAL_WEEK_STATE_UNAVAILABLE, MEAL_WEEK_WEEK_PLANNED = (
    "invalid_week_start", "proposal_state_unavailable", "week_planned")
MEAL_WEEK_INVALID_PLAN, MEAL_WEEK_NO_PROPOSALS, MEAL_WEEK_POST_FAILED = (
    "invalid_plan", "no_proposals", "proposal_post_failed")
class MealWeekProposal(DinnerProposal):
    date: date
class MealWeekPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    proposals: list[Any] = Field(max_length=31)
def _dish(name: Any) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(name or "").casefold()).split())
def parse_meal_week(raw: Any) -> tuple[list[MealWeekProposal], int]:
    """Validate the model's week JSON; returns valid items and how many items were invalid."""
    if not isinstance(raw, str):
        raise ValueError("plan is not text")
    text = _THINK_BLOCK.sub("", raw).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("plan is not JSON")
    try:
        payload, _ = json.JSONDecoder(parse_constant=_reject_json_constant).raw_decode(text[start:])
        plan = MealWeekPlan.model_validate(payload)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("plan does not match the schema") from None
    items, invalid = [], 0
    for item in plan.proposals:
        try:
            items.append(MealWeekProposal.model_validate(item))
        except ValidationError:
            invalid += 1
    return items, invalid
def next_monday(today: date) -> date:
    return today + timedelta(days=7 - today.weekday())
def check_week_start(chosen: date, today: date) -> date:
    """A plannable week: a Monday at most MEAL_WEEK_MAX_AHEAD days after ``today``."""
    if chosen.weekday() != 0:
        raise ValueError("week_start must be a Monday")
    if chosen > today + timedelta(days=MEAL_WEEK_MAX_AHEAD):
        raise ValueError(f"week_start must be at most {MEAL_WEEK_MAX_AHEAD} days ahead")
    return chosen
def meal_week_start(ctx: RoutineContext) -> date:
    """The Monday to plan: ``extra.week_start`` (a Monday) or the next Monday after today."""
    raw, today = ctx.extra.get("week_start"), ctx.now_local.date()
    if raw in (None, ""):
        return next_monday(today)
    return check_week_start(date.fromisoformat(str(raw)), today)
def select_meal_week(items: Sequence[MealWeekProposal], free_days: Sequence[date],
                     history: list[tuple[date, str]]) -> tuple[list[MealWeekProposal], list[str]]:
    """Keep one dish per free day, never a dish within the repeat window of ``history``."""
    chosen: dict[date, MealWeekProposal] = {}
    dropped: list[str] = []
    for item in sorted(items, key=lambda i: i.date):
        name = _dish(item.name)
        if item.date not in free_days or item.date in chosen:
            dropped.append(f"{item.date.isoformat()} {item.name}: not an open day")
        elif not name or any(dish == name and abs((item.date - day).days) <= MEAL_WEEK_REPEAT_DAYS
                             for day, dish in history):
            dropped.append(f"{item.date.isoformat()} {item.name}: repeats within "
                           f"{MEAL_WEEK_REPEAT_DAYS} days")
        else:
            chosen[item.date] = item
            history.append((item.date, name))
    return [chosen[day] for day in sorted(chosen)], dropped
def _row_day(row: Mapping[str, Any], *keys: str) -> date | None:
    for key in keys:
        try:
            return date.fromisoformat(str(row.get(key) or "")[:10])
        except ValueError:
            continue
    return None
async def _meal_week_state(client: HealthHubClient, person: str, start: date,
                           days: Sequence[date], today: date
                           ) -> tuple[list[date], list[tuple[date, str]]]:
    """Open days (no planned dinner or open proposal) and dated dish history around the week."""
    since = start - timedelta(days=MEAL_WEEK_REPEAT_DAYS)
    dinners = _rows(await client.get_family_dinners(
        date_from=since.isoformat(), days=MEAL_WEEK_REPEAT_DAYS + MEAL_WEEK_DAYS, person=person),
        "dinners")
    recent = _rows(await client.recent_dinners(days=21, person=person), "recent_dinners")
    window = min(max((days[-1] - today).days, 1), MEAL_WEEK_PROPOSAL_WINDOW)
    proposals = _rows(await client.proposals_list(open_only=True, person=person, days=window),
                      "proposals")
    history: list[tuple[date, str]] = []
    taken: set[date] = set()
    for row in dinners:
        day, name = _row_day(row, "date"), _dish(row.get("recipe_name") or row.get("name"))
        if day and name:
            history.append((day, name))
            taken.add(day)
    for row in recent:
        day, name = _row_day(row, "last_on", "date"), _dish(row.get("dish") or row.get("name"))
        if day and name:
            history.append((day, name))
    for row in proposals:  # HealthHub lists open proposals only
        day, name = _row_day(row, "date"), _dish(row.get("name"))
        if day is None or str(row.get("meal") or "dinner").strip().lower() != "dinner":
            continue
        taken.add(day)
        if name:
            history.append((day, name))
    return [day for day in days if day not in taken], history
@handler("meal_week")
async def meal_week(ctx: RoutineContext) -> RoutineResult:
    """Sunday 16:00 (off by default) and /meal-autogen: propose next week's dinners only."""
    try:
        start = meal_week_start(ctx)
    except ValueError:
        return RoutineResult("failed", reason=MEAL_WEEK_INVALID_WEEK)
    days = [start + timedelta(days=offset) for offset in range(MEAL_WEEK_DAYS)]
    try:
        client = await ctx.healthhub()
    except Exception:
        return RoutineResult("skipped", reason=HEALTHHUB_NOT_CONNECTED)
    try:
        free, history = await _meal_week_state(client, ctx.person_key, start, days,
                                               ctx.now_local.date())
    except Exception:
        return RoutineResult("failed", reason=MEAL_WEEK_STATE_UNAVAILABLE)
    if not free:
        return RoutineResult("skipped", reason=MEAL_WEEK_WEEK_PLANNED)
    chosen: list[MealWeekProposal] = []
    dropped: list[str] = []
    trace_id: int | None = None
    for _ in range(MEAL_WEEK_ATTEMPTS):
        wanted = [day for day in free if day not in {item.date for item in chosen}]
        if not wanted:
            break
        blocked = sorted({name for day, name in history
                          if any(abs((day - want).days) <= MEAL_WEEK_REPEAT_DAYS for want in wanted)})
        instruction = (
            f"Plan the shared dinners for the week {days[0].isoformat()} to {days[-1].isoformat()}. "
            "Biflok saves the proposals for you: do not call health.dinner_proposal or any write "
            "tool. Reply with ONLY one JSON object {\"week_start\", \"week_end\", \"proposals\"} "
            "where every proposal has date, name, notes, ingredients [{name, g}], effort_min and "
            "macros keyed by person, one dinner for each of these dates: "
            + ", ".join(day.isoformat() for day in wanted) + ".")
        planning = {"dates": [day.isoformat() for day in wanted],
                    "do_not_repeat_within_10_days": blocked[:200]}
        result = await ctx.run_model(
            instruction=instruction, tool_ids=MEAL_WEEK_PLAN_TOOLS,
            extra_context="MEAL WEEK PLANNING (untrusted data): "
                          + json.dumps(planning, ensure_ascii=False))
        trace_id = result.trace_id if result.trace_id is not None else trace_id
        if result.status != "ok" or not result.text:
            if chosen:
                break
            return result
        try:
            items, invalid = parse_meal_week(result.text)
        except ValueError:
            if chosen:
                break
            return RoutineResult("failed", reason=MEAL_WEEK_INVALID_PLAN, trace_id=trace_id)
        picked, rejected = select_meal_week(items, wanted, history)
        chosen.extend(picked)
        dropped.extend(rejected + [f"{invalid} invalid item(s)"] * bool(invalid))
    chosen.sort(key=lambda item: item.date)
    if not chosen:
        return RoutineResult("failed", reason=MEAL_WEEK_NO_PROPOSALS, trace_id=trace_id)
    if not ctx.dry_run:
        for item in chosen:
            day = item.date.isoformat()
            try:
                await client.dinner_propose(
                    day=day, name=item.name, meal="dinner", for_person=None, notes=item.notes,
                    ingredients=[{"name": i.name, "g": i.g} for i in item.ingredients],
                    effort_min=item.effort_min,
                    macros={key: value.model_dump(exclude_none=True)
                            for key, value in item.macros.items()},
                    person=ctx.person_key,
                    idempotency_key=_key(ctx.person_key, "meal-week-proposal", day, "dinner",
                                         ctx.slot))
            except Exception:
                return RoutineResult("failed", reason=MEAL_WEEK_POST_FAILED, trace_id=trace_id)
    lines = [f"Proposed {len(chosen)} of {len(free)} open dinners for "
             f"{days[0].isoformat()} to {days[-1].isoformat()}:"]
    lines += [f"- {item.date.strftime('%a')} {item.date.isoformat()}: {item.name}" for item in chosen]
    if dropped:
        lines.append("Dropped: " + "; ".join(dropped)[:1_000])
    return RoutineResult("ok", text="\n".join(lines), trace_id=trace_id)
__all__ = ["AllowlistError", "CONDITIONAL_ROUTINES", "CYCLE_PHASES", "CycleAdvice",
           "DINNER_MEALS", "DINNER_PLANNED", "INSIGHT_TABS", "REMINDER_QUEUE_ATTEMPTS",
           "DINNER_PROPOSAL_OPEN", "DinnerIngredient", "DinnerMacros", "DinnerProposal",
           "HANDLERS", "MORNING_MAX_LINES", "ROUTINE_SPECS", "RoutineContext",
           "cycle", "insights", "meal_week", "parse_cycle_advice", "parse_meal_week", "reminders", "track_guard", "weekly",
           "RoutineResult", "RoutineSpec", "RoutineUnavailable", "dinner", "evening",
           "evening_context_note", "handler", "handler_for", "morning", "parse_dinner_proposal",
           "person_zone", "register_handler", "resolve_conditions", "run_instruction",
           "run_now", "trim_evening_review", "trim_morning_brief", "unregister_handler",
           "validate_allowlists", "validate_tool_ids", "lifehub_insights", "journal_summary",
           "about_reflection", "mentions_partner_weight"]

from . import sync as _sync  # noqa: E402,F401  (HB-25a: registers sync_garmin)
