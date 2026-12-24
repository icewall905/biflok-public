"""Saved model endpoint and tool settings for the conversation API."""

from datetime import datetime
import ipaddress
import logging
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_validator,
)
from sqlalchemy import text

from .colony.budget import (
    DEFAULT_DEADLINE_SECONDS,
    DEFAULT_MAX_MODEL_CALLS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_TOOL_CALLS,
)
from .config import Backend, Settings, ThinkingEffort
from .llm import configure_endpoint
from .settings_store import OptionalToken, SecretBox, normalise_url, timestamp, write_settings_row

logger = logging.getLogger(__name__)

KEY = "model_endpoints"
Capacity = Annotated[int, Field(strict=True, ge=1, le=16)]
ModelTimeout = Annotated[float, Field(gt=0, le=120)]
EndpointURL = Annotated[str, BeforeValidator(normalise_url)]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
FallbackMode = Literal["deployment", "custom", "disabled"]

# Model roles: a bee or other caller names a role, and the role names one of the two
# endpoints Biflok already keeps. Anything unknown resolves to ``primary`` with a warning.
PRIMARY_ROLE = "primary"
FALLBACK_ROLE = "fallback"
DEFAULT_ROLE_ENDPOINTS: dict[str, str] = {PRIMARY_ROLE: PRIMARY_ROLE, FALLBACK_ROLE: FALLBACK_ROLE}
# The Desktop bee's roles (03 §3.3). They are known roles without being endpoints: each
# answers on another role's endpoint until an owner maps it itself, so a household that
# never touches them keeps running on ``primary`` exactly as before.
VISION_ROLE = "vision"
VISION_FAST_ROLE = "vision_fast"
KNOWN_ROLES = frozenset({PRIMARY_ROLE, FALLBACK_ROLE, VISION_ROLE, VISION_FAST_ROLE})
# ``vision_fast`` → ``vision`` → ``primary``: the observer's notes may run on a cheap model
# while the session itself runs on the vision model, and both settle on ``primary`` when
# nobody maps them.
ROLE_FALLBACKS: dict[str, tuple[str, ...]] = {
    VISION_ROLE: (PRIMARY_ROLE,),
    VISION_FAST_ROLE: (VISION_ROLE, PRIMARY_ROLE),
}
# Every endpoint a role may point at: the two slots ``llm`` already tries.
EndpointRole = Literal["primary", "fallback"]


def _role_key(value: str) -> str:
    key = value.strip()
    if not key or len(key) > 64:
        raise ValueError("A model role is a short name such as 'primary' or 'fallback'")
    return key


class EndpointFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: EndpointURL
    model: ModelName
    max_streams: Capacity | None = None
    disable_thinking: bool = False
    thinking_effort: ThinkingEffort | None = Field(default=None, json_schema_extra={"x-biflok-versioned": True})


class EndpointUpdate(EndpointFields):
    api_key: OptionalToken = None
    remove_key: bool = False

    @model_validator(mode="after")
    def one_key_action(self) -> "EndpointUpdate":
        if self.api_key is not None and self.remove_key:
            raise ValueError("Choose either a new API key or Remove API key.")
        return self


class SavedEndpoint(EndpointFields):
    encrypted_key: str | None = None
    use_deployment_key: bool = False

    def backend(self, deployment: Backend | None, box: SecretBox) -> Backend:
        api_key = None
        if self.encrypted_key:
            api_key = SecretStr(box.decrypt(self.encrypted_key))
        elif self.use_deployment_key and deployment and same_url(self.url, str(deployment.url)):
            api_key = deployment.api_key
        return Backend(
            url=self.url, model=self.model, api_key=api_key, disable_thinking=self.disable_thinking,
            thinking_effort=self.thinking_effort,
            max_streams=self.max_streams or (deployment.max_streams if deployment else 1),
        )


RoleMap = Annotated[dict[str, EndpointRole], Field(max_length=32)]


class SettingsFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fallback_mode: FallbackMode = "deployment"
    attempt_timeout: ModelTimeout | None = None
    tools_enabled: bool | None = None
    tool_selection: Literal["keywords", "all", "decay"] | None = None
    # A role name mapped to the endpoint slot it answers on. Saved settings that predate
    # the map have no member, and the default map keeps ``primary``/``fallback`` as before.
    # It rides on ``ModelUpdate`` as a reviewed optional request field (UP-32), which the
    # OpenAPI compatibility gate admits only when the property carries this marker.
    # ``None`` (a request that omits it) keeps the saved map, so an older console that
    # only knows the endpoint fields cannot silently reset a household's roles.
    role_endpoints: RoleMap | None = Field(
        default_factory=lambda: dict(DEFAULT_ROLE_ENDPOINTS),
        json_schema_extra={"x-biflok-versioned": True},
    )

    @field_validator("role_endpoints")
    @classmethod
    def _role_names(cls, value: dict[str, EndpointRole] | None) -> dict[str, EndpointRole] | None:
        if value is None:
            return None
        cleaned = {_role_key(role): endpoint for role, endpoint in value.items()}
        duplicated = {role for role in cleaned if sum(key.strip() == role for key in value) > 1}
        if duplicated:
            raise ValueError("A model role may only be listed once")
        return cleaned


class ModelUpdate(SettingsFields):
    primary: EndpointUpdate | None = None
    fallback: EndpointUpdate | None = None

    # An omitted map preserves the saved one (``None``); an explicit ``{}`` restores the
    # default behaviour, because the endpoint defaults still answer for every role.
    role_endpoints: RoleMap | None = Field(
        default=None, json_schema_extra={"x-biflok-versioned": True},
    )

    @model_validator(mode="after")
    def require_custom_fallback(self) -> "ModelUpdate":
        if (self.fallback_mode == "custom") != (self.fallback is not None):
            raise ValueError("Provide fallback endpoint details when using a custom fallback.")
        return self


class ModelSettings(SettingsFields):
    primary: SavedEndpoint | None = None
    fallback: SavedEndpoint | None = None


class EndpointKeyRequired(Exception):
    pass


def same_url(first: str, second: str) -> bool:
    return first.rstrip("/") == second.rstrip("/")


_LOCAL_V4 = tuple(ipaddress.ip_network(c) for c in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "169.254.0.0/16", "0.0.0.0/32"))
_LOCAL_V6 = tuple(ipaddress.ip_network(c) for c in (
    "::1/128", "::/128", "fe80::/10", "fc00::/7"))


def is_local_endpoint(url: object) -> bool:
    """Whether a model URL points at localhost, a LAN host or a private/loopback address.

    Read-only and offline: no DNS lookup. Host names that are not ``localhost``/``.local``
    count as external, and an invalid or hostless URL is conservatively external too.
    """
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlsplit(raw if "://" in raw else "//" + raw)
        host = parsed.hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    networks = _LOCAL_V4 if isinstance(address, ipaddress.IPv4Address) else _LOCAL_V6
    return any(address in network for network in networks)


def role_chain(role: str) -> tuple[str, ...]:
    """A role and the roles it falls back to, in order, starting with itself.

    ``vision_fast`` answers on ``vision`` until an owner maps it, and ``vision`` answers on
    ``primary``; every other role is only itself, so nothing about them changes.
    """
    key = role.strip() if role and role.strip() else PRIMARY_ROLE
    return (key, *ROLE_FALLBACKS.get(key, ()))


