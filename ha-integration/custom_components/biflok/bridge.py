"""Publish explicitly selected, Assist-exposed states to the read-only bridge."""

import asyncio

from aiohttp import ClientError
from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from .client import BiflokClient, BiflokError


@callback
def entity_area(hass: HomeAssistant, entity_id: str | None, device_id: str | None = None) -> str | None:
    if entity_id and (entity := er.async_get(hass).async_get(entity_id)):
        if entity.area_id:
            return entity.area_id
        device_id = device_id or entity.device_id
    if device_id and (device := dr.async_get(hass).async_get(device_id)):
        return device.area_id
    return None


async def run_bridge(hass: HomeAssistant, client: BiflokClient, entry_id: str, entities: tuple[str, ...]) -> None:
    pending = asyncio.Event()

    @callback
    def changed(_event):
        pending.set()

    unsubscribe = async_track_state_change_event(hass, entities, changed)
    endpoint = client.url.joinpath("v1", "bridge").with_scheme("wss" if client.url.scheme == "https" else "ws")
    retry = 1
    try:
        while True:
            try:
                async with asyncio.timeout(8):
                    socket = await client.session.ws_connect(endpoint, headers=client.headers)
                async with socket:
                    while True:
                        pending.clear()
                        states = {
                            entity_id: {"state": state.state, "area_id": entity_area(hass, entity_id)}
                            for entity_id in entities
                            if async_should_expose(hass, "conversation", entity_id)
                            and (state := hass.states.get(entity_id)) is not None
                        }
                        async with asyncio.timeout(5):
                            await socket.send_json({"type": "snapshot", "bridge_id": entry_id, "states": states})
                            reply = await socket.receive_json()
                        if reply != {"type": "ack"}:
                            raise BiflokError("Invalid Biflok bridge acknowledgement")
                        retry = 1
                        try:
                            async with asyncio.timeout(15):
                                await pending.wait()
                            await asyncio.sleep(.2)
                        except TimeoutError:
                            pass
            except (ClientError, BiflokError, TimeoutError, ValueError, TypeError):
                await asyncio.sleep(retry)
                retry = min(retry * 2, 30)
    finally:
        unsubscribe()
