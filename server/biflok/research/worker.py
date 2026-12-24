"""Durable worker and delivery for deep-research reports.

The worker leases one active report at a time, renews the lease while the state
machine runs, releases it on failure so another attempt can resume, and delivers a
finished report through the same inbox-job path as ``matrix_research``.

Voice-origin reports deliver the summary only; every other origin appends the console
link. A Matrix-origin report also replies in the room it came from, once; the inbox job
always remains as the fallback.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import logging
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy import text

from . import engine as research_engine

LOGGER = logging.getLogger("biflok.research.worker")
DEFAULT_CONSOLE_URL = "https://biflok.example"
HEARTBEAT_SECONDS = 30
POLL_SECONDS = 2
DELIVERABLE = frozenset({"done", "partial"})


def idempotency_key(report_id: int):
    """The stable job idempotency key of one report's inbox delivery."""
    return uuid5(NAMESPACE_URL, f"biflok-research-report:{int(report_id)}")


def delivery_message(report: dict[str, Any], console_url: str | None = None) -> str:
    """Build the inbox message: summary only for voice, otherwise summary plus link."""
    from ..matrix_research import RESULT_LIMIT

    report_id = int(report["id"])
    stats = report.get("stats")
    stats = stats if isinstance(stats, dict) else {}
    origin = str(stats.get("origin") or "")
    summary = str(report.get("summary") or "").strip() or "Research report ready."
    if origin.startswith("voice"):
        return (summary[:RESULT_LIMIT].strip() or "Research report ready.")
    base = str(console_url or DEFAULT_CONSOLE_URL).rstrip("/")
    suffix = f"\n\nFull report: {base}/#/hive/research/{report_id}"
    room = max(1, RESULT_LIMIT - len(suffix))
    message = f"{summary[:room]}{suffix}"
    return message[:RESULT_LIMIT].strip() or "Research report ready."


async def deliver_report(state, report_id: int) -> bool:
    """Create the owner's inbox job for a finished report, idempotently."""
    from ..jobs import JobQueue
    from ..matrix_research import ResearchInboxJob

    engine = state.db
    report = await research_engine.get_report(engine, report_id)
    if report is None or report["status"] not in DELIVERABLE:
        return False
    settings = getattr(state, "settings", None)
    console_url = getattr(settings, "console_url", None)
    message = delivery_message(report, console_url)
    due_at = report.get("created_at") or datetime.now(timezone.utc)
    async with engine.begin() as connection:
        entry, _ = await JobQueue(engine).create(
            str(report["person_key"]),
            ResearchInboxJob(
                kind="intention", message=message, due_at=due_at,
                idempotency_key=idempotency_key(report_id),
            ),
            connection=connection,
        )
        await connection.execute(text("""
            UPDATE jobs SET status = 'delivered', delivered_at = now(), notify_status = 'skipped'
            WHERE id = :id
        """), {"id": entry.id})
    await _deliver_matrix(state, report, message)
    return True


async def _deliver_matrix(state, report: dict[str, Any], message: str) -> bool:
    """Reply in the original Matrix room once; the inbox job is the fallback."""
    stats = report.get("stats")
    stats = stats if isinstance(stats, dict) else {}
    matrix = stats.get("matrix")
    if not isinstance(matrix, dict) or stats.get("matrix_delivered"):
        return False
    fields = ("event_id", "homeserver", "bot_user", "room_id", "sender")
    if not all(isinstance(matrix.get(field), str) and matrix[field] for field in fields):
        LOGGER.warning("Research report %s has incomplete Matrix metadata", report.get("id"))
        return False
    from ..matrix_bot import MEMBERS_PATH, MatrixLoop
    from ..matrix_research import RESULT_LIMIT
    from ..notify import remember_outbound

    bot = MatrixLoop(SimpleNamespace(state=state))
    delivered = False
    try:
        settings = await bot.settings()
        if settings.enabled and settings.token and settings.url == matrix["homeserver"]:
            client = await bot.client(settings)
            if await bot.whoami(client) == matrix["bot_user"]:
                room = quote(matrix["room_id"], safe="")
                response = await client.get(MEMBERS_PATH.format(room=room), timeout=10)
                response.raise_for_status()
                if set(response.json().get("joined", {})) == {matrix["bot_user"], matrix["sender"]}:
                    encryption = await client.get(
                        f"/_matrix/client/v3/rooms/{room}/state/m.room.encryption",
                        timeout=10,
                    )
                    if encryption.status_code == 404:
                        await bot.send(
                            client, matrix["room_id"], message, matrix["event_id"] + "-research",
                            reply_to=matrix["event_id"], message_limit=RESULT_LIMIT,
                        )
                        delivered = True
                    else:
                        encryption.raise_for_status()
        if not delivered:
            LOGGER.warning(
                "Research report %s Matrix reply skipped; the inbox job stands", report.get("id"),
            )
    except (httpx.HTTPError, ValueError):
        LOGGER.warning(
            "Research report %s Matrix reply failed; the inbox job stands",
            report.get("id"), exc_info=True,
        )
    finally:
        await bot.close()
    if delivered:
        async with state.db.begin() as connection:
            await connection.execute(text("""
                UPDATE research_reports
                SET stats = COALESCE(stats, '{}'::jsonb) || '{"matrix_delivered": true}'::jsonb
                WHERE id = :id
            """), {"id": int(report["id"])})
        await remember_outbound(
            state.db, person_key=report["person_key"], channel="matrix", text=message,
            room_id=matrix["room_id"], outbound_kind="background",
        )
    return delivered


async def _heartbeat(engine, report_id: int) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            if not await research_engine.renew_report(engine, report_id):
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.warning("Research report %s lease renewal failed", report_id, exc_info=True)
            return


async def process_report(state, report_id: int) -> None:
    """Run one leased report while renewing its lease, then deliver if finished."""
    engine = state.db
    worker = asyncio.create_task(research_engine.run_report(state, report_id))
    heartbeat = asyncio.create_task(_heartbeat(engine, report_id))
    try:
        await worker
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    try:
        await research_engine.release_report(engine, report_id)
    except Exception:
        LOGGER.warning("Research report %s lease was not released", report_id, exc_info=True)
    report = await research_engine.get_report(engine, report_id)
    if report is not None and report["status"] in DELIVERABLE:
        await deliver_report(state, report_id)


async def run(state, stopping) -> None:
    """Claim, run, renew, release and deliver research reports until stopping is set."""
    while not stopping.is_set():
        report = None
        try:
            report = await research_engine.claim_report(state.db)
            if report is not None:
                await process_report(state, int(report["id"]))
                continue
        except asyncio.CancelledError:
            if report is not None:
                with suppress(Exception):
                    await research_engine.release_report(state.db, int(report["id"]))
            raise
        except Exception:
            LOGGER.exception("Research worker could not finish an attempt")
            if report is not None:
                try:
                    await research_engine.release_report(
                        state.db, int(report["id"]), delay=30,
                    )
                except Exception:
                    LOGGER.warning("Research report will retry after its lease expires")
        try:
            await asyncio.wait_for(stopping.wait(), POLL_SECONDS)
        except TimeoutError:
            pass
