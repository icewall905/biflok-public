"""Deliver due reminders through the channels a person's settings choose."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import re
from typing import Annotated, Any, NamedTuple
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import (
    assistants, broadcast, conversation_settings, locale_settings, memory_v2_settings, reach, speaker_feedback,
    transcript,
)
from .settings_store import (
    EntityID, SecretBox, SecretStorageUnavailable, public_home_assistant_sections, read_home_assistant, timestamp,
)

LOGGER = logging.getLogger(__name__)
KEY = "notifications"
SECTION = "notifications"
MAX_TARGETS = 64
MAX_OWNER = 128
MAX_ATTEMPTS = 3
SERVICE_NAME = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
# An Ntfy topic is the whole path segment; anything else must not become one.
NTFY_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# A Matrix channel names a room to post in, or a Matrix ID the bot writes a direct message
# to: the homeserver answers a user id in the room path with 403.
# A room id may carry a port in its server name, or (from room version 12) no server name
# at all; an alias (#home:server) is resolved through the room directory when sent.
MATRIX_ROOM = re.compile(r"^(?:![^\s:]+(?::[^\s]+)?|#[^\s:]+:[^\s]+)$")
MATRIX_USER = re.compile(r"^@[^\s:]+:[^\s]+$")
MATRIX_DM_TIMEOUT = httpx.Timeout(15, connect=5)
# A Matrix 4xx is about the room rather than the message: another channel still
# deserves its turn in the same pass.
MATRIX_REFUSALS = frozenset({403, 404})
# A room that refuses three messages in a row is out of the routing for an hour, so a
# broken channel cannot swallow a whole batch of reminders.
HEALTH_KEY = "notification_channels"
HEALTH_WORKER = "worker"
DEGRADED_AFTER = 3
REFUSAL_WINDOW = timedelta(hours=1)
DEGRADED_FOR = timedelta(hours=1)
BOT_OFF = "The Matrix bot is switched off; sign it in under Settings → Matrix."
BOT_SIGNED_OUT = "The Matrix bot has not been signed in; sign it in under Settings → Matrix."
BOT_UNREADABLE = "The Matrix bot's token cannot be read; check BIFLOK_SECRET_KEY."
NOT_A_MATRIX_ID = "The Matrix channel does not name a Matrix ID."


def matrix_mode(target: str) -> str | None:
    """Say whether a Matrix channel names a room, or a person the bot writes to."""
    if MATRIX_ROOM.fullmatch(target):
        return "room"
    if MATRIX_USER.fullmatch(target):
        return "dm"
    return None
MISSING_TARGET = "No notification service is configured for this owner."
GIVING_UP = " Giving up after 3 attempts."
TITLES = {"reminder": "Reminder", "timer": "Timer", "intention": "Intention", "mail_alert": "Mail",
          "health_message": "Health"}
# Why a delivered message was sent, in the kinds the transcript keeps.
OUTBOUND_KINDS = {"reminder": "reminder", "timer": "reminder", "intention": "proactive"}
STATUSES = frozenset({"pending", "sent", "failed", "uncertain", "skipped"})
COUNTED = frozenset({"failed", "uncertain"})
COUNTS = ("sent", "failed", "uncertain", "skipped")
# The Desktop Bee app on the person's computer; the API pushes it over the open socket.
DESKTOP = "desktop"
DESKTOP_OFFLINE = "Desktop Bee is not running on this person's computer."
# A schedule or a default channel names one of these; the person's own rows say where it lands.
CHANNEL_KINDS = {"phone": "ha_notify", "speaker": "speaker_area", "matrix": "matrix",
                 "ntfy": "ntfy", "gotify": "gotify", "desktop": DESKTOP}
# Channels Biflok pushes itself, with the person's own account supplying the URL and token.
HTTP_CHANNELS = frozenset({"ntfy", "gotify"})
CONSOLE = "console"
CONSOLE_TARGET = "inbox"
SPEAKER = "speaker_area"
MEDIA_PLAYER = "media_player."
SATELLITE = "assist_satellite."
# A playback origin: the satellite entity that took the request, or the area it sits in.
SATELLITE_ENTITY = re.compile(r"^assist_satellite\.[a-z0-9_]+$")
AREA_SLUG = re.compile(r"^[a-z0-9_]+$")
ALL_SPEAKERS = "all"
# Where a delivered message went, in the channel names a transcript row keeps.
OUTBOUND_CHANNELS = {"matrix": "matrix", SPEAKER: "voice", CONSOLE: "console"}


def normalise_entity(value: Any) -> str | None:
    """Treat a blank entity field as absent so an empty input clears the setting."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("An entity must be text")
    return value.strip() or None


TtsEntity = Annotated[EntityID | None, BeforeValidator(normalise_entity)]


class Delivery(NamedTuple):
    """One attempt's outcome, with the HTTP status a homeserver answered when it gave one.

    ``detail`` carries additive response data (a Matrix homeserver's ``event_id``) and stays
    ``None`` whenever the attempt had none, so existing outcomes compare unchanged.
    """

    status: str
    error: str | None = None
    code: int | None = None
    detail: dict[str, str] | None = None


def matrix_event_id(response: httpx.Response) -> str | None:
    """The ``event_id`` a successful Matrix send answered with, when it is a non-empty string."""
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    event_id = body.get("event_id")
    return event_id if isinstance(event_id, str) and event_id.strip() else None


async def keep_alert_event(engine: AsyncEngine, job: Mapping, event_id: str) -> None:
    """Hand a delivered mail alert's Matrix event id to the mail-triage notifier, best effort."""
    if not event_id or job.get("kind") != "mail_alert":
        return
    # The notifier imports this module for its outcome constants, so the import waits for a send.
    from .mailtriage import notifier as triage_notifier
    try:
        await triage_notifier.record_matrix_event(engine, int(job["id"]), event_id)
    except Exception as error:  # noqa: BLE001 - the alert was sent; the event id is extra
        LOGGER.warning("Could not keep the Matrix event id of a mail alert",
                       extra={"job_id": job.get("id"), "error": type(error).__name__})


@dataclass(frozen=True)
class Route:
    """One place a job could be delivered, and whether the person's quiet hours cover now."""

    kind: str
    target: str
    quiet: bool = False
    presence_entity: str | None = None
    # The reach-plan step this route belongs to; None when the older routing chose it.
    step: int | None = None


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    targets: dict[str, str] = Field(default_factory=dict, max_length=MAX_TARGETS)
    tts_entity: TtsEntity = None
    # Play every due timer and reminder on every speaker instead of the one that asked.
    all_speakers: bool = False
    confirm_spoken: bool = False
    excluded_speakers: list[EntityID] = Field(default_factory=list, max_length=128)

    @field_validator("excluded_speakers")
    @classmethod
    def satellite_exclusions(cls, value: list[str]) -> list[str]:
        if any(not SATELLITE_ENTITY.fullmatch(entity) for entity in value):
            raise ValueError("Choose Assist satellite entity IDs to exclude.")
        return sorted(set(value))

    @field_validator("targets")
    @classmethod
    def owners_map_to_notify_services(cls, value: dict[str, str]) -> dict[str, str]:
        owners: dict[str, str] = {}
        for owner, service in value.items():
            name = owner.strip()
            if not 1 <= len(name) <= MAX_OWNER:
                raise ValueError(f"An owner must be between 1 and {MAX_OWNER} characters")
            if name in owners:
                raise ValueError("Each owner may be listed once")
            candidate = service.strip()
            if not SERVICE_NAME.fullmatch(candidate):
                raise ValueError("A target must be a notify service name such as notify_resident")
            owners[name] = candidate
        return owners


def stored_settings(value: dict | None) -> dict[str, Any]:
    """Read a stored section as the fields the model owns, ignoring anything else."""
    stored = value or {}
    targets = stored.get("targets")
    return {
        "enabled": stored.get("enabled", False),
        "targets": targets if isinstance(targets, dict) else {},
        "tts_entity": stored.get("tts_entity"),
        "all_speakers": stored.get("all_speakers", False),
        "confirm_spoken": stored.get("confirm_spoken", False),
        "excluded_speakers": stored.get("excluded_speakers", []),
    }


