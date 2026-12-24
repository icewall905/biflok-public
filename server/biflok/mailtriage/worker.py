"""The mail-triage worker loop (MT-16, 03 §3.1–3.7, §3.11).

:func:`run` is started by ``jobs.run_worker`` next to the other standing tasks and keeps the
Postmaster's clock: every :data:`TICK_SECONDS` it

1. polls each profile whose ``next_poll_at`` has come (:func:`poller.poll`, 03 §3.1),
2. processes up to :data:`biflok.mailtriage.models.MAX_PER_TICK` due items across all profiles
   (:func:`processor.process`, 03 §3.2–3.7),
3. settles alerts whose delivery has come back (:func:`processor.refresh_alerts`, 03 §3.6),
4. and once a day calls :func:`store.purge` to apply the retention window (03 §3.11).

One mailbox or one message can fail without stopping the loop: every profile and every item
is run inside its own ``try``, so the next one still gets its turn. An item is never processed
twice at once: each profile has its own :class:`asyncio.Lock`, and a lock that is already held
means the profile is skipped this tick rather than waited for.

The mailbox is opened through ``mail.account_by_id`` with the worker's ``SecretBox``, exactly
as :mod:`~biflok.mailtriage.processor` does, unless the state names an opener (the tests do).
Nothing here logs a subject, a sender, a body or any secret (06 §6.1, §6.4): only ids, counts
and exception class names. ``BIFLOK_MAILTRIAGE_DISABLED=true`` skips the loop entirely, so a
deployment can switch the bee off without removing it.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from .. import mail
from ..env_aliases import resolve_setting
from ..mailsend import store as sent_store
from . import poller, processor, store
from .models import MAX_PER_TICK

LOGGER = logging.getLogger(__name__)

# The plan's tick: a 30-second wait between rounds, as ``proactive.run`` waits its own.
TICK_SECONDS = 30
# 03 §3.11: the retention pass is cheap and only needed once a day.
PURGE_EVERY = timedelta(hours=24)
DISABLED_SETTING = "MAILTRIAGE_DISABLED"
# The most profiles one tick polls; the rest wait for the next round.
DUE_PROFILE_LIMIT = 50
# The fields the per-profile lock is kept by.
PROFILE_KEY_FIELDS = ("id", "name", "folder")

BoxOpener = Callable[[Any], Any]


def disabled(environ: Any = None) -> bool:
    """Whether ``BIFLOK_MAILTRIAGE_DISABLED=true`` switches the whole loop off."""
    value = resolve_setting(os.environ if environ is None else environ, DISABLED_SETTING, "") or ""
    return value.strip().casefold() == "true"


def eligible(profile: Any) -> bool:
    """A profile a test fake does not own is polled only when it is switched on."""
    return not callable(getattr(profile, "id", None)) and bool(getattr(profile, "enabled", True))


def runnable(profile: Any) -> bool:
    """Whether a profile's queued items may be processed: switched on and with an account."""
    return bool(getattr(profile, "enabled", True)) and getattr(profile, "account_id", None) is not None


def profile_key(profile: Any) -> Any:
    """One profile's lock key: its id, with its name and folder where a fake has no id."""
    return tuple(getattr(profile, field, None) for field in PROFILE_KEY_FIELDS)


def opener_for(state: Any, engine: Any) -> BoxOpener:
    """One call per profile: the injected opener when the state names one, else the saved account.

    A state with a ``mail_opener``/``box_for`` hook owns how its mailboxes are opened (tests);
    otherwise the profile's saved IMAP account is read through ``mail.account_by_id`` with the
    worker's ``SecretBox``, which is the path ``processor._open`` takes for real mail.
    """

    def open_saved(profile: Any) -> Any:
        async def open_mailbox() -> mail.MailClient:
            account = await mail.account_by_id(
                engine, getattr(state, "secret_box", None), profile.account_id)
            return mail.MailClient(account._replace(folder=profile.folder))

        return open_mailbox

    if getattr(state, "mail_opener", None) is not None:
        return lambda profile: state.mail_opener(profile)
    if getattr(state, "box_for", None) is not None:
        return lambda profile: state.box_for(profile)
    return open_saved


