"""Named API tokens for the agent log API and the MCP endpoint.

A ``full`` token reads every person's logs, the way the console administrator
does. A ``limited`` token reads only the person its account is linked to, and is
the only kind a Basic account may create. Only a ``full`` token may carry
``can_write``; it allows write tools through the MCP endpoint and acts as an
owner/admin. Either kind may carry ``can_desktop``, which lets the holder connect
the Desktop app: it is the person the token is bound to that the bee acts as, and
a ``full`` token without one is refused there. Only a SHA-256 digest is stored;
the secret is shown once, when it is created.

Every token write records an ``api_token_audit`` row through :func:`record_audit`.
Arguments and result summaries are redacted with the existing secret patterns and
capped at a bounded size before they reach the table.
"""

from collections.abc import Mapping
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .auth import digest
from .hive.schema import SECRET_PATTERNS
from .tools.execution import SECRETISH

PREFIX = "rtn_"
FIELDS = ("id, name, scope, person_key, created_by, created_at, last_used_at, revoked_at, "
          "can_write, can_desktop")
Scope = Literal["full", "limited"]
# The two audit actions a desktop session records; the payload is the session id and
# nothing that was on screen.
DESKTOP_SESSION_START = "desktop.session.start"
DESKTOP_SESSION_END = "desktop.session.end"
DesktopAuditAction = Literal["desktop.session.start", "desktop.session.end"]

