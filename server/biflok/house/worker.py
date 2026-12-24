"""The house's place in the jobs worker: every second the events, now and then the rest."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import time
from zoneinfo import ZoneInfo

from sqlalchemy.exc import SQLAlchemyError

from .. import locale_settings
from . import events, messages, patterns, settings as house_settings, triggers

LOGGER = logging.getLogger("biflok.house.worker")
TICK_SECONDS = 1.0
OFF_SECONDS = 30.0
PRUNE_SECONDS = 3600.0
PATTERN_HOUR = 4


def next_night(now: datetime, zone_name: str) -> datetime:
    zone = ZoneInfo(zone_name)
    local = now.astimezone(zone)
    night = local.replace(hour=PATTERN_HOUR, minute=0, second=0, microsecond=0)
    return (night if night > local else night + timedelta(days=1)).astimezone(timezone.utc)


async def run(engine, stopping: asyncio.Event, dispatcher=None) -> None:
    recovered = False
    next_prune = 0.0
    night: datetime | None = None
    while not stopping.is_set():
        pause = TICK_SECONDS
        try:
            if time.monotonic() >= next_prune:
                # Kept even while turned off: the promise about how long history lives still holds.
                next_prune = time.monotonic() + PRUNE_SECONDS
                await events.prune(engine)
            if (await house_settings.get(engine)).enabled:
                if not recovered:
                    await messages.recover(engine)
                    recovered = True
                await triggers.run_once(engine)
                await messages.settle(engine, dispatcher)
                now = datetime.now(timezone.utc)
                zone = (await locale_settings.get(engine)).timezone
                if night is not None and now >= night:
                    LOGGER.info("Found %d routines in the house history", await patterns.refresh(engine, zone))
                    night = None
                night = night or next_night(now, zone)
            else:
                pause = OFF_SECONDS
        except SQLAlchemyError:
            LOGGER.warning("Biflok could not go through the house events; retrying")
            pause = 5.0
        except Exception:
            LOGGER.warning("Biflok could not go through the house events; retrying", exc_info=True)
            pause = OFF_SECONDS
        try:
            await asyncio.wait_for(stopping.wait(), pause)
        except TimeoutError:
            pass