def public_notifications_value(
    value: dict | None, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe a stored section with nothing but what the console needs."""
    settings = stored_settings(value)
    return {
        "enabled": bool(settings["enabled"]),
        "targets": {str(owner): str(service) for owner, service in settings["targets"].items()},
        "tts_entity": settings["tts_entity"],
        "all_speakers": bool(settings["all_speakers"]),
        "confirm_spoken": bool(settings["confirm_spoken"]),
        "excluded_speakers": settings["excluded_speakers"],
        "updated_at": timestamp(updated_at),
        "updated_by": updated_by,
    }


async def read_notifications(engine: AsyncEngine) -> NotificationSettings:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    if row is None:
        return NotificationSettings()
    try:
        return NotificationSettings.model_validate(stored_settings(row["value"]))
    except ValidationError:
        LOGGER.warning("Biflok could not read the saved notification targets; notifications are paused")
        return NotificationSettings()


async def public_notifications(engine: AsyncEngine) -> dict:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    if row is None:
        return public_notifications_value(None)
    return public_notifications_value(row["value"], row["updated_at"], row["updated_by"])


async def save_notifications(engine: AsyncEngine, author: str, data: NotificationSettings) -> dict:
    """Upsert the section and append its snapshot in one transaction."""
    value = data.model_dump(mode="json")
    snapshot = json.dumps(value)
    async with engine.begin() as connection:
        await connection.execute(text("SELECT value FROM settings WHERE key = :key FOR UPDATE"), {"key": KEY})
        saved = (await connection.execute(text("""
            INSERT INTO settings (key, value, updated_by)
            VALUES (:key, CAST(:value AS jsonb), :author)
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = now(),
                updated_by = EXCLUDED.updated_by
            RETURNING value, updated_at, updated_by
        """), {"key": KEY, "value": snapshot, "author": author})).mappings().one()
        await connection.execute(text("""
            INSERT INTO settings_revisions (author, section, snapshot)
            VALUES (:author, :section, CAST(:snapshot AS jsonb))
        """), {"author": author, "section": SECTION, "snapshot": snapshot})
    return public_notifications_value(saved["value"], saved["updated_at"], saved["updated_by"])


async def claim_pending(engine: AsyncEngine, limit: int = 5) -> list[dict]:
    """Pick the delivered jobs a pass should still notify, up to the attempt cap."""
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, owner, person_key, kind, message, notify_attempts, origin_satellite,
                origin_area, outbound_kind, created_at, due_at, speaker_prompt_until, acknowledged_at,
                notify_status, reach_step, reach_next_at, bee_id,
                EXISTS (SELECT 1 FROM person_preferences
                        WHERE person_key = jobs.person_key AND key = 'speaker_fallback_all'
                          AND value = 'true'::jsonb) AS speaker_fallback_all
            FROM jobs
            WHERE status = 'delivered'
                AND acknowledged_at IS NULL
                AND (speaker_prompt_until IS NULL OR speaker_prompt_until <= now())
                AND notify_attempts < :attempts
                AND (COALESCE(notify_status, 'pending') IN ('pending', 'failed')
                     -- Delivered but unanswered: the next step of the person's reach plan.
                     OR (notify_status IN ('sent', 'uncertain') AND reach_next_at <= now()))
            ORDER BY due_at, id LIMIT :limit
        """), {"attempts": MAX_ATTEMPTS, "limit": limit})
        return [dict(row) for row in rows.mappings()]


@dataclass(frozen=True)
class ChannelHealth:
    """One channel's refusal streak, and the hour it is out for when the streak is long."""

    refusals: int = 0
    since: datetime | None = None
    last_refusal: datetime | None = None
    degraded_until: datetime | None = None
    error: str | None = None

    def degraded(self, now: datetime) -> bool:
        """Say whether the channel is still out of the routing at this moment."""
        return self.degraded_until is not None and self.degraded_until > now


CLEARED = ChannelHealth()


def read_stamp(value: Any) -> datetime | None:
    """Read a stored stamp, treating anything unreadable as no stamp at all."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def channel_name(kind: str, target: str) -> str:
    """Name a channel the way the worker's bookkeeping and the overview spell it."""
    return f"{kind}:{target}"


def stored_health(value: Any) -> ChannelHealth:
    """Read one channel's stored health, treating anything unreadable as healthy."""
    if not isinstance(value, Mapping):
        return CLEARED
    refusals = value.get("refusals")
    error = value.get("error")
    return ChannelHealth(
        refusals=refusals if isinstance(refusals, int) and not isinstance(refusals, bool) else 0,
        since=read_stamp(value.get("since")),
        last_refusal=read_stamp(value.get("last_refusal")),
        degraded_until=read_stamp(value.get("degraded_until")),
        error=error if isinstance(error, str) else None,
    )


def stored_health_value(health: ChannelHealth) -> dict:
    """Write one channel's health as the bookkeeping a later pass reads back."""
    return {
        "refusals": health.refusals,
        "since": timestamp(health.since),
        "last_refusal": timestamp(health.last_refusal),
        "degraded_until": timestamp(health.degraded_until),
        "error": health.error,
    }


def public_health(health: ChannelHealth) -> dict:
    """Describe one channel's health with nothing but what the overview needs."""
    return {
        "refusals": health.refusals,
        "since": timestamp(health.since),
        "last_refusal_at": timestamp(health.last_refusal),
        "degraded_until": timestamp(health.degraded_until),
        "error": health.error,
    }


def refused(health: ChannelHealth, when: datetime, error: str | None) -> ChannelHealth:
    """Fold one refusal into a channel's health.

    Three refusals inside an hour take the channel out for that hour; a streak that started
    longer ago than the window is not consecutive, so the count starts again.
    """
    streak = (health.refusals + 1
              if health.since is not None and when - health.since < REFUSAL_WINDOW else 1)
    return ChannelHealth(
        refusals=streak,
        since=health.since if streak > 1 else when,
        last_refusal=when,
        degraded_until=when + DEGRADED_FOR if streak >= DEGRADED_AFTER else health.degraded_until,
        error=error,
    )


async def channel_health(engine: AsyncEngine) -> dict[str, ChannelHealth]:
    """Read the worker's record of the channels that refused recent messages."""
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"),
                                        {"key": HEALTH_KEY})
    stored = value.get("channels") if isinstance(value, Mapping) else None
    if not isinstance(stored, Mapping):
        return {}
    return {str(name): stored_health(entry) for name, entry in stored.items()}


async def note_channel(
    engine: AsyncEngine, kind: str, target: str, *, refusal: str | None = None,
    now: datetime | None = None,
) -> ChannelHealth:
    """Record one attempt against a channel: a refusal counts toward degradation, a send clears it."""
    when = now or datetime.now(timezone.utc)
    name = channel_name(kind, target)
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key FOR UPDATE
        """), {"key": HEALTH_KEY})).mappings().one_or_none()
        stored = row["value"].get("channels") if row is not None and isinstance(row["value"], Mapping) else None
        channels = {str(key): dict(entry) for key, entry in (stored or {}).items()
                    if isinstance(entry, Mapping)}
        if refusal is None:
            channels.pop(name, None)
            health = CLEARED
        else:
            health = refused(stored_health(channels.get(name)), when, refusal)
            channels[name] = stored_health_value(health)
        await connection.execute(text("""
            INSERT INTO settings (key, value, updated_by)
            VALUES (:key, CAST(:value AS jsonb), :author)
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = now(),
                updated_by = EXCLUDED.updated_by
        """), {"key": HEALTH_KEY, "author": HEALTH_WORKER,
               "value": json.dumps({"channels": channels}, separators=(",", ":"), ensure_ascii=False)})
    return health


async def public_channels(engine: AsyncEngine, now: datetime | None = None) -> dict:
    """Describe the channels that are out of the routing, or close to it, for the overview."""
    when = now or datetime.now(timezone.utc)
    health = await channel_health(engine)
    degraded, refusing = [], []
    for name, state in sorted(health.items()):
        if state.degraded(when):
            degraded.append({"channel": name, **public_health(state)})
        elif state.refusals and state.since is not None and when - state.since < REFUSAL_WINDOW:
            # A streak that started longer ago than the window is history, not a refusal in a row.
            refusing.append({"channel": name, **public_health(state)})
    return {"degraded": degraded, "refusing": refusing}


def quiet_hours_cover(hours: Mapping[str, Any] | None, local_time: str | None) -> bool:
    """Say whether a quiet-hours window holds the person's local time."""
    if not hours or local_time is None:
        return False
    start, end = str(hours.get("start") or ""), str(hours.get("end") or "")
    if not start or not end:
        return False
    return start <= local_time < end if start <= end else local_time >= start or local_time < end


def channel_routes(rows: Sequence[Mapping], local_time: str | None) -> list[Route]:
    """Name each of a person's channel rows as a candidate, quiet or not."""
    routes = []
    for row in rows:
        kind, target = str(row["kind"]), str(row["target"])
        # Only a name the service could serve is a candidate, so a stray row cannot
        # become a request path.
        if kind == "ha_notify" and not SERVICE_NAME.fullmatch(target):
            continue
        if kind == "ntfy" and not NTFY_TOPIC.fullmatch(target):
            continue
        if kind == "matrix" and matrix_mode(target) is None:
            LOGGER.warning("A Matrix channel names neither a room nor a Matrix ID; skipping it")
            continue
        presence = str(row.get("presence_entity") or "")
        routes.append(Route(kind, target, quiet_hours_cover(row["quiet_hours"], local_time),
                            presence or None))
    return routes


def chosen_routes(
    choice: str | None, rows: Sequence[Mapping], local_time: str | None,
) -> list[Route]:
    """Resolve a channel token or an exact target against the person's own channels."""
    name = str(choice or "").strip()
    if not name:
        return []
    if name.lower() == CONSOLE:
        return [Route(CONSOLE, CONSOLE_TARGET)]
    kind = CHANNEL_KINDS.get(name.lower())
    chosen = ([row for row in rows if row["kind"] == kind] if kind is not None
              else [row for row in rows if str(row["target"]) == name])
    return channel_routes(chosen, local_time)


