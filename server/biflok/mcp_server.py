"""JSON-RPC 2.0 MCP server at ``/mcp``, generated from the Hive action registry.

The endpoint speaks the streamable HTTP transport with JSON replies only (no SSE
streams). It implements ``initialize``, ``ping``, ``tools/list`` and ``tools/call``
for protocol versions ``2025-06-18``, ``2025-03-26`` and ``2024-11-05``.

Authentication is ``Authorization: Bearer <token>``. A stored API token without
``can_write`` sees read tools only; a full token with ``can_write`` also sees the
write verbs and acts as the owner/administrator in the action layer. Limited tokens
can never carry ``can_write``. The deployment's static ``BIFLOK_AGENT_TOKEN`` is
accepted as a read-only full token. Every tool call is recorded through
:func:`biflok.api_tokens.record_audit`, including read calls, validation failures,
guardrail denials and denied writes.

Tool results are returned as MCP ``CallToolResult`` objects. A stale ``base_rev``
conflict keeps the conflict details in the structured content but sets ``isError``
true so clients that only check ``isError`` do not mistake it for success. Likewise,
``ActionError`` and validation failures are tool results with ``isError`` true.
Protocol and authentication failures use JSON-RPC errors or HTTP 401.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hmac import compare_digest
import json
import logging
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import api_tokens
from .hive import actions as hive_actions
from .hive.context import CallContext

try:  # pragma: no cover - exercised through the normal package install
    from importlib.metadata import PackageNotFoundError, version as _package_version

    try:
        SERVER_VERSION = _package_version("biflok")
    except PackageNotFoundError:
        SERVER_VERSION = "0.1.0"
except Exception:  # pragma: no cover
    SERVER_VERSION = "0.1.0"

SERVER_NAME = "biflok"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = PROTOCOL_VERSIONS[0]
INSTRUCTIONS = "Read `hive.overview` first; always `get` before `update`; pass `base_rev` and a `reason`."
MAX_RESULT_CHARS = 40_000

LOGGER = logging.getLogger("biflok.mcp")
router = APIRouter(tags=["mcp"])

Scope = Literal["full", "limited"]


@dataclass(frozen=True)
class McpToken:
    """The authenticated caller behind an MCP request."""

    token_id: int | None
    name: str | None
    scope: Scope
    person_key: str | None
    can_write: bool

    @property
    def is_full(self) -> bool:
        return self.scope == "full"


async def _authenticate(request: Request) -> McpToken | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, presented = header.partition(" ")
    if scheme.casefold() != "bearer":
        return None
    presented = presented.strip()
    if not presented:
        return None

    settings = getattr(request.app.state, "settings", None)
    expected = getattr(settings, "agent_token", None) if settings is not None else None
    if expected is not None:
        expected_value = (
            expected.get_secret_value() if hasattr(expected, "get_secret_value") else str(expected)
        )
        if compare_digest(presented.encode(), expected_value.encode()):
            # The deployment bootstrap token has no api_tokens row and is read-only on MCP.
            return McpToken(None, "deployment", "full", None, False)

    engine = getattr(request.app.state, "db", None)
    if engine is None:
        return None
    try:
        stored = await api_tokens.resolve(engine, presented)
    except SQLAlchemyError:
        LOGGER.warning("Biflok MCP could not look up the presented token")
        return None
    if stored is None:
        return None

    name: str | None = None
    try:
        async with engine.connect() as connection:
            found = await connection.scalar(
                text("SELECT name FROM api_tokens WHERE id = :id"), {"id": stored["id"]},
            )
        name = str(found) if found is not None else None
    except SQLAlchemyError:
        name = None
    scope: Scope = "full" if stored.get("scope") == "full" else "limited"
    return McpToken(
        token_id=int(stored["id"]),
        name=name,
        scope=scope,
        person_key=stored.get("person_key"),
        can_write=bool(scope == "full" and stored.get("can_write")),
    )


def _result(identifier: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def _error(identifier: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}


def _valid_id(value: Any) -> bool:
    return value is None or (isinstance(value, (str, int)) and not isinstance(value, bool))


def _request_id(message: Mapping[str, Any]) -> Any:
    value = message.get("id") if "id" in message else None
    return value if _valid_id(value) else None


def _initialize_result(params: Mapping[str, Any] | None) -> dict[str, Any]:
    requested = params.get("protocolVersion") if isinstance(params, Mapping) else None
    version = requested if requested in PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        "instructions": INSTRUCTIONS,
    }


def _tool_definitions(token: McpToken) -> list[dict[str, Any]]:
    definitions: list[dict[str, Any]] = []
    for action in hive_actions.ACTIONS.values():
        if action.access == "write" and not token.can_write:
            continue
        definitions.append({
            "name": action.name,
            "description": action.description,
            "inputSchema": action.args_schema(),
            "annotations": {"readOnlyHint": action.access == "read"},
        })
    return definitions


def _truncated_json(encoded: str) -> str:
    base = {"truncated": True, "total_chars": len(encoded), "preview": ""}
    overhead = len(json.dumps(base, ensure_ascii=False))
    preview = encoded[: max(0, MAX_RESULT_CHARS - overhead)]
    while True:
        candidate = json.dumps({**base, "preview": preview}, ensure_ascii=False)
        if len(candidate) <= MAX_RESULT_CHARS:
            return candidate
        excess = len(candidate) - MAX_RESULT_CHARS
        if not preview:
            return candidate
        preview = preview[: max(0, len(preview) - max(1, excess))]


def _serialize_result(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, default=str)
    if len(encoded) <= MAX_RESULT_CHARS:
        return encoded
    return _truncated_json(encoded)


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _validation_message(error: ValidationError) -> str:
    parts: list[str] = []
    for item in error.errors(include_url=False, include_input=False):
        location = ".".join(str(part) for part in item.get("loc", ()))
        detail = str(item.get("msg", "invalid"))
        parts.append(f"{location}: {detail}" if location else detail)
    return "; ".join(parts)[:1000] or "Invalid arguments"


def _call_context(request: Request, token: McpToken) -> CallContext:
    full = token.is_full
    author_ref = (
        f"token:{token.token_id}" if token.token_id is not None else "deployment-token"
    )
    return CallContext(
        person_key=None if full else token.person_key,
        is_admin=full,
        via="mcp",
        author_kind="token",
        author_ref=author_ref,
        token_name=token.name,
        engine=getattr(request.app.state, "db", None),
        tool_registry=getattr(request.app.state, "configured_tools", None),
        extra={"state": request.app.state},
    )


async def _audit(
    request: Request,
    token: McpToken,
    action: str,
    args: Any,
    ok: bool,
    summary: str | None,
) -> None:
    engine = getattr(request.app.state, "db", None)
    if engine is None:
        LOGGER.warning("Biflok MCP could not audit %s because no database is attached", action)
        return
    try:
        await api_tokens.record_audit(
            engine, token.token_id, action[:128], args, ok, summary,
        )
    except Exception:  # noqa: BLE001 - audit trouble must not break the tool result
        LOGGER.warning("Biflok could not write an MCP audit row for %s", action, exc_info=True)


async def _execute_tool(
    request: Request, token: McpToken, action: hive_actions.Action, raw_args: dict[str, Any],
) -> dict[str, Any]:
    if action.access == "write" and not token.can_write:
        message = "Forbidden: this API token does not allow writes."
        await _audit(request, token, action.name, raw_args, False, message)
        return _tool_error(message)

    try:
        parsed = action.args_model.model_validate(raw_args)
    except ValidationError as error:
        message = _validation_message(error)
        await _audit(request, token, action.name, raw_args, False, message)
        return _tool_error(f"Invalid arguments: {message}")

    audit_args = parsed.model_dump(mode="json")
    try:
        result = await hive_actions.call(action.name, parsed, _call_context(request, token))
    except hive_actions.ActionError as error:
        message = f"{error.code}: {error.message}"
        await _audit(request, token, action.name, audit_args, False, message)
        return _tool_error(message)
    except Exception:  # noqa: BLE001 - never leak an internal traceback to the client
        LOGGER.warning("Biflok MCP tool %s failed", action.name, exc_info=True)
        message = "Internal error while running the tool."
        await _audit(request, token, action.name, audit_args, False, message)
        return _tool_error(message)

    text_value = _serialize_result(result)
    # A conflict is a business outcome, so the audit row stays ok even though
    # the MCP result is flagged with isError so clients do not treat it as success.
    await _audit(request, token, action.name, audit_args, True, text_value)
    is_conflict = isinstance(result, Mapping) and result.get("conflict") is True
    return _tool_result_text(text_value, is_error=is_conflict)


def _tool_result_text(text_value: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text_value}], "isError": is_error}


async def _dispatch_message(
    request: Request, token: McpToken, message: Any,
) -> dict[str, Any] | None:
    if not isinstance(message, Mapping):
        return _error(None, -32600, "Invalid Request")
    if message.get("jsonrpc") != "2.0":
        return _error(_request_id(message), -32600, "Invalid Request")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        return _error(_request_id(message), -32600, "Invalid Request")
    has_id = "id" in message
    if has_id and not _valid_id(message.get("id")):
        return _error(None, -32600, "Invalid Request")
    identifier = message.get("id")
    params = message.get("params")
    if params is not None and not isinstance(params, (Mapping, list)):
        if not has_id:
            return None
        return _error(identifier, -32602, "Invalid params")

    if method == "initialize":
        if params is not None and not isinstance(params, Mapping):
            return _error(identifier, -32602, "Invalid params") if has_id else None
        result = _initialize_result(params)
        return _result(identifier, result) if has_id else None

    if method == "notifications/initialized":
        return _result(identifier, {}) if has_id else None

    if method == "ping":
        return _result(identifier, {}) if has_id else None

    if method == "tools/list":
        if params is not None and not isinstance(params, Mapping):
            return _error(identifier, -32602, "Invalid params") if has_id else None
        return _result(identifier, {"tools": _tool_definitions(token)}) if has_id else None

    if method == "tools/call":
        if not has_id:
            return None
        if not isinstance(params, Mapping):
            return _error(identifier, -32602, "Invalid params: expected an object")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _error(identifier, -32602, "Invalid params: tool name is required")
        raw_arguments = params.get("arguments", {})
        if raw_arguments is None:
            raw_arguments = {}
        if not isinstance(raw_arguments, Mapping):
            message_text = "Invalid params: arguments must be an object"
            await _audit(request, token, name[:128], raw_arguments, False, message_text)
            return _error(identifier, -32602, message_text)
        arguments = dict(raw_arguments)
        action = hive_actions.ACTIONS.get(name)
        if action is None:
            message_text = f"Unknown tool: {name[:128]}"
            await _audit(request, token, name[:128] or "unknown", arguments, False, message_text)
            return _error(identifier, -32602, message_text)
        result = await _execute_tool(request, token, action, arguments)
        return _result(identifier, result)

    if not has_id:
        return None
    return _error(identifier, -32601, f"Method not found: {method[:128]}")


async def _dispatch_payload(
    request: Request, token: McpToken, payload: Any,
) -> tuple[Any | None, int]:
    if isinstance(payload, list):
        if not payload:
            return _error(None, -32600, "Invalid Request"), 200
        responses: list[dict[str, Any]] = []
        for item in payload:
            response = await _dispatch_message(request, token, item)
            if response is not None:
                responses.append(response)
        if not responses:
            return None, 202
        return responses, 200
    response = await _dispatch_message(request, token, payload)
    if response is None:
        return None, 202
    return response, 200


@router.post("/mcp")
async def handle_mcp(request: Request) -> Response:
    token = await _authenticate(request)
    if token is None:
        LOGGER.warning(
            "Biflok MCP refused an unauthenticated request from %s",
            request.client.host if request.client else "-",
        )
        return JSONResponse(
            {"detail": "Invalid API token"}, status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    raw = await request.body()
    if not raw:
        return JSONResponse(_error(None, -32700, "Parse error"), status_code=200)
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(_error(None, -32700, "Parse error"), status_code=200)

    response_payload, status = await _dispatch_payload(request, token, payload)
    if response_payload is None:
        return Response(status_code=status)
    return JSONResponse(response_payload, status_code=status)
