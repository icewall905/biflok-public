"""Keep a person's connected accounts, their public settings and their secret.

An account is one service a person connected to Biflok: mail, calendars, Matrix, and a
few others. The kind says what it is, the label is the person's own name for it, the
config holds the settings that are safe to show back, and the secret — a password, an app
password or an access token — is encrypted with the application's ``SecretBox`` before it
is stored. ``Account`` never carries the secret; the store only decrypts one when a
connection check asks for it.

An imap account may also keep outgoing-mail settings (``smtp_host`` and the rest of
02 §2.2 of the mail client plan, decision D1): they live in the same config JSON and
reuse the account's IMAP username and secret, so no new account kind and no new secret
are needed to send mail.
"""

from __future__ import annotations

import asyncio
import imaplib
import json
import smtplib
import ssl
import xml.etree.ElementTree as ElementTree
from contextlib import suppress
from datetime import datetime
from email.utils import parseaddr
from ipaddress import ip_address, ip_network
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .mailsend import ERROR_MESSAGES
from .settings_store import SecretBox, SecretStorageUnavailable

AccountKind = Literal["imap", "caldav", "carddav", "matrix", "nextcloud", "plex", "ntfy", "gotify",
                      "custom", "jellyfin", "jellyseerr", "syndex", "pantrynanny", "healthhub",
                      "lifehub_mcp"]
# The kinds with a connection check; the rest say so instead of guessing.
TESTABLE_KINDS: tuple[str, ...] = ("imap", "caldav", "matrix", "jellyfin", "jellyseerr", "syndex",
                                   "pantrynanny", "healthhub", "lifehub_mcp")
CANNOT_TEST = "cannot test this kind yet"
MAX_LABEL = 80
MAX_SECRET = 4096
MAX_URL = 2048
CONFIG_KEYS = frozenset({
    "url", "host", "port", "ssl", "username", "folder",
    # Outgoing mail on an imap account (mail-client-plan D1, 02 §2.2). The IMAP username
    # and secret are reused, so none of these keys is secret-shaped.
    "smtp_host", "smtp_port", "smtp_security", "from_address", "from_name", "sent_folder",
})
# Anything secret-shaped belongs in the encrypted secret, never in the settings.
SECRET_WORDS = ("password", "passwd", "token", "secret", "api_key", "apikey", "credential", "private")
# The settings an account of each kind cannot do without.
REQUIRED = {
    "imap": ("host",),
    "caldav": ("url",),
    "carddav": ("url",),
    "matrix": ("url",),
    "nextcloud": ("url",),
    "ntfy": ("url",),
    "gotify": ("url",),
    "jellyfin": ("url",),
    "jellyseerr": ("url",),
    "syndex": ("url",),
    "pantrynanny": ("url",),
    "healthhub": ("url",),
    "lifehub_mcp": ("url",),
}
# The kinds the Health bee connects through; migration 0073 widened the kind CHECK for them.
HEALTH_ACCOUNT_KINDS = ("healthhub", "lifehub_mcp")
# Plain HTTP is only allowed towards these private ranges; every other host needs HTTPS.
RFC1918 = tuple(ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
TIMEOUT = httpx.Timeout(10, connect=5)
IMAP_TIMEOUT = 10
DEFAULT_IMAP_PORT = 993
# Outgoing mail (02 §2.2, 03 §3.3): submission over SSL on port 465 unless the settings
# say otherwise, with the same 30 s deadline the sender of 03 §3.3 uses.
SMTP_TIMEOUT = 30
DEFAULT_SMTP_PORT = 465
SMTP_SECURITIES = ("ssl", "starttls")
DEFAULT_SMTP_SECURITY = "ssl"
REJECTED = frozenset({401, 403})
MATRIX_WHOAMI = "/_matrix/client/v3/account/whoami"
MATRIX_LOGIN = "/_matrix/client/v3/login"
JELLYFIN_INFO = "/System/Info"
JELLYSEERR_ME = "/api/v1/auth/me"
# The fields a Jellyseerr answer may name its user in, in the order they are trusted.
JELLYSEERR_NAMES = ("username", "jellyfinUsername", "plexUsername", "email")
# The first message of an MCP session, which is also what tells a hub from any other endpoint.
MCP_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "Biflok", "version": "1"},
    },
}
MCP_ACCEPT = "application/json, text/event-stream"
# The follow-up messages of an MCP session, sent once the initialize answer came back.
MCP_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
MCP_TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
NOT_A_HUB = "The Syndex hub answered, but not as a hub; check the URL points at its /mcp endpoint."
# The Life Hub read-only MCP (health-bee-plan/reference/healthhub-survey.md): the server name
# that proves the endpoint, and the tools 06 §6.1 reads through a lifehub_mcp account.
LIFEHUB_SERVER = "healthhub-readonly"
LIFEHUB_TOOLS = ("get_metrics", "get_symptoms", "get_medications", "get_today_summary")
# The HealthHub agent API route a connection check asks, appended to the saved base URL.
HEALTHHUB_ME = "/api/agent/v1/me"
# What each MCP service says when it refuses the stored secret.
MCP_REJECTED = {
    "syndex": "The Syndex hub rejected that API key.",
    "pantrynanny": "PantryNanny rejected that device token.",
    "lifehub": "The Life Hub MCP rejected that token.",
}
CALENDAR_PROBE = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:displayname/>'
    '<d:current-user-principal/></d:prop></d:propfind>'
)
HOME_PROBE = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
    '<d:prop><c:calendar-home-set/></d:prop></d:propfind>'
)
DAV = "{DAV:}"
CALDAV = "{urn:ietf:params:xml:ns:caldav}"
NOT_A_CALENDAR = "That URL is not a calendar; Biflok reads one calendar collection."
FIELDS = (
    "id, person_key, kind, label, config, (secret IS NOT NULL) AS configured, enabled, "
    "verified_at, created_at, updated_at"
)
OWNER = "(CAST(:person_key AS text) IS NULL OR person_key = :person_key)"
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LABEL)]
Token = Annotated[SecretStr, StringConstraints(max_length=MAX_SECRET)]