async def person_channels(engine: AsyncEngine, person: str) -> Mapping | None:
    """Read a person's timezone, local time, default channel and channels in one query."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT p.timezone,
                to_char(now() AT TIME ZONE p.timezone, 'HH24:MI') AS local_time,
                (SELECT value #>> '{}' FROM person_preferences
                    WHERE person_key = p.key AND key = 'default_channel') AS default_channel,
                (SELECT value FROM person_preferences
                    WHERE person_key = p.key AND key = 'reach_plan') AS reach_plan,
                COALESCE((SELECT jsonb_agg(jsonb_build_object(
                        'kind', c.kind, 'target', c.target, 'priority', c.priority,
                        'quiet_hours', c.quiet_hours, 'presence_entity', c.presence_entity)
                        ORDER BY c.priority, c.target)
                    FROM person_channels c WHERE c.person_key = p.key AND c.enabled), '[]') AS channels
            FROM people p WHERE p.key = :person AND p.enabled
        """), {"person": person})).mappings().first()
    return row


def plan_rule(listed: Mapping | None, job: Mapping) -> reach.ReachRule | None:
    """The person's reach-plan rule for this job's kind, when they set one."""
    if listed is None:
        return None
    return reach.parse(listed.get("reach_plan")).rule(job.get("kind"))


def step_routes(
    channel: str, job: Mapping, rows: Sequence[Mapping], local_time: str | None,
) -> list[Route]:
    """Resolve one reach-plan step to the routes it may deliver through."""
    if channel == "here":
        origin = str(job.get("origin_satellite") or "").strip()
        area = str(job.get("origin_area") or "").strip()
        # A reminder keeps the person's quiet hours in the room too, as in quiet_room.
        personal = channel_routes(rows, local_time)
        quiet = bool(personal) and all(candidate.quiet for candidate in personal)
        here = [Route(SPEAKER, origin, quiet and job.get("kind") == "reminder")] \
            if SATELLITE_ENTITY.fullmatch(origin) else []
        if AREA_SLUG.fullmatch(area):
            here.append(Route(SPEAKER, area, quiet and job.get("kind") == "reminder"))
        return here
    if channel == "speakers":
        return [Route(SPEAKER, ALL_SPEAKERS)]
    return chosen_routes(channel, rows, local_time)


def plan_routes(
    rule: reach.ReachRule, job: Mapping, rows: Sequence[Mapping], local_time: str | None,
) -> list[Route]:
    """Every route of the rule from the step the job is on, each tagged with its step."""
    first = max(0, int(job.get("reach_step") or 0))
    if job.get("speaker_prompt_until") is not None and first == 0 and rule.steps[0].channel == "here":
        # The speaker already asked in the room and nobody answered: that was step one.
        first = 1
    routes: list[Route] = []
    for place in range(first, len(rule.steps)):
        for candidate in step_routes(rule.steps[place].channel, job, rows, local_time):
            routes.append(Route(candidate.kind, candidate.target, candidate.quiet,
                                candidate.presence_entity, place))
    return routes


async def job_rule(engine: AsyncEngine, job: Mapping) -> reach.ReachRule | None:
    """The reach-plan rule that drives this job, unless its schedule named a channel."""
    person = str(job.get("person_key") or "")
    if not person or (await scheduled_placement(engine, job))[0] is not None:
        return None
    return plan_rule(await person_channels(engine, person), job)


async def schedule_next_step(engine: AsyncEngine, job: Mapping, rule: reach.ReachRule,
                             step: int) -> None:
    """After step ``step`` delivered, set when the next step runs if nobody answers."""
    following = step + 1
    due = following < len(rule.steps) and reach.escalates(job.get("kind"))
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE jobs SET reach_step = :following,
                reach_next_at = CASE WHEN CAST(:due AS boolean)
                    THEN now() + make_interval(mins => :wait) ELSE NULL END
            WHERE id = :id AND acknowledged_at IS NULL AND notify_status IN ('sent', 'uncertain')
        """), {"id": job["id"], "following": following, "due": due,
               "wait": rule.steps[step].wait_minutes})
    if due:
        LOGGER.info(json.dumps({"event": "biflok.delivery.escalation_scheduled", "job_id": job["id"],
                                "step": following, "wait_minutes": rule.steps[step].wait_minutes}))


async def end_escalation(engine: AsyncEngine, job_id: int) -> None:
    """Stop escalating a job whose remaining steps had nothing left to deliver through."""
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE jobs SET reach_next_at = NULL WHERE id = :id"),
                                 {"id": job_id})


async def scheduled_placement(
    engine: AsyncEngine, job: Mapping,
) -> tuple[str | None, str | None]:
    """Read the channel and the kind the job's own schedule asked for, if it came from one."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT s.channel, s.kind FROM jobs j JOIN schedules s ON s.id = j.schedule_id
            WHERE j.id = :id
        """), {"id": job.get("id")})).mappings().first()
    return (row["channel"], row["kind"]) if row is not None else (None, None)


async def route(engine: AsyncEngine, person: str | None, job: Mapping) -> list[Route]:
    """Order a job's delivery candidates, each channel once.

    The plan's order: the schedule's own channel, the person's default_channel, their
    enabled channels by priority, and the legacy owner target last. A candidate whose
    quiet hours cover the person's local time is marked quiet rather than dropped, so a
    pass can defer it and still know whether anything else might work. A channel that is
    degraded after refusing its last messages is skipped until its hour is up. A job
    without a person falls straight to the legacy target.
    """
    listed = await person_channels(engine, person) if person else None
    rows = tuple(listed["channels"]) if listed is not None else ()
    local_time = listed["local_time"] if listed is not None else None
    health = await channel_health(engine)
    now = datetime.now(timezone.utc)
    ordered: list[Route] = []
    seen: set[tuple[str, str]] = set()

    def offer(candidates: Iterable[Route]) -> None:
        for candidate in candidates:
            if (candidate.kind, candidate.target) in seen:
                continue
            state = health.get(channel_name(candidate.kind, candidate.target))
            if state is not None and state.degraded(now):
                LOGGER.info(json.dumps({
                    "event": "biflok.delivery.degraded",
                    "channel": channel_name(candidate.kind, candidate.target),
                    "until": timestamp(state.degraded_until),
                }))
                continue
            seen.add((candidate.kind, candidate.target))
            ordered.append(candidate)

    scheduled = (await scheduled_placement(engine, job))[0]
    rule = plan_rule(listed, job) if scheduled is None else None
    if rule is not None:
        # The person's reach plan for this kind decides, from the step the job is on; the
        # rest of their channels are not tried behind it.
        offer(plan_routes(rule, job, rows, local_time))
        return ordered
    offer(chosen_routes(scheduled, rows, local_time))
    if listed is not None:
        offer(chosen_routes(listed["default_channel"], rows, local_time))
    offer(channel_routes(rows, local_time))
    settings = await read_notifications(engine)
    if legacy := settings.targets.get(str(job.get("owner") or "")):
        offer([Route("ha_notify", legacy)])
    return ordered


def plan_label(kind: str, target: str, mode: str | None) -> str:
    """Name one delivery route the way a person reads it in the console."""
    if kind == "matrix":
        return (f"Matrix direct message from the bot to {target}" if mode == "dm"
                else f"Matrix room {target}")
    if kind == "ha_notify":
        return f"Home Assistant notification {target}"
    if kind == SPEAKER:
        return f"Speaker {target}"
    if kind == CONSOLE:
        return "This console"
    if kind == DESKTOP:
        return "Desktop Bee on your computer (when it is running)"
    return f"{kind} {target}"


async def delivery_plan(engine: AsyncEngine, box: SecretBox | None, person: str) -> dict:
    """Where this person's reminders would go, in the order delivery would try them.

    The console asks this so "where do my reminders go" is answered by the code that
    delivers them, rather than by a second copy of the ordering rules.
    """
    listed = await person_channels(engine, person)
    settings = await read_notifications(engine)
    rows = tuple(listed["channels"]) if listed is not None else ()
    local_time = listed["local_time"] if listed is not None else None
    default = str(listed["default_channel"] or "") if listed is not None else ""
    bot = None
    if box is not None:
        from .matrix_bot import read_matrix_bot
        try:
            bot = await read_matrix_bot(engine, box)
        except SecretStorageUnavailable:
            bot = None
    house = False
    if box is not None:
        try:
            home = await read_home_assistant(engine, box)
            house = bool(home.url and home.token)
        except SecretStorageUnavailable:
            house = False

    routes: list[dict] = []
    seen: set[tuple[str, str]] = set()

    async def offer(candidates: Iterable[Route], source: str) -> None:
        for candidate in candidates:
            if (candidate.kind, candidate.target) in seen:
                continue
            seen.add((candidate.kind, candidate.target))
            kind, target = candidate.kind, candidate.target
            mode = matrix_mode(target) if kind == "matrix" else None
            usable, reason = True, None
            if kind == "matrix" and mode == "dm":
                usable = bot is not None and bot_problem(bot) is None
                reason = None if usable else (bot_problem(bot) if bot is not None else BOT_UNREADABLE)
            elif kind == "matrix":
                usable = box is not None and await matrix_account(engine, box, person) is not None
                reason = None if usable else "Connect your own Matrix account to post in this room."
            elif kind in {"ha_notify", SPEAKER}:
                usable = house
                reason = None if usable else "The Home Assistant connection is not set up."
            elif kind in HTTP_CHANNELS:
                usable = box is not None and await http_account(engine, box, person, kind) is not None
                reason = None if usable else f"Connect a {kind} account for this person."
            elif kind == DESKTOP:
                from .desktop import notices as desktop_notices
                usable = await desktop_notices.reachable(engine, person)
                reason = None if usable else DESKTOP_OFFLINE
            priority = next((int(row["priority"]) for row in rows
                             if str(row["kind"]) == kind and str(row["target"]) == target), None)
            routes.append({
                "kind": kind, "target": target, "mode": mode, "source": source,
                "priority": priority, "quiet": candidate.quiet, "usable": usable,
                "reason": reason, "label": plan_label(kind, target, mode),
            })

    await offer(chosen_routes(default, rows, local_time), "default")
    await offer(channel_routes(rows, local_time), "priority")
    if legacy := settings.targets.get(person):
        await offer([Route("ha_notify", legacy)], "legacy")

    notes: list[str] = []
    if not settings.enabled:
        notes.append("Delivery is switched off on the server, so no channel sends.")
    if default and not any(route["source"] == "default" for route in routes):
        notes.append(f"Your default is {default}, but no channel of that kind is set up.")
    if not routes:
        notes.append("No channel is set up for this person, so nothing is delivered.")
    plan = reach.parse(listed.get("reach_plan")) if listed is not None else reach.EMPTY
    return {
        "person": person,
        "notify_enabled": bool(settings.enabled),
        "reach": {kind: reach.describe(kind, rule) for kind, rule in plan.rules.items()},
        "default_channel": default or None,
        "routes": routes,
        "notes": notes,
    }


async def record(
    engine: AsyncEngine, job_id: int, status: str, error: str | None, *,
    channel: str | None = None,
) -> None:
    if status not in STATUSES:
        raise ValueError(f"{status!r} is not a notification status")
    async with engine.begin() as connection:
        await connection.execute(text("""
            UPDATE jobs SET notify_status = :status,
                notify_error = :error,
                notify_channel = COALESCE(:channel, notify_channel),
                notified_at = CASE WHEN CAST(:sent AS boolean) THEN now() ELSE notified_at END,
                notify_attempts = notify_attempts
                    + CASE WHEN CAST(:counted AS boolean) THEN 1 ELSE 0 END
            WHERE id = :id
        """), {
            "id": job_id, "status": status, "error": error, "channel": channel,
            "sent": status == "sent", "counted": status in COUNTED,
        })
    LOGGER.info(json.dumps({
        "event": "biflok.delivery", "job_id": job_id, "outcome": status,
        "channel_kind": channel.partition(":")[0] if channel else None,
    }))


def record_attempt(job_id: int, where: Route, attempt: Delivery) -> None:
    """Log one channel attempt, so a channel the pass walked past is still on the record."""
    LOGGER.info(json.dumps({
        "event": "biflok.delivery.attempt", "job_id": job_id, "outcome": attempt.status,
        "channel": f"{where.kind}:{where.target}", "http_status": attempt.code,
        "error": attempt.error,
    }, ensure_ascii=False))


async def send_notification(
    client: httpx.AsyncClient, service: str, title: str, message: str,
) -> tuple[str, str | None]:
    """Post one notification and say whether Home Assistant confirmed it."""
    try:
        response = await client.post(f"/api/services/notify/{service}", json={"title": title, "message": message})
    except httpx.TimeoutException:
        return "uncertain", "Home Assistant did not confirm the notification in time."
    except httpx.HTTPError:
        return "failed", "Could not reach Home Assistant."
    if response.is_success:
        return "sent", None
    if 400 <= response.status_code < 500:
        return "failed", f"Home Assistant refused the notification (HTTP {response.status_code})."
    return "uncertain", f"Home Assistant accepted the request but did not confirm it (HTTP {response.status_code})."


async def presence_home(client: httpx.AsyncClient, entity: str) -> bool:
    """Say whether a person's presence entity is home; anything unreadable counts as away."""
    if not ENTITY_ID.fullmatch(entity):
        LOGGER.warning("A speaker channel names a presence entity Home Assistant cannot serve; skipping it")
        return False
    try:
        response = await client.get(f"/api/states/{entity}")
    except httpx.TimeoutException:
        LOGGER.warning("Home Assistant did not answer whether the person is home in time; skipping the speaker")
        return False
    except httpx.HTTPError:
        LOGGER.warning("Could not reach Home Assistant to read the presence entity; skipping the speaker")
        return False
    if not response.is_success:
        LOGGER.warning("Home Assistant answered %s for the presence entity; skipping the speaker",
                       response.status_code)
        return False
    try:
        state = response.json()
    except ValueError:
        LOGGER.warning("Home Assistant answered with something unreadable for the presence "
                       "entity; skipping the speaker")
        return False
    home = isinstance(state, dict) and state.get("state") == "home"
    if not home:
        LOGGER.info("The person is not home, so the reminder waits for another channel")
    return home


