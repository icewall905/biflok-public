"""Store console settings and encrypt the secrets among them."""

from datetime import datetime
import json
import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, StringConstraints, TypeAdapter, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

KEY = "home_assistant"
SECTION = "home_assistant"
VOICE_ID_KEY = "voice_id"
VOICE_ID_SECTION = "voice_id"
SPEECH_KEY = "speech"
SPEECH_SECTION = "speech"
# What a stored secret shows as in a settings view: the console never needs the value back,
# only the knowledge that one is there.
SECRET_MASK = "********"
MAX_URL = 2048
MAX_TOKEN = 4096
REJECTED = frozenset({401, 403})
REJECTED_MESSAGE = "Home Assistant rejected the token."


class SecretStorageUnavailable(Exception):
    """Raised when a secret cannot be handled without a usable key."""

    def __init__(self, message: str = "Set BIFLOK_SECRET_KEY before storing a token.") -> None:
        super().__init__(message)
        self.message = message


def normalise_url(value: Any) -> str | None:
    """Return a bare http(s) URL and refuse anything a base URL cannot carry."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("The URL must be text")
    candidate = value.strip()
    if not candidate:
        return None
    if len(candidate) > MAX_URL:
        raise ValueError(f"The URL must be at most {MAX_URL} characters")
    if any(character.isspace() for character in candidate):
        raise ValueError("The URL must not include spaces")
    parsed = urlsplit(candidate)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("The URL must start with http:// or https://")
    if not parsed.hostname:
        raise ValueError("The URL must include a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("The URL must not include a username or password")
    if parsed.query or parsed.fragment:
        raise ValueError("The URL must not include a query or a fragment")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("The URL must include a valid port") from None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("The URL must include a valid port")
    return candidate.rstrip("/")


def normalise_secret(value: Any) -> str | None:
    """Treat a blank secret as absent so an empty field leaves storage alone."""
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A token must be text")
    return value.strip() or None


BaseUrl = Annotated[str | None, BeforeValidator(normalise_url)]
Token = Annotated[SecretStr, StringConstraints(max_length=MAX_TOKEN)]
OptionalToken = Annotated[Token | None, BeforeValidator(normalise_secret)]
TokenAdapter = TypeAdapter(OptionalToken)


class HomeAssistantSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: BaseUrl = None
    verify_tls: bool = True
    token: OptionalToken = None


ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
EntityID = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255)]

# Home Assistant's own identifier for a device: the lowercase string its registry hands out.
HA_DEVICE = re.compile(r"[a-z0-9_-]{1,64}")


def normalise_device_id(value: Any) -> str | None:
    """Treat a blank device field as absent, and refuse anything that is not a device ID."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A device ID must be text")
    device = value.strip()
    if not device:
        return None
    if not HA_DEVICE.fullmatch(device):
        raise ValueError("A device ID must be Home Assistant's own device identifier")
    return device


DeviceId = Annotated[str | None, BeforeValidator(normalise_device_id)]


class HomeControlSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    mode: Literal["all", "allowlist", "blocklist"] = "allowlist"
    allowlist: set[EntityID] = Field(default_factory=set, max_length=4000)
    blocklist: set[EntityID] = Field(default_factory=set, max_length=4000)

    @model_validator(mode="after")
    def require_list(self):
        if self.enabled and (self.mode == "allowlist" and not self.allowlist):
            raise ValueError("Select at least one entity for the whitelist.")
        return self

    def allows(self, entity: str) -> bool:
        return self.enabled and (
            self.mode == "all"
            or (self.mode == "allowlist" and entity in self.allowlist)
            or (self.mode == "blocklist" and entity not in self.blocklist)
        )

    def public(self) -> dict:
        return {"enabled": self.enabled, "mode": self.mode,
                "allowlist": sorted(self.allowlist), "blocklist": sorted(self.blocklist)}


class VoiceIdSettings(BaseModel):
    """The Speaker ID backend, the token for it, and the device enrollment is started from."""

    model_config = ConfigDict(extra="forbid")

    backend_url: BaseUrl = None
    token: OptionalToken = None
    device_id: DeviceId = None


