"""Queue mail-triage alerts as ``mail_alert`` jobs and read their delivery back.

An alert is one ``jobs`` row of the kind ``mail_alert``; the worker's existing notification
loop routes it through ``notify.route`` exactly as it routes an ``intention``. This module
only builds and queues that row, and reads the delivery result ``notify.record`` leaves on it.

Alert text is plain text from an untrusted model: :func:`sanitize_alert` strips HTML, neutralises
Matrix room-wide mentions and clips it to the job's message limit before it is stored. Mail
bodies, subjects and secrets never reach the log here; only ids and UIDs do.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ..jobs import JobConflict, JobQueue, SystemJob
from ..notify import MAX_ATTEMPTS, STATUSES
from .models import Profile

LOGGER = logging.getLogger(__name__)

# Alerts the notifier can queue. ``alert`` is one important message; ``failure`` is the
# "needs manual review" note of 04 §4.7; ``outage`` is one note per mailbox outage; ``test``
# is a console test. The purpose keeps each kind of alert idempotent on its own.
Purpose = Literal["alert", "failure", "outage", "test"]
PURPOSES: frozenset[str] = frozenset({"alert", "failure", "outage", "test"})

# The jobs message column and ``NewJob`` cap the stored text at 1 000 characters.
ALERT_LIMIT = 1000
# Strip a selection of the job limit before storing, so the ellipsis still fits.
ELLIPSIS = "…"
# Matrix room-wide mentions; a mail alert must never ping everyone in a room.
MENTIONS = re.compile(r"@(?:room|everyone)\b", re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>", re.DOTALL)
_WHITESPACE = re.compile(r"[ \t\f\v]+")
# Text that held markup-split paragraphs: one line break, not one per tag pair.
_PARAGRAPH = re.compile(r"\n[ \t]*\n+")
# Tags whose removal should leave a line break where they stood, not run words together.
_BLOCK = re.compile(
    r"</?(?:p|div|br|li|ul|ol|tr|td|th|table|h[1-6]|blockquote|section|article|hr)\b[^>]*>",
    re.IGNORECASE,
)

# The alert delivered for a job, as a person's channels reported it.
AlertState = Literal["pending", "delivered", "failed"]


@dataclass(frozen=True)
class AlertStatus:
    """A queued alert's delivery state and the per-channel detail notify recorded."""

    state: AlertState
    job_id: int
    # ``delivered`` and a channel confirmed it (``sent``); ``uncertain`` is delivered but not
    # confirmed, and a message is never marked read on an unconfirmed alert.
    confirmed: bool
    job_status: str
    message: str
    notify_status: str | None
    detail: dict[str, Any]
    error: str | None


def sanitize_alert(value: object, limit: int = ALERT_LIMIT) -> str:
    """Make model-written alert text safe to send as a plain-text notification.

    Strip HTML tags (a block tag leaves a line break so words do not run together), decode the
    common entities, neutralise ``@room`` and ``@everyone`` so the alert cannot ping a room,
    collapse whitespace and clip to ``limit`` characters (1 000, the job's message cap). An
    empty result gets a short fallback, because a job message cannot be blank.
    """
    raw = "" if value is None else str(value)
    # Decode first: an entity-encoded tag (``&lt;p&gt;``) must not survive into the alert.
    raw = _ENTITIES(raw)
    raw = _BLOCK.sub("\n", raw)
    raw = _TAG.sub("", raw)
    raw = MENTIONS.sub(lambda match: f"{match.group(0)[:1]}\u200b{match.group(0)[1:]}", raw)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    raw = _WHITESPACE.sub(" ", raw)
    lines = [line.strip() for line in raw.split("\n")]
    text_value = _PARAGRAPH.sub("\n", "\n".join(lines)).strip()
    if not text_value:
        return "Mail triage has an alert for you."
    if len(text_value) > limit:
        text_value = text_value[: limit - len(ELLIPSIS)].rstrip() + ELLIPSIS
    return text_value


def _ENTITIES(value: str) -> str:
    """Decode the entities an alert may hold without pulling in the email machinery."""
    return (
        value.replace("&nbsp;", " ")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
    )