async def send_speaker(
    client: httpx.AsyncClient, route: Route, message: str, tts_entity: str | None,
) -> tuple[str | None, str | None]:
    """Announce a reminder through a satellite or a media player.

    A ``None`` status means nothing was sent: the person is away, or the channel cannot
    speak, so the pass moves on to the next candidate without recording an outcome.
    """
    if route.presence_entity is not None and not await presence_home(client, route.presence_entity):
        return None, None
    if route.target.startswith(MEDIA_PLAYER):
        if tts_entity is None:
            LOGGER.warning("A media player speaker channel needs a TTS entity in the notification "
                           "settings; skipping it")
            return None, None
        path = "/api/services/tts/speak"
        payload = {"entity_id": tts_entity, "media_player_entity_id": route.target, "message": message}
    elif route.target.startswith(SATELLITE):
        path = "/api/services/assist_satellite/announce"
        payload = {"entity_id": route.target, "message": message}
    else:
        path = "/api/services/assist_satellite/announce"
        payload = {"area_id": route.target, "message": message}
    try:
        response = await client.post(path, json=payload,
                                     timeout=httpx.Timeout(broadcast.SPEAKER_TIMEOUT))
    except httpx.TimeoutException:
        return "uncertain", "Home Assistant did not confirm the announcement in time."
    except httpx.HTTPError:
        return "failed", "Could not reach Home Assistant."
    if response.is_success:
        return "sent", None
    if 400 <= response.status_code < 500:
        return "failed", f"Home Assistant refused the announcement (HTTP {response.status_code})."
    return "uncertain", f"Home Assistant accepted the announcement but did not confirm it (HTTP {response.status_code})."


async def test_speaker_channel(
    client: httpx.AsyncClient, route: Route, tts_entity: str | None, blocked: set[str],
) -> Delivery:
    """Test a saved speaker route without falling back to other channels."""
    target = route.target
    if target in blocked:
        return Delivery("skipped", "This speaker target is blocked in Home Assistant settings.")
    message = "This is a test notification from Biflok."
    if SATELLITE_ENTITY.fullmatch(target) or re.fullmatch(r"media_player\.[a-z0-9_]+", target):
        status, error = await send_speaker(client, route, message, tts_entity)
        if status is None:
            return Delivery("skipped", "The speaker channel is unavailable or its presence check is unsatisfied.")
        return Delivery(status, error)
    if not AREA_SLUG.fullmatch(target):
        return Delivery("skipped", "Choose a Home Assistant speaker entity or area ID.")
    if route.presence_entity is not None and not await presence_home(client, route.presence_entity):
        return Delivery("skipped", "The speaker channel's presence check is unsatisfied.")
    # Resolve area membership before dispatch so Home Assistant cannot expand the
    # area target to a blocked satellite.
    try:
        template = "{{ area_entities(" + json.dumps(target) + ") | tojson }}"
        response = await client.post("/api/template", json={"template": template})
        response.raise_for_status()
        members = response.json()
    except (httpx.HTTPError, ValueError):
        return Delivery("failed", "Could not read the Home Assistant area's speakers.")
    if not isinstance(members, list):
        return Delivery("failed", "Home Assistant returned an invalid speaker list.")
    targets = sorted({entity for entity in members if isinstance(entity, str)
                      and SATELLITE_ENTITY.fullmatch(entity) and entity not in blocked})
    if not targets:
        return Delivery("skipped", "There are no unblocked Assist satellites in this area.")
    if len(targets) > broadcast.MAX_SATELLITES:
        return Delivery("skipped", "Choose an area with fewer Assist satellites.")
    results = await broadcast.announce(client, message, targets)
    reached = sum(result["status"] == "sent" for result in results)
    if reached != len(targets):
        return Delivery("uncertain", f"Home Assistant confirmed {reached} of {len(targets)} speaker tests.")
    return Delivery("sent")


