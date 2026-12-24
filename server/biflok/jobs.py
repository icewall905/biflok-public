"""Lease due jobs and publish them to Biflok's PostgreSQL-backed inbox."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import re
import signal
import time
from types import SimpleNamespace
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import AwareDatetime, BaseModel, StringConstraints, field_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from . import (
    episodes, heartbeat, learning, mailcache, memory_embedding, memory_v2_settings, model_settings,
    persona_reflection, proactive, telemetry, turn_labels, usage,
)
from . import faults, interactive, llm
from .config import Backend, Settings
from .tools.ledger import settle_stale
from .curation import CurationSettings, curation_pass, read_curation
from .db import database_url
from .env_aliases import resolve_environment
from .hive.bees import seed_bees
from .hive.seeds import seed_agents
from .notify import notify_pending
from .rules import RuleStore
from .settings_store import SecretBox, SecretStorageUnavailable, read_home_assistant

LOGGER = logging.getLogger(__name__)
PUBLIC_FIELDS = (
    "id, kind, message, created_at, due_at, status, attempts, delivered_at, "
    "notify_status, notified_at, notify_error, origin_satellite, origin_area"
)
NOTIFY_REFRESH_SECONDS = 30
CURATION_REFRESH_SECONDS = 30
# How often the worker looks for agents somebody spoke to on the board.
BOARD_WAKE_SECONDS = 30
MODEL_SETTINGS_REFRESH_SECONDS = 30
SPOKEN_WINDOW_MINUTES = 45
# How long after a room timer went off "stop" or "got it" at its speaker still means it.
ROOM_TIMER_ACK_MINUTES = 5
EPISODE_REFRESH_SECONDS = 60
EPISODE_BATCH = 5
EXPIRY_SECONDS = 86_400
# A key of this pass's own, so no other advisory lock of the worker can be taken for it.
EPISODE_LOCK_KEY = 0x45504953
# Nothing has asked the pass for an encoder yet.
UNLOADED = object()
# The kinds a client may create or filter by. The public request contract stays at these three.
JobKind = Literal["timer", "reminder", "intention"]
# What a stored row may carry: ``mail_alert`` is queued only by mail triage (migration 0072
# widens the jobs.kind CHECK for it) and ``health_message`` only by the Health bee's delivery
# (migration 0073), never through the public create route.
StoredJobKind = Literal["timer", "reminder", "intention", "mail_alert", "health_message"]
JobStatus = Literal["queued", "leased", "delivered", "cancelled"]
NotifyStatus = Literal["pending", "sent", "failed", "uncertain", "skipped"]
# Where a request was spoken: an Assist satellite entity, and the area it sits in.
ORIGIN_SATELLITE = re.compile(r"^assist_satellite\.[a-z0-9_]+$")
ORIGIN_AREA = re.compile(r"^[a-z0-9_]+$")


def playback_origin(value: str | None, pattern: re.Pattern[str]) -> str | None:
    """Keep an origin that names a place, and drop anything else.

    A caller's origin is delivery metadata, never a reason to refuse the request: a
    device id or an empty string simply means the job falls back to channel routing.
    """
    if value is None:
        return None
    text = value.strip()
    return text if pattern.fullmatch(text) else None


class NewJob(BaseModel):
    kind: JobKind
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    due_at: AwareDatetime
    idempotency_key: UUID
    schedule_id: int | None = None
    origin_satellite: str | None = None
    origin_area: str | None = None

    @field_validator("origin_satellite")
    @classmethod
    def _satellite_origin(cls, value: str | None) -> str | None:
        return playback_origin(value, ORIGIN_SATELLITE)

    @field_validator("origin_area")
    @classmethod
    def _area_origin(cls, value: str | None) -> str | None:
        return playback_origin(value, ORIGIN_AREA)

    def fingerprint(self) -> bytes:
        scheduled = self.due_at.astimezone(timezone.utc).isoformat()
        payload = json.dumps([self.kind, self.message, scheduled], separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode()).digest()


class SystemJob(NewJob):
    """A job Biflok queues for itself, which may use a kind clients cannot create."""

    kind: StoredJobKind  # type: ignore[assignment]
    # What the delivered message is in the transcript, when its kind alone would misname it:
    # a background turn that failed is an apology, not an answer about the subject.
    outbound_kind: Literal["background_failure"] | None = None


class Reschedule(BaseModel):
    due_at: AwareDatetime


class Job(BaseModel):
    id: int
    kind: StoredJobKind
    message: str
    created_at: datetime
    due_at: datetime
    status: JobStatus
    attempts: int
    delivered_at: datetime | None
    notify_status: NotifyStatus | None = None
    notified_at: datetime | None = None
    notify_error: str | None = None
    origin_satellite: str | None = None
    origin_area: str | None = None


@dataclass(frozen=True)
class Lease:
    job_id: int
    token: UUID


@dataclass(frozen=True)
class SpokenJob:
    """A reminder a speaker announced, read back from the jobs table.

    The worker speaks a reminder in its own process, so the API's RecentTurns cannot
    see the delivery. notify.record leaves notify_channel and notified_at on the row,
    and that row is what a spoken acknowledgement acts on.
    """

    id: int
    message: str
    target: str
    notified_at: datetime


class JobConflict(Exception):
    pass


class JobQueue:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def create(
        self, owner: str, data: NewJob, *, connection: AsyncConnection | None = None,
    ) -> tuple[Job, bool]:
        if connection is None:
            async with self.engine.begin() as transaction:
                return await self.create(owner, data, connection=transaction)
        params = {"owner": owner, "request_hash": data.fingerprint(), "outbound_kind": None, **data.model_dump()}
        result = await connection.execute(text(f"""
            INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, person_key,
                schedule_id, origin_satellite, origin_area, outbound_kind)
            VALUES (:owner, :idempotency_key, :request_hash, :kind, :message, :due_at,
                (SELECT key FROM people WHERE key = :owner AND enabled), :schedule_id,
                :origin_satellite, :origin_area, :outbound_kind)
            ON CONFLICT (owner, idempotency_key) DO NOTHING
            RETURNING {PUBLIC_FIELDS}
        """), params)
        if row := result.mappings().first():
            return Job.model_validate(row), True
        result = await connection.execute(text(f"""
            SELECT {PUBLIC_FIELDS}, request_hash FROM jobs
            WHERE owner = :owner AND idempotency_key = :idempotency_key
        """), params)
        existing = result.mappings().one()
        if existing["request_hash"] != params["request_hash"]:
            raise JobConflict("This idempotency key already belongs to a different job")
        return Job.model_validate(existing), False

    async def list(
        self, owner: str, *, before: int, limit: int, kind: JobKind | None = None,
        status: JobStatus | None = None, search: str | None = None,
    ) -> list[Job]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(f"""
                SELECT {PUBLIC_FIELDS} FROM jobs
                WHERE owner = :owner AND id < :before
                    AND (CAST(:kind AS text) IS NULL OR kind = :kind)
                    AND (CAST(:status AS text) IS NULL OR status = :status)
                    AND (CAST(:search AS text) IS NULL OR strpos(lower(message), lower(:search)) > 0)
                ORDER BY id DESC LIMIT :limit
            """), {"owner": owner, "before": before, "limit": limit, "kind": kind, "status": status, "search": search})
            return [Job.model_validate(row) for row in result.mappings()]

    async def summary(self, owner: str) -> dict[str, int]:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT count(*) FILTER (WHERE status IN ('queued', 'leased')) AS pending,
                    count(*) FILTER (WHERE status IN ('queued', 'leased') AND due_at < now()) AS overdue,
                    count(*) FILTER (WHERE status = 'delivered') AS delivered,
                    count(*) FILTER (WHERE status = 'cancelled') AS cancelled
                FROM jobs WHERE owner = :owner
            """), {"owner": owner})).mappings().one()
            return dict(row)

    async def spoken_reminders(
        self, owner: str, *, minutes: int = SPOKEN_WINDOW_MINUTES, limit: int = 20,
    ) -> list[SpokenJob]:
        """List the reminders a speaker announced to the owner in the last few minutes.

        Only the owner's own rows count, and only a speaker delivery: a phone, console
        or Matrix notification is not something a person can answer out loud.
        """
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT id, message, notify_channel, notified_at FROM jobs
                WHERE person_key = :owner AND kind = 'reminder'
                    AND notify_channel LIKE 'speaker_area:%'
                    AND notify_status = 'sent' AND acknowledged_at IS NULL
                    AND notified_at > now() - make_interval(mins => :minutes)
                ORDER BY notified_at DESC, id DESC LIMIT :limit
            """), {"owner": owner, "minutes": minutes, "limit": limit})
            return [
                SpokenJob(row["id"], row["message"], str(row["notify_channel"]).partition(":")[2],
                          row["notified_at"])
                for row in rows.mappings()
            ]

    async def acknowledge_reminder(self, owner: str, job_id: int) -> bool:
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                UPDATE jobs SET acknowledged_at = now()
                WHERE id = :id AND person_key = :owner AND kind = 'reminder'
                    AND notify_status = 'sent' AND notify_channel LIKE 'speaker_area:%'
                    AND acknowledged_at IS NULL
                RETURNING id
            """), {"id": job_id, "owner": owner}) is not None

    async def acknowledge_room_timer(
        self, satellite: str, *, minutes: int = ROOM_TIMER_ACK_MINUTES, named: bool = False,
    ) -> int | None:
        """Mark the newest unanswered room timer that went off at this speaker as heard.

        A room timer belongs to whoever stands there, so anyone may answer it; answering
        stops the speakers it would otherwise be asked on next. Only a timer still waiting to
        be heard counts (notify status pending or failed, never after a fallback was sent or
        left uncertain), and words that do not say "timer" or "alarm" (``named``) answer it only
        while it is still asking at a speaker: a bare "stop" is otherwise for the music.
        """
        async with self.engine.begin() as connection:
            return await connection.scalar(text("""
                UPDATE jobs SET acknowledged_at = now(),
                    notify_status = 'sent', notify_error = NULL,
                    notify_channel = 'speaker_area:' || :satellite,
                    notified_at = COALESCE(notified_at, now())
                WHERE id = (
                    SELECT id FROM jobs
                    WHERE kind = 'timer' AND owner LIKE 'household:%' AND person_key IS NULL
                        AND origin_satellite = :satellite AND status = 'delivered'
                        AND acknowledged_at IS NULL
                        AND delivered_at > now() - make_interval(mins => :minutes)
                        AND COALESCE(notify_status, 'pending') IN ('pending', 'failed')
                        AND (speaker_prompt_until > now() OR CAST(:named AS boolean))
                    ORDER BY delivered_at DESC, id DESC LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING id
            """), {"satellite": satellite, "minutes": minutes, "named": named})

    async def pending_timers(self, owner: str, *, after: int, limit: int,
                             household: bool = False, satellite: str | None = None) -> list[Job]:
        """The owner's running timers; with ``household``, the rooms' timers as well.

        A timer set at a kitchen speaker belongs to the room, yet "how long is left?" from
        anyone in the house is about it (turn 779). With ``satellite``, every timer set at
        that speaker counts too, whoever set it (turn 980).
        """
        async with self.engine.connect() as connection:
            result = await connection.execute(text(f"""
                SELECT {PUBLIC_FIELDS} FROM jobs
                WHERE (owner = :owner OR (:household AND owner LIKE 'household:%')
                       OR (CAST(:satellite AS text) IS NOT NULL AND origin_satellite = :satellite))
                    AND kind = 'timer' AND status IN ('queued', 'leased') AND id > :after
                ORDER BY id LIMIT :limit
            """), {"owner": owner, "household": household, "satellite": satellite, "after": after,
                   "limit": limit})
            return [Job.model_validate(row) for row in result.mappings()]

    async def finished_timer(self, owner: str, *, since: datetime, household: bool = False,
                             satellite: str | None = None) -> Job | None:
        """The speaker's most recent timer that went off at or after ``since``."""
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(f"""
                SELECT {PUBLIC_FIELDS} FROM jobs
                WHERE (owner = :owner OR (:household AND owner LIKE 'household:%')
                       OR (CAST(:satellite AS text) IS NOT NULL AND origin_satellite = :satellite))
                    AND kind = 'timer' AND status = 'delivered' AND delivered_at >= :since
                ORDER BY delivered_at DESC LIMIT 1
            """), {"owner": owner, "household": household, "satellite": satellite,
                   "since": since})).mappings().first()
            return None if row is None else Job.model_validate(row)

    async def extend_timer(
        self, owner: str, seconds: int, *, timer_id: int | None,
        satellite: str | None, area: str | None, restart: bool = False, label: str | None = None,
    ) -> tuple[Job | None, bool]:
        """Extend one live timer, or with ``restart`` run it for ``seconds`` from now, and report
        ambiguity without changing any timer. ``label`` picks the timer called that."""
        async with self.engine.begin() as connection:
            params = dict(owner=owner, seconds=seconds, id=timer_id, satellite=satellite, area=area, label=label)
            rows = (await connection.execute(text("""
                SELECT id FROM jobs
                WHERE owner = :owner AND kind = 'timer' AND status = 'queued' AND due_at > now()
                  AND (id = :id OR (CAST(:id AS bigint) IS NULL AND
                       (origin_satellite = :satellite OR origin_area = :area)))
                  AND (CAST(:label AS text) IS NULL OR lower(message) = :label)
                ORDER BY id LIMIT 2 FOR UPDATE
            """), params)).scalars().all()
            if len(rows) != 1:
                return None, len(rows) > 1
            result = await connection.execute(text(f"""
                UPDATE jobs SET due_at = {"now()" if restart else "due_at"} + make_interval(secs => :seconds)
                WHERE id = :id RETURNING {PUBLIC_FIELDS}
            """), {**params, "id": rows[0]})
            return Job.model_validate(result.mappings().one()), False

    async def owners(self, *, limit: int = 50) -> Sequence[dict[str, int | str]]:
        async with self.engine.connect() as connection:
            rows = await connection.execute(text("""
                SELECT owner, count(*) AS jobs FROM jobs
                GROUP BY owner ORDER BY count(*) DESC, owner LIMIT :limit
            """), {"limit": limit})
            return [{"owner": row["owner"], "jobs": row["jobs"]} for row in rows.mappings()]

    async def change(
        self, owner: str, job_id: int, *, due_at: datetime | None = None, kind: JobKind | None = None,
        satellite: str | None = None,
    ) -> Job | None:
        """Cancel when due_at is absent. Invalidate any outstanding lease.

        With ``satellite``, a timer set at that speaker may be changed whoever owns it: the
        room's timers are the room's (turn 980).
        """
        async with self.engine.begin() as connection:
            params = {"owner": owner, "id": job_id, "due_at": due_at, "cancel": due_at is None, "kind": kind,
                      "satellite": satellite}
            result = await connection.execute(text(f"""
                SELECT {PUBLIC_FIELDS} FROM jobs WHERE id = :id
                    AND (owner = :owner OR (CAST(:satellite AS text) IS NOT NULL AND kind = 'timer'
                                            AND origin_satellite = :satellite))
                    AND (CAST(:kind AS text) IS NULL OR kind = :kind)
                FOR UPDATE
            """), params)
            row = result.mappings().first()
            if row is None:
                return None
            if row["status"] == "cancelled" and due_at is None:
                return Job.model_validate(row)
            if row["status"] not in {"queued", "leased"}:
                raise JobConflict("Only pending jobs can be changed")
            result = await connection.execute(text(f"""
                UPDATE jobs SET due_at = COALESCE(CAST(:due_at AS timestamptz), due_at),
                    status = CASE WHEN :cancel THEN 'cancelled' ELSE 'queued' END,
                    lease_token = NULL, lease_until = NULL
                WHERE id = :id RETURNING {PUBLIC_FIELDS}
            """), params)
            return Job.model_validate(result.mappings().one())

    async def claim(self, *, lease_seconds: int = 30) -> Lease | None:
        token = uuid4()
        async with self.engine.begin() as connection:
            job_id = await connection.scalar(text("""
                WITH next_job AS (
                    SELECT id FROM jobs
                    WHERE due_at <= now() AND (status = 'queued' OR status = 'leased' AND lease_until <= now())
                    ORDER BY due_at, id
                    FOR UPDATE SKIP LOCKED LIMIT 1
                )
                UPDATE jobs SET status = 'leased', attempts = attempts + 1,
                    lease_token = :token, lease_until = now() + make_interval(secs => :seconds)
                FROM next_job WHERE jobs.id = next_job.id RETURNING jobs.id
            """), {"token": token, "seconds": lease_seconds})
            return Lease(job_id, token) if job_id is not None else None

    async def deliver(self, lease: Lease) -> bool:
        # A delivered row is the inbox entry. Publication and acknowledgement
        # commit together, so retrying the lease cannot create a second entry.
        async with self.engine.begin() as connection:
            job_id = await connection.scalar(text("""
                UPDATE jobs SET status = 'delivered', delivered_at = now(), lease_token = NULL, lease_until = NULL
                WHERE id = :id AND status = 'leased' AND lease_token = :token
                    AND lease_until > now()
                RETURNING id
            """), {"id": lease.job_id, "token": lease.token})
            return job_id is not None