def normalise_secret(value):
    """Treat a blank secret as absent, so an empty field leaves the stored one alone."""
    if isinstance(value, SecretStr):
        value = value.get_secret_value()
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A secret must be text")
    return value if value.strip() else None


AccountSecret = Annotated[Token | None, BeforeValidator(normalise_secret)]


def checked_url(value) -> str:
    """Return an http(s) URL an account may keep, or say what is wrong with it."""
    if not isinstance(value, str):
        raise ValueError("The URL must be text")
    candidate = value.strip()
    if not candidate:
        raise ValueError("The URL must not be blank")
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
    try:
        parsed.port
    except ValueError:
        raise ValueError("The URL must include a valid port") from None
    return candidate


def https_required(url: str) -> bool:
    """Whether a URL must use HTTPS: always, except towards an RFC1918 address."""
    if urlsplit(url).scheme == "https":
        return False
    try:
        address = ip_address(urlsplit(url).hostname or "")
    except ValueError:
        return True
    return not any(address in network for network in RFC1918)


def plain_address(value) -> str | None:
    """The value when it is exactly one plain address, and None otherwise.

    Unlike the ``PlainAddress`` of the mailsend models, which normalises
    ``"Display Name <addr@example.com>"`` to ``"addr@example.com"``, a saved setting must
    BE the plain address (02 §2.2: "no display name, no CR/LF"), so a display name, a
    second address or any extra text is refused here rather than stripped. CR and LF are
    refused either way, so no address can carry a header line in (03 §3.6).
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or "\r" in candidate or "\n" in candidate:
        return None
    _name, addr = parseaddr(candidate)
    if (
        not addr
        or addr != candidate
        or addr.count("@") != 1
        or addr.startswith("@")
        or addr.endswith("@")
        or any(character.isspace() for character in addr)
        or any(character in addr for character in ",;<>")
    ):
        return None
    return addr


def checked_from_address(value) -> str:
    """The From address a settings value may keep: one plain address, nothing else."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("from_address must be text that is not blank")
    candidate = value.strip()
    if "\r" in candidate or "\n" in candidate:
        raise ValueError("The from address must not contain line breaks")
    if plain_address(candidate) is None:
        raise ValueError(
            "The from address must be one plain address, like name@example.com, "
            "without a display name")
    return candidate


def checked_settings_value(key: str, value):
    """Check one public setting, so a connection check can trust what it reads."""
    if key == "url":
        return checked_url(value)
    if key == "host":
        if not isinstance(value, str) or not value.strip() or any(
            character.isspace() for character in value.strip()
        ):
            raise ValueError("The server host must be a name without spaces")
        host = value.strip()
        if len(host) > 255:
            raise ValueError("The server host must be at most 255 characters")
        return host
    if key == "smtp_host":
        # 02 §2.2: the host is a hostname — not a URL, not an address, no spaces.
        if not isinstance(value, str) or not value.strip() or any(
            character.isspace() for character in value.strip()
        ):
            raise ValueError("The outgoing mail server host must be a name without spaces")
        host = value.strip()
        if len(host) > 255:
            raise ValueError("The outgoing mail server host must be at most 255 characters")
        if any(marker in host for marker in ("://", "/", "@")):
            raise ValueError(
                "The outgoing mail server host must be a hostname, not a URL or an address")
        return host
    if key == "port":
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
            raise ValueError("The port must be a whole number between 1 and 65535")
        return value
    if key == "smtp_port":
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
            raise ValueError(
                "The outgoing mail server port must be a whole number between 1 and 65535")
        return value
    if key == "ssl":
        if not isinstance(value, bool):
            raise ValueError("ssl must be true or false")
        return value
    if key == "smtp_security":
        if not isinstance(value, str) or value not in SMTP_SECURITIES:
            raise ValueError("The outgoing mail security must be ssl or starttls")
        return value
    if key == "from_address":
        return checked_from_address(value)
    if key == "from_name":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("from_name must be text that is not blank")
        name = value.strip()
        if len(name) > 255:
            raise ValueError("from_name must be at most 255 characters")
        if "\r" in name or "\n" in name:
            raise ValueError("The from name must not contain line breaks")
        return name
    if key == "sent_folder":
        # Blank is allowed and kept: an empty sent_folder means "discover the Sent
        # folder" (02 §2.2, 03 §3.5), so it is not held to the not-blank rule below.
        if not isinstance(value, str) or "\r" in value or "\n" in value:
            raise ValueError("The sent folder must be text without line breaks")
        folder = value.strip()
        if len(folder) > 255:
            raise ValueError("sent_folder must be at most 255 characters")
        return folder
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be text that is not blank")
    if len(value.strip()) > 255:
        raise ValueError(f"{key} must be at most 255 characters")
    return value.strip()