async def send_matrix(
    url: str, token: str, room: str, job_id: int | str, message: str, *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Delivery:
    if not MATRIX_ROOM.fullmatch(room):
        return Delivery("failed", "The Matrix channel does not name a room.")
    async with httpx.AsyncClient(
        base_url=url, headers={"Authorization": f"Bearer {token}"}, trust_env=False,
        timeout=httpx.Timeout(10, connect=5), transport=transport,
    ) as client:
        try:
            if room.startswith("#"):
                found = await client.get(f"/_matrix/client/v3/directory/room/{quote(room, safe='')}")
                room_id = found.json().get("room_id") if found.is_success else None
                if not isinstance(room_id, str):
                    return Delivery("failed", f"The Matrix room alias {room} does not resolve to a room.")
                room = room_id
            path = f"/_matrix/client/v3/rooms/{quote(room, safe='')}/send/m.room.message/biflok-{job_id}"
            response = await client.put(path, json={"msgtype": "m.text", "body": message})
        except (httpx.HTTPError, ValueError):
            return Delivery("failed", "Could not confirm delivery to the Matrix homeserver.")
    if response.is_success:
        event_id = matrix_event_id(response)
        return Delivery("sent", detail={"event_id": event_id} if event_id else None)
    if response.status_code == 403:
        return Delivery("failed", ("The Matrix homeserver refused the message (HTTP 403): the account "
                                   "is not in that room."), response.status_code)
    return Delivery("failed", f"The Matrix homeserver returned HTTP {response.status_code}.",
                    response.status_code)


async def send_ntfy(
    url: str, token: str | None, topic: str, title: str, message: str, *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str | None]:
    """Publish one message to an Ntfy topic, with the token only when the server wants one."""
    headers = {"Title": title}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10, connect=5), trust_env=False, transport=transport,
    ) as client:
        try:
            response = await client.post(f"{url.rstrip('/')}/{quote(topic, safe='')}",
                                         content=message.encode(), headers=headers)
        except httpx.TimeoutException:
            return "uncertain", "Ntfy did not confirm the notification in time."
        except httpx.HTTPError:
            return "failed", "Could not reach the Ntfy server."
    if response.is_success:
        return "sent", None
    if 400 <= response.status_code < 500:
        return "failed", f"The Ntfy server refused the notification (HTTP {response.status_code})."
    return "uncertain", (f"The Ntfy server accepted the request but did not confirm it "
                         f"(HTTP {response.status_code}).")


async def send_gotify(
    url: str, token: str, title: str, message: str, *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str | None]:
    """Push one message through a Gotify app token."""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10, connect=5), trust_env=False, transport=transport,
    ) as client:
        try:
            # The token travels as a header: a query string would land in every request log.
            response = await client.post(f"{url.rstrip('/')}/message", headers={"X-Gotify-Key": token},
                                         json={"title": title, "message": message, "priority": 5})
        except httpx.TimeoutException:
            return "uncertain", "Gotify did not confirm the notification in time."
        except httpx.HTTPError:
            return "failed", "Could not reach the Gotify server."
    if response.is_success:
        return "sent", None
    if 400 <= response.status_code < 500:
        return "failed", f"Gotify refused the notification (HTTP {response.status_code})."
    return "uncertain", (f"Gotify accepted the request but did not confirm it "
                         f"(HTTP {response.status_code}).")


async def http_account(
    engine: AsyncEngine, box: SecretBox | None, person: str, kind: str,
) -> tuple[str, str | None] | None:
    """The URL and token of a person's enabled Ntfy or Gotify account, ready to push to.

    Ntfy topics may be public, so its account may keep no token; a Gotify app cannot answer
    without one, so an account whose token cannot be read is treated as missing.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT a.config->>'url' AS url, a.secret FROM person_accounts a
            JOIN people p ON p.key = a.person_key
            WHERE a.person_key = :person AND p.enabled AND a.kind = :kind AND a.enabled
                AND COALESCE(a.config->>'url', '') <> ''
            ORDER BY a.verified_at DESC NULLS LAST, a.id LIMIT 1
        """), {"person": person, "kind": kind})).mappings().first()
    if row is None:
        return None
    token = None
    if row["secret"] is not None and box is not None:
        try:
            token = box.decrypt(row["secret"])
        except SecretStorageUnavailable:
            token = None
    if not token and kind == "gotify":
        return None
    return row["url"], token