def endpoint_for_role(
    role: str, configured: Settings, saved: ModelSettings | None = None,
) -> tuple[Backend, str] | None:
    """The backend a model role answers on, and the endpoint it settled on (``primary`` or ``fallback``).

    ``configured`` is the resolved settings (``resolve``'s output); ``saved`` supplies the
    role map, and without it (or without a map in it) the ``primary``/``fallback`` defaults
    apply and ``vision``/``vision_fast`` follow their chain. An unknown role, or a role
    mapped to an endpoint this deployment has no backend for, resolves to ``primary`` and
    says so in the log. ``None`` means no endpoint is configured at all.
    """
    key = role.strip() if role and role.strip() else PRIMARY_ROLE
    endpoints = dict(DEFAULT_ROLE_ENDPOINTS)
    if saved is not None:
        endpoints.update(saved.role_endpoints)
    endpoint = next(
        (endpoints[candidate] for candidate in role_chain(key) if candidate in endpoints), None,
    )
    if endpoint is None:
        logger.warning("Unknown model role %r; using the primary endpoint.", key)
        endpoint = PRIMARY_ROLE
    backend = configured.fallback if endpoint == FALLBACK_ROLE else configured.primary
    if backend is None and endpoint != PRIMARY_ROLE:
        logger.warning("Model role %r maps to an unconfigured fallback; using the primary endpoint.", key)
        endpoint = PRIMARY_ROLE
        backend = configured.primary
    if backend is None:
        return None
    return backend, endpoint


async def read(engine) -> ModelSettings:
    async with engine.connect() as connection:
        value = await connection.scalar(text("SELECT value FROM settings WHERE key = :key"), {"key": KEY})
    return ModelSettings.model_validate(value or {})


async def save(engine, author: str, model: ModelSettings) -> dict:
    async with engine.begin() as connection:
        return await write_settings_row(connection, author, KEY, KEY, model.model_dump())