class NotificationLoop:
    """Hold one Home Assistant client and rebuild it when the saved settings change."""

    def __init__(
        self, engine: AsyncEngine, box: SecretBox, *, refresh_seconds: float = NOTIFY_REFRESH_SECONDS,
    ) -> None:
        self.engine = engine
        self.box = box
        self.refresh_seconds = refresh_seconds
        self.client: httpx.AsyncClient | None = None
        self.stamp: tuple[str, bool, str] | None = None
        self.read_at = 0.0

    async def run_once(self) -> None:
        if time.monotonic() - self.read_at >= self.refresh_seconds:
            await self.reload()
        await notify_pending(self.engine, lambda: self.client, box=self.box)

    async def reload(self) -> None:
        self.read_at = time.monotonic()
        try:
            settings = await read_home_assistant(self.engine, self.box)
        except (SecretStorageUnavailable, ValueError):
            LOGGER.warning("Biflok cannot read the Home Assistant settings for notifications; retrying")
            await self.close()
            return
        token = settings.token.get_secret_value() if settings.token is not None else None
        if settings.url is None or token is None:
            await self.close()
            return
        stamp = (settings.url, settings.verify_tls, hashlib.sha256(token.encode()).hexdigest())
        if stamp == self.stamp:
            return
        await self.close()
        self.stamp = stamp
        self.client = httpx.AsyncClient(
            base_url=settings.url, verify=settings.verify_tls, timeout=httpx.Timeout(10, connect=5),
            trust_env=False, headers={"Authorization": f"Bearer {token}"},
        )

    async def close(self) -> None:
        client, self.client = self.client, None
        self.stamp = None
        if client is not None:
            await client.aclose()