async def matrix_account(engine: AsyncEngine, box: SecretBox, person: str) -> tuple[str, str] | None:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT a.config->>'url' AS url, a.secret FROM person_accounts a
            JOIN people p ON p.key = a.person_key
            WHERE a.person_key = :person AND p.enabled AND a.kind = 'matrix' AND a.enabled
                AND a.secret IS NOT NULL AND COALESCE(a.config->>'url', '') <> ''
            ORDER BY a.verified_at DESC NULLS LAST, a.id LIMIT 1
        """), {"person": person})).mappings().first()
    if row is None:
        return None
    try:
        return row["url"], box.decrypt(row["secret"])
    except SecretStorageUnavailable:
        return None


def bot_problem(bot) -> str | None:
    """Why the bot cannot write a direct message, or None when it can."""
    if not bot.enabled or bot.token is None or not bot.url:
        return BOT_OFF
    if bot.user_id is None:
        return BOT_SIGNED_OUT
    return None


async def send_matrix_dm(
    engine: AsyncEngine, box: SecretBox, mxid: str, job_id: int | str, message: str, *,
    transport: httpx.AsyncBaseTransport | None = None, rooms: dict[str, str] | None = None,
    detail: dict[str, str] | None = None,
) -> tuple[str, str | None]:
    """Write one reminder into the bot's direct room with a person, opening it if needed.

    A configuration gap (bot off, no token, no sign-in) is ``skipped`` and spends no
    attempt; a homeserver that refuses or fails is ``failed`` and is retried.
    """
    # matrix_bot imports conversation, which imports this module, so the import waits
    # until a delivery actually needs a direct message.
    from .matrix_bot import SEND_PATH, BotConflict, dm_room, join_room, read_matrix_bot

    if not MATRIX_USER.fullmatch(mxid):
        return "skipped", NOT_A_MATRIX_ID
    try:
        bot = await read_matrix_bot(engine, box)
    except SecretStorageUnavailable:
        return "skipped", BOT_UNREADABLE
    if problem := bot_problem(bot):
        return "skipped", problem
    assert bot.url is not None and bot.token is not None and bot.user_id is not None
    room = (rooms or {}).get(mxid)
    async with httpx.AsyncClient(
        base_url=bot.url, verify=bot.verify_tls, trust_env=False, transport=transport,
        timeout=MATRIX_DM_TIMEOUT,
        headers={"Authorization": f"Bearer {bot.token.get_secret_value()}"},
    ) as client:
        try:
            if room is None:
                room = await dm_room(client, mxid, me=bot.user_id)
                if rooms is not None:
                    rooms[mxid] = room
            path = SEND_PATH.format(room=quote(room, safe=""),
                                    txn=quote(f"biflok-{job_id}", safe=""))
            payload = {"msgtype": "m.text", "body": message[:2048]}
            response = await client.put(path, json=payload)
            if response.status_code == 403 and await join_room(client, room):
                # The bot was let back into the room, so the one message is retried.
                response = await client.put(path, json=payload)
        except BotConflict:
            return "failed", "The homeserver did not create a room to deliver the message in."
        except httpx.HTTPStatusError as error:
            return "failed", (f"The Matrix homeserver refused to find or open a direct room "
                              f"(HTTP {error.response.status_code}).")
        except httpx.TimeoutException:
            return "uncertain", "The Matrix homeserver did not confirm the message in time."
        except httpx.HTTPError:
            return "failed", "Could not reach the Matrix homeserver."
    if response.is_success:
        if detail is not None and (event_id := matrix_event_id(response)):
            detail["event_id"] = event_id
        return "sent", None
    return "failed", f"The Matrix homeserver returned HTTP {response.status_code}."


async def playback_targets(
    engine: AsyncEngine, settings: NotificationSettings, job: Mapping,
    client: httpx.AsyncClient | None, house: Callable[[], Awaitable[list[str] | None]],
) -> list[str]:
    """Say where a due timer or reminder should be heard first, in order.

    The speaker that took the request answers it, unless the person asked for every
    speaker or the schedule named a channel of its own. Only a request that was spoken
    has a room to answer in; a job a console or an admin created keeps channel routing.
    A satellite Home Assistant no longer lists is left out, so the room it sat in gets
    that turn instead.
    """
    if client is None or job.get("kind") not in {"timer", "reminder"}:
        return []
    origin = str(job.get("origin_satellite") or "").strip()
    area = str(job.get("origin_area") or "").strip()
    if not (SATELLITE_ENTITY.fullmatch(origin) or AREA_SLUG.fullmatch(area)):
        return []
    if job.get("notify_attempts"):
        # The room is tried once. A speaker that did not answer must not spend the
        # retries the person's own channels need.
        return []
    channel, kind = await scheduled_placement(engine, job)
    if channel is not None or kind not in (None, "reminder"):
        return []
    if settings.all_speakers:
        excluded = set(settings.excluded_speakers)
        return [target for target in await house() or [] if target not in excluded][:broadcast.MAX_SATELLITES]
    listed = await house() if SATELLITE_ENTITY.fullmatch(origin) else None
    targets = [origin] if origin and (listed is None or origin in listed) else []
    return targets + ([area] if AREA_SLUG.fullmatch(area) else [])


def notification_title(kind: str) -> str:
    return TITLES.get(kind, "Biflok")


def announcement_text(job: Mapping) -> str:
    """Say a timer as an announcement; a reminder already says what it is about.

    A timer's message is its label, which is what the Jobs list shows. Once it is due
    the person should hear that the time is up, and what it was for when they named it.
    """
    message = str(job.get("message") or "")
    if job.get("kind") != "timer":
        return message
    label = message.strip()
    if label.casefold() in {"", "timer", "alarm", "countdown"}:
        return "Time's up!"
    name = label if "timer" in label.casefold() else f"{label} timer"
    return f"Time's up! {name[:1].upper()}{name[1:]}."


def outbound_kind(job: Mapping) -> str:
    """Why the assistant sent this message: a reminder, an opted-in brief, or a notification."""
    if job.get("outbound_kind"):
        return str(job["outbound_kind"])
    return OUTBOUND_KINDS.get(str(job.get("kind") or ""), "notify")


def outbound_channel(kind: str) -> str:
    """The channel a delivered message went out on, as a transcript row names it."""
    return OUTBOUND_CHANNELS.get(kind, "api")


async def remember_outbound(
    engine: AsyncEngine, *, person_key: str | None, channel: str, text: str, outbound_kind: str,
    assistant_id: str | None = None, room_id: str | None = None, satellite_id: str | None = None,
) -> None:
    """Write a message we delivered into the transcript, when memory v2 keeps one.

    The message is already on its way to the person, so nothing here may fail the delivery:
    the switches and the write are best effort, and a message nobody owns goes to the room
    or the satellite it was spoken into.
    """
    try:
        settings = await memory_v2_settings.load(engine)
        if not settings.enabled:
            return
        if person_key is None and room_id is None and satellite_id is None:
            return
        assistant = assistant_id or await assistants.chosen(engine, person_key)
        async with engine.begin() as connection:
            await transcript.record_outbound(
                connection, person_key=person_key, assistant_id=assistant, channel=channel,
                text=text, outbound_kind=outbound_kind, room_id=room_id, satellite_id=satellite_id,
            )
    except Exception:  # noqa: BLE001 - the message was sent; the transcript is a nicety
        LOGGER.warning("Could not write a delivered message into the transcript", exc_info=True)


async def remember_sent(
    engine: AsyncEngine, job: Mapping, status: str, where: Route, text: str,
) -> None:
    """Remember one delivered job message in the thread of the person, or of the place."""
    if status != "sent":
        return
    person = str(job.get("person_key") or job.get("owner") or "") or None
    room = where.target if where.kind == "matrix" and where.target.startswith("!") else None
    satellite = (where.target if where.kind == SPEAKER and SATELLITE_ENTITY.fullmatch(where.target)
                 else None)
    await remember_outbound(
        engine, person_key=person, channel=outbound_channel(where.kind), text=text,
        outbound_kind=outbound_kind(job), room_id=room, satellite_id=satellite,
    )



ROOM_OWNER = "household:"
ROOM_UNANSWERED = "Nobody confirmed the room timer on any speaker."
ROOM_QUIET = "Nobody confirmed the room timer at its speaker, and quiet hours keep the other speakers silent."
ROOM_NO_FALLBACK = "Nobody confirmed the room timer at its speaker, and there is no other speaker to ask."


def room_timer(job: Mapping) -> bool:
    """A timer that belongs to the room it was set in, not to a person (turns 1741, 1742).

    Nobody's phone or console is behind it: it is asked on its own speaker, then on the
    household's fallback speakers, and nowhere else.
    """
    return (job.get("kind") == "timer" and not job.get("person_key")
            and str(job.get("owner") or "").startswith(ROOM_OWNER)
            and bool(SATELLITE_ENTITY.fullmatch(str(job.get("origin_satellite") or ""))))


async def room_timer_preferences(engine: AsyncEngine) -> tuple[list[str], bool]:
    """The household's room-timer fallback speakers, and whether its quiet hours hold now."""
    preferences, _ = await conversation_settings.get(engine)
    quiet = False
    if preferences.quiet_hours is not None:
        locale = await locale_settings.get(engine)
        try:
            zone: Any = ZoneInfo(locale.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            zone = timezone.utc
        quiet = quiet_hours_cover(preferences.quiet_hours.model_dump(),
                                  datetime.now(zone).strftime("%H:%M"))
    return list(preferences.room_timer_fallback_speakers), quiet


async def area_satellites(client: httpx.AsyncClient, area: str) -> list[str]:
    """The Assist satellites Home Assistant places in an area; none when it cannot say."""
    try:
        template = "{{ area_entities(" + json.dumps(area) + ") | tojson }}"
        response = await client.post("/api/template", json={"template": template})
        response.raise_for_status()
        members = response.json()
    except (httpx.HTTPError, ValueError):
        LOGGER.warning("Could not read the speakers of a room-timer fallback area")
        return []
    if not isinstance(members, list):
        return []
    return sorted({entity for entity in members
                   if isinstance(entity, str) and SATELLITE_ENTITY.fullmatch(entity)})


async def room_fallback_targets(
    client: httpx.AsyncClient, entries: Iterable[str], *, listed: list[str] | None,
    skip: set[str],
) -> list[str]:
    """Resolve the fallback setting (areas or satellites) to satellites, in the saved order.

    A blocked, excluded or originating speaker is left out; so is one Home Assistant does
    not list right now, when it lists any.
    """
    resolved: list[str] = []
    for entry in entries:
        if SATELLITE_ENTITY.fullmatch(entry):
            members = [entry]
        elif AREA_SLUG.fullmatch(entry):
            members = await area_satellites(client, entry)
        else:
            continue
        for member in members:
            if member in resolved or member in skip or (listed and member not in listed):
                continue
            resolved.append(member)
    return resolved[:broadcast.MAX_SATELLITES]


async def begin_room_fallback(engine: AsyncEngine, job_id: int) -> datetime | None:
    """Claim the one fallback round of a room timer, with a lease long enough for a question."""
    async with engine.begin() as connection:
        return await connection.scalar(text("""
            UPDATE jobs SET speaker_prompt_until = now() + make_interval(secs => :seconds),
                speaker_fallback_at = now()
            WHERE id = :id AND status = 'delivered' AND acknowledged_at IS NULL
              AND speaker_fallback_at IS NULL
              AND (speaker_prompt_until IS NULL OR speaker_prompt_until <= now())
              AND COALESCE(notify_status, 'pending') IN ('pending', 'failed')
            RETURNING speaker_prompt_until
        """), {"id": job_id, "seconds": speaker_feedback.LEASE_SECONDS})


async def room_timer_fallback(
    engine: AsyncEngine, client: httpx.AsyncClient, settings: NotificationSettings,
    job: dict, targets: list[str], *, quiet: bool, counts: dict[str, int],
) -> None:
    """Ask the fallback speakers at once whether anyone heard a room timer.

    The first speaker that hears a yes acknowledges it. When none does, or quiet hours
    hold, or there is nobody else to ask, the job ends ``uncertain`` and is not retried.
    """
    origin = str(job["origin_satellite"])
    if quiet or not targets:
        if await still_unacknowledged(engine, job["id"]):
            await record(engine, job["id"], "uncertain", ROOM_QUIET if quiet else ROOM_NO_FALLBACK,
                         channel=f"{SPEAKER}:{origin}")
            counts["uncertain"] += 1
        return
    deadline = await begin_room_fallback(engine, job["id"])
    if deadline is None:
        return
    message = announcement_text(job)
    question = speaker_feedback.confirmation_text(job, message)
    outcomes = await asyncio.gather(*(speaker_feedback.ask(client, target, question) for target in targets))
    heard = next((target for target, outcome in zip(targets, outcomes) if outcome == "received"), None)
    if heard is None:
        for target, outcome in zip(targets, outcomes):
            if outcome == "unavailable" and await still_unacknowledged(engine, job["id"]):
                # A speaker that cannot ask a question can still play the plain alert.
                await send_speaker(client, Route(SPEAKER, target), message, settings.tts_entity)
    if not await speaker_feedback.finish(engine, job["id"], deadline, heard or origin,
                                         received=heard is not None):
        return
    if heard is not None:
        counts["sent"] += 1
        await remember_sent(engine, job, "sent", Route(SPEAKER, heard), message)
        return
    await record(engine, job["id"], "uncertain", ROOM_UNANSWERED, channel=f"{SPEAKER}:{origin}")
    counts["uncertain"] += 1


def quiet_room(job: Mapping, candidates: list[Route]) -> bool:
    personal = [candidate for candidate in candidates if candidate.kind != CONSOLE]
    return job["kind"] == "reminder" and bool(personal) and all(candidate.quiet for candidate in personal)

async def still_unacknowledged(engine: AsyncEngine, job_id: int) -> bool:
    async with engine.connect() as connection:
        return bool(await connection.scalar(text("""
            SELECT acknowledged_at IS NULL FROM jobs WHERE id = :id
        """), {"id": job_id}))


async def notify_pending(
    engine: AsyncEngine, client_factory: Callable[[], httpx.AsyncClient | None], *, limit: int = 5,
    box: SecretBox | None = None, transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, int]:
    """Walk each due job's channels once; every outcome is recorded so nothing is sent twice."""
    counts = {status: 0 for status in COUNTS}
    # One direct room per person per pass, so a batch of reminders does not scan the
    # bot's rooms once each (and cannot open a second room while the first is in flight).
    dm_rooms: dict[str, str] = {}
    settings = await read_notifications(engine)
    if not settings.enabled:
        return counts
    pending = await claim_pending(engine, limit=limit)
    if not pending:
        return counts
    client = client_factory()
    house: list[str] | None = []
    listed = False

    async def speakers() -> list[str] | None:
        """List the house's satellites once per pass, and only when a job needs them."""
        nonlocal house, listed
        if not listed:
            listed = True
            try:
                house = await broadcast.satellites(client) if client is not None else []
            except (httpx.HTTPError, ValueError):
                LOGGER.warning("Could not list the speakers; using the person's channels instead")
                house = None
        return house

    blocked: set[str] = set()
    rooms = client is not None and any(room_timer(job) for job in pending)
    rules = {job["id"]: await job_rule(engine, job) for job in pending}
    # A reach plan may speak in the room or the whole house, so it needs the blocklist too.
    planned = any(rule is not None for rule in rules.values())
    if client is not None and (settings.confirm_spoken or settings.all_speakers or rooms or planned):
        _, policy = await public_home_assistant_sections(engine)
        blocked = set(policy["blocklist"])

    routes = {job["id"]: await route(engine, job["person_key"], job) for job in pending}
    handled: set[int] = set()

    async def prompt(job: dict, origin: str, available: bool) -> None:
        deadline = await speaker_feedback.begin(engine, job["id"])
        if deadline is None:
            handled.add(job["id"])
            return
        text = announcement_text(job)
        outcome = (await speaker_feedback.ask(client, origin, speaker_feedback.confirmation_text(job, text))
                   if available else "missed")
        if outcome == "unavailable" and await still_unacknowledged(engine, job["id"]):
            # Older or unavailable question services can still play a plain timer alert.
            await send_speaker(client, Route(SPEAKER, origin), text, settings.tts_entity)
        received = outcome == "received"
        if not await speaker_feedback.finish(engine, job["id"], deadline, origin, received=received):
            handled.add(job["id"])
            return
        job["speaker_prompt_until"] = deadline
        if received:
            handled.add(job["id"])
            counts["sent"] += 1
            await remember_sent(engine, job, "sent", Route(SPEAKER, origin), text)

    # Ask on different satellites in parallel, with at most one open question per satellite.
    # A room timer always asks at its own speaker, which rings whatever the quiet hours say.
    if (settings.confirm_spoken or rooms) and client is not None:
        questions: list[tuple[dict, str, bool]] = []
        used: set[str] = set()
        for job in pending:
            origin = str(job.get("origin_satellite") or "")
            if not (settings.confirm_spoken or room_timer(job)):
                continue
            rule = rules[job["id"]]
            if (job["kind"] not in {"timer", "reminder"} or job.get("speaker_prompt_until") is not None
                    or job["notify_attempts"] or not SATELLITE_ENTITY.fullmatch(origin) or origin in blocked
                    or quiet_room(job, routes[job["id"]])
                    # A reach plan asks in the room only when the room is the step it is on.
                    or (rule is not None and (int(job.get("reach_step") or 0) != 0
                                              or rule.steps[0].channel != "here"))):
                continue
            channel, kind = await scheduled_placement(engine, job)
            if channel is not None or kind not in (None, "reminder"):
                continue
            listed_targets = await speakers()
            if origin in used:
                handled.add(job["id"])
                continue
            used.add(origin)
            questions.append((job, origin, listed_targets is None or origin in listed_targets))
        await asyncio.gather(*(prompt(job, origin, available) for job, origin, available in questions))

    if rooms and client is not None:
        # A room timer nobody answered at its own speaker (or whose speaker is blocked) is
        # asked on the fallback speakers at once, one open question per speaker; it never
        # reaches a person's channels (turns 1741, 1742).
        waiting = [job for job in pending if room_timer(job) and job["id"] not in handled
                   and (job.get("speaker_prompt_until") is not None or job["origin_satellite"] in blocked)]
        if waiting:
            entries, quiet = await room_timer_preferences(engine)
            listed_targets = await speakers()
            busy: set[str] = set()
            fallbacks: list[tuple[dict, list[str]]] = []
            for job in waiting:
                handled.add(job["id"])
                if not await still_unacknowledged(engine, job["id"]):
                    continue
                skip = blocked | set(settings.excluded_speakers) | {job["origin_satellite"]}
                targets = [] if quiet else await room_fallback_targets(
                    client, entries, listed=listed_targets, skip=skip)
                if targets and not set(targets) - busy:
                    continue  # Every fallback speaker is already asking; the next pass gets it.
                targets = [target for target in targets if target not in busy]
                busy.update(targets)
                fallbacks.append((job, targets))
            await asyncio.gather(*(room_timer_fallback(engine, client, settings, job, targets,
                                                       quiet=quiet, counts=counts)
                                   for job, targets in fallbacks))

    for job in pending:
        if job["id"] in handled or not await still_unacknowledged(engine, job["id"]):
            continue
        candidates = [candidate for candidate in routes[job["id"]]
                      if candidate.kind != SPEAKER or candidate.target not in blocked]
        legacy = settings.targets.get(str(job["owner"] or ""))
        title = notification_title(job["kind"])
        text = announcement_text(job)
        delivered = False
        recorded = False
        # Reasons a channel could not be tried at all, so a job that ends skipped says why.
        problems: list[str] = []
        # Channels that answered and refused the message itself, which another pass may get past.
        refused: list[Route] = []
        speakers_failed: str | None = None
        awaiting_fallback = job.get("speaker_prompt_until") is not None
        rule = rules[job["id"]]
        if rule is not None and job.get("origin_satellite") in blocked:
            # A blocked speaker silences its room too: its area would reach the same speaker.
            candidates = [candidate for candidate in candidates if candidate.step is None
                          or rule.steps[candidate.step].channel != "here"]
        # Delivered once already, and now on a later step of the person's reach plan.
        escalating = rule is not None and job.get("notify_status") in {"sent", "uncertain"}
        if escalating:
            text = f"No answer yet. {text}"
        if awaiting_fallback and rule is not None:
            # The plan's own later steps follow an unanswered speaker question.
            if not escalating:
                text = f"Unconfirmed on the speaker. {text}"
        elif awaiting_fallback:
            candidates = [candidate for candidate in candidates if candidate.kind not in {SPEAKER, CONSOLE}]
            if (client is not None and job.get("speaker_fallback_all")
                    and not quiet_room(job, candidates)
                    and await speaker_feedback.claim_broadcast(engine, job["id"])):
                excluded = blocked | set(settings.excluded_speakers) | {job.get("origin_satellite")}
                others = [target for target in await speakers() or [] if target not in excluded]
                await broadcast.announce(client, text, others[:broadcast.MAX_SATELLITES])
            text = f"Unconfirmed on the speaker. {text}"
        targets = [] if awaiting_fallback or rule is not None or job.get("origin_satellite") in blocked else [
            target for target in await playback_targets(engine, settings, job, client, speakers)
            if target not in blocked
        ]
        if quiet_room(job, candidates):
            # A timer was just set by someone standing there; a reminder may have been set
            # days ago, and the person's quiet hours hold for the room as well as the phone.
            targets = []
        if settings.all_speakers and client is not None and len(targets) > 1:
            results = await broadcast.announce(client, text, targets)
            heard = ("sent" if any(item["status"] == "sent" for item in results) else
                     "uncertain" if any(item["status"] == "uncertain" for item in results)
                     else "failed")
            missed = [item["satellite"] for item in results if item["status"] != "sent"]
            error = (f"{', '.join(missed)} did not confirm the announcement."
                     if missed else None)
            if error and job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                error = f"{error}{GIVING_UP}"
            room = job.get("origin_satellite") or job.get("origin_area") or ALL_SPEAKERS
            if heard in {"sent", "uncertain"}:
                await record(engine, job["id"], heard, error, channel=f"{SPEAKER}:{room}")
                await remember_sent(engine, job, heard, Route(SPEAKER, ALL_SPEAKERS), text)
                counts[heard] += 1
                continue
            # No speaker answered: the person's own channels get their turn in this same
            # pass, and only one outcome is recorded for it.
            speakers_failed = error or "No speaker confirmed the announcement."
        elif client is not None and targets:
            # The room, then the area it sits in, then the person's own channels.
            firsts = [Route(SPEAKER, target) for target in targets]
            keys = {(first.kind, first.target) for first in firsts}
            candidates = [c for c in candidates if (c.kind, c.target) not in keys]
            candidates = firsts + candidates
        for candidate in candidates:
            winner = candidate
            if candidate.quiet:
                continue
            if not await still_unacknowledged(engine, job["id"]):
                recorded = True
                break
            if candidate.kind == CONSOLE:
                await record(engine, job["id"], "sent", None,
                             channel=f"{CONSOLE}:{candidate.target}")
                await remember_sent(engine, job, "sent", candidate, text)
                counts["sent"] += 1
                delivered = recorded = True
                break
            if candidate.kind == DESKTOP:
                from .desktop import notices as desktop_notices
                person_key = str(job["person_key"] or "")
                if person_key and await desktop_notices.reachable(engine, person_key):
                    await desktop_notices.queue(engine, person_key, title, text, job["id"])
                    await record(engine, job["id"], "sent", None, channel=f"{DESKTOP}:{person_key}")
                    await remember_sent(engine, job, "sent", candidate, text)
                    counts["sent"] += 1
                    delivered = recorded = True
                    break
                # The computer is off: the next channel in the person's order gets its turn.
                problems.append(DESKTOP_OFFLINE)
                continue
            if candidate.kind == "matrix" and box is not None and job["person_key"]:
                if matrix_mode(candidate.target) == "dm":
                    dm_detail: dict[str, str] = {}
                    status, error = "skipped", None
                    if job.get("bee_id"):
                        from . import bee_matrix
                        status, error = await bee_matrix.deliver(
                            engine, box, str(job["bee_id"]), str(job["person_key"]), candidate.target,
                            text, key=f"job-{job['id']}", transport=transport,
                        )
                    if status not in {"sent", "uncertain"}:
                        # No bee asked for this, or it has no room with the person: the bot writes.
                        status, error = await send_matrix_dm(
                            engine, box, candidate.target, job["id"], text,
                            transport=transport, rooms=dm_rooms, detail=dm_detail,
                        )
                    if status == "skipped":
                        # Nothing was written, so the next channel still gets its turn.
                        problems.append(str(error))
                        continue
                    if status == "failed" and job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                        error = f"{error}{GIVING_UP}"
                    await record(engine, job["id"], status, error,
                                 channel=f"matrix:{candidate.target}")
                    await remember_sent(engine, job, status, candidate, text)
                    if status == "sent" and dm_detail.get("event_id"):
                        await keep_alert_event(engine, job, dm_detail["event_id"])
                    counts[status] += 1
                    recorded = True
                    delivered = status in {"sent", "uncertain"}
                    break
                if account := await matrix_account(engine, box, job["person_key"]):
                    attempt = await send_matrix(
                        *account, candidate.target, job["id"], text, transport=transport,
                    )
                    if attempt.code in MATRIX_REFUSALS:
                        # The room refused us, which no retry into the same room fixes: record
                        # the attempt and let the next channel in the route order have its turn.
                        record_attempt(job["id"], candidate, attempt)
                        await note_channel(engine, candidate.kind, candidate.target,
                                           refusal=attempt.error)
                        refused.append(candidate)
                        problems.append(str(attempt.error))
                        continue
                    if attempt.status == "sent":
                        # The room takes messages again, so its refusal streak is over.
                        await note_channel(engine, candidate.kind, candidate.target)
                    status, error = attempt.status, attempt.error
                    if status == "failed" and job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                        error = f"{error}{GIVING_UP}"
                    await record(engine, job["id"], status, error, channel=f"matrix:{candidate.target}")
                    await remember_sent(engine, job, status, candidate, text)
                    if status == "sent" and attempt.detail and attempt.detail.get("event_id"):
                        await keep_alert_event(engine, job, attempt.detail["event_id"])
                    counts[status] += 1
                    recorded = True
                    break
                problems.append(f"No connected Matrix account can post into {candidate.target}.")
                continue
            if candidate.kind == "matrix":
                # Say why, or a skipped job reads as if nobody had a channel at all.
                problems.append("Matrix delivery needs BIFLOK_SECRET_KEY in the worker."
                                if box is None else "This job has no owner to deliver to.")
                continue
            if candidate.kind in HTTP_CHANNELS and job["person_key"]:
                if push := await http_account(engine, box, job["person_key"], candidate.kind):
                    url, token = push
                    if candidate.kind == "ntfy":
                        status, error = await send_ntfy(url, token, candidate.target, title,
                                                        text, transport=transport)
                    else:
                        # http_account never offers a Gotify app whose token is unreadable.
                        assert token is not None
                        status, error = await send_gotify(url, token, title, text,
                                                          transport=transport)
                    if status == "failed" and job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                        error = f"{error}{GIVING_UP}"
                    await record(engine, job["id"], status, error,
                                 channel=f"{candidate.kind}:{candidate.target}")
                    await remember_sent(engine, job, status, candidate, text)
                    counts[status] += 1
                    recorded = True
                    break
                problems.append(f"No connected {candidate.kind} account for this person.")
                continue
            if client is None:
                problems.append("Home Assistant is not connected, so speakers and phone notifications are unavailable.")
                continue
            if candidate.kind == SPEAKER and candidate.target == ALL_SPEAKERS:
                # A reach-plan step for the whole house, minus exclusions and the blocklist.
                excluded = blocked | set(settings.excluded_speakers)
                house_targets = [target for target in await speakers() or [] if target not in excluded]
                if not house_targets:
                    problems.append("No speaker in the house is available.")
                    continue
                results = await broadcast.announce(client, text, house_targets[:broadcast.MAX_SATELLITES])
                states = {item["status"] for item in results}
                reached = next((status for status in ("sent", "uncertain") if status in states), None)
                if reached is None:
                    problems.append("No speaker confirmed the announcement.")
                    continue
                await record(engine, job["id"], reached, None, channel=f"{SPEAKER}:{ALL_SPEAKERS}")
                await remember_sent(engine, job, reached, candidate, text)
                counts[reached] += 1
                delivered = recorded = True
                break
            if candidate.kind == SPEAKER:
                spoken, error = await send_speaker(client, candidate, text, settings.tts_entity)
                if spoken is None:
                    # Nothing spoke here; the next channel gets its turn.
                    continue
                if spoken == "failed" and job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                    error = f"{error}{GIVING_UP}"
                await record(engine, job["id"], spoken, error,
                             channel=f"{SPEAKER}:{candidate.target}")
                await remember_sent(engine, job, spoken, candidate, text)
                counts[spoken] += 1
                recorded = True
                if spoken in {"sent", "uncertain"}:
                    delivered = True
                    break
                continue
            if candidate.kind != "ha_notify":
                continue
            if legacy is not None and candidate.target == legacy:
                LOGGER.warning("Using a legacy notification target for an unmapped job")
            status, error = await send_notification(client, candidate.target, title, text)
            if status == "failed" and job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                error = f"{error}{GIVING_UP}"
            await record(engine, job["id"], status, error,
                         channel=f"ha_notify:{candidate.target}")
            await remember_sent(engine, job, status, candidate, text)
            counts[status] += 1
            delivered = recorded = True
            break
        else:
            winner = None
        if rule is not None and winner is not None and winner.step is not None:
            # Set the next step's time; the update holds only if this step delivered.
            await schedule_next_step(engine, job, rule, winner.step)
        if delivered:
            continue
        if recorded:
            # A speaker tried and did not confirm; that outcome is already on the job.
            continue
        if escalating:
            # The first delivery stands; later steps had nothing to send through. Quiet
            # hours wait for the next pass, anything else ends the escalation.
            if not any(candidate.quiet for candidate in candidates):
                await end_escalation(engine, job["id"])
            continue
        if any(candidate.quiet or (
            client is None and candidate.kind in {"ha_notify", SPEAKER}
        ) for candidate in candidates):
            # Everything usable is waiting for quiet hours to end; try again next pass.
            continue
        if speakers_failed is not None:
            # The speakers were tried and failed, which is worth another attempt.
            await record(engine, job["id"], "failed", speakers_failed,
                         channel=f"{SPEAKER}:{job.get('origin_satellite') or ALL_SPEAKERS}")
            counts["failed"] += 1
            continue
        if refused:
            # Every channel was refused, all of which named their own reason in `problems`.
            error = "; ".join(problems)
            if job["notify_attempts"] + 1 >= MAX_ATTEMPTS:
                error = f"{error}{GIVING_UP}"
            await record(engine, job["id"], "failed", error,
                         channel=f"{refused[0].kind}:{refused[0].target}")
            counts["failed"] += 1
            continue
        await record(engine, job["id"], "skipped", "; ".join(problems) or MISSING_TARGET)
        counts["skipped"] += 1
    return counts


async def notify_services(
    url: str, token: str, verify_tls: bool, *, transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """List the notify services a Home Assistant instance offers."""
    async with httpx.AsyncClient(
        base_url=url, verify=verify_tls, timeout=httpx.Timeout(10, connect=5), trust_env=False,
        headers={"Authorization": f"Bearer {token}"}, transport=transport,
    ) as client:
        response = await client.get("/api/services")
        response.raise_for_status()
        domains = response.json()
    if not isinstance(domains, list):
        raise ValueError("Home Assistant answered with something unreadable.")
    names: set[str] = set()
    for domain in domains:
        if isinstance(domain, dict) and domain.get("domain") == "notify":
            services = domain.get("services")
            if isinstance(services, dict):
                names.update(str(name) for name in services if SERVICE_NAME.fullmatch(str(name)))
    return sorted(names)