class VoiceIdUpdate(VoiceIdSettings):
    """One console save: a field left out keeps what is stored, an empty token clears it."""


def normalise_text(value: Any) -> str | None:
    """Treat a blank text field as absent, so an empty box means the backend's own default."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A text field must be text")
    return value.strip() or None


OptionalText = Annotated[str | None, BeforeValidator(normalise_text)]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
VoiceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
# The two backends the household's satellites already speak to; any other pair can be saved.
STT_DEFAULT_URL = "https://stt.example"
TTS_DEFAULT_URL = "https://tts.example"


class SpeechSettings(BaseModel):
    """The speech backends the chat page and the console speak through, and the key for them."""

    model_config = ConfigDict(extra="forbid")

    stt_url: BaseUrl = STT_DEFAULT_URL
    # Unset means the first model the backend lists, which is how the satellites pick it.
    stt_model: OptionalText = None
    stt_language: OptionalText = "en"
    tts_url: BaseUrl = TTS_DEFAULT_URL
    tts_model: ModelName = "omnivoice"
    tts_voice: VoiceName = "jarvis"
    tts_format: Literal["mp3", "wav"] = "mp3"
    api_key: OptionalToken = None
    enabled: bool = True


class SpeechUpdate(SpeechSettings):
    """One console save: a field left out keeps what is stored, an empty key clears it."""


class HomeControlConflict(Exception):
    """The stored Home Assistant connection changed or is incomplete."""


class SecretBox:
    """Encrypt stored secrets with a Fernet key, or report that none is usable."""

    def __init__(self, key: str | None) -> None:
        self._fernet: Fernet | None = None
        candidate = key.strip() if isinstance(key, str) else None
        if candidate:
            try:
                self._fernet = Fernet(candidate)
            except (TypeError, ValueError):
                self._fernet = None

    @property
    def available(self) -> bool:
        return self._fernet is not None

    def encrypt(self, plaintext: str) -> str:
        if self._fernet is None:
            raise SecretStorageUnavailable()
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        if self._fernet is None:
            raise SecretStorageUnavailable("Set BIFLOK_SECRET_KEY before reading a stored token.")
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except (InvalidToken, TypeError, ValueError):
            raise SecretStorageUnavailable(
                "The stored token was written with a different BIFLOK_SECRET_KEY."
            ) from None


def timestamp(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def public_home_assistant_value(
    value: dict | None, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe a stored section without ever handing back its secret."""
    stored = value or {}
    return {
        "url": stored.get("url"),
        "has_token": bool(stored.get("token")),
        "verify_tls": bool(stored.get("verify_tls", True)),
        "updated_at": timestamp(updated_at),
        "updated_by": updated_by,
    }


async def read_home_assistant(engine: AsyncEngine, box: SecretBox) -> HomeAssistantSettings:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    return home_assistant_from_value(row["value"] if row is not None else None, box)


def home_assistant_from_value(value: dict | None, box: SecretBox) -> HomeAssistantSettings:
    stored = value or {}
    values: dict[str, Any] = {"url": stored.get("url"), "verify_tls": stored.get("verify_tls", True)}
    if stored.get("token"):
        values["token"] = box.decrypt(stored["token"])
    return HomeAssistantSettings.model_validate(values)


async def public_home_assistant(engine: AsyncEngine) -> dict:
    connection, _ = await public_home_assistant_sections(engine)
    return connection


async def public_home_assistant_sections(engine: AsyncEngine) -> tuple[dict, dict]:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": KEY})).mappings().one_or_none()
    stored = (row["value"] or {}) if row else {}
    updated_at = row["updated_at"] if row else None
    updated_by = row["updated_by"] if row else None
    connection_view = public_home_assistant_value(stored, updated_at, updated_by)
    policy = HomeControlSettings.model_validate(stored.get("control", {}))
    return connection_view, public_home_control_value(policy, updated_at, updated_by)


