"""The background mail-cache sync loop: fill the local cache from IMAP, read-only.

Each tick lists the enabled imap accounts, opens each mailbox through
:func:`biflok.mail.account_by_id` (or an injected ``client_factory`` in tests), lists its
selectable folders and refreshes one batch of cache entries per folder. Only ``UID SEARCH
SINCE`` and ``BODY.PEEK`` reads are made; nothing is stored or marked read on the mailbox.
Attachments are never stored. When a folder has more uncached UIDs than one batch, the tick
answers ``True`` so :func:`run` loops back after :data:`CACHE_BUSY_DELAY_SECONDS` instead of
waiting the full :data:`CACHE_TICK_SECONDS`.

Failures are contained per account and per folder: a warning carries the account id and the
exception class name only, never a subject, address, body, folder content or secret.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from .. import mail
from . import store
from .store import (
    CACHE_ACCOUNT_COOLDOWN_SECONDS,
    CACHE_BATCH_SIZE,
    CACHE_BUSY_DELAY_SECONDS,
    CACHE_READ_TIMEOUT,
    CACHE_TICK_SECONDS,
    DEFAULT_CACHE_MONTHS,
    cached_uids,
    get_cache_months,
    months_cutoff,
    replace_folder_cache,
)

LOGGER = logging.getLogger(__name__)

ClientFactory = Callable[[int], Awaitable[mail.MailClient]]


def _folder_name(folder: Any) -> str:
    if isinstance(folder, str):
        return folder
    name = getattr(folder, "name", None)
    return str(name) if name is not None else str(folder)


async def _sync_one_folder(
    engine: Any, client: Any, account_id: int, folder: Any, cutoff: datetime,
    now: datetime, batch_size: int,
) -> bool:
    """Sync one folder for the window starting at ``cutoff``; return whether more remain."""
    name = _folder_name(folder)
    since = cutoff.date()
    uidvalidity, uids = await client.perform(
        lambda connection: mail.cache_uids(connection, since), mail.SEARCH_FAILED, name,
        timeout=CACHE_READ_TIMEOUT,
    )
    if uidvalidity is None:
        return False
    cached = await cached_uids(engine, account_id, name, uidvalidity)
    missing = [uid for uid in uids if uid not in cached]
    size = batch_size if isinstance(batch_size, int) and not isinstance(batch_size, bool) else 0
    size = max(0, size)
    batch = missing[:size]
    entries: list[dict] = []
    if batch:
        entries = await client.perform(
            lambda connection: mail.cache_entries(connection, batch), mail.READ_FAILED, name,
            timeout=CACHE_READ_TIMEOUT,
        )
    await replace_folder_cache(
        engine, account_id, name, uidvalidity, uids, entries or [], now=now,
    )
    return len(missing) > len(batch)


async def sync_folder(
    engine: Any, client: Any, account_id: int, person_key: str, folders: list[Any],
    now: datetime, batch_size: int = CACHE_BATCH_SIZE,
) -> bool:
    """Sync every given folder for the person's cache window; return whether more remain.

    The cutoff comes from the person's saved ``mail_cache_months`` preference. Every folder
    is handled inside its own ``try``, so one folder's failure is logged (account id and
    exception class only) and the next folder still gets its turn. The full UID list from
    ``SEARCH SINCE`` is passed to :func:`replace_folder_cache` so expunged or out-of-window
    rows are removed even when no new messages need fetching; only the first ``batch_size``
    missing UIDs are fetched per folder.
    """
    try:
        months = await get_cache_months(engine, person_key)
    except Exception as error:  # noqa: BLE001 - fall back to the default window
        LOGGER.warning("Mail cache could not read the cache window", extra={
            "account_id": account_id, "kind": type(error).__name__})
        months = DEFAULT_CACHE_MONTHS
    cutoff = months_cutoff(now, months)
    more_any = False
    for folder in folders or []:
        try:
            more = await _sync_one_folder(
                engine, client, account_id, folder, cutoff, now, batch_size,
            )
        except Exception as error:  # noqa: BLE001 - the next folder still syncs
            LOGGER.warning("Mail cache could not sync folder", extra={
                "account_id": account_id, "kind": type(error).__name__})
            continue
        more_any = more_any or more
    return more_any


async def _tick_accounts(
    engine: Any, state: Any, *, moment: datetime, batch_size: int,
    client_factory: ClientFactory | None, skip: set[int],
) -> tuple[bool, set[int]]:
    """One tick skipping blocked accounts; return ``(more, failed_account_ids)``."""
    try:
        accounts = await store.accounts_to_sync(engine)
    except Exception as error:  # noqa: BLE001 - the loop retries on its next tick
        LOGGER.warning("Mail cache could not list accounts", extra={
            "kind": type(error).__name__})
        return False, set()
    more_any = False
    failed: set[int] = set()
    for account in accounts:
        account_id = int(account["id"])
        if account_id in skip:
            continue
        person_key = account["person_key"]
        try:
            if client_factory is not None:
                client = await client_factory(account_id)
            else:
                opened = await mail.account_by_id(
                    engine, getattr(state, "secret_box", None), account_id)
                client = mail.MailClient(opened)
            folders = await client.folders()
        except Exception as error:  # noqa: BLE001 - other accounts still sync
            LOGGER.warning("Mail cache could not open account", extra={
                "account_id": account_id, "kind": type(error).__name__})
            failed.add(account_id)
            continue
        try:
            more = await sync_folder(
                engine, client, account_id, person_key, list(folders or []), moment, batch_size,
            )
        except Exception as error:  # noqa: BLE001 - other accounts still sync
            LOGGER.warning("Mail cache could not sync account", extra={
                "account_id": account_id, "kind": type(error).__name__})
            failed.add(account_id)
            continue
        more_any = more_any or more
    return more_any, failed


async def tick(
    engine: Any, state: Any, now: datetime | None = None, *,
    batch_size: int = CACHE_BATCH_SIZE,
    client_factory: ClientFactory | None = None,
) -> bool:
    """Sync one batch per folder for every enabled imap account; return ``True`` if more.

    ``client_factory(account_id)`` is an optional async hook for tests returning a
    :class:`biflok.mail.MailClient`-like object (``folders()`` and ``perform()``); without it
    the saved account is opened through :func:`biflok.mail.account_by_id` with the state's
    ``secret_box``. One account's or folder's failure never stops the rest of the tick.
    """
    moment = now if now is not None else datetime.now(UTC)
    more, _ = await _tick_accounts(
        engine, state, moment=moment, batch_size=batch_size,
        client_factory=client_factory, skip=set(),
    )
    return more


async def run(engine: Any, stopping: asyncio.Event, state: Any = None) -> None:
    """The loop ``jobs.run_worker`` starts: tick, wait, repeat until ``stopping`` is set.

    ``state`` needs ``db`` and may carry ``secret_box``; a missing state gets a plain
    namespace over ``engine``. While a tick reports more work the wait is brief
    (:data:`CACHE_BUSY_DELAY_SECONDS`), otherwise the full :data:`CACHE_TICK_SECONDS`.
    An account that failed to open is skipped for :data:`CACHE_ACCOUNT_COOLDOWN_SECONDS`
    so one unreachable mailbox cannot hold back the busy loop for the others.
    """
    if state is None:
        state = SimpleNamespace(db=engine, secret_box=None)
    cooldown: dict[int, float] = {}
    while not stopping.is_set():
        loop_time = asyncio.get_running_loop().time()
        skip = {aid for aid, until in cooldown.items() if until > loop_time}
        more = False
        failed: set[int] = set()
        try:
            more, failed = await _tick_accounts(
                engine, state, moment=datetime.now(UTC), batch_size=CACHE_BATCH_SIZE,
                client_factory=None, skip=skip,
            )
        except Exception as error:  # noqa: BLE001 - the next tick still runs
            LOGGER.warning("Mail cache tick failed", extra={"kind": type(error).__name__})
        after = asyncio.get_running_loop().time()
        for account_id in failed:
            cooldown[account_id] = after + CACHE_ACCOUNT_COOLDOWN_SECONDS
        delay = CACHE_BUSY_DELAY_SECONDS if more else CACHE_TICK_SECONDS
        try:
            await asyncio.wait_for(stopping.wait(), delay)
        except TimeoutError:
            continue


__all__ = ["ClientFactory", "run", "sync_folder", "tick"]
