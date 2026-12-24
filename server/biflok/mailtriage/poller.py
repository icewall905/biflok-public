"""The mail-triage poll: find new mail and move the mailbox cursor (MT-13, 03 §3.1).

One call of :func:`poll` reads a profile's folder read-only, finds the unseen messages newer
than the cursor, inserts one ``mail_triage_items`` row per new UID with its headers, and keeps
the profile's position and poll state. It never writes to the mailbox: the poller sends no
``STORE``, and the one IMAP write of the whole bee lives in the processor's act step.

Mail headers are untrusted data (06 §6.1). They travel only as bound parameters into
``store.insert_new``; this module logs ids and counts, never a subject, a sender or a body.

``box`` is the profile's opener (``mail.mail_for``'s function) or an opened
:class:`~biflok.mail.MailClient` — the worker passes the opener, a test passes its fake.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from .. import mail
from ..mail import MAX_LIMIT, MISSING, MailClient
from . import notifier, store

LOGGER = logging.getLogger(__name__)

# 03 §3.1.4: at most this many new UIDs per poll; the rest wait for the next one.
POLL_CAP = 200
# How many windows one backfill page may try before the poll gives up on it. Each try is one
# round trip; a mailbox that never has a quiet one keeps its mail unread and the poll simply
# tries again next time rather than reading a window that may have shifted under it.
PAGE_ATTEMPTS = 5
# 03 §3.1.6: how long the next poll waits after 1st, 2nd, 3rd, 4th and later failures.
BACKOFF_MINUTES = (1, 2, 5, 10, 15)
# 03 §3.1.6: after this long of continuous failure the person hears about it, once per outage.
OUTAGE_ALERT_AFTER = timedelta(minutes=30)
OUTAGE_TEXT = (
    "Postmaster can't reach your mailbox. "
    "It will keep trying; your messages are safe on the server."
)
# A failure that is not one of ``mail.py``'s user-safe ``LookupError`` messages is never
# repeated to the person (06 §6.4): a database or bug message is not written to be read.
FALLBACK_ERROR = "Biflok could not check your mailbox; it will try again."

Box = MailClient | Callable[[], MailClient | None] | Callable[[], Awaitable[MailClient | None]]


def backoff(failures: int) -> timedelta:
    """The wait before the next poll after ``failures`` failures in a row (1, 2, 5, 10, 15 min)."""
    index = min(max(failures, 1), len(BACKOFF_MINUTES)) - 1
    return timedelta(minutes=BACKOFF_MINUTES[index])


def failure_step(since: datetime, now: datetime) -> int:
    """Which backoff step an outage that began at ``since`` is on at ``now``.

    The profile stores the first failure of the outage, not a counter. Each poll waits its
    step before the next, so the time the outage has lasted names the step: under a minute is
    the first, under 1+2 the second, under 1+2+5 the third, under 1+2+5+10 the fourth, and
    the 15-minute cap after that.
    """
    minutes = (now - since).total_seconds() / 60
    total = 0
    for failures, step in enumerate(BACKOFF_MINUTES, start=1):
        if minutes < total + step:
            return failures
        total += step
    return len(BACKOFF_MINUTES)


# The ``LookupError`` texts ``mail.py`` raises for a person to read. A ``KeyError`` or an
# ``IndexError`` (a ``LookupError`` too) is a bug, not one of these, and is never repeated.
SAFE_ERRORS = frozenset({
    mail.MISSING, mail.UNREADABLE, mail.REJECTED, mail.UNREACHABLE, mail.SLOW, mail.GARBLED,
    mail.SEARCH_FAILED, mail.READ_FAILED, mail.NOT_FOUND, mail.MAILBOX_CHANGED,
    mail.MAILBOX_CURSOR_UNAVAILABLE, mail.FLAG_FAILED,
})


def safe_error(error: BaseException) -> str:
    """The user-safe words ``mail.py`` already uses for this failure, or a neutral line."""
    if isinstance(error, LookupError) and str(error) in SAFE_ERRORS:
        return str(error)
    return FALLBACK_ERROR


def backfill_since(days: Any) -> date | None:
    """The IMAP ``SINCE`` date covering the last ``days`` days, or None when no backfill is set."""
    if not isinstance(days, int) or isinstance(days, bool) or days <= 0:
        return None
    return (datetime.now(UTC) - timedelta(days=days)).date()


def headers_by_uid(rows: list[dict]) -> dict[int, dict]:
    """Index ``headers_of``'s answer by UID; a message gone before the fetch is simply absent."""
    found: dict[int, dict] = {}
    for row in rows:
        uid = row.get("uid")
        if isinstance(uid, int) and not isinstance(uid, bool):
            found[uid] = row
    return found