def public_home_control_value(
    policy: HomeControlSettings, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe the saved device-control policy, with who changed it and when."""
    revision = timestamp(updated_at)
    return {**policy.public(), "connection_revision": revision,
            "updated_at": revision, "updated_by": updated_by}


async def save_home_assistant(
    engine: AsyncEngine, author: str, *, url: str | None, token: SecretStr | str | None = None,
    clear_token: bool = False, verify_tls: bool = True, box: SecretBox,
) -> dict:
    """Upsert the section and append its snapshot, keeping the token unless told otherwise."""
    settings = HomeAssistantSettings(url=url, verify_tls=verify_tls)
    supplied = TokenAdapter.validate_python(token)
    secret = supplied.get_secret_value() if supplied is not None else None
    if secret is not None and not box.available:
        raise SecretStorageUnavailable()
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key FOR UPDATE
        """), {"key": KEY})).mappings().one_or_none()
        stored = dict(row["value"]) if row is not None else {}
        if clear_token:
            encrypted = None
        elif secret is not None:
            encrypted = box.encrypt(secret)
        else:
            encrypted = stored.get("token")
        value = {"url": settings.url, "verify_tls": settings.verify_tls, "token": encrypted}
        if control := stored.get("control"):
            unchanged = all(stored.get(field) == current for field, current in value.items())
            value["control"] = control if unchanged else {**control, "enabled": False}
        saved = await write_home_assistant_row(connection, author, SECTION, value)
    return public_home_assistant_value(saved["value"], saved["updated_at"], saved["updated_by"])


async def write_home_assistant_row(connection, author: str, section: str, value: dict):
    return await write_settings_row(connection, author, KEY, section, value)


async def write_settings_row(connection, author: str, key: str, section: str, value: dict):
    snapshot = json.dumps(value)
    saved = (await connection.execute(text("""
            INSERT INTO settings (key, value, updated_by)
            VALUES (:key, CAST(:value AS jsonb), :author)
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = now(),
                updated_by = EXCLUDED.updated_by
            RETURNING value, updated_at, updated_by
    """), {"key": key, "value": snapshot, "author": author})).mappings().one()
    await connection.execute(text("""
            INSERT INTO settings_revisions (author, section, snapshot)
            VALUES (:author, :section, CAST(:snapshot AS jsonb))
    """), {"author": author, "section": section, "snapshot": snapshot})
    return saved


async def save_home_control(engine: AsyncEngine, author: str, data: HomeControlSettings,
                            connection_revision: str | None, box: SecretBox) -> dict:
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at FROM settings WHERE key = :key FOR UPDATE
        """), {"key": KEY})).mappings().one_or_none()
        if row is None or timestamp(row["updated_at"]) != connection_revision:
            raise HomeControlConflict("Home Assistant settings changed. Reload Settings and try again.")
        value = row["value"] or {}
        if data.enabled:
            stored = home_assistant_from_value(value, box)
            if not stored.url or not stored.token:
                raise HomeControlConflict("Save the Home Assistant URL and access token before enabling control.")
        saved = await write_home_assistant_row(connection, author, "home_assistant_control",
                                               {**value, "control": data.public()})
    return public_home_control_value(data, saved["updated_at"], saved["updated_by"])


def public_voice_id_value(
    value: dict | None, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe the stored Voice ID backend without ever handing back its token."""
    stored = value or {}
    return {
        "backend_url": stored.get("backend_url"),
        "has_token": bool(stored.get("token")),
        "device_id": stored.get("device_id"),
        "updated_at": timestamp(updated_at),
        "updated_by": updated_by,
    }


async def read_voice_id(engine: AsyncEngine, box: SecretBox) -> VoiceIdSettings:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": VOICE_ID_KEY})).mappings().one_or_none()
    return voice_id_from_value(row["value"] if row is not None else None, box)


def voice_id_from_value(value: dict | None, box: SecretBox) -> VoiceIdSettings:
    """The stored Voice ID settings, with the token decrypted for a caller that needs it."""
    stored = value or {}
    values: dict[str, Any] = {"backend_url": stored.get("backend_url"), "device_id": stored.get("device_id")}
    if stored.get("token"):
        values["token"] = box.decrypt(stored["token"])
    return VoiceIdSettings.model_validate(values)