def checked_config(kind: str | None, config: dict | None = None, *, complete: bool = True) -> dict:
    """Keep an account's settings honest: known keys, plain values, nothing secret.

    ``complete`` also demands the settings a kind cannot work without, which an update
    of one unrelated field need not repeat.
    """
    settings: dict = {}
    for key, value in (config or {}).items():
        if any(word in key.lower() for word in SECRET_WORDS):
            raise ValueError(f"Keep {key!r} in the secret instead of the settings")
        if key not in CONFIG_KEYS:
            raise ValueError(f"{key!r} is not one of {', '.join(sorted(CONFIG_KEYS))}")
        settings[key] = checked_settings_value(key, value)
    if kind == "pantrynanny" and "url" in settings:
        endpoint = urlsplit(settings["url"])
        if endpoint.scheme != "https" or endpoint.query or endpoint.fragment:
            raise ValueError("Use the PantryNanny HTTPS MCP endpoint without a query or fragment.")
    if kind in HEALTH_ACCOUNT_KINDS and "url" in settings:
        endpoint = urlsplit(settings["url"])
        if endpoint.query or endpoint.fragment:
            raise ValueError(f"Use the {kind} endpoint without a query or fragment.")
        if https_required(settings["url"]):
            raise ValueError("Use an HTTPS URL, except towards a private RFC1918 address.")
    if complete:
        for key in REQUIRED.get(kind or "", ()):
            if key not in settings:
                raise ValueError(f"This {kind} account needs its {key} setting")
    return settings


def require_imap_tls(kind: str, config: dict) -> None:
    """Refuse a mail account without TLS on port 993, which is also the default port.

    That port only speaks TLS: a plain connection waits for a greeting that never comes and
    fails as a timeout, which says nothing about the setting that caused it.
    """
    if kind == "imap" and config.get("ssl") is False and imap_port(config) == DEFAULT_IMAP_PORT:
        raise ValueError(
            f"Port {DEFAULT_IMAP_PORT}, the default mail port, needs TLS. "
            "Turn on TLS or use another port")


class Account(BaseModel):
    """One connected account as the console reads it; it never carries the secret."""

    model_config = ConfigDict(extra="forbid")

    id: int
    person_key: str
    kind: AccountKind
    label: str
    config: dict = Field(default_factory=dict)
    configured: bool = False  # a secret is stored, and it is never read back out here
    enabled: bool = True
    verified_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AccountDraft(BaseModel):
    """The fields a person fills in; the person is always named by the caller."""

    model_config = ConfigDict(extra="forbid")

    kind: AccountKind
    label: Label
    config: dict = Field(default_factory=dict)
    secret: AccountSecret = None
    enabled: bool = True


class NewAccount(AccountDraft):
    """One account to add for one person."""

    person_key: str


