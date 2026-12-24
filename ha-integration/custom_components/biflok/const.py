"""Names shared by the config entry, conversation agent, and sensors."""

DOMAIN = "biflok"
CONF_ASSISTANT = "assistant_id"
CONF_PREFER_LOCAL = "prefer_local"
CONF_BRIDGE_ENTITIES = "bridge_entities"
CONF_EVENT_ENTITIES = "event_entities"
CONF_ENTRY_ID = "entry_id"
DEFAULT_ASSISTANT = "biflok"
MAX_BRIDGE_ENTITIES = 256
SIGNAL_LATENCY = "biflok_latency_{}"


def normalize_assistant_id(value):
    """Return the canonical Biflok default when an option is unset."""
    return value or DEFAULT_ASSISTANT