def _item_parts(item_or_key: object) -> tuple[object, object, object]:
    """Read ``(profile_id, uidvalidity, uid)`` from an item mapping, an item id, or a key tuple.

    A mapping (an item row) or an object with those attributes answers directly; an id is
    resolved against ``mail_triage_items``; a three-tuple is taken as the key itself.
    """
    if isinstance(item_or_key, tuple) and len(item_or_key) == 3:
        return item_or_key
    if isinstance(item_or_key, dict):
        return item_or_key.get("profile_id"), item_or_key.get("uidvalidity"), item_or_key.get("uid")
    parts = tuple(part for part in ("profile_id", "uidvalidity", "uid") if hasattr(item_or_key, part))
    if len(parts) == 3:
        item = cast(Any, item_or_key)
        return item.profile_id, item.uidvalidity, item.uid
    return (item_or_key, None, None)


async def _resolve_item(
    engine: AsyncEngine, item_or_key: object,
) -> tuple[object, object, object]:
    profile_id, uidvalidity, uid = _item_parts(item_or_key)
    if uidvalidity is not None and uid is not None:
        return profile_id, uidvalidity, uid
    if isinstance(item_or_key, int):
        async with engine.connect() as connection:
            row = (await connection.execute(text("""
                SELECT profile_id, uidvalidity, uid FROM mail_triage_items WHERE id = :id
            """), {"id": item_or_key})).mappings().first()
        if row is None:
            raise LookupError(f"No mail triage item has id {item_or_key}")
        return row["profile_id"], row["uidvalidity"], row["uid"]
    raise ValueError("An alert needs a profile, a UIDVALIDITY and a UID")


def alert_key(profile_id: object, uidvalidity: object, uid: object, purpose: str) -> UUID:
    """The idempotency key of one item's alert: the same message and purpose never queue twice."""
    if purpose not in PURPOSES:
        raise ValueError(f"{purpose!r} is not a mail triage alert purpose")
    return uuid5(NAMESPACE_URL, f"mailtriage:{profile_id}:{uidvalidity}:{uid}:{purpose}")


async def queue_alert(
    engine: AsyncEngine, person_key: str, item_or_key: object, text_value: object, *,
    purpose: str = "alert",
) -> int:
    """Queue one alert as a ``mail_alert`` job for ``person_key`` and return the job id.

    The idempotency key is derived from the item and ``purpose``, so the same message's alert,
    failure or outage note never queues twice. Text is sanitised to plain text and clipped to
    the job limit here, whatever the caller passed. A returning job whose key is already taken
    with different text comes back as the existing job's id, not a second job.
    """
    profile_id, uidvalidity, uid = await _resolve_item(engine, item_or_key)
    key = alert_key(profile_id, uidvalidity, uid, purpose)
    message = sanitize_alert(text_value)
    job = SystemJob(kind="mail_alert", message=message, due_at=datetime.now(UTC),
                 idempotency_key=key)
    try:
        created, _ = await JobQueue(engine).create(person_key, job)
        return created.id
    except JobConflict:
        # The key already belongs to a job with different text (a retried alert whose model
        # answer changed); the earlier alert still covers the same message.
        LOGGER.info("A mail alert for a message is already queued; keeping the first", extra={
            "profile_id": profile_id, "uid": uid, "purpose": purpose,
        })
        existing = await _existing_id(engine, person_key, key)
        if existing is None:
            raise
        return existing