class CurationLoop:
    """Curate memories on the saved schedule, re-reading it a few times a minute."""

    def __init__(self, engine: AsyncEngine, *, refresh_seconds: float = CURATION_REFRESH_SECONDS) -> None:
        self.engine = engine
        self.refresh_seconds = refresh_seconds
        self.settings = CurationSettings()
        self.read_at = 0.0

    async def run_once(self) -> None:
        if time.monotonic() - self.read_at >= self.refresh_seconds:
            await self.reload()
        if not self.settings.enabled:
            return
        await curation_pass(self.engine)

    async def reload(self) -> None:
        self.read_at = time.monotonic()
        self.settings = await read_curation(self.engine)


def expiry_sweep():
    """The daily open-loop sweep, while this release has an ``open_loops`` module to run it."""
    try:
        from .open_loops import expire
    except ImportError:
        return None
    return expire


class EpisodeLoop:
    """Close finished sessions into episodes and summarize a few of them, every minute.

    Summarizing asks the curator model, which can take half a minute, so the pass runs beside
    the queue loop instead of inside it: delivering a reminder never waits for a summary. The
    session-level advisory lock keeps a second worker from closing or summarizing alongside
    this one, and the switches are read again on every cycle. A worker with no curator model
    has nothing to summarize, and hears so once rather than every minute.
    """

    def __init__(
        self, engine: AsyncEngine, *, cache: str | None = None, client: httpx.AsyncClient | None = None,
        backend: Backend | None = None, encoder=UNLOADED,
        refresh_seconds: float = EPISODE_REFRESH_SECONDS, batch: int = EPISODE_BATCH,
        lock_key: int = EPISODE_LOCK_KEY,
    ) -> None:
        self.engine = engine
        self.cache = cache
        self.client = client
        self.backend = backend
        self.encoder = encoder
        self.refresh_seconds = refresh_seconds
        self.batch = batch
        self.lock_key = lock_key
        self.next_expiry = 0.0
        self.reported_off = False

    async def run(self, stopping: asyncio.Event) -> None:
        while not stopping.is_set():
            await self.run_once()
            try:
                await asyncio.wait_for(stopping.wait(), self.refresh_seconds)
            except TimeoutError:
                continue

    async def run_once(self) -> None:
        """One pass: close what is due, summarize a few sessions, and sweep the loops once a day."""
        backend = self.backend or episodes.curator_backend()
        if backend is None:
            if not self.reported_off:
                LOGGER.info("Biflok has no curator model configured; episodes are off in this worker")
                self.reported_off = True
            return
        if self.client is None:
            self.client = httpx.AsyncClient(trust_env=False)
        try:
            await self.episode_pass(backend, self.client)
        except SQLAlchemyError:
            LOGGER.warning("Biflok could not summarize sessions into episodes; retrying")

    async def episode_pass(self, backend: Backend, client: httpx.AsyncClient) -> None:
        settings = await memory_v2_settings.load(self.engine)
        encoder = await self.embedding()
        async with self.engine.connect() as lock:
            if not await lock.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": self.lock_key}):
                return
            await lock.commit()
            try:
                await episodes.close_due(self.engine, settings)
                for _ in range(self.batch):
                    if not await episodes.summarize_once(self.engine, client, backend=backend, encoder=encoder):
                        break
                await self.sweep()
            finally:
                await lock.scalar(text("SELECT pg_advisory_unlock(:key)"), {"key": self.lock_key})

    async def sweep(self) -> None:
        """Expire open loops about once a day."""
        if time.monotonic() < self.next_expiry:
            return
        self.next_expiry = time.monotonic() + EXPIRY_SECONDS
        expire = expiry_sweep()
        if expire is None:
            return
        try:
            async with self.engine.begin() as connection:
                await expire(connection, datetime.now(timezone.utc))
        except SQLAlchemyError:
            LOGGER.warning("Biflok could not expire the open loops; trying again tomorrow")

    async def embedding(self):
        """The encoder of the routing cache, loaded once, or None when this worker has none.

        Reading the model from disk can fail on a worker that never downloaded it, and a
        summary without an embedding still helps: it is found by its words instead.
        """
        if self.encoder is UNLOADED:
            self.encoder = None
            if self.cache:
                try:
                    self.encoder = await asyncio.to_thread(memory_embedding.load, self.cache)
                except Exception:
                    LOGGER.warning("Biflok could not load the embedding model; episodes get no embedding")
        return self.encoder

    async def close(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            await client.aclose()


async def watch_dispatcher(engine: AsyncEngine):
    """Prepare what runs the due watches, or nothing when this worker has no model.

    The worker keeps its own model client and tool sources, built the way the API builds
    them, so a standing task runs with the same tools, policy and client a conversation
    turn would have. A deployment that gives the worker no model configuration still
    delivers jobs: it just cannot carry out a standing task.
    """
    from .watch_runs import WatchDispatcher, watch_runtime  # watch_runs imports this module

    try:
        settings = Settings.from_env()
    except (KeyError, ValueError):
        LOGGER.warning("Biflok has no model configured; standing tasks will not run here")
        return None, None
    client = httpx.AsyncClient(timeout=None, trust_env=False)
    try:
        state = await watch_runtime(engine, settings, client)
        state.deployment_settings = settings
        await refresh_watch_models(state)
        return WatchDispatcher(state), client
    except Exception:
        LOGGER.warning("Biflok could not prepare its tool sources for standing tasks", exc_info=True)
        await client.aclose()
        return None, None


async def runner_dispatcher(engine: AsyncEngine):
    """Prepare the Hive automation runner, or nothing when this worker has no model.

    The worker keeps its own model client and tool sources, built the way the API builds
    them, so an automation run has the same tools, policy and client a conversation turn
    would have. ``watch_dispatcher`` stays available for the legacy watch path until UP-24
    rewires it; the worker tick registers the runner in its place.
    """
    from .hive.runner import RunnerDispatcher, runner_runtime

    try:
        settings = Settings.from_env()
    except (KeyError, ValueError):
        LOGGER.warning("Biflok has no model configured; automations will not run here")
        return None, None
    client = httpx.AsyncClient(timeout=None, trust_env=False)
    try:
        state = await runner_runtime(engine, settings, client)
        state.deployment_settings = settings
        await refresh_watch_models(state)
        return RunnerDispatcher(state), client
    except Exception:
        LOGGER.warning("Biflok could not prepare its tool sources for automations", exc_info=True)
        await client.aclose()
        return None, None


automation_dispatcher = runner_dispatcher


async def refresh_watch_models(state) -> None:
    try:
        saved = await model_settings.read(state.db)
        if saved == getattr(state, "model_overrides", None):
            return
        configured = model_settings.resolve(state.deployment_settings, saved, state.secret_box)
    except (SQLAlchemyError, SecretStorageUnavailable):
        LOGGER.warning("Could not reload model settings for standing tasks. Keeping the last usable settings.")
        return
    model_settings.activate(state, configured, saved)


async def run_worker() -> None:
    # Canonical BIFLOK_* settings only; the copy leaves os.environ untouched.
    environment = resolve_environment(os.environ, warn=True)
    engine = create_async_engine(database_url(), pool_pre_ping=True, hide_parameters=True)
    # Every model call here is background work that gives way to the API's live turns.
    interactive.watch_api(engine)
    try:
        await seed_bees(engine)
    except Exception:
        # A worker that cannot reach the definition store still delivers jobs; the
        # seeding pass runs again on the next start.
        LOGGER.warning("Biflok could not seed the brand bees; continuing", exc_info=True)
    try:
        await seed_agents(engine)
    except Exception:
        LOGGER.warning("Biflok could not seed the built-in agents; continuing", exc_info=True)
    try:
        from .hive.runner import reconcile_unfinished_runs

        if closed := await reconcile_unfinished_runs(engine):
            LOGGER.info("Closed %d unfinished automation runs left by a previous worker", closed)
    except Exception:
        LOGGER.warning("Biflok could not reconcile unfinished automation runs; continuing",
                       exc_info=True)
    queue = JobQueue(engine)
    notifications = NotificationLoop(engine, SecretBox(environment.get("BIFLOK_SECRET_KEY")))
    curation = CurationLoop(engine)
    stopping = asyncio.Event()
    learning_task = asyncio.create_task(learning.run(engine, stopping))
    embed_cache = environment.get("BIFLOK_MEMORY_EMBED_CACHE") or environment.get("BIFLOK_ROUTING_EMBED_CACHE")
    backfill = asyncio.create_task(memory_embedding.backfill(engine, embed_cache, stopping)) if embed_cache else None
    watches, watch_client = await runner_dispatcher(engine)
    from . import matrix_research

    research_task = asyncio.create_task(matrix_research.run(watches.state, stopping)) if watches else None
    from .research import worker as research_worker

    research_reports_task = (
        asyncio.create_task(research_worker.run(watches.state, stopping)) if watches else None
    )
    next_model_refresh = time.monotonic() + MODEL_SETTINGS_REFRESH_SECONDS
    next_settle = time.monotonic()
    next_alert = time.monotonic()
    next_rules = time.monotonic()
    next_wake = time.monotonic()
    proactive_task = asyncio.create_task(proactive.run(engine, stopping, state=watches.state if watches else None))
    # The Postmaster's loop (MT-16): polls, processes and housekeeps mail triage; optional.
    from . import mailtriage  # mailtriage's notifier imports this module

    mailtriage_task = asyncio.create_task(mailtriage.run(
        engine, stopping, state=watches.state if watches else SimpleNamespace(db=engine)))
    from .health import worker as health_worker

    health_state = watches.state if watches else SimpleNamespace(
        db=engine, secret_box=SecretBox(environment.get("BIFLOK_SECRET_KEY")))
    episode_worker = EpisodeLoop(engine, cache=embed_cache)
    health_state.health_encoder = episode_worker.embedding  # HB-23c document indexing seam
    health_task = asyncio.create_task(health_worker.run(engine, stopping, health_state))
    cache_task = asyncio.create_task(mailcache.run(
        engine, stopping,
        state=SimpleNamespace(
            db=engine, secret_box=SecretBox(environment.get("BIFLOK_SECRET_KEY")))))
    from . import calendar_bee  # imports calendar_api, which imports this module through tools

    calendar_task = asyncio.create_task(calendar_bee.run(engine, stopping, state=health_state))
    from .hive import news as news_desk

    # Reading feeds needs the worker's web client, so the desk runs only where bees do.
    news_task = asyncio.create_task(news_desk.run(stopping, watches.state)) if watches else None
    from .house import worker as house_worker  # imports this module through its messages

    house_task = asyncio.create_task(house_worker.run(engine, stopping, watches))
    from .week import worker as week_worker  # imports this module through its messages

    week_task = asyncio.create_task(week_worker.run(engine, stopping, state=health_state))
    episode_task = asyncio.create_task(episode_worker.run(stopping))
    reflection_worker = persona_reflection.ReflectionLoop(engine)
    reflection_task = asyncio.create_task(reflection_worker.run(stopping))
    label_export = turn_labels.LabelExportLoop(engine)
    label_export_task = asyncio.create_task(label_export.run(stopping))
    # Bees, teams and standing tasks run here: their model calls are written from this process.
    usage_task = asyncio.create_task(usage.flush_periodically(engine))
    fault_task = faults.start(watches.state, worker=True) if watches else None
    fallback_task = asyncio.create_task(
        llm.watch_fallback(watches.state.client, lambda: watches.state.settings)) if watches else None
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(stop_signal, stopping.set)
    try:
        while not stopping.is_set():
            heartbeat.beat()
            try:
                await heartbeat.save(engine)
            except (SQLAlchemyError, OSError):
                LOGGER.warning("Biflok could not save the worker's sign of life; retrying")
            from .schedules import expand_due  # imported here because schedules imports this module

            if watches is not None and time.monotonic() >= next_model_refresh:
                await refresh_watch_models(watches.state)
                next_model_refresh = time.monotonic() + MODEL_SETTINGS_REFRESH_SECONDS
            try:
                await expand_due(engine, dispatch=watches)
            except SQLAlchemyError:
                LOGGER.warning("Biflok could not expand schedules; retrying")
            if watches is not None and time.monotonic() >= next_wake:
                next_wake = time.monotonic() + BOARD_WAKE_SECONDS
                watches.learn_voices()
                try:
                    await watches.wake_for_board()
                except SQLAlchemyError:
                    LOGGER.warning("Biflok could not look for board posts to answer; retrying")
            delivered = False
            try:
                lease = await queue.claim()
                if lease is not None:
                    delivered = await queue.deliver(lease)
            except SQLAlchemyError:
                LOGGER.warning("Biflok job queue unavailable; retrying")
            try:
                await notifications.run_once()
            except (SQLAlchemyError, httpx.HTTPError):
                LOGGER.warning("Biflok could not deliver due notifications; retrying")
            try:
                await curation.run_once()
            except SQLAlchemyError:
                LOGGER.warning("Biflok could not curate memories; retrying")
            if time.monotonic() >= next_alert:
                next_alert = time.monotonic() + telemetry.ALERT_SECONDS
                try:
                    alert = await telemetry.warn_fallback_tools(engine)
                    if alert["warning"]:
                        LOGGER.warning("Noise alert: %s", alert["warning"])
                except SQLAlchemyError:
                    LOGGER.warning("Biflok could not check the fallback tool ratio; retrying tomorrow")
            if time.monotonic() >= next_settle:
                next_settle = time.monotonic() + 60
                try:
                    if settled := await settle_stale(engine):
                        LOGGER.warning("Marked %d stuck tool actions uncertain", settled)
                except SQLAlchemyError:
                    LOGGER.warning("Biflok could not settle stuck tool actions; retrying")
            if time.monotonic() >= next_rules:
                # Hourly: an UPDATE over the partial expiry index, so it costs nothing.
                next_rules = time.monotonic() + 3600
                try:
                    if retired := await RuleStore(engine).retire_expired():
                        LOGGER.info("Retired %d person rules whose time had passed", retired)
                except SQLAlchemyError:
                    LOGGER.warning("Biflok could not retire expired person rules; retrying")
            if delivered:
                continue
            try:
                await asyncio.wait_for(stopping.wait(), 1)
            except TimeoutError:
                pass
    finally:
        stopping.set()
        for watching in (fault_task, fallback_task):
            if watching is not None:
                watching.cancel()
        if research_task is not None:
            research_task.cancel()
            await asyncio.gather(research_task, return_exceptions=True)
        if news_task is not None:
            news_task.cancel()
            await asyncio.gather(news_task, return_exceptions=True)
        if research_reports_task is not None:
            research_reports_task.cancel()
            await asyncio.gather(research_reports_task, return_exceptions=True)
        if watches is not None:
            await watches.stop()
        try:
            mailtriage_task.cancel()
            health_task.cancel()
            cache_task.cancel()
            calendar_task.cancel()
            house_task.cancel()
            week_task.cancel()
            await asyncio.gather(mailtriage_task, health_task, cache_task, calendar_task, house_task, week_task,
                                 return_exceptions=True)
            await asyncio.gather(learning_task, proactive_task, episode_task, reflection_task,
                                 label_export_task)
            if backfill:
                await backfill
        finally:
            usage_task.cancel()
            await asyncio.gather(usage_task, return_exceptions=True)
            await episode_worker.close()
            await reflection_worker.close()
            await notifications.close()
            if watch_client is not None:
                await watch_client.aclose()
            await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