def voice_id_value(stored: dict | None, update: VoiceIdUpdate, box: SecretBox) -> dict:
    """The row a save writes: an absent field keeps its stored value, an empty token clears it."""
    stored = stored or {}
    supplied = update.model_fields_set
    secret = update.token.get_secret_value() if update.token is not None else None
    if secret is not None and not box.available:
        raise SecretStorageUnavailable()
    if "token" in supplied:
        encrypted = box.encrypt(secret) if secret is not None else None
    else:
        encrypted = stored.get("token")
    settings = VoiceIdSettings(
        backend_url=update.backend_url if "backend_url" in supplied else stored.get("backend_url"),
        device_id=update.device_id if "device_id" in supplied else stored.get("device_id"),
    )
    return {"backend_url": settings.backend_url, "device_id": settings.device_id, "token": encrypted}


async def save_voice_id(
    engine: AsyncEngine, author: str, data: VoiceIdUpdate | dict, box: SecretBox,
) -> dict:
    """Upsert the Voice ID section and append its snapshot, keeping the token unless told otherwise."""
    update = data if isinstance(data, VoiceIdUpdate) else VoiceIdUpdate.model_validate(data)
    # A bad URL or an unusable key is refused here, before the transaction opens.
    voice_id_value({}, update, box)
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key FOR UPDATE
        """), {"key": VOICE_ID_KEY})).mappings().one_or_none()
        value = voice_id_value(dict(row["value"]) if row is not None else {}, update, box)
        saved = await write_settings_row(connection, author, VOICE_ID_KEY, VOICE_ID_SECTION, value)
    return public_voice_id_value(saved["value"], saved["updated_at"], saved["updated_by"])


def public_speech_value(
    value: dict | None, updated_at: datetime | None = None, updated_by: str | None = None,
) -> dict:
    """Describe the stored speech backends without ever handing back the key.

    The key itself is a fixed mask: the console shows that one is stored, so the field can
    be left blank to keep it, and never sends the value anywhere.
    """
    stored = value or {}
    return {
        "stt_url": stored.get("stt_url") or STT_DEFAULT_URL,
        "stt_model": stored.get("stt_model"),
        "stt_language": stored.get("stt_language", "en"),
        "tts_url": stored.get("tts_url") or TTS_DEFAULT_URL,
        "tts_model": stored.get("tts_model") or "omnivoice",
        "tts_voice": stored.get("tts_voice") or "jarvis",
        "tts_format": stored.get("tts_format") or "mp3",
        "enabled": bool(stored.get("enabled", True)),
        "has_api_key": bool(stored.get("api_key")),
        "api_key": SECRET_MASK if stored.get("api_key") else None,
        "updated_at": timestamp(updated_at),
        "updated_by": updated_by,
    }


async def public_speech(engine: AsyncEngine) -> dict:
    """The stored speech settings as the console reads them, even when nothing is saved."""
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value, updated_at, updated_by FROM settings WHERE key = :key
        """), {"key": SPEECH_KEY})).mappings().one_or_none()
    return public_speech_value(row["value"] if row is not None else None,
                               row["updated_at"] if row is not None else None,
                               row["updated_by"] if row is not None else None)


