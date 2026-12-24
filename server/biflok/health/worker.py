"""Health routine worker (HB-21, 05 §5.1): due slots, delivery, pause, purge, dry-run.

The loop is started by ``jobs.run_worker`` next to the mail-triage loop. Each 30-second
tick ensures a profile for every person with a HealthHub account (with resolved 05 §5.1
conditions, deviation #11), disables conditional routines whose condition is a known False
via ``update_routine`` (an unknown one, such as in an outage, changes nothing), then asks each enabled routine of each
connected, enabled profile whether it is due in the person's timezone (``people.timezone``,
falling back to the HealthHub profile timezone). A due slot is claimed through
:func:`biflok.health.store.claim_slot` (unique ``(routine_id, slot)``; stale running rows are
reclaimed by the store); each person has its own ``asyncio.Lock`` and every routine runs in
its own try/except, so one failing person or routine never blocks another.

Unimplemented routines (no handler in :data:`routines.HANDLERS`) are claimed and recorded
``skipped`` without calling the model or ``context.build_context``; later tickets register
handlers. Success stores the full text in ``health_routine_runs.message_md``; ``delivery``
selects ``notify`` (one ``health_message`` job via :func:`delivery.queue_message`), ``inbox``
(no job; shown in Activity and the phone feed, which reads the routine's *current* delivery)
or ``silent``. Three consecutive failures pause the routine (``enabled=false``, ``last_error``
kept) and queue one ``health_message`` alert ``"Hale paused <routine>: <reason>"``.
``record_routine_result`` clears ``last_error`` on ``skipped`` while keeping the streak; HB-21
follows the store and pins that behaviour in tests.

``BIFLOK_HEALTH_DISABLED=true`` exits the loop immediately; ``BIFLOK_HEALTH_DRY_RUN=true``
runs due handlers with ``dry_run=True`` and writes no health rows, jobs or HealthHub writes
(no slot claim, status, delivery, ensure_profile or purge). The Hive runner may still save
its ordinary Biflok turn trace for a dry-run model call; no health-state write occurs. Only
ids, routine names and exception class names are logged.

Each normal tick also indexes up to three oldest ``pending`` health documents through
``knowledge.index_document`` using the encoder resolved from ``state.health_encoder`` (the
job process sets it to ``EpisodeLoop.embedding``; tests inject an encoder, a loader or None).
Without an encoder every pending document stays ``pending`` with
``error='embedding model unavailable'``; a failure on one document never stops the others.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import text

from ..env_aliases import resolve_setting
from ..jobs import JobConflict, JobQueue, SystemJob
from . import delivery, knowledge, routines, store
from .models import HealthProfile, HealthRoutine, RoutineUpdate

LOGGER = logging.getLogger(__name__)
TICK_SECONDS = 30
PURGE_EVERY = timedelta(hours=24)
DISABLED_SETTING = "HEALTH_DISABLED"
DRY_RUN_SETTING = "HEALTH_DRY_RUN"
DOCUMENT_BATCH = 3
ENCODER_UNAVAILABLE = "embedding model unavailable"


def disabled(environ: Any = None) -> bool:
    source = os.environ if environ is None else environ
    return str(resolve_setting(source, DISABLED_SETTING, "") or "").strip().casefold() == "true"


def dry_run_enabled(environ: Any = None) -> bool:
    source = os.environ if environ is None else environ
    return str(resolve_setting(source, DRY_RUN_SETTING, "") or "").strip().casefold() == "true"


class _Locks:
    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def get(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock


def _with_state(state: Any, engine: Any) -> Any:
    if state is not None and getattr(state, "db", None) is not None:
        return state
    if state is None:
        return SimpleNamespace(db=engine)
    try:
        state.db = engine
        return state
    except AttributeError:
        fallback = SimpleNamespace(db=engine)
        if hasattr(state, "health_encoder"):
            fallback.health_encoder = state.health_encoder
        return fallback


async def healthhub_people(engine: Any) -> list[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT DISTINCT p.key FROM people p
            JOIN person_accounts a ON a.person_key = p.key
            WHERE p.enabled AND a.enabled AND a.kind = 'healthhub'
            ORDER BY p.key
        """))
        return [str(row[0]) for row in rows]


async def open_conditions(engine: Any, person_key: str) -> set[str]:
    """The conditional routines whose condition still decides something.

    That is a routine without a row yet (the condition is its default) or an enabled one
    (a False condition disables it). A disabled routine is never enabled from here.
    """
    disabled_rows = {row.routine for row in await store.list_routines(engine, person_key)
                     if not row.enabled}
    return set(routines.CONDITIONAL_ROUTINES) - disabled_rows