class AccountChange(BaseModel):
    """What a person may change; fields left unset keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    kind: AccountKind | None = None
    label: Label | None = None
    config: dict | None = None
    secret: AccountSecret = None
    enabled: bool | None = None


class AccountStore:
    """Read and write a person's accounts, sealing each secret with the box.

    A store given a person only ever sees that person's rows, and no method here writes
    a secret to a log: the plaintext leaves the store only through :meth:`secret`, for
    one connection check.
    """

    def __init__(self, engine: AsyncEngine, box: SecretBox) -> None:
        self.engine = engine
        self.box = box

    def seal(self, secret: SecretStr | None) -> str | None:
        """Encrypt one secret, refusing to keep it when there is no usable key."""
        if secret is None:
            return None
        if not self.box.available:
            raise SecretStorageUnavailable("Set BIFLOK_SECRET_KEY before storing an account secret.")
        return self.box.encrypt(secret.get_secret_value())

    async def list(self, person_key: str) -> list[Account]:
        """This person's accounts, by kind and then by label, without any secret."""
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {FIELDS} FROM person_accounts
                WHERE person_key = :person_key ORDER BY kind, lower(label), id
            """), {"person_key": person_key})
            return [Account.model_validate(row) for row in rows.mappings()]

    async def get(self, account_id: int, *, person_key: str | None = None) -> Account | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(f"""
                SELECT {FIELDS} FROM person_accounts WHERE id = :id AND {OWNER}
            """), {"id": account_id, "person_key": person_key})).mappings().first()
            return Account.model_validate(row) if row is not None else None

    async def create(self, data: NewAccount) -> Account:
        """Add one account for one person; the caller names the owner, never the model."""
        if data.person_key == "household":
            raise ValueError("A connected account belongs to a person")
        config = checked_config(data.kind, data.config)
        require_imap_tls(data.kind, config)
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                INSERT INTO person_accounts (person_key, kind, label, config, secret, enabled)
                VALUES (:person_key, :kind, :label, CAST(:config AS jsonb), :secret, :enabled)
                RETURNING {FIELDS}
            """), {"person_key": data.person_key, "kind": data.kind, "label": data.label,
                   "config": json.dumps(config), "secret": self.seal(data.secret),
                   "enabled": data.enabled})).mappings().one()
            return Account.model_validate(row)

    async def update(
        self, account_id: int, change: AccountChange, *, person_key: str | None = None,
    ) -> Account | None:
        """Change what was given and keep the rest; a blank secret keeps the stored one."""
        given = change.model_dump(exclude_unset=True, exclude={"secret"})
        async with self.engine.begin() as connection:
            stored = (await connection.execute(text(f"""
                SELECT {FIELDS} FROM person_accounts WHERE id = :id AND {OWNER} FOR UPDATE
            """), {"id": account_id, "person_key": person_key})).mappings().first()
            if stored is None:
                return None
            config = checked_config(
                given.get("kind") or stored["kind"], given.get("config", stored["config"]),
            )
            # An account saved before this rule can still be renamed or switched off.
            if "config" in given or "kind" in given:
                require_imap_tls(given.get("kind") or stored["kind"], config)
            values = {**given, "config": json.dumps(config)}
            if change.secret is not None:
                values["secret"] = self.seal(change.secret)
            assignments = ", ".join(
                f"{field} = CAST(:{field} AS jsonb)" if field == "config" else f"{field} = :{field}"
                for field in values
            )
            row = (await connection.execute(text(f"""
                UPDATE person_accounts SET {assignments}, updated_at = now()
                WHERE id = :id RETURNING {FIELDS}
            """), {**values, "id": account_id})).mappings().one()
            return Account.model_validate(row)

    async def delete(self, account_id: int, *, person_key: str | None = None) -> bool:
        async with self.engine.begin() as connection:
            deleted = await connection.scalar(text(f"""
                DELETE FROM person_accounts WHERE id = :id AND {OWNER} RETURNING id
            """), {"id": account_id, "person_key": person_key})
            return deleted is not None

    async def verify(self, account_id: int, *, person_key: str | None = None) -> Account | None:
        """Keep the moment a connection check last reached the service."""
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                UPDATE person_accounts SET verified_at = now(), updated_at = now()
                WHERE id = :id AND {OWNER} RETURNING {FIELDS}
            """), {"id": account_id, "person_key": person_key})).mappings().first()
            return Account.model_validate(row) if row is not None else None

    async def adopt_matrix(
        self, account_id: int, *, user_id: str | None, token: str | None, person_key: str | None = None,
    ) -> None:
        """Keep the user id a homeserver named, and the access token a password sign-in gave."""
        if not user_id and not token:
            return
        async with self.engine.begin() as connection:
            if user_id:
                await connection.execute(text(f"""
                    UPDATE person_accounts SET config = jsonb_set(config, '{{username}}', to_jsonb(CAST(:user_id AS text))),
                        updated_at = now()
                    WHERE id = :id AND kind = 'matrix' AND {OWNER}
                """), {"id": account_id, "person_key": person_key, "user_id": user_id})
            if token:
                await connection.execute(text(f"""
                    UPDATE person_accounts SET secret = :secret, updated_at = now()
                    WHERE id = :id AND kind = 'matrix' AND {OWNER}
                """), {"id": account_id, "person_key": person_key, "secret": self.seal(SecretStr(token))})

    async def secret(self, account_id: int, *, person_key: str | None = None) -> str | None:
        """Decrypt one secret for a connection check, and for nothing else."""
        async with self.engine.connect() as connection:
            stored = await connection.scalar(text(f"""
                SELECT secret FROM person_accounts WHERE id = :id AND {OWNER}
            """), {"id": account_id, "person_key": person_key})
        return None if stored is None else self.box.decrypt(stored)


def failure(message: str) -> dict:
    return {"ok": False, "message": message}


async def check_connection(
    kind: str, config: dict, secret: str | None, *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Ask one account's service whether it accepts the stored secret.

    Every message is written here: an upstream answer's own text is never passed on, and
    neither the secret nor an authorization header can reach the caller.
    """
    if kind not in TESTABLE_KINDS:
        raise ValueError(CANNOT_TEST)
    if secret is None:
        return failure("Store this account's secret before testing it.")
    if kind == "imap":
        result = await check_imap(config, secret)
        # 02 §2.2: an imap account with an outgoing server set is tested there too, after
        # the IMAP login. Without smtp_host the IMAP answer is returned untouched, exactly
        # as the check behaved before the outgoing settings existed.
        if not result["ok"] or not str(config.get("smtp_host") or "").strip():
            return result
        outgoing = await check_smtp(config, secret)
        if not outgoing["ok"]:
            return outgoing
        return {"ok": True,
                "message": "Signed in to the mail server and the outgoing mail server."}
    if kind == "caldav":
        return await check_caldav(config, secret, transport)
    if kind == "jellyfin":
        return await check_jellyfin(config, secret, transport)
    if kind == "jellyseerr":
        return await check_jellyseerr(config, secret, transport)
    if kind == "syndex":
        return await check_mcp_account(config, secret, transport, service="syndex")
    if kind == "pantrynanny":
        return await check_mcp_account(config, secret, transport, service="pantrynanny")
    if kind == "lifehub_mcp":
        return await check_mcp_account(config, secret, transport, service="lifehub")
    if kind == "healthhub":
        return await check_healthhub(config, secret, transport)
    return await check_matrix(config, secret, transport)