async def read_speech(engine: AsyncEngine, box: SecretBox) -> SpeechSettings:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key
        """), {"key": SPEECH_KEY})).mappings().one_or_none()
    return speech_from_value(row["value"] if row is not None else None, box)


def speech_from_value(value: dict | None, box: SecretBox) -> SpeechSettings:
    """The stored speech settings, with the key decrypted for a caller that needs it."""
    stored = dict(value or {})
    values: dict[str, Any] = {field: stored[field] for field in stored if field != "api_key"}
    if stored.get("api_key"):
        values["api_key"] = box.decrypt(stored["api_key"])
    return SpeechSettings.model_validate(values)


def speech_value(stored: dict | None, update: SpeechUpdate, box: SecretBox) -> dict:
    """The row a save writes: an absent field keeps its stored value, an empty key clears it."""
    kept = dict(stored or {})
    settings = SpeechSettings.model_validate({field: value for field, value in kept.items()
                                             if field != "api_key"})
    supplied = update.model_fields_set
    settings = settings.model_copy(update={field: getattr(update, field)
                                           for field in supplied if field != "api_key"})
    secret = update.api_key.get_secret_value() if update.api_key is not None else None
    if secret == SECRET_MASK:
        # The mask a view shows is not a key, so a console that posts it back unchanged keeps
        # whatever is stored rather than sealing the asterisks as the key.
        secret, supplied = None, supplied - {"api_key"}
    if secret is not None and not box.available:
        raise SecretStorageUnavailable()
    if "api_key" in supplied:
        encrypted = box.encrypt(secret) if secret is not None else None
    else:
        encrypted = kept.get("api_key")
    return {**settings.model_dump(exclude={"api_key"}), "api_key": encrypted}


async def save_speech(
    engine: AsyncEngine, author: str, data: SpeechUpdate | dict, box: SecretBox,
) -> dict:
    """Upsert the speech section and append its snapshot, keeping the key unless told otherwise."""
    update = data if isinstance(data, SpeechUpdate) else SpeechUpdate.model_validate(data)
    # A bad URL or an unusable key is refused here, before the transaction opens.
    speech_value({}, update, box)
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT value FROM settings WHERE key = :key FOR UPDATE
        """), {"key": SPEECH_KEY})).mappings().one_or_none()
        value = speech_value(dict(row["value"]) if row is not None else {}, update, box)
        saved = await write_settings_row(connection, author, SPEECH_KEY, SPEECH_SECTION, value)
    return public_speech_value(saved["value"], saved["updated_at"], saved["updated_by"])


async def recent_settings_revisions(engine: AsyncEngine, limit: int = 20) -> list[dict]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT id, created_at, author, section FROM settings_revisions ORDER BY id DESC LIMIT :limit
        """), {"limit": limit})
        return [
            {"id": row["id"], "created_at": timestamp(row["created_at"]),
             "author": row["author"], "section": row["section"]}
            for row in rows.mappings()
        ]


def failure(message: str) -> dict:
    return {"ok": False, "message": message, "version": None, "location_name": None, "entity_count": None}


def label(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


async def test_home_assistant(
    url: str, token: str | None, verify_tls: bool, *, transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Ask a Home Assistant instance for its configuration and its entities."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(
            base_url=url, verify=verify_tls, timeout=httpx.Timeout(10, connect=5), trust_env=False,
            headers=headers, transport=transport,
        ) as client:
            configuration = await client.get("/api/config")
            if configuration.status_code in REJECTED:
                return failure(REJECTED_MESSAGE)
            if not configuration.is_success:
                return failure(f"Home Assistant answered {configuration.status_code} for its configuration.")
            details = configuration.json()
            if token is None:
                version = label(details.get("version")) if isinstance(details, dict) else None
                reachable = f"Reached Home Assistant {version}" if version else "Reached Home Assistant"
                return {
                    "ok": False, "message": f"{reachable}, but no access token is stored.",
                    "version": version,
                    "location_name": label(details.get("location_name")) if isinstance(details, dict) else None,
                    "entity_count": None,
                }
            states = await client.get("/api/states")
            if states.status_code in REJECTED:
                return failure(REJECTED_MESSAGE)
            if not states.is_success:
                return failure(f"Home Assistant answered {states.status_code} for its entities.")
            entities = states.json()
    except httpx.TimeoutException:
        return failure("Home Assistant did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure("Could not reach Home Assistant.")
    except ValueError:
        return failure("Home Assistant answered with something unreadable.")
    if not isinstance(details, dict) or not isinstance(entities, list):
        return failure("Home Assistant answered with something unreadable.")
    version = label(details.get("version"))
    message = f"Connected to Home Assistant {version}." if version else "Connected to Home Assistant."
    return {
        "ok": True,
        "message": message,
        "version": version,
        "location_name": label(details.get("location_name")),
        "entity_count": len(entities),
    }
