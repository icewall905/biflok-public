"""Environment configuration for the chat-only service."""

import os
from typing import Annotated, Literal

from pydantic import AnyHttpUrl, BaseModel, Field, SecretStr, StringConstraints, TypeAdapter, ValidationError, model_validator

from .env_aliases import resolve_environment, resolve_setting
from .tools.providers.mcp_client import McpServer, ServerName


ThinkingEffort = Literal["low", "high", "xhigh"]


class Backend(BaseModel):
    url: AnyHttpUrl
    model: str = Field(min_length=1)
    api_key: SecretStr | None = None
    disable_thinking: bool = False
    # How hard a reasoning model thinks, sent as ``reasoning_effort``; ``None`` leaves it to the model.
    thinking_effort: ThinkingEffort | None = None
    max_streams: int = Field(default=1, ge=1, le=16)


LightId = Annotated[str, StringConstraints(pattern=r"^light\.[a-z0-9_]+$", max_length=255)]


class SatelliteLightPilot(BaseModel):
    satellite_id: str = Field(min_length=1, max_length=255)
    device_id: str = Field(min_length=1, max_length=128)
    target: LightId
    policy_alias: LightId


class Settings(BaseModel):
    api_key: SecretStr = Field(min_length=1)
    secret_key: SecretStr | None = None
    agent_token: SecretStr | None = Field(default=None, repr=False)
    primary: Backend
    fallback: Backend | None = None
    # A small fast model for routing, so the classifier does not queue behind the
    # conversation's endpoint slots. Unset means the primary backend answers.
    routing: Backend | None = None
    attempt_timeout: float = Field(default=8, gt=0, le=120)
    # The fallback is often cold when it is needed: its first prompt fills a cache the primary
    # already had. Unset, it gets attempt_timeout like the primary.
    fallback_attempt_timeout: float | None = Field(default=None, gt=0, le=120)
    # Turns no room waits on (Matrix, the console) give each backend this long instead.
    text_attempt_timeout: float = Field(default=30, gt=0, le=300)
    text_fallback_attempt_timeout: float = Field(default=30, gt=0, le=300)
    secure_cookie: bool = True
    trace_retain_messages: bool = False
    trace_retention_days: int = Field(default=30, ge=1, le=365)
    tools_enabled: bool = False
    # "keywords" offers the tools whose words the request uses; "all" offers every tool the
    # caller may use on every turn, in a fixed order, so the prompt prefix stays cacheable.
    # "decay" keeps keyword-matched tools for five more turns before their leases expire.
    tool_selection: Literal["keywords", "all", "decay"] = "keywords"
    conversation_routing: bool = False
    routing_shadow: bool = False
    web_search_url: AnyHttpUrl | None = None
    # Life Hub, for its supermarket offers search.
    lifehub_url: AnyHttpUrl | None = None
    ha_calendar_entity: str | None = Field(default=None, pattern=r"^calendar\.[a-z0-9_]+$", max_length=128)
    # The household's shopping and to-do lists, when the names in Home Assistant do not say.
    shopping_list: str | None = Field(default=None, pattern=r"^todo\.[a-z0-9_]+$", max_length=128)
    tasks_list: str | None = Field(default=None, pattern=r"^todo\.[a-z0-9_]+$", max_length=128)
    web_fetch_user_agent: str = Field(default="BiflokBot/1.0", min_length=1, max_length=200)
    console_url: str = Field(default="https://biflok.example", min_length=1, max_length=200)
    browser_url: AnyHttpUrl | None = None
    browser_token: SecretStr | None = Field(default=None, repr=False)
    fast_path_mode: Literal["off", "shadow", "active"] = "off"
    # One release of fallback: the old proactive schedule path keeps sending morning
    # briefs directly while the seeded Morning brief automation is rolled out.
    proactive_legacy_morning_brief: bool = False
    tool_rounds: int = Field(default=4, ge=1, le=8)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    satellite_light_pilot: SatelliteLightPilot | None = None
    tool_light_targets: frozenset[str] = frozenset()
    tool_adults: frozenset[str] = frozenset()
    # Colony capabilities, requested one at a time and off until the call site that uses
    # one enforces its own full conjunction.
    colony_planning: bool = False
    colony_execution: bool = False
    colony_ui: bool = False
    colony_live_actions: bool = False
    mcp_servers: dict[ServerName, McpServer] = Field(default_factory=dict, repr=False)

    def routing_backend(self) -> Backend:
        """The backend the routing classifier calls, which is the primary unless one is set."""
        return self.routing or self.primary

    @model_validator(mode="after")
    def shared_endpoint_capacity(self) -> "Settings":
        if self.fallback and str(self.primary.url).rstrip("/") == str(self.fallback.url).rstrip("/"):
            capacity = min(self.primary.max_streams, self.fallback.max_streams)
            self.primary = self.primary.model_copy(update={"max_streams": capacity})
            self.fallback = self.fallback.model_copy(update={"max_streams": capacity})
        return self

    @classmethod
    def from_env(cls, *, warn: bool = False) -> "Settings":
        # Canonical BIFLOK_* settings only; the process environment is left untouched.
        env = resolve_environment(os.environ, warn=warn)
        try:
            mcp_servers = TypeAdapter(dict[ServerName, McpServer]).validate_json(
                env.get("BIFLOK_MCP_SERVERS") or "{}",
            )
        except ValidationError:
            raise ValueError("Invalid BIFLOK_MCP_SERVERS configuration") from None

        def backend(role: str) -> Backend:
            prefix = f"BIFLOK_{role}_"
            return Backend(
                url=env[prefix + "URL"],
                model=env[prefix + "MODEL"],
                api_key=env.get(prefix + "API_KEY") or None,
                disable_thinking=env.get(prefix + "DISABLE_THINKING", "false"),
                thinking_effort=env.get(prefix + "THINKING_EFFORT") or None,
                max_streams=env.get(prefix + "MAX_STREAMS", "1"),
            )

        agent_token = env.get("BIFLOK_AGENT_TOKEN") or None
        if agent_token is not None and not 24 <= len(agent_token) <= 512:
            raise ValueError("BIFLOK_AGENT_TOKEN must be 24 to 512 characters")

        def flag(suffix: str) -> bool:
            # Only true or false, any case, around trimmed whitespace. The message names the
            # key so a mistyped value never ends up in a log.
            key = "BIFLOK_" + suffix
            value = env.get(key, "false").strip().casefold()
            if value == "true":
                return True
            if value == "false":
                return False
            raise ValueError(f"Invalid {key}: expected true or false")

        return cls.model_validate({
            "api_key": env["BIFLOK_API_KEY"],
            "secret_key": env.get("BIFLOK_SECRET_KEY") or None,
            "agent_token": agent_token,
            "primary": backend("PRIMARY"),
            "fallback": backend("FALLBACK") if env.get("BIFLOK_FALLBACK_URL") else None,
            "routing": backend("ROUTING") if env.get("BIFLOK_ROUTING_URL") else None,
            "attempt_timeout": env.get("BIFLOK_ATTEMPT_TIMEOUT", "8"),
            "fallback_attempt_timeout": env.get("BIFLOK_FALLBACK_ATTEMPT_TIMEOUT") or None,
            "text_attempt_timeout": env.get("BIFLOK_TEXT_ATTEMPT_TIMEOUT", "30"),
            "text_fallback_attempt_timeout": env.get("BIFLOK_TEXT_FALLBACK_ATTEMPT_TIMEOUT", "30"),
            "secure_cookie": env.get("BIFLOK_SECURE_COOKIE", "true"),
            "trace_retain_messages": env.get("BIFLOK_TRACE_RETAIN_MESSAGES", "false"),
            "trace_retention_days": env.get("BIFLOK_TRACE_RETENTION_DAYS", "30"),
            "tools_enabled": env.get("BIFLOK_TOOLS_ENABLED", "false"),
            "tool_selection": env.get("BIFLOK_TOOL_SELECTION", "keywords"),
            "conversation_routing": env.get("BIFLOK_CONVERSATION_ROUTING", "false"),
            "routing_shadow": env.get("BIFLOK_ROUTING_SHADOW", "false"),
            "web_search_url": env.get("BIFLOK_WEB_SEARCH_URL") or None,
            "lifehub_url": env.get("BIFLOK_LIFEHUB_URL") or None,
            "ha_calendar_entity": env.get("BIFLOK_HA_CALENDAR_ENTITY") or None,
            "shopping_list": env.get("BIFLOK_SHOPPING_LIST") or None,
            "tasks_list": env.get("BIFLOK_TASKS_LIST") or None,
            "web_fetch_user_agent": env.get("BIFLOK_WEB_FETCH_USER_AGENT", "BiflokBot/1.0"),
            "console_url": resolve_setting(os.environ, "CONSOLE_URL", "https://biflok.example")
            or "https://biflok.example",
            "browser_url": env.get("BIFLOK_BROWSER_URL") or None,
            "browser_token": env.get("BIFLOK_BROWSER_TOKEN") or None,
            "fast_path_mode": env.get("BIFLOK_FAST_PATH_MODE", "off"),
            "proactive_legacy_morning_brief": flag("PROACTIVE_LEGACY_MORNING_BRIEF"),
            "tool_rounds": env.get("BIFLOK_TOOL_ROUNDS", "4"),
            "timezone": env.get("BIFLOK_TIMEZONE") or env.get("TZ") or "UTC",
            "satellite_light_pilot": SatelliteLightPilot.model_validate_json(env["BIFLOK_SATELLITE_LIGHT_PILOT"])
            if env.get("BIFLOK_SATELLITE_LIGHT_PILOT") else None,
            "tool_light_targets": frozenset(value.strip() for value in env.get("BIFLOK_TOOL_LIGHT_TARGETS", "").split(",")
                                     if value.strip()),
            "tool_adults": frozenset(value.strip() for value in env.get("BIFLOK_TOOL_ADULTS", "").split(",")
                              if value.strip()),
            "colony_planning": flag("COLONY_PLANNING"),
            "colony_execution": flag("COLONY_EXECUTION"),
            "colony_ui": flag("COLONY_UI"),
            "colony_live_actions": flag("COLONY_LIVE_ACTIONS"),
            "mcp_servers": mcp_servers,
        })