async def saved_stamp(engine) -> tuple[datetime | None, str | None]:
    """When and by whom the saved model settings last changed."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return (row["updated_at"], row["updated_by"]) if row is not None else (None, None)


def updated_endpoint(data: EndpointUpdate | None, current: Backend | None, saved: SavedEndpoint | None,
                     deployment: Backend | None, box: SecretBox) -> SavedEndpoint | None:
    if data is None:
        return None
    encrypted_key = None
    use_deployment_key = False
    if data.api_key is not None:
        encrypted_key = box.encrypt(data.api_key.get_secret_value())
    elif not data.remove_key and current and current.api_key:
        if not same_url(data.url, str(current.url)):
            raise EndpointKeyRequired("Enter the API key for the new URL or select Remove API key.")
        encrypted_key = saved.encrypted_key if saved else None
        use_deployment_key = encrypted_key is None and bool(deployment and same_url(data.url, str(deployment.url)))
    return SavedEndpoint(
        **data.model_dump(exclude={"api_key", "remove_key"}),
        encrypted_key=encrypted_key, use_deployment_key=use_deployment_key,
    )


def update(data: ModelUpdate, current: Settings, saved: ModelSettings, deployment: Settings,
           box: SecretBox) -> ModelSettings:
    roles = saved.role_endpoints if data.role_endpoints is None else data.role_endpoints
    # A saved row that predates the map has no member; the endpoint defaults stand in.
    roles = dict(DEFAULT_ROLE_ENDPOINTS) if roles is None else dict(roles)
    return ModelSettings(
        **data.model_dump(exclude={"primary", "fallback", "role_endpoints"}),
        primary=updated_endpoint(data.primary, current.primary, saved.primary, deployment.primary, box),
        fallback=updated_endpoint(data.fallback, current.fallback, saved.fallback, deployment.fallback, box),
        role_endpoints=roles,
    )


def resolve(deployment: Settings, saved: ModelSettings, box: SecretBox) -> Settings:
    primary = saved.primary.backend(deployment.primary, box) if saved.primary else deployment.primary.model_copy()
    fallback = None
    if saved.fallback_mode == "custom" and saved.fallback:
        fallback = saved.fallback.backend(deployment.fallback, box)
    elif saved.fallback_mode == "deployment" and deployment.fallback:
        fallback = deployment.fallback.model_copy()
    if fallback and same_url(str(primary.url), str(fallback.url)):
        primary.max_streams = fallback.max_streams = min(primary.max_streams, fallback.max_streams)
    return deployment.model_copy(update={
        "primary": primary, "fallback": fallback,
        "attempt_timeout": saved.attempt_timeout or deployment.attempt_timeout,
        "tools_enabled": deployment.tools_enabled if saved.tools_enabled is None else saved.tools_enabled,
        "tool_selection": saved.tool_selection or deployment.tool_selection,
    })


def activate(state, settings: Settings, saved: ModelSettings) -> None:
    for backend in (settings.primary, settings.fallback):
        if backend is not None:
            configure_endpoint(backend)
    state.settings = settings
    state.model_overrides = saved
    # The role map rides along so a runner can look a bee's ``model_role`` up without the
    # registry: ``endpoint_for_role(role, state.settings, saved)``.
    state.model_role_endpoints = dict(saved.role_endpoints)


def colony(settings: Settings) -> dict:
    """What colony work may use: one entry per configured endpoint, then one mission's ceilings.

    Nothing that identifies a provider belongs here — no URL, model name, key or key-presence
    flag — because this projection says how much colony work may spend, not which endpoint
    answers. Both endpoints carry ``unapproved`` and no capabilities until the trusted
    scheduler resolver classifies them: a hostname never establishes approval, and a model
    that answered the existing probe is not approved by that. A fallback on the primary's own
    URL shares that endpoint's capacity, the rule ``resolve`` and ``Settings`` already apply by
    ``same_url``, so it is the same pool and the same effective limit.
    """
    primary, fallback = settings.primary, settings.fallback
    shared = fallback is not None and same_url(str(primary.url), str(fallback.url))
    return {
        "endpoints": [
            {
                "role": role,
                "pool": "primary" if shared else role,
                "max_streams": backend.max_streams,
                "privacy_class": "unapproved",
                "capabilities": [],
            }
            for role, backend in (("primary", primary), ("fallback", fallback))
            if backend is not None
        ],
        "mission_budget": {
            "max_model_calls": DEFAULT_MAX_MODEL_CALLS,
            "max_tool_calls": DEFAULT_MAX_TOOL_CALLS,
            "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
            "deadline_seconds": DEFAULT_DEADLINE_SECONDS,
        },
    }


def public(state, updated_at: datetime | None = None, updated_by: str | None = None) -> dict:
    settings = state.settings
    deployment = getattr(state, "deployment_settings", settings)
    saved = getattr(state, "model_overrides", ModelSettings())

    def endpoint(backend: Backend | None, defaults: Backend | None,
                 override: SavedEndpoint | None) -> dict | None:
        if backend is None:
            return None
        return {
            "url": str(backend.url), "model": backend.model, "has_key": backend.api_key is not None,
            "disable_thinking": backend.disable_thinking, "thinking_effort": backend.thinking_effort,
            "max_streams": backend.max_streams,
            "deployment_max_streams": defaults.max_streams if defaults else 1,
            "stream_override": override.max_streams if override else None,
        }

    return {
        "primary": endpoint(settings.primary, deployment.primary, saved.primary),
        "fallback": endpoint(settings.fallback, deployment.fallback, saved.fallback),
        "primary_overridden": saved.primary is not None,
        "fallback_mode": saved.fallback_mode,
        "has_deployment_fallback": deployment.fallback is not None,
        "colony": colony(settings),
        "attempt_timeout": settings.attempt_timeout,
        "timeout_override": saved.attempt_timeout,
        "deployment_timeout": deployment.attempt_timeout,
        "tools_enabled": settings.tools_enabled,
        "tools_override": saved.tools_enabled,
        "deployment_tools_enabled": deployment.tools_enabled,
        "tool_selection": settings.tool_selection,
        "tool_selection_override": saved.tool_selection,
        "role_endpoints": dict(saved.role_endpoints),
        "deployment_role_endpoints": dict(DEFAULT_ROLE_ENDPOINTS),
        "deployment_tool_selection": deployment.tool_selection,
        "warning": getattr(state, "model_settings_warning", ""),
        "updated_at": timestamp(updated_at),
        "updated_by": updated_by,
    }