class _Locks:
    """One lock per profile, created when it is first needed."""

    def __init__(self) -> None:
        self._locks: dict[Any, asyncio.Lock] = {}

    def get(self, profile: Any) -> asyncio.Lock:
        key = profile_key(profile)
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock


async def due_profiles_tick(state: Any, now: datetime) -> list[Any]:
    """Poll every profile whose poll is due, one at a time, never failing the whole tick."""
    engine = state.db
    try:
        profiles = await store.due_profiles(engine, now, limit=DUE_PROFILE_LIMIT)
    except Exception:
        LOGGER.warning("Mail triage could not read due profiles", exc_info=True)
        return []
    opener = opener_for(state, engine)
    polled: list[Any] = []
    for profile in profiles:
        if not eligible(profile):
            continue
        try:
            await poller.poll(engine, opener(profile), profile)
        except Exception as error:  # noqa: BLE001 - the next profile still runs
            LOGGER.warning("Mail triage could not poll a profile", extra={
                "profile_id": getattr(profile, "id", None), "kind": type(error).__name__})
            continue
        polled.append(profile)
    return polled


async def process_tick(state: Any, polled: list[Any], limit: int = MAX_PER_TICK) -> int:
    """Process up to ``limit`` due items across all profiles; return how many ran.

    An item is owned by its row's profile, which is re-read first. Profiles are tried in the
    order they polled and any other profile with a due item, and each is held by its own lock
    for the whole of its items, so two workers never process one profile's items at once.
    """
    engine = state.db
    if limit <= 0:
        return 0
    try:
        item_ids = await store.due_items(engine, limit=limit)
    except Exception:
        LOGGER.warning("Mail triage could not read due items", exc_info=True)
        return 0
    profiles: dict[Any, Any] = {}
    owned: list[tuple[Any, int]] = []
    for item_id in item_ids:
        profile_id = await _item_profile(engine, item_id)
        if profile_id is None:
            continue
        profile = profiles.get(profile_id)
        if profile is None:
            profile = profiles[profile_id] = await _profile(engine, profile_id)
            if profile is None:
                continue
        if not runnable(profile):
            # Paused, or without a mailbox: the item waits untouched, spending no attempt.
            continue
        owned.append((profile, item_id))
    order = {profile_key(profile): index for index, profile in enumerate(polled)}
    owned.sort(key=lambda pair: order.get(profile_key(pair[0]), len(order)))
    state = _with_engine(state, engine)
    locks = getattr(state, "_mailtriage_locks", None) or _Locks()
    state._mailtriage_locks = locks  # one lock table per state for the run
    processed = 0
    for profile, item_id in owned:
        if processed >= limit:
            break
        lock = locks.get(profile)
        if lock.locked():
            continue
        async with lock:
            try:
                await processor.process(state, item_id)
            except Exception as error:  # noqa: BLE001 - the next item still runs
                LOGGER.warning("Mail triage could not process an item", extra={
                    "profile_id": getattr(profile, "id", None), "item_id": item_id,
                    "kind": type(error).__name__})
                continue
            processed += 1
    return processed


async def _item_profile(engine: Any, item_id: int) -> Any:
    """The profile id an item belongs to, or ``None`` when the row is gone."""
    from sqlalchemy import text

    async with engine.connect() as connection:
        row = (await connection.execute(
            text("SELECT profile_id FROM mail_triage_items WHERE id = :id"), {"id": item_id},
        )).first()
    return row[0] if row is not None else None


async def _profile(engine: Any, profile_id: int) -> Any:
    try:
        return await store.get_profile(engine, profile_id)
    except Exception:  # noqa: BLE001 - one failure never stops the loop
        LOGGER.warning("Mail triage could not read a profile", extra={"profile_id": profile_id})
        return None