async def reconcile_conditions(
    engine: Any, person_key: str, conditions: dict[str, bool | None],
) -> None:
    """Disable an enabled conditional routine whose condition is a known False.

    Nothing re-enables it afterwards, so an unknown condition (an outage) changes nothing.
    """
    for row in await store.list_routines(engine, person_key):
        if row.routine not in routines.CONDITIONAL_ROUTINES or not row.enabled:
            continue
        if conditions.get(row.routine) is not False:
            continue
        try:
            await store.update_routine(engine, person_key, row.routine,
                                       RoutineUpdate(version=row.version, enabled=False))
        except (store.VersionConflict, ValueError):
            LOGGER.info("Health routine %s condition reconciliation skipped a changed row",
                        row.routine)


def _safe_reason(error: BaseException) -> str:
    if isinstance(error, routines.RoutineUnavailable):
        return str(error)[:500]
    return type(error).__name__[:500]


async def _document_encoder(state: Any) -> Any:
    """Resolve ``state.health_encoder``: a direct encoder or a sync/async loader."""
    candidate = getattr(state, "health_encoder", None)
    if candidate is None or hasattr(candidate, "embed"):
        return candidate
    if not callable(candidate):
        return None
    try:
        resolved = candidate()
        if hasattr(resolved, "__await__"):
            resolved = await resolved
        return resolved
    except Exception as error:
        LOGGER.warning("Health document encoder unavailable (%s)", type(error).__name__)
        return None


async def index_pending_documents(state: Any) -> int:
    """Index the oldest pending documents (HB-23c); returns how many became indexed."""
    engine = state.db
    documents = await store.pending_documents(engine, DOCUMENT_BATCH)
    if not documents:
        return 0
    encoder = await _document_encoder(state)
    if encoder is None:
        try:
            pending = await store.pending_documents(engine, None)
        except Exception as error:
            LOGGER.warning("Health pending documents could not be listed (%s)",
                           type(error).__name__)
            pending = documents
        for document in pending:
            try:
                await store.set_document_status(
                    engine, document.id, "pending", error=ENCODER_UNAVAILABLE)
            except Exception as error:
                LOGGER.warning("Health document %s status update failed (%s)",
                               document.id, type(error).__name__)
        return 0
    indexed = 0
    for document in documents:
        try:
            status = await knowledge.index_document(engine, encoder, document)
            indexed += status == "indexed"
        except Exception as error:
            LOGGER.warning("Health document %s indexing failed (%s)",
                           document.id, type(error).__name__)
    return indexed


async def _today_runs(engine: Any, person_key: str, zone: str, now_local: datetime) -> list[Any]:
    entries: list[Any] = []
    cursor: str | None = None
    day_start = datetime.combine(now_local.date(), time.min,
                                 tzinfo=ZoneInfo(zone)).astimezone(UTC)
    for _ in range(50):
        page, cursor = await store.list_activity(engine, person_key, cursor=cursor, limit=100)
        entries.extend(page)
        if len(page) < 100 or cursor is None:
            break
        last = page[-1].run.started_at
        if last is not None and last.astimezone(ZoneInfo(zone)) < day_start:
            break
    return entries


async def _queue_pause_alert(engine: Any, person_key: str, routine: HealthRoutine,
                             reason: str | None, slot: str, now: datetime) -> int | None:
    text_value = f"Hale paused {routine.routine}: {reason or 'repeated failure'}"[:1000]
    key = uuid5(NAMESPACE_URL, f"health:paused:{routine.id}:{slot}")
    job = SystemJob(kind="health_message", message=text_value, due_at=now,
                    idempotency_key=key)
    try:
        created, _ = await JobQueue(engine).create(person_key, job)
        return created.id
    except JobConflict:
        return None


async def _maybe_pause(state: Any, row: HealthRoutine, reason: str | None, slot: str,
                       now: datetime) -> bool:
    engine = state.db
    rows = await store.list_routines(engine, row.person_key)
    current = next((item for item in rows if item.id == row.id), None)
    if current is None or current.failures < 3 or not current.enabled:
        return False
    paused = False
    try:
        updated = await store.update_routine(
            engine, row.person_key, row.routine,
            RoutineUpdate(version=current.version, enabled=False))
        paused = updated is not None
    except (store.VersionConflict, ValueError):
        rows = await store.list_routines(engine, row.person_key)
        current = next((item for item in rows if item.id == row.id), None)
        paused = bool(current and current.failures >= 3 and not current.enabled)
    if paused:
        try:
            await _queue_pause_alert(engine, row.person_key, row, reason, slot, now)
        except Exception as error:
            LOGGER.warning("Health pause alert could not be queued (%s)", type(error).__name__)
    return paused


