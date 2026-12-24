"""Connect a Biflok assistant to Home Assistant."""

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector, EntitySelectorConfig, SelectOptionDict, SelectSelector, SelectSelectorConfig,
    TextSelector, TextSelectorConfig, TextSelectorType,
)

from .client import BiflokAuthError, BiflokClient, BiflokError, backend_url
from .const import (
    CONF_ASSISTANT, CONF_BRIDGE_ENTITIES, CONF_EVENT_ENTITIES, CONF_PREFER_LOCAL, DEFAULT_ASSISTANT, DOMAIN,
    MAX_BRIDGE_ENTITIES, normalize_assistant_id,
)


class BiflokConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            if not 1 <= len(key) <= 512:
                errors[CONF_API_KEY] = "invalid_auth"
            try:
                url = backend_url(user_input[CONF_URL])
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            if not errors:
                client = BiflokClient(async_get_clientsession(self.hass), url, key)
                try:
                    assistants = await client.assistants()
                except BiflokAuthError:
                    errors[CONF_API_KEY] = "invalid_auth"
                except BiflokError:
                    errors["base"] = "cannot_connect"
                else:
                    assistant = next(iter(assistants))
                    return self.async_create_entry(
                        title=assistants[assistant],
                        data={CONF_URL: str(url), CONF_API_KEY: key},
                        options={CONF_ASSISTANT: assistant, CONF_PREFER_LOCAL: True},
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_URL): str,
                vol.Required(CONF_API_KEY): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return BiflokOptionsFlow()


class BiflokOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        options = self.config_entry.options
        errors = {}
        if user_input is not None:
            for field in (CONF_BRIDGE_ENTITIES, CONF_EVENT_ENTITIES):
                if len(user_input[field]) > MAX_BRIDGE_ENTITIES:
                    errors[field] = "too_many_entities"
            if not errors:
                return self.async_create_entry(title="", data=user_input)
        current = normalize_assistant_id(options.get(CONF_ASSISTANT, DEFAULT_ASSISTANT))
        assistants: dict[str, str] = {}
        try:
            client = BiflokClient(
                async_get_clientsession(self.hass),
                backend_url(self.config_entry.data[CONF_URL]),
                self.config_entry.data[CONF_API_KEY],
            )
            assistants = await client.assistants()
        except (BiflokError, ValueError):
            # The form must still open when Biflok is unreachable.
            pass
        assistants.setdefault(current, self.config_entry.title)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(CONF_ASSISTANT, default=current): SelectSelector(
                    SelectSelectorConfig(options=[
                        SelectOptionDict(value=key, label=label) for key, label in assistants.items()
                    ]),
                ),
                vol.Required(CONF_PREFER_LOCAL, default=options.get(CONF_PREFER_LOCAL, True)): bool,
                vol.Required(CONF_BRIDGE_ENTITIES, default=options.get(CONF_BRIDGE_ENTITIES, [])): EntitySelector(
                    EntitySelectorConfig(multiple=True),
                ),
                vol.Required(CONF_EVENT_ENTITIES, default=options.get(CONF_EVENT_ENTITIES, [])): EntitySelector(
                    EntitySelectorConfig(multiple=True),
                ),
            }),
            errors=errors,
        )