async def refresh_tick(state: Any) -> None:
    """Settle alerted items from their delivery; one failure never stops the loop."""
    try:
        await processor.refresh_alerts(state)
    except Exception:
        LOGGER.warning("Mail triage could not settle alerts", exc_info=True)


async def purge_due(state: Any, last: datetime | None, now: datetime) -> datetime:
    """Run the retention pass when it is due, returning when it next is.

    ``last`` is the next due time the previous round returned (``None`` on the first round),
    so a round inside the day keeps the schedule and a round at or after it purges and starts
    a new day from ``now``.
    """
    if last is not None and now < last:
        return last
    try:
        deleted = await store.purge(state.db, now)
    except Exception:
        LOGGER.warning("Mail triage could not purge old items", exc_info=True)
        return now + PURGE_EVERY
    LOGGER.info("Mail triage purged old items", extra={"deleted": deleted})
    try:
        await sent_store.purge(state.db, now)
    except Exception as error:  # noqa: BLE001 - the mail triage purge still ran
        LOGGER.warning("Mail send retention could not run",
                       extra={"kind": type(error).__name__})
    return now + PURGE_EVERY


async def tick(state: Any, *, lock: asyncio.Lock | None = None) -> int:
    """One round of the loop: poll, process, settle alerts, maybe purge. Returns items run.

    A state that already carries a database is used as given — also when that database is
    ``None``, which means no mail is touched (a test with no DB). Only a state without a
    ``db`` attribute at all is given ``engine``.
    """
    if not hasattr(state, "db"):
        state = _with_engine(state, getattr(state, "db", None))
    async with (lock or asyncio.Lock()):
        now = datetime.now(UTC)
        polled = await due_profiles_tick(state, now)
        processed = await process_tick(state, polled)
        await refresh_tick(state)
        next_purge = await purge_due(state, getattr(state, "_mailtriage_purged_at", None), now)
        state._mailtriage_purged_at = next_purge  # one schedule per state
        return processed


async def run(engine: Any, stopping: asyncio.Event, state: Any) -> None:
    """The loop ``jobs.run_worker`` starts: one tick, then a 30-second wait, until stopping.

    ``state`` needs ``db`` (an ``AsyncEngine``) and may carry ``secret_box`` and an opener;
    a state without one gets a plain namespace pointing at ``engine``. The tick lock makes
    ``tick`` wait for a running round, so ``run`` and a direct ``tick`` never overlap.
    """
    if disabled():
        LOGGER.info("Mail triage is switched off by BIFLOK_MAILTRIAGE_DISABLED")
        return
    lock = asyncio.Lock()
    if state is not None:
        state._mailtriage_tick_lock = lock  # one tick at a time per run
    while not stopping.is_set():
        try:
            await tick(state, lock=lock)
        except Exception as error:  # noqa: BLE001 - the next tick still runs
            LOGGER.warning("Mail triage tick failed", extra={"kind": type(error).__name__})
        try:
            await asyncio.wait_for(stopping.wait(), TICK_SECONDS)
        except TimeoutError:
            continue


def _with_engine(state: Any, engine: Any) -> Any:
    """The worker's state: the caller's when it has a ``db``, else a thin one over ``engine``."""
    if state is not None and hasattr(state, "db"):
        return state
    if state is None:
        return SimpleNamespace(db=engine, engine=engine)
    try:
        state.db = engine
    except AttributeError:  # pragma: no cover - a frozen state really has no db
        return SimpleNamespace(db=engine, engine=engine)
    return state


__all__ = [
    "DISABLED_SETTING",
    "DUE_PROFILE_LIMIT",
    "PURGE_EVERY",
    "TICK_SECONDS",
    "disabled",
    "due_profiles_tick",
    "eligible",
    "opener_for",
    "process_tick",
    "profile_key",
    "purge_due",
    "refresh_tick",
    "run",
    "tick",
]