async def execute_claimed(state: Any, row: HealthRoutine, profile: HealthProfile, name: str,
                          slot: str, function: routines.Handler | None, *,
                          moment: datetime, now_local: datetime, zone: str,
                          extra: dict[str, Any] | None = None,
                          trigger_kind: str = "schedule") -> dict[str, Any]:
    """Claim and execute one routine slot (shared by the tick and run_now)."""
    engine = state.db
    run_id = await store.claim_slot(engine, row.id, slot, now=moment)
    if run_id is None:
        return {"run_id": None, "status": "claimed", "slot": slot}
    ctx = routines.RoutineContext(
        state=state, person_key=row.person_key, profile=profile, routine=row, slot=slot,
        now=moment, now_local=now_local, zone=zone, extra=extra, dry_run=False,
        trigger_kind=trigger_kind, bee=getattr(state, "health_bee", None))
    try:
        if function is None:
            result = routines.RoutineResult("skipped", reason="routine not implemented")
        else:
            try:
                result = routines._normalise(await function(ctx))
            except Exception as error:
                LOGGER.warning("Health routine %s failed (%s)", name, type(error).__name__)
                result = routines.RoutineResult("failed", reason=_safe_reason(error))
    finally:
        await ctx.close()
    status = result.status if result.status in ("ok", "skipped", "failed") else "failed"
    reason = result.reason if status != "ok" else None
    message_md = result.text if status == "ok" and result.text else None
    job_id: int | None = None
    if status == "ok" and message_md and row.routine == "dinner":
        try:
            job_id = await delivery.deliver_dinner_line(
                engine, row.person_key, row.id, slot, message_md,
                day=now_local.date().isoformat(), now=moment)
        except Exception as error:
            LOGGER.warning("Health routine %s delivery failed (%s)", name, type(error).__name__)
            status, reason, message_md = "failed", "delivery_failed", None
    elif status == "ok" and message_md and row.delivery == "notify":
        try:
            job_id = await delivery.queue_message(
                engine, row.person_key, row.id, slot, message_md, now=moment)
        except Exception as error:
            LOGGER.warning("Health routine %s delivery failed (%s)", name, type(error).__name__)
            status, reason, message_md = "failed", "delivery_failed", None
    await store.finish_run(engine, run_id, status, reason=reason, trace_id=result.trace_id,
                           message_md=message_md, job_id=job_id, now=moment)
    await store.record_routine_result(engine, row.id, status,
                                      error=reason if status == "failed" else None, now=moment)
    paused = False
    if status == "failed":
        paused = await _maybe_pause(state, row, reason, slot, moment)
    return {"run_id": run_id, "status": status, "message_md": message_md,
            "reason": reason, "trace_id": result.trace_id, "job_id": job_id,
            "slot": slot, "paused": paused}


async def _dry_tick(state: Any, profile: HealthProfile, now_local: datetime, zone: str,
                    runs: list[Any]) -> int:
    engine = state.db
    seen = getattr(state, "_health_dry_run_seen", None)
    if seen is None:
        seen = set()
        try:
            state._health_dry_run_seen = seen
        except AttributeError:
            pass
    count = 0
    for row in await store.list_routines(engine, profile.person_key):
        if not row.enabled:
            continue
        spec = routines.ROUTINE_SPECS.get(row.routine)
        if spec is None:
            continue
        slot = spec.due(now_local, row, runs)
        if slot is None or (row.id, slot) in seen:
            continue
        seen.add((row.id, slot))
        function = routines.handler_for(row.routine)
        if function is None:
            continue
        ctx = routines.RoutineContext(
            state=state, person_key=profile.person_key, profile=profile, routine=row,
            slot=slot, now=now_local.astimezone(UTC), now_local=now_local, zone=zone,
            dry_run=True, bee=getattr(state, "health_bee", None))
        try:
            await function(ctx)
        except Exception as error:
            LOGGER.warning("Health dry-run routine %s failed (%s)", row.routine, type(error).__name__)
        finally:
            await ctx.close()
        count += 1
    return count


