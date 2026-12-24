"""Work that outlives the request that started it, and the answer it delivers later.

A voice turn that runs past its hand-off point keeps working after the satellite has
been told so. Its task is kept in ``app.state.background`` (cancelled at shutdown) and,
once done, the answer is announced on the satellite that asked and queued as an
``intention`` job, which reaches the person's phone or Matrix through their own channel
routing whenever notifications are switched on.

The satellite is not spoken to over a room that is playing something, or inside the
person's quiet hours (:func:`etiquette`). The queued copy then carries the answer to their
phone instead; a speaker nobody recognised has no phone to queue to, so the answer is
dropped rather than said to a room that is asleep or busy.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import datetime, timezone
import logging
import re
from uuid import NAMESPACE_URL, uuid5

import httpx

from . import assistants, textual_calls
from .jobs import JobConflict, JobQueue, SystemJob
from .notify import (
    SPEAKER, Route, person_channels, quiet_hours_cover, read_notifications, remember_outbound, send_speaker,
)
from .settings_store import SecretBox, read_home_assistant

LOGGER = logging.getLogger("uvicorn.error")
MAX_MESSAGE = 1000
# A satellite must not talk over a room that is playing, and an announcement does not go
# into the person's quiet hours.
ACTIVE_PLAYBACK = frozenset({"playing", "paused", "buffering"})
MEDIA_PLAYER = "media_player."
BUSY = "media_active"
QUIET = "quiet_hours"
# A turn that could not finish still tells the person so; the apology is kept in the
# transcript under its own kind, so it never returns as history or as "you sent recently".
ANSWER = "background"
FAILURE = "background_failure"


def start(state, work: Coroutine) -> asyncio.Task:
    """Run ``work`` as an app-owned task, so it is neither collected early nor left at shutdown."""
    tasks: set[asyncio.Task] | None = getattr(state, "background", None)
    if tasks is None:
        tasks = state.background = set()
    task = asyncio.create_task(work)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


async def cancel_all(state) -> None:
    tasks = list(getattr(state, "background", ()) or ())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def media_active(state, bridge_id: str | None) -> bool:
    """Say whether anything in the room the turn came from is playing now."""
    bridge = getattr(state, "bridge", None)
    if bridge is None or not bridge_id:
        return False
    try:
        snapshot = bridge.read(bridge_id) or {}
    except Exception:  # noqa: BLE001 - an unreadable snapshot is no reason to stay silent
        return False
    return any(entity_id.startswith(MEDIA_PLAYER) and getattr(entity, "state", None) in ACTIVE_PLAYBACK
               for entity_id, entity in snapshot.items())


async def quiet_at(state, person_key: str | None, places: set[str]) -> bool:
    """Say whether the person's own quiet hours cover now at one of these speakers."""
    engine = getattr(state, "db", None)
    if engine is None or not person_key or not places:
        return False
    try:
        listed = await person_channels(engine, person_key)
    except Exception:  # noqa: BLE001 - an unreadable setting only means it may speak
        return False
    if listed is None:
        return False
    return any(str(row["kind"]) == SPEAKER and str(row["target"]) in places
               and quiet_hours_cover(row["quiet_hours"], listed["local_time"])
               for row in listed["channels"])


async def etiquette(state, satellite_id: str | None, *, person_key: str | None = None,
                    area_id: str | None = None, bridge_id: str | None = None) -> str | None:
    """Say why this satellite should not be spoken to now, or None when it may be."""
    if media_active(state, bridge_id):
        return BUSY
    places = {place for place in (satellite_id, area_id) if place}
    if await quiet_at(state, person_key, places):
        return QUIET
    return None


async def announce(state, satellite_id: str, message: str, *, failed: bool = False) -> str | None:
    """Speak ``message`` on one satellite through Home Assistant; the status, or None if unsent.

    ``failed`` says the message is the apology for a turn that could not finish.
    """
    # A tool call the model wrote as text is not something anyone should hear.
    message = textual_calls.strip(message)
    if not message or state.db is None or not re.fullmatch(r"assist_satellite\.[a-z0-9_]+", satellite_id):
        return None
    box = getattr(state, "secret_box", None) or SecretBox(None)
    try:
        settings = await read_home_assistant(state.db, box)
    except Exception:  # noqa: BLE001 - an unreadable setting only means no announcement
        LOGGER.warning("The Home Assistant connection could not be read for a background answer")
        return None
    if not settings.url or settings.token is None:
        return None
    try:
        tts_entity = (await read_notifications(state.db)).tts_entity
    except Exception:  # noqa: BLE001
        tts_entity = None
    async with httpx.AsyncClient(
        base_url=str(settings.url), verify=settings.verify_tls, timeout=httpx.Timeout(10, connect=5),
        trust_env=False, headers={"Authorization": f"Bearer {settings.token.get_secret_value()}"},
    ) as client:
        status, error = await send_speaker(client, Route("speaker_area", satellite_id), message, tts_entity)
    if error:
        LOGGER.warning("A background answer could not be announced on %s: %s", satellite_id, error)
    if status == "sent":
        await remember_outbound(
            state.db, person_key=None, channel="voice", text=message, outbound_kind=FAILURE if failed else ANSWER,
            assistant_id=assistants.DEFAULT_ASSISTANT, satellite_id=satellite_id,
        )
    return status


async def queue_copy(state, person_key: str | None, turn_id, message: str, *, failed: bool = False) -> bool:
    """Queue the answer for the person's own channels (phone, Matrix…) as an intention.

    ``failed`` marks the apology for a turn that could not finish, so its delivery is kept
    out of the conversation the next turn reads.
    """
    # A tool call the model wrote as text is not an answer anyone should receive.
    message = textual_calls.strip(message)
    if state.db is None or not person_key or not message.strip():
        return False
    try:
        _, created = await JobQueue(state.db).create(person_key, SystemJob(
            kind="intention", message=message.strip()[:MAX_MESSAGE], due_at=datetime.now(timezone.utc),
            idempotency_key=uuid5(NAMESPACE_URL, f"background:{turn_id}"),
            outbound_kind=FAILURE if failed else None,
        ))
    except JobConflict:
        return False
    return created