def ascending(found: list[Any]) -> list[int]:
    """Whole, positive, distinct UIDs oldest first, so a bogus answer cannot grow the batch."""
    return sorted(
        uid for uid in found if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0
    )


def outage_key(profile_id: int, since: datetime) -> tuple[int, int, int]:
    """The item key the outage alert is identified by: stable within one outage only.

    ``notifier.queue_alert`` keys a job on ``(profile, uidvalidity, uid, purpose)``. An outage
    has no message, so it uses UIDVALIDITY 0 and the start of the outage as its UID: a
    repeated poll of the same outage asks for the same job, and a later outage gets its own
    key, so it can alert again. The start is counted in whole microseconds since the epoch,
    which keeps two outages that began in the same second apart while a repeated poll of one
    outage asks for the same job.
    """
    span = (since - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
    return (profile_id, 0, 1 + int(span) % (2**63 - 1))


async def open_box(box: Box) -> MailClient:
    """The profile's client, from an opener (sync or async, ``mail_for``'s function) or as given."""
    if isinstance(box, MailClient):
        return box
    client = box()
    if hasattr(client, "__await__"):
        client = await client  # type: ignore[misc]
    if client is None:
        raise LookupError(MISSING)
    return client


async def poll(engine: AsyncEngine, box: Box, profile: Any) -> list[int]:
    """Poll one profile's folder once (03 §3.1) and return its new item ids, newest first.

    ``profile`` is a snapshot from ``store.due_profiles`` or ``store.get_profile``. Any IMAP
    failure is recorded on the profile with a backoff, written to the trail as ``poll_failed``
    and, after 30 minutes of continuous failure, alerted once; this call does not raise for
    it, so one bad mailbox never stops the worker's tick.
    """
    try:
        return await _poll(engine, await open_box(box), profile)
    except Exception as error:  # noqa: BLE001 - every failure is a recorded poll failure
        return await _failed(engine, profile, error)


async def _poll(engine: AsyncEngine, client: MailClient, profile: Any) -> list[int]:
    uidvalidity, uidnext = await client.status()
    cursor = getattr(profile, "cursor", None)
    first_run = cursor is None or cursor.uidvalidity is None
    if not first_run and cursor.uidvalidity != uidvalidity:
        # 03 §3.1.3: a new UID sequence invalidates the old cursor; rebase and enqueue nothing.
        await store.add_event(engine, profile.id, None, "uidvalidity_changed",
                              {"old": int(cursor.uidvalidity), "new": uidvalidity})
        await store.set_cursor(engine, profile.id, uidvalidity, uidnext - 1)
        await _succeed(engine, profile, 0)
        return []

    base = 0 if first_run else int(cursor.last_seen_uid or 0)
    if first_run:
        # 03 §3.1.2: no backlog unless the profile asked for recent unread mail.
        since = backfill_since(profile.backfill_unread_days)
        uids = await _backfill_uids(client, since, uidnext) if since is not None else []
    else:
        uids = await _next_uids(client, base)
    inserted, kept = (await _store_new(engine, profile.id, uidvalidity, uids, client)
                      if uids else ([], []))
    if first_run:
        # 03 §3.1.2: with nothing collected — no backfill, or a backfill that matched
        # nothing — the backlog is skipped by design and the cursor starts at UIDNEXT - 1.
        # Once a backfill collected matches, the cursor advances only to the newest
        # collected UID, never to UIDNEXT - 1. Every collected UID either has an item row
        # now, conflicted with a row an earlier poll already stored, or was expunged
        # mid-fetch and is gone from the mailbox, so no collected message is left below
        # the cursor without a row; the cap tail above it stays unseen and the next
        # (steady-state) poll collects it. The advance is based on the collected UIDs,
        # not the inserted ones, because a poll that died between its inserts and its
        # cursor write leaves the next first run re-collecting the same UIDs with every
        # insert conflicting — and the cursor must still stop at the newest collected UID
        # rather than jump to UIDNEXT - 1, above tail messages that never got a row.
        last = max(uids) if uids else uidnext - 1
        await store.set_cursor(engine, profile.id, uidvalidity, last)
    elif kept:
        # Move to the newest collected UID that has a row — inserted now, or already stored by
        # a poll that died before its cursor write (otherwise every later poll would collect
        # the same full page, conflict on each insert and never advance). A UID whose headers
        # could not be fetched and that lies above this comes back next poll.
        await store.set_cursor(engine, profile.id, uidvalidity, max(base, max(kept)))
    await _succeed(engine, profile, len(inserted))
    return [item_id for item_id, _ in inserted]


def page_end(seen: int, page: list[int], want: int) -> bool:
    """Whether a page of ``page`` UIDs, ``want`` asked for, was the end of the range."""
    return len(page) < want or (bool(page) and seen <= page[-1])


async def _next_uids(client: MailClient, base: int) -> list[int]:
    """Up to ``POLL_CAP`` UIDs newer than ``base``, oldest first (03 §3.1.4).

    Each round asks for the next page after the last UID it took and stops at the cap, so a
    mailbox with many unseen messages yields its oldest 200 and the rest wait for the next
    poll rather than being skipped.
    """
    found: list[int] = []
    last = base
    while len(found) < POLL_CAP:
        want = POLL_CAP - len(found)
        page = ascending([uid for uid in await client.unseen_after(last, limit=want, oldest=True)
                          if uid > last])
        found.extend(page)
        if not page or page_end(last, page, want):
            break
        last = page[-1]
    return found


async def _backfill_uids(client: MailClient, since: date, uidnext: int) -> list[int]:
    """The oldest recent UNSEEN UIDs a first run enqueues, below UIDNEXT, at most ``POLL_CAP``.

    Pages are anchored by UID, never by position in a newest-first list: each page searches
    the matches above the last UID collected and reads the OLDEST window of them, and a
    window is accepted only when it provably reaches the bottom of the very answer that
    produced it (``offset + limit >=`` that answer's own total). Mail that arrives mid-poll
    takes a UID at or above the UIDNEXT read when the poll started, so it can only ever
    appear above every window and above the cursor the poll finally writes; it cannot push
    a pre-existing message out from under a verified window, and a window that did shift is
    detected by that check and retaken rather than read. The matches above the cap wait for
    later polls, oldest first, exactly as before.
    """
    found: set[int] = set()
    anchor: int | None = None
    while len(found) < POLL_CAP:
        want = min(MAX_LIMIT, POLL_CAP - len(found))
        counted = await _count_above(client, since, anchor)
        if counted <= 0:
            break
        page = await _oldest_page(client, since, uidnext, anchor, want, counted)
        if page is None:
            # No window could be verified. With nothing collected yet, fail the poll so no
            # cursor is written and the next poll takes the backfill again; with some
            # collected, stop here — everything uncollected sits above the cursor and is
            # collected by the next poll.
            if not found:
                raise LookupError(mail.MAILBOX_CHANGED)
            break
        uids, whole = page
        if not uids:
            break
        found.update(uids)
        anchor = max(uids)
        if whole:
            break
    return sorted(found)[:POLL_CAP]


async def _count_above(client: MailClient, since: date, anchor: int | None) -> int:
    """How many backfill matches sit above ``anchor`` right now; no headers are fetched."""
    answer = await client.search_page(unread=True, since=since, after_uid=anchor,
                                      limit=1, count_only=True)
    return int(answer.get("total") or 0)


async def _oldest_page(
    client: MailClient, since: date, uidnext: int, anchor: int | None, want: int, counted: int,
) -> tuple[list[int], bool] | None:
    """The oldest ``want`` matches above ``anchor`` in one verifiable window.

    Returns the collectible UIDs (below ``uidnext``, above ``anchor``) and whether the
    window began at the top of the list — meaning it held every match above the anchor —
    or ``None`` when no window could be verified within ``PAGE_ATTEMPTS`` tries. A window
    is verified when it reaches the bottom of the answer that produced it: every match
    older than the window's newest UID is then inside it, because an arrival only ever
    adds newer UIDs above the window, never lifts an older one out from under it.
    """
    offset = max(0, counted - want)
    for _ in range(PAGE_ATTEMPTS):
        answer = await client.search_page(unread=True, since=since, after_uid=anchor,
                                          limit=want, offset=offset)
        total = int(answer.get("total") or 0)
        if offset + want >= total:
            rows = answer.get("messages") or []
            uids = [uid for uid in (_uid_of(row) for row in rows)
                    if isinstance(uid, int) and not isinstance(uid, bool)
                    and 0 < uid < uidnext and (anchor is None or uid > anchor)]
            return uids, offset == 0
        # The list grew between the count and this page: re-anchor the window at this
        # answer's own bottom and try again rather than read a shifted slice.
        offset = max(0, total - want)
    return None


def _uid_of(row: Any) -> Any:
    return row.get("uid") if isinstance(row, dict) else getattr(row, "uid", None)


async def _store_new(
    engine: AsyncEngine, profile_id: int, uidvalidity: int, uids: list[int], client: MailClient,
) -> tuple[list[tuple[int, int]], list[int]]:
    """Insert one row per new UID with its batched headers and queue one ``queued`` event each.

    Returns ``(item_id, uid)`` for every row this call inserted, oldest first, and every UID
    that has a row now (inserted, or already stored); a UID that was already stored is skipped
    by ``ON CONFLICT DO NOTHING`` and gets no second event. A message whose headers could not
    be fetched (it was expunged mid-read) is skipped for this poll.
    """
    headers = headers_by_uid(await client.headers(list(uids)))
    stored: list[tuple[int, int]] = []
    kept: list[int] = []
    for uid in uids:
        row = headers.get(uid)
        if row is None:
            continue
        item_id = await store.insert_new(engine, profile_id, uidvalidity, uid, row)
        kept.append(uid)
        if item_id is None:
            continue
        await store.add_event(engine, profile_id, item_id, "queued",
                              {"profile_id": profile_id, "uidvalidity": uidvalidity, "uid": uid})
        stored.append((item_id, uid))
    return stored, kept


async def _succeed(engine: AsyncEngine, profile: Any, new: int) -> None:
    """Record a successful poll: the next one after ``poll_seconds``, no error, no outage."""
    seconds = max(int(getattr(profile, "poll_seconds", 60) or 60), 30)
    await store.set_poll_result(engine, profile.id, ok=True,
                                next_poll_at=datetime.now(UTC) + timedelta(seconds=seconds))
    LOGGER.info("Mail triage polled a mailbox", extra={"profile_id": profile.id, "new": new})


async def _failed(engine: AsyncEngine, profile: Any, error: BaseException) -> list[int]:
    """Record an IMAP failure, back off, and alert once after 30 minutes of the same outage.

    The alert is queued once per outage: its job key carries the outage's start, and the
    profile's ``outage_alerted`` records that it went out. A recovery clears both, so a later
    outage alerts again.
    """
    message = safe_error(error)
    LOGGER.warning("Mail triage could not poll a mailbox", extra={
        "profile_id": profile.id, "error": message, "kind": type(error).__name__,
    })
    await store.add_event(engine, profile.id, None, "poll_failed",
                          {"error": message, "kind": type(error).__name__})
    now = datetime.now(UTC)
    # ``set_poll_result`` keeps the first ``error_since`` of the running outage; the snapshot
    # the caller holds already carries it (the worker re-reads the row before each poll).
    since = getattr(profile, "error_since", None) or now
    next_poll_at = now + backoff(failure_step(since, now))
    if now - since >= OUTAGE_ALERT_AFTER and not getattr(profile, "outage_alerted", False):
        try:
            await notifier.queue_alert(engine, profile.person_key, outage_key(profile.id, since),
                                       OUTAGE_TEXT, purpose="outage")
        except Exception:  # a failed alert must not hide the poll failure
            LOGGER.warning("Mail triage could not queue an outage alert", exc_info=True,
                           extra={"profile_id": profile.id})
        else:
            await store.add_event(engine, profile.id, None, "outage_alerted",
                                  {"minutes": int((now - since).total_seconds() // 60)})
            await store.set_poll_result(engine, profile.id, ok=False, error=message,
                                        next_poll_at=next_poll_at, outage_alerted=True)
            return []
    await store.set_poll_result(engine, profile.id, ok=False, error=message, next_poll_at=next_poll_at)
    return []


__all__ = [
    "BACKOFF_MINUTES",
    "FALLBACK_ERROR",
    "OUTAGE_ALERT_AFTER",
    "OUTAGE_TEXT",
    "PAGE_ATTEMPTS",
    "POLL_CAP",
    "ascending",
    "backfill_since",
    "backoff",
    "failure_step",
    "headers_by_uid",
    "open_box",
    "outage_key",
    "poll",
    "safe_error",
]
