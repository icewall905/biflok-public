"""Biflok integration lifecycle and Home Assistant actions."""

from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.service import async_register_admin_service

from .bridge import run_bridge
from .client import BiflokClient, BiflokError, backend_url
from .const import (
    CONF_ASSISTANT, CONF_BRIDGE_ENTITIES, CONF_ENTRY_ID, CONF_EVENT_ENTITIES, DEFAULT_ASSISTANT, DOMAIN,
    MAX_BRIDGE_ENTITIES, SIGNAL_LATENCY, normalize_assistant_id,
)
from .events import run_events

PLATFORMS = (Platform.CONVERSATION, Platform.SENSOR, Platform.BINARY_SENSOR, Platform.DEVICE_TRACKER)


@dataclass
class Runtime:
    client: BiflokClient
    assistant_id: str
    last_turn_ms: float | None = None

    @callback
    def record_turn(self, hass: HomeAssistant, entry_id: str, started: float) -> None:
        self.last_turn_ms = round((perf_counter() - started) * 1000, 1)
        async_dispatcher_send(hass, SIGNAL_LATENCY.format(entry_id))


type BiflokEntry = ConfigEntry[Runtime]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    def entry_for(call: ServiceCall) -> BiflokEntry:
        entries = [
            entry for entry in hass.config_entries.async_loaded_entries(DOMAIN)
            if not call.data.get(CONF_ENTRY_ID) or entry.entry_id == call.data[CONF_ENTRY_ID]
        ]
        if len(entries) != 1:
            raise HomeAssistantError("Select exactly one loaded Biflok config entry")
        return entries[0]

    async def ask(call: ServiceCall):
        entry = entry_for(call)
        started = perf_counter()
        try:
            return await entry.runtime_data.client.request("POST", "v1/converse", {
                "text": call.data["text"],
                "language": call.data.get("language", hass.config.language),
                "conversation_id": call.data.get("conversation_id"),
                "user_id": call.context.user_id,
                "turn_id": str(uuid4()),
                "assistant_id": entry.runtime_data.assistant_id,
                "bridge_id": entry.entry_id if entry.options.get(CONF_BRIDGE_ENTITIES) else None,
            })
        except BiflokError as error:
            raise HomeAssistantError(str(error)) from None
        finally:
            entry.runtime_data.record_turn(hass, entry.entry_id, started)

    async def reload(call: ServiceCall) -> None:
        await hass.config_entries.async_reload(entry_for(call).entry_id)

    entry_field = {vol.Optional(CONF_ENTRY_ID): str}
    hass.services.async_register(DOMAIN, "ask", ask, schema=vol.Schema({
        **entry_field,
        vol.Required("text"): vol.All(str, vol.Length(min=1, max=8192)),
        vol.Optional("language"): str,
        vol.Optional("conversation_id"): str,
    }), supports_response=SupportsResponse.ONLY)
    async_register_admin_service(hass, DOMAIN, "reload", reload, schema=vol.Schema(entry_field))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BiflokEntry) -> bool:
    entry.runtime_data = Runtime(
        BiflokClient(async_get_clientsession(hass), backend_url(entry.data[CONF_URL]), entry.data[CONF_API_KEY]),
        normalize_assistant_id(entry.options.get(CONF_ASSISTANT, DEFAULT_ASSISTANT)),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(reload_entry))
    entities = tuple(entry.options.get(CONF_BRIDGE_ENTITIES, []))[:MAX_BRIDGE_ENTITIES]
    if entities:
        entry.async_create_background_task(
            hass, run_bridge(hass, entry.runtime_data.client, entry.entry_id, entities),
            name=f"Biflok state bridge {entry.entry_id}",
        )
    watched = tuple(entry.options.get(CONF_EVENT_ENTITIES, []))[:MAX_BRIDGE_ENTITIES]
    if watched:
        entry.async_create_background_task(
            hass, run_events(hass, entry.runtime_data.client, entry.entry_id, watched),
            name=f"Biflok house events {entry.entry_id}",
        )
    return True


async def reload_entry(hass: HomeAssistant, entry: BiflokEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BiflokEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
