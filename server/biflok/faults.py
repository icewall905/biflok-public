"""Tell the household's operator when something Biflok needs stays broken.

The worker looks every half minute at the model, Home Assistant, the disk and the nightly
database dump; the API looks at the worker. A fault that lasts goes to one Matrix room
(``BIFLOK_ALERT_ROOM``) once, and once more when it is over. No room means no alerts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from time import time
from urllib.parse import quote

import httpx
from sqlalchemy import text

LOGGER = logging.getLogger(__name__)

EVERY_SECONDS = 30.0
# How long a fault lasts before anyone is told: a restart or a short network drop is not news.
LASTING_SECONDS = 120.0
DISK_FULL_SHARE = .80
DUMP_LATE_HOURS = 27

# A check answers (state, detail); only "down" is a fault, and "off" is not in use.
Check = Callable[[], Awaitable[tuple[str, str | None]]]
Send = Callable[[str, str], Awaitable[bool]]


@dataclass
class Fault:
    since: float
    told: bool = False


class Watch:
    """What is broken now, and what was already said about it."""

    def __init__(self, checks: dict[str, tuple[str, Check]], send: Send,
                 clock: Callable[[], float] = time) -> None:
        self.checks = checks
        self.send = send
        self.clock = clock
        self.faults: dict[str, Fault] = {}

    async def look(self) -> None:
        for key, (label, check) in self.checks.items():
            try:
                async with asyncio.timeout(15):
                    state, detail = await check()
            except Exception as error:  # noqa: BLE001 - a check that breaks is the fault it reports
                state, detail = "down", None
                LOGGER.debug("The %s check failed: %s", key, type(error).__name__)
            await self.note(key, label, state == "down", detail)

    async def note(self, key: str, label: str, down: bool, detail: str | None) -> None:
        now, fault = self.clock(), self.faults.get(key)
        if down:
            if fault is None:
                fault = self.faults[key] = Fault(now)
            if not fault.told and now - fault.since >= LASTING_SECONDS:
                fault.told = await self.send(f"{key}-down-{int(fault.since)}",
                                             f"Biflok: {label} is not working. {detail or 'It gives no answer.'}")
        elif fault is not None:
            if fault.told and not await self.send(
                    f"{key}-up-{int(fault.since)}",
                    f"Biflok: {label} works again, after {max(1, round((now - fault.since) / 60))} min."):
                return  # Said on the next look instead.
            del self.faults[key]

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except Exception:  # noqa: BLE001 - the watch outlives whatever it stumbles on
                LOGGER.warning("Biflok could not look for faults", exc_info=True)
            await asyncio.sleep(EVERY_SECONDS)


async def disk() -> tuple[str, str | None]:
    usage = shutil.disk_usage("/")
    share = usage.used / usage.total
    return ("down" if share >= DISK_FULL_SHARE else "up"), f"The disk is {share:.0%} full."


async def nightly_dump(engine) -> tuple[str, str | None]:
    """The age of the last good dump, which ``deploy/backup`` writes down when it is done."""
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = 'backup_state'"))
    if value is None:
        return "off", None
    value = json.loads(value) if isinstance(value, str) else value
    age = datetime.now(timezone.utc) - datetime.fromisoformat(value["at"])
    hours = age.total_seconds() / 3600
    return ("down" if hours > DUMP_LATE_HOURS else "up"), f"The last good database dump is {hours:.0f} hours old."


async def joined(url: str, token: str, room: str) -> bool:
    """Accept an invitation to the alert room, if there is one."""
    try:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10,
                                     headers={"Authorization": f"Bearer {token}"}) as client:
            return (await client.post(f"/_matrix/client/v3/join/{quote(room, safe='')}", json={})).is_success
    except httpx.HTTPError:
        return False


def matrix_sender(engine, box, room: str) -> Send:
    from . import matrix_bot, notify

    async def send(key: str, message: str) -> bool:
        bot = await matrix_bot.read_matrix_bot(engine, box)
        if not bot.url or bot.token is None:
            LOGGER.warning("A fault could not be reported: the Matrix bot is not signed in")
            return False
        url, token = str(bot.url), bot.token.get_secret_value()
        sent = await notify.send_matrix(url, token, room, f"fault-{key}", message)
        if sent[0] != "sent" and await joined(url, token, room):
            # The bot was invited since the last try and had not come in yet.
            sent = await notify.send_matrix(url, token, room, f"fault-{key}", message)
        if sent[0] != "sent":
            LOGGER.warning("A fault could not be reported: %s", sent[1])
        return sent[0] == "sent"

    return send


def start(state, *, worker: bool) -> asyncio.Task | None:
    """Watch from this process: the worker watches what Biflok needs, the API the worker."""
    room = (os.environ.get("BIFLOK_ALERT_ROOM") or "").strip()
    if not room:
        return None
    from . import overview

    async def model() -> tuple[str, str | None]:
        return await overview.model_probe(state, state.settings.primary)

    async def house() -> tuple[str, str | None]:
        try:
            return await overview._home_assistant_probe(state)
        except overview.Unconfigured:
            return "off", None

    async def queue() -> tuple[str, str | None]:
        word, detail = await overview._worker_probe(state)
        return ("down" if word == "degraded" else word), detail

    checks: dict[str, tuple[str, Check]] = {
        "model": ("the main model", model), "house": ("the connection to Home Assistant", house),
        "disk": ("the disk", disk), "dump": ("the nightly database dump", lambda: nightly_dump(state.db)),
    } if worker else {"worker": ("the worker (reminders and timers)", queue)}
    return asyncio.create_task(Watch(checks, matrix_sender(state.db, state.secret_box, room)).run())
