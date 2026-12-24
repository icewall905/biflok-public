"""Build HTTP tools from the OpenAPI 3.x operations an administrator selects.

Every selected operation becomes one ``Tool`` whose argument model is generated
from the operation's path and query parameters and its JSON request body. The
handler calls an injected ``httpx.AsyncClient`` against a validated base URL,
substitutes path and query parameters, sends the body as JSON, bounds the
response size and returns the decoded JSON object.

The builder refuses credentials of any kind: a base URL that carries user
information, a query or a fragment, header or cookie parameters, non-http(s)
schemes, taken operation ids and writes without an explicit string target field.
Unsupported schemas are rejected with an error instead of being approximated.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Annotated, Any, Literal, get_args, get_origin
from urllib.parse import quote, urlsplit

import httpx
from pydantic import Field, StringConstraints, create_model

from ..registry import Tool, ToolArguments, ToolOutput

READ_METHODS = frozenset({"get", "head"})
METHOD_ORDER = ("get", "head", "post", "put", "patch", "delete")
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_TIMEOUT = 60.0
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
ANNOTATED_KEYS = frozenset({"description", "title", "example", "deprecated", "readOnly", "writeOnly", "default"})
STRING_KEYS = ANNOTATED_KEYS | {"type", "enum", "minLength", "maxLength", "pattern", "nullable"}
INTEGER_KEYS = ANNOTATED_KEYS | {"type", "enum", "minimum", "maximum", "nullable"}
NUMBER_KEYS = ANNOTATED_KEYS | {"type", "minimum", "maximum", "nullable"}
BOOLEAN_KEYS = ANNOTATED_KEYS | {"type", "nullable"}
ARRAY_KEYS = ANNOTATED_KEYS | {"type", "items", "minItems", "maxItems", "nullable"}
ITEM_KEYS = frozenset({"type", "description", "title", "minLength", "maxLength", "pattern"})
BODY_KEYS = frozenset({"type", "properties", "required", "description", "title", "additionalProperties"})
NUMBER_TYPES = (int, float)


class OpenApiError(ValueError):
    """Raised when a document, operation or response cannot be used safely."""


@dataclass(frozen=True)
class _Binding:
    parameter: str
    field: str
    location: Literal["path", "query", "body"]


@dataclass(frozen=True)
class _Call:
    method: str
    url: str
    path: tuple[_Binding, ...]
    query: tuple[_Binding, ...]
    body: tuple[_Binding, ...]
    has_body: bool
    access: str
    timeout: float
    limit: int


def load_spec(source: dict | str | Path) -> dict:
    """Read one OpenAPI 3.x JSON document from a mapping or a file path."""

    if isinstance(source, dict):
        document = source
    else:
        try:
            document = json.loads(Path(source).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise OpenApiError(f"Cannot read the OpenAPI document: {error}") from None
    if not isinstance(document, dict):
        raise OpenApiError("The OpenAPI document must be a JSON object")
    version = document.get("openapi")
    if not isinstance(version, str) or not version.startswith("3."):
        raise OpenApiError("Only OpenAPI 3.x documents are supported")
    paths = document.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise OpenApiError("The OpenAPI document declares no paths")
    return document


def build_tools(
    spec: dict | str | Path,
    *,
    client: httpx.AsyncClient,
    base_url: str,
    operations: Iterable[str] | None = None,
    target_fields: Mapping[str, str] | None = None,
    taken: Iterable[str] = (),
    prefix: str | None = None,
    confirmation: bool = False,
    timeout: float = 10.0,
    max_response_bytes: int = 65536,
) -> list[Tool]:
    """Build one tool per selected operation, refusing anything ambiguous."""

    if not isinstance(client, httpx.AsyncClient):
        raise OpenApiError("An httpx.AsyncClient is required")
    root = _base_url(base_url)
    if not 0 < timeout <= MAX_TIMEOUT:
        raise OpenApiError(f"The timeout must be between 0 and {MAX_TIMEOUT} seconds")
    if isinstance(max_response_bytes, bool) or not 0 < max_response_bytes <= MAX_RESPONSE_BYTES:
        raise OpenApiError(f"The response limit must be between 1 and {MAX_RESPONSE_BYTES} bytes")
    if prefix is not None and not re.fullmatch(r"[a-z0-9_]{1,32}", prefix):
        raise OpenApiError("The prefix must be a lower-case identifier")
    document = load_spec(spec)
    selected = None if operations is None else list(operations)
    reserved = set(taken)
    tools = []
    for path, method, operation in _operations(document):
        operation_id = operation.get("operationId")
        if selected is not None and operation_id not in selected:
            continue
        tools.append(_tool(
            path, method, operation, reserved, root, client,
            (target_fields or {}).get(operation_id),
            prefix, confirmation, timeout, max_response_bytes,
        ))
    built = {tool.id for tool in tools}
    missing = [
        name for name in selected or ()
        if (f"{prefix}.{name}" if prefix else name) not in built
    ]
    if missing:
        raise OpenApiError(f"Unknown operation id: {missing[0]}")
    return tools


def _base_url(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise OpenApiError("The base URL must be a non-empty string")
    try:
        split = urlsplit(value)
    except ValueError as error:
        raise OpenApiError(f"The base URL is not a valid URL: {error}") from None
    if split.scheme not in {"http", "https"}:
        raise OpenApiError("The base URL must use http or https")
    if not split.hostname:
        raise OpenApiError("The base URL must name a host")
    if split.username or split.password or "@" in split.netloc:
        raise OpenApiError("The base URL must not carry credentials")
    if split.query or split.fragment:
        raise OpenApiError("The base URL must not carry a query or fragment")
    return value.rstrip("/")


def _operations(document: dict) -> list[tuple[str, str, dict]]:
    found = []
    for path, item in document["paths"].items():
        if not isinstance(item, dict):
            raise OpenApiError(f"{path}: a path item must be an object")
        shared = _parameters(item.get("parameters", []), path)
        for method in METHOD_ORDER:
            operation = item.get(method)
            if operation is None:
                continue
            if not isinstance(operation, dict):
                raise OpenApiError(f"{path}: the {method.upper()} operation must be an object")
            merged = {**shared, **_parameters(operation.get("parameters", []), f"{method.upper()} {path}")}
            found.append((path, method, {**operation, "parameters": list(merged.values())}))
    if not found:
        raise OpenApiError("The OpenAPI document declares no supported operation")
    return found


def _parameters(value: Any, where: str) -> dict[tuple[str, str], dict]:
    if not isinstance(value, list):
        raise OpenApiError(f"{where}: parameters must be a list")
    found: dict[tuple[str, str], dict] = {}
    for parameter in value:
        if not isinstance(parameter, dict) or "$ref" in parameter:
            raise OpenApiError(f"{where}: only inline parameters are supported")
        name, location = parameter.get("name"), parameter.get("in")
        if not isinstance(name, str) or not name:
            raise OpenApiError(f"{where}: a parameter needs a name")
        if location not in {"path", "query"}:
            raise OpenApiError(f"{where}: parameters in '{location}' are not supported")
        found[(name, location)] = parameter
    return found


def _field_name(raw: Any, where: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise OpenApiError(f"{where}: a name must be a non-empty string")
    name = re.sub(r"[^0-9A-Za-z_]", "_", raw)
    if not name[0].isalpha():
        name = f"p_{name}"
    if name.startswith("_"):
        name = f"p{name}"
    if name.lower().startswith("model_"):
        raise OpenApiError(f'{where}: the name "{raw}" uses a reserved prefix')
    return name


def _reject_keys(schema: dict, allowed: frozenset[str], where: str) -> None:
    unsupported = sorted(set(schema) - allowed)
    if unsupported:
        raise OpenApiError(f"{where}: unsupported keyword '{unsupported[0]}'")


def _enum(values: Any, kind: type, where: str) -> Any:
    if not isinstance(values, list) or not values:
        raise OpenApiError(f"{where}: the enum must be a non-empty list")
    if len(values) > 32:
        raise OpenApiError(f"{where}: the enum has more than 32 values")
    for value in values:
        if isinstance(value, bool) or not isinstance(value, kind):
            raise OpenApiError(f"{where}: the enum values must be {kind.__name__}")
    return Literal[tuple(values)]


def _bounds(schema: dict, where: str) -> dict:
    limits = {}
    for keyword, name in (("minimum", "ge"), ("maximum", "le")):
        if keyword not in schema:
            continue
        value = schema[keyword]
        if isinstance(value, bool) or not isinstance(value, NUMBER_TYPES):
            raise OpenApiError(f"{where}: '{keyword}' must be a number")
        limits[name] = value
    return limits


def _string_constraints(schema: dict, where: str) -> dict:
    constraints = {}
    for keyword, name in (("minLength", "min_length"), ("maxLength", "max_length")):
        if keyword not in schema:
            continue
        value = schema[keyword]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise OpenApiError(f"{where}: '{keyword}' must be a non-negative integer")
        constraints[name] = value
    if "pattern" in schema:
        pattern = schema["pattern"]
        if not isinstance(pattern, str) or not pattern:
            raise OpenApiError(f"{where}: 'pattern' must be a non-empty string")
        try:
            re.compile(pattern)
        except re.error as error:
            raise OpenApiError(f"{where}: 'pattern' is not a regular expression: {error}") from None
        constraints["pattern"] = pattern
    return constraints


def _annotation(schema: Any, where: str) -> Any:
    if not isinstance(schema, dict):
        raise OpenApiError(f"{where}: the schema must be an object")
    if "$ref" in schema:
        raise OpenApiError(f"{where}: $ref schemas are not supported")
    kind = schema.get("type")
    if kind == "string":
        _reject_keys(schema, STRING_KEYS, where)
        annotation = (
            _enum(schema["enum"], str, where) if "enum" in schema
            else Annotated[str, StringConstraints(**_string_constraints(schema, where))]
        )
    elif kind == "integer":
        _reject_keys(schema, INTEGER_KEYS, where)
        limits = _bounds(schema, where)
        annotation = _enum(schema["enum"], int, where) if "enum" in schema else int
        if limits and "enum" not in schema:
            annotation = Annotated[int, Field(**limits)]
    elif kind == "number":
        _reject_keys(schema, NUMBER_KEYS, where)
        limits = _bounds(schema, where)
        annotation = Annotated[float, Field(**limits)] if limits else float
    elif kind == "boolean":
        _reject_keys(schema, BOOLEAN_KEYS, where)
        annotation = bool
    elif kind == "array":
        _reject_keys(schema, ARRAY_KEYS, where)
        items = schema.get("items")
        if not isinstance(items, dict) or items.get("type") != "string":
            raise OpenApiError(f"{where}: only arrays of strings are supported")
        _reject_keys(items, ITEM_KEYS, f"{where} items")
        item = Annotated[str, StringConstraints(**_string_constraints(items, f"{where} items"))]
        sizes = {}
        for keyword, name in (("minItems", "min_length"), ("maxItems", "max_length")):
            if keyword not in schema:
                continue
            value = schema[keyword]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise OpenApiError(f"{where}: '{keyword}' must be a non-negative integer")
            sizes[name] = value
        annotation = Annotated[list[item], Field(**sizes)] if sizes else list[item]
    elif kind is None:
        raise OpenApiError(f"{where}: the schema is missing 'type'")
    else:
        raise OpenApiError(f'{where}: unsupported type "{kind}"')
    if schema.get("nullable") is True:
        return annotation | None
    return annotation


def _body(operation: dict, where: str) -> tuple[dict, list[str]]:
    request = operation.get("requestBody")
    if request is None:
        return {}, []
    if not isinstance(request, dict) or "$ref" in request:
        raise OpenApiError(f"{where}: only an inline request body is supported")
    content = request.get("content")
    if not isinstance(content, dict) or set(content) != {"application/json"}:
        raise OpenApiError(f"{where}: the request body must be application/json")
    media = content["application/json"]
    schema = media.get("schema") if isinstance(media, dict) else None
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise OpenApiError(f"{where}: the request body must be an object schema")
    _reject_keys(schema, BODY_KEYS, f"{where} body")
    if schema.get("additionalProperties") not in (None, False):
        raise OpenApiError(f"{where}: additional body properties are not supported")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise OpenApiError(f"{where}: the body properties must be an object")
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(name, str) for name in required):
        raise OpenApiError(f"{where}: the required body fields must be a list of names")
    if unknown := sorted(set(required) - set(properties)):
        raise OpenApiError(f"{where}: the required field '{unknown[0]}' has no schema")
    return properties, required if request.get("required") is True else []


def _model(
    operation_id: str, bindings: list[_Binding], annotations: dict[str, Any], required: set[str],
) -> type[ToolArguments]:
    stem = "".join(part.title() for part in re.split(r"[^0-9A-Za-z]+", operation_id) if part) or "Operation"
    definitions = {
        binding.field: (annotations[binding.field], ... if binding.field in required else None)
        for binding in bindings
    }
    return create_model(f"{stem}Arguments", __base__=ToolArguments, **definitions)


def _bindings(
    operation: dict, where: str,
) -> tuple[list[_Binding], dict[str, Any], set[str], bool]:
    bindings: list[_Binding] = []
    annotations: dict[str, Any] = {}
    required: set[str] = set()
    for parameter in operation.get("parameters", []):
        detail = parameter.get("in")
        name = parameter["name"]
        scope = f'{where} parameter "{name}"'
        field = _field_name(name, scope)
        if field in annotations:
            raise OpenApiError(f"{where}: the parameter '{name}' collides with another name")
        annotations[field] = _annotation(parameter.get("schema"), scope)
        if detail == "path" or parameter.get("required") is True:
            required.add(field)
        bindings.append(_Binding(name, field, detail))
    properties, body_required = _body(operation, where)
    payload = operation.get("requestBody") is not None
    for name, schema in properties.items():
        scope = f'{where} body field "{name}"'
        field = _field_name(name, scope)
        if field in annotations:
            raise OpenApiError(f"{where}: the body field '{name}' collides with another name")
        annotations[field] = _annotation(schema, scope)
        if name in body_required:
            required.add(field)
        bindings.append(_Binding(name, field, "body"))
    return bindings, annotations, required, payload


def _tool(
    path: str,
    method: str,
    operation: dict,
    reserved: set[str],
    root: str,
    client: httpx.AsyncClient,
    target_field: str | None,
    prefix: str | None,
    confirmation: bool,
    timeout: float,
    max_response_bytes: int,
) -> Tool:
    where = f"{method.upper()} {path}"
    operation_id = operation.get("operationId")
    if not isinstance(operation_id, str) or not operation_id:
        raise OpenApiError(f"{where}: the operation needs an operationId")
    tool_id = f"{prefix}.{operation_id}" if prefix else operation_id
    if tool_id in reserved:
        raise OpenApiError(f"Operation id already taken: {tool_id}")
    reserved.add(tool_id)
    bindings, annotations, required, has_body = _bindings(operation, where)
    model = _model(operation_id, bindings, annotations, required)
    placeholders = set(PLACEHOLDER.findall(path))
    declared = {binding.parameter for binding in bindings if binding.location == "path"}
    if missing := sorted(placeholders - declared):
        raise OpenApiError(f"{where}: the path parameter '{missing[0]}' is not declared")
    access = "read" if method in READ_METHODS else "write"
    if access == "write":
        if target_field is None:
            raise OpenApiError(f"{where}: a write operation needs an explicit target field")
        if target_field not in model.model_fields:
            raise OpenApiError(f"{where}: the target field '{target_field}' is not an argument")
        if not _is_string(model.model_fields[target_field].annotation):
            raise OpenApiError(f"{where}: the target field '{target_field}' must be a string")
    call = _Call(
        method=method,
        url=f"{root}/{path.lstrip('/')}",
        path=tuple(binding for binding in bindings if binding.location == "path"),
        query=tuple(binding for binding in bindings if binding.location == "query"),
        body=tuple(binding for binding in bindings if binding.location == "body"),
        has_body=has_body,
        access=access,
        timeout=timeout,
        limit=max_response_bytes,
    )
    description = operation.get("summary") or operation.get("description") or where
    description = " ".join(str(description).split())[:300]
    return Tool(
        tool_id,
        description,
        model,
        _handler(call, client),
        access,
        target_field=target_field if access == "write" else None,
        confirmation=confirmation,
    )


def _is_string(annotation: Any) -> bool:
    if annotation is str:
        return True
    return get_origin(annotation) is Literal and all(isinstance(value, str) for value in get_args(annotation))


def _handler(call: _Call, client: httpx.AsyncClient) -> Callable[[ToolArguments], Awaitable[ToolOutput]]:
    async def handler(arguments: ToolArguments) -> ToolOutput:
        values = arguments.model_dump(mode="json")
        url = call.url
        for binding in call.path:
            value = values.get(binding.field)
            if value is None:
                raise OpenApiError(f"Missing path parameter: {binding.parameter}")
            url = url.replace("{" + binding.parameter + "}", quote(str(value), safe=""))
        if PLACEHOLDER.search(url):
            raise OpenApiError(f"Unresolved path parameter in {call.url}")
        params: list[tuple[str, Any]] = []
        for binding in call.query:
            value = values.get(binding.field)
            if value is None:
                continue
            if isinstance(value, list):
                params.extend((binding.parameter, item) for item in value)
            else:
                params.append((binding.parameter, value))
        body = {
            binding.parameter: values[binding.field]
            for binding in call.body
            if values.get(binding.field) is not None
        }
        async with client.stream(
            call.method, url, params=params or None,
            json=body if call.has_body else None, timeout=call.timeout,
        ) as response:
            content = await _read(response, call.limit)
            status, success = response.status_code, response.is_success
        return _output(content, status, success, call.access)

    return handler


async def _read(response: httpx.Response, limit: int) -> bytes:
    buffer = bytearray()
    async for chunk in response.aiter_bytes():
        if len(buffer) + len(chunk) > limit:
            raise OpenApiError(f"The response body is larger than {limit} bytes")
        buffer.extend(chunk)
    return bytes(buffer)


def _output(content: bytes, status: int, success: bool, access: str) -> ToolOutput:
    verified = success if access == "write" else None
    if not content:
        return ToolOutput({}, verified=verified)
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError):
        if not success:
            return ToolOutput({"status": status}, verified=verified)
        raise OpenApiError("The response body is not JSON") from None
    if not isinstance(data, dict):
        raise OpenApiError("The response JSON is not an object")
    return ToolOutput(data, verified=verified)