async def check_caldav(
    config: dict, secret: str, transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """PROPFIND the saved URL and accept it only when it is one calendar collection.

    A DAV root or a calendar home answers the PROPFIND as well, but the agenda's
    calendar-query REPORT then fails (Nextcloud answers 415), so such a URL is refused and
    the calendars under the principal's calendar-home-set are listed for the person to pick.
    """
    url = config.get("url")
    if not url:
        return failure("Set the calendar URL before testing this account.")
    username = config.get("username")
    try:
        async with httpx.AsyncClient(
            auth=httpx.BasicAuth(username, secret) if username else None, transport=transport,
            timeout=TIMEOUT, trust_env=False,
        ) as client:
            response = await propfind(client, url, CALENDAR_PROBE, "0")
            if response.status_code in REJECTED:
                return failure("The calendar server rejected those credentials.")
            if response.status_code not in (200, 207):
                return failure(f"The calendar server answered {response.status_code}.")
            resources = dav_resources(response.content)
            if any(resource["calendar"] for resource in resources):
                return {"ok": True, "message": "Reached the calendar."}
            principal = next((r["principal"] for r in resources if r["principal"]), None)
            calendars = await calendars_under(client, url, principal) if principal else []
    except httpx.TimeoutException:
        return failure("The calendar server did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure("Could not reach the calendar server.")
    if not calendars:
        return failure(f"{NOT_A_CALENDAR} Set the address of one calendar, such as "
                       ".../remote.php/dav/calendars/<user>/<calendar>/.")
    listed = "\n".join(f"{name}: {address}" for name, address in calendars)
    return failure(f"{NOT_A_CALENDAR} Set the URL to one of these:\n{listed}")


async def propfind(client: httpx.AsyncClient, url: str, body: str, depth: str) -> httpx.Response:
    return await client.request("PROPFIND", url, content=body, headers={
        "Depth": depth, "Content-Type": "application/xml; charset=utf-8"})


async def calendars_under(
    client: httpx.AsyncClient, url: str, principal: str,
) -> list[tuple[str, str]]:
    """Follow current-user-principal to calendar-home-set and list the calendars in it."""
    principal_url = urljoin(url, principal)
    response = await propfind(client, principal_url, HOME_PROBE, "0")
    if response.status_code not in (200, 207):
        return []
    home = next((r["home"] for r in dav_resources(response.content) if r["home"]), None)
    if not home:
        return []
    home_url = urljoin(principal_url, home)
    response = await propfind(client, home_url, CALENDAR_PROBE, "1")
    if response.status_code not in (200, 207):
        return []
    found = []
    for resource in dav_resources(response.content):
        if resource["calendar"] and resource["href"]:
            address = urljoin(home_url, resource["href"])
            found.append((resource["name"] or address.rstrip("/").rsplit("/", 1)[-1], address))
    return found


def dav_resources(payload: bytes) -> list[dict]:
    """Read the properties a PROPFIND multistatus reports, one dict per resource."""
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError:
        return []
    resources = []
    for response in root.iter(f"{DAV}response"):
        def href_in(tag: str) -> str | None:
            found = response.find(f".//{tag}/{DAV}href")
            return found.text.strip() if found is not None and found.text else None
        resources.append({
            "href": (response.findtext(f"{DAV}href") or "").strip(),
            "name": (response.findtext(f".//{DAV}displayname") or "").strip(),
            "calendar": response.find(f".//{DAV}resourcetype/{CALDAV}calendar") is not None,
            "principal": href_in(f"{DAV}current-user-principal"),
            "home": href_in(f"{CALDAV}calendar-home-set"),
        })
    return resources


async def check_matrix(
    config: dict, secret: str, transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Ask a homeserver whose account the stored secret opens.

    The secret is tried as an access token first. When that is refused and the account
    names a Matrix user, it is tried once as that user's password; a successful sign-in
    hands back a fresh access token, which replaces the password so the password is never
    kept. The answer carries the homeserver's own user id for the account's settings.
    """
    url = (config.get("url") or "").rstrip("/")
    if not url:
        return failure("Set the homeserver URL before testing this account.")
    username = str(config.get("username") or "").strip()
    try:
        async with httpx.AsyncClient(base_url=url, transport=transport, timeout=TIMEOUT, trust_env=False) as client:
            response = await client.get(MATRIX_WHOAMI, headers={"Authorization": f"Bearer {secret}"})
            if response.status_code == 200:
                user_id = matrix_user_id(response)
                return {"ok": True, "user_id": user_id,
                        "message": f"Signed in to the Matrix homeserver as {user_id}." if user_id
                        else "Signed in to the Matrix homeserver."}
            if response.status_code not in REJECTED and response.status_code != 400:
                return failure(f"The Matrix homeserver answered {response.status_code}.")
            if not username:
                return failure("The Matrix homeserver rejected that access token. To sign in with a "
                               "password instead, set the Matrix ID.")
            login = await client.post(MATRIX_LOGIN, json={
                "type": "m.login.password",
                "identifier": {"type": "m.id.user", "user": username},
                "password": secret,
                "initial_device_display_name": "Biflok",
            })
    except httpx.TimeoutException:
        return failure("The Matrix homeserver did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure("Could not reach the Matrix homeserver.")
    if login.status_code in REJECTED:
        return failure("The Matrix homeserver rejected that access token, and that password for "
                       f"{username}.")
    if login.status_code != 200:
        return failure(f"The Matrix homeserver answered {login.status_code} to the sign-in.")
    try:
        token = login.json().get("access_token")
    except ValueError:
        token = None
    if not isinstance(token, str) or not token:
        return failure("The Matrix homeserver signed in but gave no access token.")
    user_id = matrix_user_id(login)
    return {"ok": True, "user_id": user_id, "access_token": token,
            "message": f"Signed in to the Matrix homeserver as {user_id or username}. The password "
                       "was swapped for an access token; the password itself is not kept."}


def matrix_user_id(response: httpx.Response) -> str | None:
    try:
        value = response.json().get("user_id")
    except (ValueError, AttributeError):
        return None
    return value.strip() if isinstance(value, str) and value.strip().startswith("@") else None


def imap_port(config: dict) -> int:
    """The port a mail connection dials, defaulting to IMAPS when the settings keep none.

    imaplib reads a port of ``None`` as port 0, which no server answers, so a check that
    passed its settings straight through waited out its whole deadline instead of
    reporting what the server said.
    """
    port = config.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return DEFAULT_IMAP_PORT
    return port


def smtp_port(config: dict) -> int:
    """The port the outgoing connection dials, defaulting to 465 when none is saved.

    Read at connect time like :func:`imap_port`, so an account stored before the outgoing
    settings existed keeps working and the stored config is never rewritten.
    """
    port = config.get("smtp_port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return DEFAULT_SMTP_PORT
    return port


def smtp_security(config: dict) -> str:
    """How the outgoing connection is secured, defaulting to ``ssl`` (02 §2.2)."""
    security = config.get("smtp_security")
    return security if security in SMTP_SECURITIES else DEFAULT_SMTP_SECURITY


def smtp_from_address(config: dict) -> str | None:
    """The address outgoing mail comes from: the saved one, else the username.

    02 §2.2 defaults ``from_address`` to the username when the username is an address; a
    username need not be one, so a non-address username leaves the default unset.
    """
    saved = config.get("from_address")
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    return plain_address(config.get("username"))


def can_send(config: dict, secret: str | None) -> bool:
    """Whether an account can send mail: an outgoing server is set and a secret exists.

    02 §2.2: exactly when ``smtp_host`` is set and the secret exists — the IMAP username
    and secret are reused for sending (D1), so no separate sending credential is asked for.
    """
    host = config.get("smtp_host")
    return (
        isinstance(host, str) and bool(host.strip())
        and isinstance(secret, str) and bool(secret.strip())
    )


def imap_login(host: str, port: int, secure: bool, username: str, secret: str) -> None:
    """Log in and straight back out; imaplib blocks, so this runs in a worker thread."""
    client = imaplib.IMAP4_SSL(host, port, timeout=IMAP_TIMEOUT) if secure else imaplib.IMAP4(host, port, timeout=IMAP_TIMEOUT)
    try:
        client.login(username, secret)
    finally:
        with suppress(Exception):
            client.logout()


async def check_imap(config: dict, secret: str) -> dict:
    """Log in to the mail server once, in a thread, with a deadline."""
    host, username = config.get("host"), config.get("username")
    if not host or not username:
        return failure("Set the mail server host and username before testing this account.")
    try:
        async with asyncio.timeout(IMAP_TIMEOUT):
            await asyncio.to_thread(imap_login, host, imap_port(config),
                                    bool(config.get("ssl", True)), username, secret)
    except TimeoutError:
        return failure("The mail server did not answer in time.")
    except imaplib.IMAP4.error:
        return failure("The mail server rejected those credentials.")
    except (OSError, EOFError, UnicodeError):
        return failure("Could not reach the mail server.")
    return {"ok": True, "message": "Signed in to the mail server."}


def smtp_login(host: str, port: int, security: str, username: str, secret: str) -> None:
    """Connect, EHLO, STARTTLS when asked, LOGIN, QUIT — and never MAIL FROM (02 §2.2).

    smtplib blocks, so this runs in a worker thread. The module-level ``smtplib`` is the
    injectable factory: a test replaces ``biflok.accounts.smtplib`` with a fake that
    records the command sequence, the same way the IMAP check's ``imaplib`` is replaced.
    The conversation stops after LOGIN — an account test never sends a message.
    """
    client = (smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT) if security == "starttls"
              else smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT,
                                    context=ssl.create_default_context()))
    try:
        client.ehlo()
        if security == "starttls":
            client.starttls(context=ssl.create_default_context())
        client.login(username, secret)
    finally:
        with suppress(Exception):
            client.quit()


def smtp_failure(code: str) -> dict:
    """A failed outgoing check as a fixed 03 §3.7 code with its Biflok-written message.

    The message is the fixed text of :data:`ERROR_MESSAGES`, never the server's own
    answer, so neither upstream text nor the secret can reach the caller through it.
    """
    return {"ok": False, "code": code, "message": ERROR_MESSAGES[code]}


async def check_smtp(config: dict, secret: str) -> dict:
    """Check the outgoing mail server once, in a thread, with a deadline (02 §2.2, 03 §3.3).

    ``smtplib.SMTP_SSL`` with the default (verifying) SSL context for security ``ssl``,
    ``smtplib.SMTP`` plus ``starttls()`` with the same default context for ``starttls``, 30 s timeout, LOGIN with the account
    username and secret, then QUIT. Every message is written here from the fixed 03 §3.7
    texts: the server's answer, the secret and anything about a message are never passed
    on or logged, and no MAIL FROM is ever issued.
    """
    host, username = config.get("smtp_host"), config.get("username")
    if not host or not username:
        return failure(
            "Set the outgoing mail server host and username before testing this account.")
    security = smtp_security(config)
    try:
        async with asyncio.timeout(SMTP_TIMEOUT):
            await asyncio.to_thread(
                smtp_login, host, smtp_port(config), security, username, secret)
    except TimeoutError:
        return smtp_failure("smtp_timeout")
    except smtplib.SMTPAuthenticationError:
        return smtp_failure("smtp_auth_failed")
    except ssl.SSLError:
        return smtp_failure("smtp_tls_failed")
    except smtplib.SMTPNotSupportedError:
        return smtp_failure("smtp_tls_failed" if security == "starttls" else "smtp_rejected")
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
        return smtp_failure("smtp_unreachable")
    except smtplib.SMTPException:
        return smtp_failure("smtp_rejected")
    # smtplib's own exceptions are OSError subclasses, so the plain OSError answers come
    # last: everything more specific above has already had its say.
    except (OSError, EOFError, UnicodeError):
        return smtp_failure("smtp_unreachable")
    return {"ok": True, "message": "Signed in to the outgoing mail server."}


def json_object(response: httpx.Response) -> dict:
    """A response's body when it is one JSON object, and an empty dict otherwise.

    A service may answer in text, in a list or in nothing at all, and a check reads such
    an answer as saying nothing rather than failing on it.
    """
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def text_in(payload: dict, key: str) -> str | None:
    """One field of an upstream body as text, or None when it is absent or not text."""
    value = payload.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def reached_line(lead: str, name: str | None, version: str | None) -> str:
    """Say which service answered, naming the service and its version when it gave them."""
    if name and version:
        return f"{lead} {name} (version {version})."
    if name:
        return f"{lead} {name}."
    if version:
        return f"{lead} (version {version})."
    return f"{lead}."


def rpc_result(response: httpx.Response) -> dict:
    """The result a JSON-RPC answer carries, whether it came as JSON or as an event stream.

    An MCP endpoint may answer with one JSON document or with a server-sent event stream,
    where each ``data:`` line is one message, so both shapes are read here.
    """
    payload = json_object(response)
    if isinstance(payload.get("result"), dict):
        return payload["result"]
    for line in response.content.decode("utf-8", "replace").splitlines():
        field, _, value = line.strip().partition(":")
        if field != "data":
            continue
        try:
            message = json.loads(value)
        except ValueError:
            continue
        if isinstance(message, dict) and isinstance(message.get("result"), dict):
            return message["result"]
    return {}


async def check_jellyfin(
    config: dict, secret: str, transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Ask a Jellyfin server which build it is, with the API key the account keeps.

    The key goes in the ``MediaBrowser`` authorization header, which is the form Jellyfin
    reads; the ``X-Emby-Token`` header is not honoured on every server.
    """
    url = (config.get("url") or "").rstrip("/")
    if not url:
        return failure("Set the Jellyfin server URL before testing this account.")
    try:
        async with httpx.AsyncClient(base_url=url, transport=transport, timeout=TIMEOUT, trust_env=False) as client:
            response = await client.get(JELLYFIN_INFO, headers={
                "Authorization": f'MediaBrowser Token="{secret}"'})
    except httpx.TimeoutException:
        return failure("The Jellyfin server did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure("Could not reach the Jellyfin server.")
    if response.status_code in REJECTED:
        return failure("The Jellyfin server rejected that API key.")
    if response.status_code != 200:
        return failure(f"The Jellyfin server answered {response.status_code}.")
    body = json_object(response)
    return {"ok": True, "message": reached_line(
        "Reached the Jellyfin server", text_in(body, "ServerName"), text_in(body, "Version"))}


async def check_jellyseerr(
    config: dict, secret: str, transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Ask Jellyseerr whose account the stored API key opens.

    Jellyseerr names its user in one of a few fields depending on how that user signed in,
    and any one of them will do to say who it is.
    """
    url = (config.get("url") or "").rstrip("/")
    if not url:
        return failure("Set the Jellyseerr URL before testing this account.")
    try:
        async with httpx.AsyncClient(base_url=url, transport=transport, timeout=TIMEOUT, trust_env=False) as client:
            response = await client.get(JELLYSEERR_ME, headers={"X-Api-Key": secret})
    except httpx.TimeoutException:
        return failure("Jellyseerr did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure("Could not reach Jellyseerr.")
    if response.status_code in REJECTED:
        return failure("Jellyseerr rejected that API key.")
    if response.status_code != 200:
        return failure(f"Jellyseerr answered {response.status_code}.")
    body = json_object(response)
    names = (text_in(body, key) for key in JELLYSEERR_NAMES)
    name = next((found for found in names if found), None)
    return {"ok": True,
            "message": f"Signed in to Jellyseerr as {name}." if name else "Signed in to Jellyseerr."}


async def check_healthhub(
    config: dict, secret: str, transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Ask HealthHub's agent API which subject the stored token opens.

    The answer's own text is never passed on: subject and scopes come back as fields and
    every message is written here, so neither the secret nor health data can leak into one.
    """
    url = (config.get("url") or "").rstrip("/")
    if not url:
        return failure("Set the HealthHub URL before testing this account.")
    if https_required(url):
        return failure("The HealthHub URL must use HTTPS, except towards a private RFC1918 address.")
    try:
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT, trust_env=False) as client:
            response = await client.get(url + HEALTHHUB_ME, headers={"Authorization": f"Bearer {secret}"})
    except httpx.TimeoutException:
        return failure("HealthHub did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure("Could not reach HealthHub.")
    if response.status_code == 401:
        return failure("HealthHub token rejected.")
    if response.status_code == 403:
        return failure("HealthHub refused the token; it may lack the read scope.")
    if response.status_code != 200:
        return failure(f"HealthHub answered {response.status_code}.")
    body = json_object(response)
    subject = text_in(body, "subject")
    if subject is None:
        return failure("HealthHub answered, but not as its agent API; check the URL is its base URL.")
    scopes = body.get("scopes")
    returned = [scope for scope in scopes if isinstance(scope, str)] if isinstance(scopes, list) else []
    return {"ok": True, "subject": subject, "scopes": returned, "message": "Connected to HealthHub."}


async def check_mcp_account(
    config: dict, secret: str, transport: httpx.AsyncBaseTransport | None = None,
    *, service: Literal["syndex", "pantrynanny", "lifehub"] = "syndex",
) -> dict:
    """Initialize MCP at the saved endpoint and check its server identity.

    ``service`` names the hub that should answer; "lifehub" (the Life Hub read-only MCP)
    is also asked to list its tools, which is what proves the account usable.
    """
    url = (config.get("url") or "").rstrip("/")
    if service == "pantrynanny":
        label, lead = "PantryNanny", "PantryNanny"
    elif service == "lifehub":
        label, lead = "the Life Hub MCP", "The Life Hub MCP"
    else:
        label, lead = "the Syndex hub", "The Syndex hub"
    if not url:
        return failure(f"Set {label} URL before testing this account.")
    if service == "pantrynanny" and urlsplit(url).scheme != "https":
        return failure("The PantryNanny MCP URL must use HTTPS.")
    if service == "lifehub" and https_required(url):
        return failure("The Life Hub MCP URL must use HTTPS, except towards a private RFC1918 address.")
    try:
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT, trust_env=False) as client:
            response = await client.post(url, json=MCP_INITIALIZE, headers={
                "Authorization": f"Bearer {secret}", "Accept": MCP_ACCEPT})
            if response.status_code in REJECTED:
                return failure(MCP_REJECTED[service])
            if response.status_code != 200:
                return failure(f"{lead} answered {response.status_code}.")
            server_info = rpc_result(response).get("serverInfo")
            if service == "pantrynanny":
                if not isinstance(server_info, dict) or server_info.get("name") != "pantrynanny":
                    return failure("The URL did not answer as PantryNanny. Use its /api/mcp endpoint.")
                return {"ok": True, "message": "Connected to PantryNanny."}
            if service == "lifehub":
                return await check_lifehub_tools(
                    client, url, secret, response.headers.get("mcp-session-id"), server_info)
            if not isinstance(server_info, dict):
                return failure(NOT_A_HUB)
            return {"ok": True, "message": reached_line(
                "Reached the Syndex hub", text_in(server_info, "name"), text_in(server_info, "version"))}
    except httpx.TimeoutException:
        return failure(f"{lead} did not answer in time.")
    except (httpx.HTTPError, UnicodeError):
        return failure(f"Could not reach {label}.")


async def check_lifehub_tools(
    client: httpx.AsyncClient, url: str, secret: str, session: str | None, server_info: object,
) -> dict:
    """Finish a Life Hub check: prove the server's identity, then list its tools."""
    if not isinstance(server_info, dict) or server_info.get("name") != LIFEHUB_SERVER:
        return failure("The URL did not answer as the Life Hub MCP. Use its /mcp endpoint.")
    headers = {"Authorization": f"Bearer {secret}", "Accept": MCP_ACCEPT}
    if session:
        headers["Mcp-Session-Id"] = session
    await client.post(url, json=MCP_INITIALIZED, headers=headers)
    answer = await client.post(url, json=MCP_TOOLS_LIST, headers=headers)
    if answer.status_code in REJECTED:
        return failure(MCP_REJECTED["lifehub"])
    if answer.status_code != 200:
        return failure(f"The Life Hub MCP answered {answer.status_code} to the tool list.")
    tools = rpc_result(answer).get("tools")
    names = {tool.get("name") for tool in tools
             if isinstance(tool, dict) and isinstance(tool.get("name"), str)} \
        if isinstance(tools, list) else set()
    if any(name not in names for name in LIFEHUB_TOOLS):
        return failure("The Life Hub MCP did not list the tools Biflok reads; "
                       "check the endpoint and the token.")
    return {"ok": True, "message": "Connected to the Life Hub MCP."}