async def _tick_person(state: Any, profile: HealthProfile, moment: datetime,
                       engine: Any, dry: bool) -> int:
    zone = await routines.person_zone(state, profile.person_key)
    now_local = moment.astimezone(ZoneInfo(zone))
    runs = await _today_runs(engine, profile.person_key, zone, now_local)
    if dry:
        return await _dry_tick(state, profile, now_local, zone, runs)
    count = 0
    rows = await store.list_routines(engine, profile.person_key)
    rows.sort(key=lambda item: item.routine == "dinner")  # evening queues before dinner appends
    for row in rows:
        if not row.enabled:
            continue
        spec = routines.ROUTINE_SPECS.get(row.routine)
        if spec is None:
            continue
        slot = spec.due(now_local, row, runs)
        if slot is None:
            continue
        try:
            result = await execute_claimed(
                state, row, profile, row.routine, slot, routines.handler_for(row.routine),
                moment=moment, now_local=now_local, zone=zone, extra={}, trigger_kind="schedule")
            count += 1
            runs.append(SimpleNamespace(routine=row.routine, run=SimpleNamespace(
                slot=slot, status=result["status"], started_at=moment)))
        except Exception as error:
            LOGGER.warning("Health routine %s tick failed (%s)", row.routine, type(error).__name__)
    return count


async def tick(state: Any, *, now: datetime | None = None, dry_run: bool | None = None,
               lock: asyncio.Lock | None = None) -> dict[str, Any]:
    """One worker tick; returns counts for tests and diagnostics."""
    engine = state.db
    moment = now or datetime.now(UTC)
    dry = dry_run_enabled() if dry_run is None else dry_run
    tick_lock = lock or getattr(state, "_health_tick_lock", None)
    if tick_lock is None:
        tick_lock = asyncio.Lock()
        try:
            state._health_tick_lock = tick_lock
        except AttributeError:
            pass
    if tick_lock.locked():
        return {"persons": 0, "runs": 0, "documents": 0, "dry_run": dry, "busy": True}
    async with tick_lock:
        documents = 0
        if not dry:
            for person in await healthhub_people(engine):
                try:
                    conditions = await routines.resolve_conditions(
                        state, person, wanted=await open_conditions(engine, person))
                    await store.ensure_profile(engine, person, conditions=conditions)
                    await reconcile_conditions(engine, person, conditions)
                except Exception as error:
                    LOGGER.warning("Health profile could not be ensured (%s)", type(error).__name__)
        profiles = await store.list_connected_profiles(engine)
        locks = getattr(state, "_health_locks", None)
        if locks is None:
            locks = _Locks()
            try:
                state._health_locks = locks
            except AttributeError:
                pass
        runs_count = 0
        handled = 0
        for profile in profiles:
            person_lock = locks.get(profile.person_key)
            if person_lock.locked():
                continue
            async with person_lock:
                try:
                    runs_count += await _tick_person(state, profile, moment, engine, dry)
                    handled += 1
                except Exception as error:
                    LOGGER.warning("Health tick failed for a person (%s)", type(error).__name__)
        if not dry and not disabled():
            try:
                documents = await index_pending_documents(state)
            except Exception as error:
                LOGGER.warning("Health document indexing tick failed (%s)",
                               type(error).__name__)
        if not dry:
            last = getattr(state, "_health_purge_at", None)
            if last is None or moment - last >= PURGE_EVERY:
                try:
                    await store.purge_runs(engine, now=moment)
                    try:
                        state._health_purge_at = moment
                    except AttributeError:
                        pass
                except Exception as error:
                    LOGGER.warning("Health run purge failed (%s)", type(error).__name__)
        return {"persons": handled, "runs": runs_count, "documents": documents,
                "dry_run": dry, "busy": False}


async def run(engine: Any, stopping: asyncio.Event, state: Any = None) -> None:
    """Start the Health worker loop (jobs.run_worker); disabled exits immediately."""
    state = _with_state(state, engine)
    if disabled():
        LOGGER.info("Health worker is switched off by BIFLOK_HEALTH_DISABLED")
        return
    while not stopping.is_set():
        if disabled():
            LOGGER.info("Health worker is switched off by BIFLOK_HEALTH_DISABLED")
            return
        try:
            await tick(state)
        except Exception as error:
            LOGGER.warning("Health tick failed (%s)", type(error).__name__)
        if disabled():
            return
        try:
            await asyncio.wait_for(stopping.wait(), TICK_SECONDS)
        except TimeoutError:
            continue


__all__ = [
    "DISABLED_SETTING", "DRY_RUN_SETTING", "PURGE_EVERY", "TICK_SECONDS", "disabled",
    "dry_run_enabled", "execute_claimed", "healthhub_people", "index_pending_documents",
    "reconcile_conditions", "run", "tick",
]
