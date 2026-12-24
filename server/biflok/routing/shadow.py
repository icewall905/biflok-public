"""Observe normal conversation turns with the read-only router."""

import asyncio
from contextlib import asynccontextmanager
from time import perf_counter

from .engine import RoutingInput

SHADOW_TIMEOUT_SECONDS = 2.5


async def record_route(state, turn, record) -> None:
    started = perf_counter()
    try:
        async with asyncio.timeout(SHADOW_TIMEOUT_SECONDS):
            snapshot = state.bridge.read(turn.bridge_id) if turn.bridge_id else {}
            playback = {key: value.state for key, value in snapshot.items() if key.startswith("media_player.")}
            result = await state.router.route(RoutingInput(
                text=turn.text,
                voice=bool(turn.satellite_id or turn.device_id),
                persona=turn.persona if turn.persona in {"mycroft", "bob", "archer"} else "mycroft",
                area=turn.area_id,
            ), playback_states=playback)
    except TimeoutError:
        record("route.shadow", started, "timeout")
    except Exception:
        # A diagnostic failure must not change the reply or log private input.
        record("route.shadow", started, "error")
    else:
        record("route.shadow", started, result.lane)
        if result.classifier:
            record("route.shadow.classifier", started, result.classifier)
        if result.candidate:
            record("route.shadow.operation", started, result.candidate.operation)


@asynccontextmanager
async def observe(state, turn, record):
    if not state.settings.routing_shadow:
        yield
        return
    observation = asyncio.create_task(record_route(state, turn, record))
    try:
        yield
        await observation
    finally:
        if not observation.done():
            observation.cancel()
            await asyncio.gather(observation, return_exceptions=True)