async def _existing_id(engine: AsyncEngine, person_key: str, key: UUID) -> int | None:
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT id FROM jobs WHERE owner = :owner AND idempotency_key = :key
        """), {"owner": person_key, "key": str(key)})


def _state(job_status: str, notify_status: str | None, attempts: int = MAX_ATTEMPTS,
           acknowledged: bool = False) -> AlertState:
    """Fold a job's lease state and notify outcome into one alert state.

    A cancelled job sends nothing, so it reads as ``failed``. Otherwise no outcome yet
    (``None`` or ``pending``) is still queued or being tried; ``sent`` and ``uncertain`` mean at
    least one channel took it; ``skipped`` (nothing could send) did not get there. ``failed``
    is final only once notify stops retrying it (``notify.claim_pending``): its attempts reached
    ``notify.MAX_ATTEMPTS``, or the job is no longer a delivered, unacknowledged one. Until
    then it is still ``pending``.
    """
    if job_status == "cancelled":
        return "failed"
    if notify_status in (None, "pending"):
        return "pending"
    if notify_status == "failed":
        retrying = job_status == "delivered" and not acknowledged and attempts < MAX_ATTEMPTS
        return "pending" if retrying else "failed"
    return "failed" if notify_status == "skipped" else "delivered"


async def record_matrix_event(engine: AsyncEngine, job_id: int, event_id: str) -> bool:
    """Keep the Matrix event id a delivered alert was sent as on its item's ``notify_detail``.

    The Matrix send happens in notify's pass; this copies the homeserver's ``event_id`` into
    ``mail_triage_items.notify_detail.matrix_event_id`` for the item whose ``job_id`` names
    that alert, merging it with any keys ``notify_detail`` already carries. An empty event id
    changes nothing; ``False`` means no item was updated.
    """
    if not isinstance(event_id, str) or not event_id.strip():
        return False
    async with engine.begin() as connection:
        updated = await connection.scalar(text("""
            UPDATE mail_triage_items
               SET notify_detail = notify_detail || jsonb_build_object(
                       'matrix_event_id', CAST(:event_id AS text)),
                   updated_at = now()
             WHERE job_id = :job_id
            RETURNING id
        """), {"job_id": job_id, "event_id": event_id})
    return updated is not None


async def alert_status(engine: AsyncEngine, job_id: int) -> AlertStatus:
    """Read one alert job's delivery: ``pending``, ``delivered`` or ``failed``, with detail.

    ``delivered`` means at least one channel took it (``notify_status`` ``sent`` or
    ``uncertain``; only ``sent`` is ``confirmed``); ``failed`` means every channel refused on
    the last attempt notify will make (``failed`` with the attempts spent); ``skipped`` (no
    usable channel) reads as ``failed`` too. A ``failed`` notify still has retries left reads
    ``pending``. The per-channel detail is what notify left on
    the row: the channel, its status and a safe error, never the alert text or any secret.
    A Matrix alert's recorded ``matrix_event_id`` is included when the item has one.
    """
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT id, kind, status, message, notify_status, notify_attempts, notify_error,
                notify_channel, notified_at, acknowledged_at,
                (SELECT i.notify_detail ->> 'matrix_event_id'
                   FROM mail_triage_items i WHERE i.job_id = jobs.id
                  ORDER BY i.id LIMIT 1) AS matrix_event_id
            FROM jobs WHERE id = :id
        """), {"id": job_id})).mappings().first()
    if row is None:
        raise LookupError(f"No job has id {job_id}")
    if row["kind"] != "mail_alert":
        raise ValueError(f"Job {job_id} is a {row['kind']} job, not a mail alert")
    job_status = str(row["status"])
    notify_status = row["notify_status"]
    if notify_status is not None and notify_status not in STATUSES:
        raise ValueError(f"Job {job_id} carries an unknown notify status {notify_status!r}")
    attempts = int(row["notify_attempts"] or 0)
    state = _state(job_status, notify_status, attempts, row["acknowledged_at"] is not None)
    cancelled = job_status == "cancelled"
    detail: dict[str, Any] = {
        "channel": row["notify_channel"],
        "outcome": notify_status,
        "attempts": attempts,
        "notified_at": row["notified_at"].isoformat() if row["notified_at"] is not None else None,
        "error": "The alert was cancelled before it was sent." if cancelled else (
            row["notify_error"] if state != "delivered" else None),
    }
    if isinstance(row["matrix_event_id"], str) and row["matrix_event_id"]:
        detail["matrix_event_id"] = row["matrix_event_id"]
    return AlertStatus(
        state=state, job_id=row["id"], confirmed=state == "delivered" and notify_status == "sent",
        job_status=job_status, message=row["message"],
        notify_status=notify_status, detail=detail,
        error="The alert was cancelled before it was sent." if cancelled else (
            row["notify_error"] if state == "failed" else None),
    )


def profile_channels(profile: Profile | Any) -> list[str]:
    """The profile's chosen channels; empty means the person's own defaults.

    ``jobs`` has no column to narrow a job's routing, so v1 queues the alert with the person's
    defaults and this is only reported back for the UI to explain.
    """
    channels = getattr(profile, "channels", None) or []
    return [str(channel) for channel in channels]


__all__ = [
    "ALERT_LIMIT",
    "PURPOSES",
    "AlertState",
    "AlertStatus",
    "Purpose",
    "alert_key",
    "alert_status",
    "profile_channels",
    "queue_alert",
    "record_matrix_event",
    "sanitize_alert",
]
