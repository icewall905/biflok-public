"""Send changes of explicitly selected entities to Biflok's house events. Send only."""

import asyncio

from aiohttp import ClientError, WSMsgType
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from .bridge import entity_area
from .client import BiflokClient, BiflokError, BiflokNotFoundError
from .outbox import Causes, Outbox

QUIET_SECONDS = 20
OFF_SECONDS = 300
MAX_REFUSALS = 3
POLICY_VIOLATION = 1008


class BatchRefused(Exception):
    """Biflok read the batch and closed the connection over its content."""


async def run_events(hass: HomeAssistant, client: BiflokClient, entry_id: str, entities: tuple[str, ...]) -> None:
    pending = asyncio.Event()
    outbox = Outbox(entry_id)
    causes = Causes()

    @callback
    def started(event):
        causes.automated(event.context.id)

    @callback
    def changed(event):
        old, new = event.data["old_state"], event.data["new_state"]
        before = old.state if old is not None else "unknown"
        after = new.state if new is not None else "unavailable"
        if before == after:
            return  # Only an attribute changed.
        outbox.add({
            "entity_id": event.data["entity_id"], "old": before, "new": after,
            "at": (new.last_changed if new is not None else event.time_fired).isoformat(),
            "cause": causes.of(event.context), "area_id": entity_area(hass, event.data["entity_id"]),
        })
        pending.set()

    def states() -> dict:
        return {
            entity_id: {"state": state.state, "since": state.last_changed.isoformat(),
                        "area_id": entity_area(hass, entity_id)}
            for entity_id in entities if (state := hass.states.get(entity_id)) is not None
        }

    async def talk() -> None:
        nonlocal retry, refusals
        async with asyncio.timeout(8):
            socket = await client.session.ws_connect(endpoint, headers=client.headers)
        async with socket:
            caught_up = False

            def catch_up() -> dict:
                nonlocal caught_up
                caught_up = True
                return states()

            while True:
                pending.clear()
                batch = outbox.batch(None if caught_up else catch_up)
                async with asyncio.timeout(10):
                    await socket.send_json(batch)
                    reply = await socket.receive()
                if reply.type is not WSMsgType.TEXT:
                    if socket.close_code == POLICY_VIOLATION:
                        raise BatchRefused
                    raise BiflokError("Biflok closed the event connection")
                answer = reply.json()
                if answer != {"type": "ack", "seq": batch["seq"]}:
                    raise BiflokError("Invalid Biflok event acknowledgement")
                outbox.acknowledge(batch["seq"])
                retry, refusals = 1, 0
                if outbox or not caught_up:
                    continue
                try:
                    async with asyncio.timeout(QUIET_SECONDS):
                        await pending.wait()
                    # Things that happen together travel together.
                    await asyncio.sleep(.2)
                except TimeoutError:
                    pass

    unsubscribe = [
        async_track_state_change_event(hass, entities, changed),
        hass.bus.async_listen("automation_triggered", started),
        hass.bus.async_listen("script_started", started),
    ]
    endpoint = client.url.joinpath("v1", "bridge", "events").with_scheme(
        "wss" if client.url.scheme == "https" else "ws")
    retry, refusals = 1, 0
    try:
        while True:
            try:
                try:
                    wanted = (await client.request("GET", "v1/bridge/events")).get("wanted") is True
                except BiflokNotFoundError:
                    # An older Biflok, or a proxy while Biflok restarts: wait, but forget nothing.
                    await asyncio.sleep(OFF_SECONDS)
                    continue
                if not wanted:
                    outbox.clear()
                    await asyncio.sleep(OFF_SECONDS)
                    continue
                await talk()
            except BatchRefused:
                refusals += 1
                if refusals >= MAX_REFUSALS:
                    outbox.refuse()
                    refusals = 0
            except (ClientError, BiflokError, TimeoutError, ValueError, TypeError):
                pass
            await asyncio.sleep(retry)
            retry = min(retry * 2, 30)
    finally:
        for stop in unsubscribe:
            stop()