MAX_AUDIT_ARGS_BYTES = 8192
MAX_AUDIT_STRING_CHARS = 2000
MAX_AUDIT_RESULT_CHARS = 2000
_SENSITIVE_KEY = re.compile(
    r"(?:token|password|passwd|secret|api[_-]?key|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)
# The repository's own bearer tokens are not in the importer's provider-key pattern set.
_LOCAL_TOKEN = re.compile(r"\brtn_[A-Za-z0-9_-]{8,}")


def new_secret() -> str:
    return PREFIX + secrets.token_urlsafe(32)


async def create(engine: AsyncEngine, *, name: str, scope: Scope, person_key: str | None,
                 created_by: str, can_write: bool = False, can_desktop: bool = False) -> dict:
    """Store a new token and return it with its one-time secret."""
    if can_write and scope != "full":
        raise ValueError("Only a full access token may allow writes")
    token = new_secret()
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO api_tokens (name, token_hash, scope, person_key, created_by, can_write,
                                    can_desktop)
            VALUES (:name, :hash, :scope, :person_key, :created_by, :can_write, :can_desktop)
            RETURNING {FIELDS}
        """), {"name": name, "hash": digest(token), "scope": scope,
               "person_key": person_key, "created_by": created_by,
               "can_write": bool(can_write), "can_desktop": bool(can_desktop)})).mappings().one()
    return {**dict(row), "token": token}


async def listing(engine: AsyncEngine, *, username: str, is_admin: bool) -> list[dict]:
    """Admins see every token; an account otherwise sees the ones it created."""
    async with engine.connect() as connection:
        rows = await connection.execute(text(f"""
            SELECT {FIELDS} FROM api_tokens
            WHERE :is_admin OR created_by = :username
            ORDER BY id DESC
        """), {"is_admin": is_admin, "username": username})
        return [dict(row) for row in rows.mappings()]


async def revoke(engine: AsyncEngine, token_id: int, *, username: str, is_admin: bool) -> bool:
    async with engine.begin() as connection:
        revoked = await connection.scalar(text("""
            UPDATE api_tokens SET revoked_at = now()
            WHERE id = :id AND revoked_at IS NULL AND (:is_admin OR created_by = :username)
            RETURNING id
        """), {"id": token_id, "is_admin": is_admin, "username": username})
        return revoked is not None


async def resolve(engine: AsyncEngine, presented: str) -> dict | None:
    """Return the live token behind a presented secret, refreshing its last use.

    A token stops working when the grant behind it goes away: a full token needs its
    creator to still be an administrator, and a limited token needs its account still
    linked to the same enabled person. A deleted account matches neither.
    """
    async with engine.begin() as connection:
        row = (await connection.execute(text("""
            SELECT t.id, t.scope, t.person_key, t.last_used_at, t.can_write, t.can_desktop
            FROM api_tokens t LEFT JOIN local_users u ON u.username = t.created_by
            WHERE t.token_hash = :hash AND t.revoked_at IS NULL
                AND (
                    (t.scope = 'full' AND u.role = 'admin')
                    OR (t.scope = 'limited' AND EXISTS (
                        SELECT 1 FROM person_identities i JOIN people p ON p.key = i.person_key
                        WHERE i.kind = 'console_user' AND i.value = t.created_by
                            AND i.person_key = t.person_key AND i.trust = 'verified' AND p.enabled
                    ))
                )
        """), {"hash": digest(presented)})).mappings().first()
        if row is None:
            return None
        if row["last_used_at"] is None or row["last_used_at"] < datetime.now(UTC) - timedelta(minutes=1):
            await connection.execute(text("UPDATE api_tokens SET last_used_at = now() WHERE id = :id"),
                                     {"id": row["id"]})
        return {"id": row["id"], "scope": row["scope"], "person_key": row["person_key"],
                "can_write": bool(row["can_write"]), "can_desktop": bool(row["can_desktop"])}


async def person_for_account(engine: AsyncEngine, username: str) -> str | None:
    """The enabled person a console account is linked to, if any."""
    async with engine.connect() as connection:
        return await connection.scalar(text("""
            SELECT i.person_key FROM person_identities i JOIN people p ON p.key = i.person_key
            WHERE i.kind = 'console_user' AND i.value = :username
                AND i.trust = 'verified' AND p.enabled
        """), {"username": username})


def _redact_text(value: str) -> str:
    """Strip URLs, credentials and secret-looking strings from one text value."""
    text_value = SECRETISH.sub("…", value)
    for pattern in SECRET_PATTERNS:
        text_value = pattern.sub("[redacted]", text_value)
    text_value = _LOCAL_TOKEN.sub("[redacted]", text_value)
    if len(text_value) > MAX_AUDIT_STRING_CHARS:
        text_value = text_value[:MAX_AUDIT_STRING_CHARS]
    return text_value


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if _SENSITIVE_KEY.search(name):
                cleaned[name] = "[redacted]"
            else:
                cleaned[name] = _redact_value(item)
        return cleaned
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _redact_text(str(value))


def _cap_encoded(encoded: str) -> tuple[str, int]:
    total = len(encoded.encode("utf-8"))
    preview = encoded.encode("utf-8")[: max(0, MAX_AUDIT_ARGS_BYTES - 256)].decode("utf-8", "ignore")
    while preview:
        candidate = json.dumps({"truncated": True, "bytes": total, "preview": preview},
                               ensure_ascii=False)
        if len(candidate.encode("utf-8")) <= MAX_AUDIT_ARGS_BYTES:
            break
        preview = preview[:-256]
    return preview, total


def redact_audit_args(value: Any) -> Any:
    """Redact and bound token-call arguments for ``api_token_audit.args``.

    Sensitive keys and secret-looking values are replaced recursively, long strings are
    clipped, and an object whose serialized form exceeds ``MAX_AUDIT_ARGS_BYTES`` is
    reduced to a bounded ``{truncated, bytes, preview}`` summary.
    """
    cleaned = _redact_value(value)
    encoded = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8")) <= MAX_AUDIT_ARGS_BYTES:
        return cleaned
    preview, total = _cap_encoded(encoded)
    return {"truncated": True, "bytes": total, "preview": preview}


def audit_args_json(value: Any) -> str:
    """The JSON text stored in ``api_token_audit.args``; always bounded."""
    cleaned = redact_audit_args(value)
    if not isinstance(cleaned, dict):
        cleaned = {"value": cleaned}
    encoded = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8")) <= MAX_AUDIT_ARGS_BYTES:
        return encoded
    preview, total = _cap_encoded(encoded)
    return json.dumps({"truncated": True, "bytes": total, "preview": preview}, ensure_ascii=False)


def redact_audit_result(value: str | None) -> str | None:
    """Redact and clip a result summary for ``api_token_audit.result_summary``."""
    if value is None:
        return None
    return _redact_text(str(value))[:MAX_AUDIT_RESULT_CHARS]


async def record_audit(engine: AsyncEngine, token_id: int | None, action: str,
                       args: Any = None, ok: bool = True,
                       result_summary: str | None = None) -> int:
    """Append one redacted audit row for a token call and return its id.

    MCP write calls (UP-44) and other token callers use this helper; a missing token row
    leaves the audit history with a null ``token_id``.
    """
    if not isinstance(action, str) or not 1 <= len(action) <= 128:
        raise ValueError("An audit action must be 1 to 128 characters")
    async with engine.begin() as connection:
        ident = await connection.scalar(text("""
            INSERT INTO api_token_audit (token_id, action, args, ok, result_summary)
            VALUES (:token_id, :action, CAST(:args AS jsonb), :ok, :result_summary)
            RETURNING id
        """), {"token_id": token_id, "action": action,
               "args": audit_args_json(args if args is not None else {}),
               "ok": ok, "result_summary": redact_audit_result(result_summary)})
        if ident is None:
            raise RuntimeError("The audit row was not written")
        return int(ident)


async def record_desktop_session(engine: AsyncEngine, token_id: int | None, action: DesktopAuditAction,
                                 session_id: Any, ok: bool = True) -> int:
    """Record a desktop session opening or closing: its id, and nothing that was on screen.

    The WebSocket route calls this with :data:`DESKTOP_SESSION_START` when the ``hello`` is
    accepted and :data:`DESKTOP_SESSION_END` when the socket closes.
    """
    return await record_audit(engine, token_id, action, {"session": str(session_id)}, ok=ok)
