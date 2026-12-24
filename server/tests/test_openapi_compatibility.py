r"""The public OpenAPI contract only ever grows (SOL-8 / SW-T12).

The snapshot in ``fixtures/openapi/biflok-v1.json`` is ``create_app().openapi()`` as it was at
``24c7108``, the frozen client-contract baseline from before the swarm runtime and asset changes.
It is generated without the application lifespan, without a database and without network access,
so it records the wire contract and nothing about a running deployment.

The comparison in this module is structural. Two schemas are compared field by field, never as
text, so:

* display metadata -- ``title``, ``description``, ``summary``, ``tags``, ``example(s)``,
  ``deprecated``, ``xml``, ``$comment`` -- never takes part, and a data field that happens to be
  *named* one of those words is still compared as a field;
* formatting, indentation, key order and JSON escaping of the snapshot file never take part;
* new paths, new operations and new schemas are additive and therefore allowed;
* every baseline path, method, operation id, parameter, security requirement, response entry and
  schema field must keep its original definition. The one exception is the last token of the
  operation id of a route that answers several methods: FastAPI reads it out of an unordered
  method set, so it is ``_get`` in one process and ``_head`` in the next for the same code;
* inside an existing object *response*, an added property is allowed only when it is optional --
  the baseline ``required`` list stays as it was;
* inside an existing *request* (body, parameter) or *authorization* requirement no addition is
  allowed at all, because a client cannot send what it has never heard of. An added *optional*
  request field may opt in with ``"x-biflok-versioned": true`` once it is explicitly versioned and
  reviewed; the baseline ``required`` list never grows, versioned or not.

The public title is ``Biflok`` after the reviewed cutover metadata delta. WebSocket and SSE details are not in the
generated schema and are covered by the HTTP and SSE contract tests instead.

Regenerate the snapshot by hand, and only for a change that is deliberately additive and reviewed:

    cd server && PYTHONHASHSEED=0 uv run --offline python -c 'from biflok.api import create_app; \
        import json; print(json.dumps(create_app().openapi(), indent=2, sort_keys=True, ensure_ascii=False))' \
        > tests/fixtures/openapi/biflok-v1.json
"""

from __future__ import annotations

import json
import os
import socket
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from biflok.api import create_app

ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / "fixtures" / "openapi" / "biflok-v1.json"
DUMP = {"indent": 2, "sort_keys": True, "ensure_ascii": False}

# The HTTP methods a path item can carry. Everything else in a path item is not an operation.
HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})

# Keywords that pin the shape of a value. They keep their baseline value.
VALUE_KEYS = (
    "format", "pattern", "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
    "exclusiveMaximum", "multipleOf", "minItems", "maxItems", "uniqueItems", "minProperties",
    "maxProperties", "contentMediaType", "readOnly", "writeOnly", "nullable",
)

# The opt-in marker for an addition to an existing request or authorization requirement.
VERSIONED = "x-biflok-versioned"

# The request and response side of the contract, used to decide which rules a schema gets.
REQUEST = "request"
RESPONSE = "response"


def generated_schema() -> dict:
    """The app's OpenAPI document, built without its lifespan, a database or the network."""
    missing_console = ROOT / "fixtures" / "openapi" / "no-console-here"
    with patch.dict(os.environ, {"BIFLOK_WEB_ROOT": str(missing_console)}):
        return create_app().openapi()


def load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _norm(value: object) -> str:
    """A stable form of a JSON value, so equality ignores key order and formatting."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _versioned(node: object) -> bool:
    return isinstance(node, dict) and node.get(VERSIONED) is True


def _type_set(node: dict) -> tuple[str, ...] | None:
    kind = node.get("type")
    if kind is None:
        return None
    if isinstance(kind, list):
        return tuple(sorted(str(item) for item in kind))
    return (str(kind),)


def _variant_key(node: object) -> tuple[str, str] | None:
    """How a ``oneOf``/``anyOf`` branch is recognised again after the change."""
    if not isinstance(node, dict):
        return None
    for keyword in ("$ref", "const", "enum", "type"):
        if keyword in node:
            return (keyword, _norm(node[keyword]))
    return None


def _additional_properties(base: object, current: object, where: str, side: str) -> list[str]:
    base_value = True if base is None else base
    current_value = True if current is None else current
    if isinstance(base_value, dict):
        if not isinstance(current_value, dict):
            return [f"{where}: additionalProperties became {current_value!r}"]
        return _schema_problems(base_value, current_value, f"{where}/additionalProperties", side)
    if base_value != current_value:
        return [f"{where}: additionalProperties {base_value!r} became {current_value!r}"]
    return []


def _discriminator_problems(base: object, current: object, where: str) -> list[str]:
    if not isinstance(base, dict):
        return []
    if not isinstance(current, dict):
        return [f"{where}: discriminator is gone"]
    problems = []
    if base.get("propertyName") != current.get("propertyName"):
        problems.append(
            f"{where}: discriminator propertyName {base.get('propertyName')!r} became "
            f"{current.get('propertyName')!r}"
        )
    if _norm(base.get("mapping")) != _norm(current.get("mapping")):
        problems.append(f"{where}: discriminator mapping changed")
    return problems


def _variant_problems(
    base_variants: object, current_variants: object, where: str, side: str,
) -> list[str]:
    if not isinstance(base_variants, list):
        return []
    if not isinstance(current_variants, list):
        return [f"{where}: the variant list is gone"]
    problems: list[str] = []
    for index, base_variant in enumerate(base_variants):
        target: int | None = None
        if index < len(current_variants) and _variant_key(current_variants[index]) == _variant_key(base_variant):
            target = index
        else:
            for candidate, current_variant in enumerate(current_variants):
                if _variant_key(current_variant) == _variant_key(base_variant):
                    target = candidate
                    break
        if target is None:
            problems.append(f"{where}[{index}]: the variant {_norm(base_variant)} is gone")
            continue
        problems.extend(
            _schema_problems(base_variant, current_variants[target], f"{where}[{target}]", side)
        )
    return problems


def _object_problems(base: dict, current: dict, where: str, side: str) -> list[str]:
    problems: list[str] = []
    base_properties = base.get("properties")
    current_properties = current.get("properties") or {}
    if isinstance(base_properties, dict) and base_properties:
        for name, base_property in base_properties.items():
            if name not in current_properties:
                problems.append(f"{where}.{name}: the field is gone (removed or renamed)")
                continue
            problems.extend(
                _schema_problems(base_property, current_properties[name], f"{where}.{name}", side)
            )

        base_required = set(base.get("required") or ())
        current_required = set(current.get("required") or ())
        if side == RESPONSE:
            if current_required != base_required:
                problems.append(
                    f"{where}: required {sorted(base_required)} became {sorted(current_required)}"
                )
        elif current_required - base_required:
            problems.append(
                f"{where}: required request field(s) added: {sorted(current_required - base_required)}"
            )

        for name in current_properties:
            if name in base_properties or _versioned(current_properties[name]):
                continue
            if side == REQUEST:
                problems.append(f"{where}.{name}: a request field was added to an existing schema")
            elif name in current_required:
                problems.append(f"{where}.{name}: a new field must be optional")

    # A free-form map carries no property list, only the value type it admits.
    if "additionalProperties" in base:
        problems.extend(
            _additional_properties(
                base["additionalProperties"], current.get("additionalProperties"), where, side,
            )
        )
    return problems


def _schema_problems(base: object, current: object, where: str, side: str) -> list[str]:
    """Everything the current schema no longer guarantees about the baseline schema."""
    if not isinstance(base, dict):
        return []
    if not isinstance(current, dict):
        return [f"{where}: the schema is no longer an object"]

    problems: list[str] = []
    if "$ref" in base:
        if current.get("$ref") != base["$ref"]:
            problems.append(f"{where}: $ref {base['$ref']!r} became {current.get('$ref')!r}")
        base = {key: value for key, value in base.items() if key != "$ref"}
        current = {key: value for key, value in current.items() if key != "$ref"}

    for keyword in ("anyOf", "oneOf", "allOf"):
        if keyword in base:
            problems.extend(
                _variant_problems(base[keyword], current.get(keyword, []), f"{where}/{keyword}", side)
            )

    if "discriminator" in base:
        problems.extend(
            _discriminator_problems(base["discriminator"], current.get("discriminator"), where)
        )

    base_type, current_type = _type_set(base), _type_set(current)
    if base_type != current_type:
        problems.append(f"{where}: type {base_type} became {current_type}")

    for keyword in VALUE_KEYS:
        if keyword in base and _norm(base[keyword]) != _norm(current.get(keyword)):
            problems.append(f"{where}: {keyword} {base[keyword]!r} became {current.get(keyword)!r}")

    if "const" in base and _norm(base["const"]) != _norm(current.get("const")):
        problems.append(f"{where}: const {base['const']!r} became {current.get('const')!r}")

    if "enum" in base:
        base_values = sorted(_norm(value) for value in base["enum"])
        current_values = sorted(_norm(value) for value in current.get("enum") or ())
        if base_values != current_values:
            problems.append(f"{where}: enum {base['enum']!r} became {current.get('enum')!r}")

    if "items" in base:
        problems.extend(
            _schema_problems(base["items"], current.get("items", {}), f"{where}/items", side)
        )

    if "propertyNames" in base:
        problems.extend(
            _schema_problems(
                base["propertyNames"], current.get("propertyNames", {}), f"{where}/propertyNames", side,
            )
        )

    for pattern, sub_schema in (base.get("patternProperties") or {}).items():
        current_patterns = current.get("patternProperties") or {}
        if pattern not in current_patterns:
            problems.append(f"{where}/patternProperties[{pattern!r}]: the pattern is gone")
            continue
        problems.extend(
            _schema_problems(
                sub_schema, current_patterns[pattern], f"{where}/patternProperties[{pattern!r}]", side,
            )
        )

    problems.extend(_object_problems(base, current, where, side))
    return problems


def _covers(base_requirement: dict, candidate: object) -> bool:
    """Whether one offered requirement still asks for everything the baseline asked for."""
    if not isinstance(candidate, dict):
        return False
    return all(
        scheme in candidate and set(scopes) <= set(candidate[scheme])
        for scheme, scopes in base_requirement.items()
    )


def _security_problems(base: object, current: object, where: str) -> list[str]:
    base_requirements = base or []
    current_requirements = current or []
    problems: list[str] = []
    for requirement in base_requirements:
        if not any(_covers(requirement, candidate) for candidate in current_requirements):
            problems.append(f"{where}: security requirement {_norm(requirement)} is gone")
    for candidate in current_requirements:
        for requirement in base_requirements:
            if _covers(requirement, candidate) and _norm(requirement) != _norm(candidate):
                problems.append(
                    f"{where}: security requirement {_norm(requirement)} became {_norm(candidate)}"
                )
                break
    return problems


def _parameter_problems(base: object, current: object, where: str) -> list[str]:
    base_parameters = [item for item in base or () if isinstance(item, dict)]
    current_parameters = [item for item in current or () if isinstance(item, dict)]
    current_by_key = {(item.get("name"), item.get("in")): item for item in current_parameters}
    problems: list[str] = []
    for parameter in base_parameters:
        key = (parameter.get("name"), parameter.get("in"))
        if key not in current_by_key:
            problems.append(f"{where}: parameter {key} is gone")
            continue
        found = current_by_key[key]
        if found.get("required") != parameter.get("required"):
            problems.append(f"{where}: parameter {key} required changed")
        for field in ("in", "name", "style", "explode", "allowEmptyValue", "allowReserved"):
            if field in parameter and parameter.get(field) != found.get(field):
                problems.append(f"{where}: parameter {key} {field} changed")
        problems.extend(
            _schema_problems(
                parameter.get("schema", {}), found.get("schema", {}), f"{where}[{key}]", REQUEST,
            )
        )
    base_keys = {(item.get("name"), item.get("in")) for item in base_parameters}
    for parameter in current_parameters:
        key = (parameter.get("name"), parameter.get("in"))
        if key in base_keys or _versioned(parameter) or _versioned(parameter.get("schema")):
            continue
        problems.append(f"{where}: parameter {key} was added to an existing operation")
    return problems


def _request_body_problems(base: object, current: object, where: str) -> list[str]:
    if not isinstance(base, dict):
        return []
    if not isinstance(current, dict):
        return [f"{where}: the request body is gone"]
    problems: list[str] = []
    if base.get("required") != current.get("required"):
        problems.append(f"{where}: required {base.get('required')!r} became {current.get('required')!r}")
    base_content = base.get("content") or {}
    current_content = current.get("content") or {}
    for media_type, carrier in base_content.items():
        if media_type not in current_content:
            problems.append(f"{where}: media type {media_type} is gone")
            continue
        problems.extend(
            _schema_problems(
                (carrier or {}).get("schema", {}),
                (current_content[media_type] or {}).get("schema", {}),
                f"{where}[{media_type}]",
                REQUEST,
            )
        )
    return problems


def _response_problems(base: object, current: object, where: str) -> list[str]:
    base_responses = base or {}
    current_responses = current or {}
    problems: list[str] = []
    for status, response in base_responses.items():
        if status not in current_responses:
            problems.append(f"{where}: response {status} is gone")
            continue
        found = current_responses[status] or {}
        base_content = (response or {}).get("content") or {}
        current_content = found.get("content") or {}
        for media_type, carrier in base_content.items():
            if media_type not in current_content:
                problems.append(f"{where}: response {status} media type {media_type} is gone")
                continue
            problems.extend(
                _schema_problems(
                    (carrier or {}).get("schema", {}),
                    (current_content[media_type] or {}).get("schema", {}),
                    f"{where}/{status}[{media_type}]",
                    RESPONSE,
                )
            )
        base_headers = (response or {}).get("headers") or {}
        current_headers = found.get("headers") or {}
        for name, header in base_headers.items():
            if name not in current_headers:
                problems.append(f"{where}: response {status} header {name} is gone")
                continue
            problems.extend(
                _schema_problems(
                    (header or {}).get("schema", {}),
                    (current_headers[name] or {}).get("schema", {}),
                    f"{where}/{status}/headers/{name}",
                    RESPONSE,
                )
            )
    return problems


def _same_operation_id(base: object, current: object, methods: set[str]) -> bool:
    """Whether two operation ids are the same one, allowing one generated token to move.

    FastAPI builds an operation id's last token from ``list(route.methods)[0]``, and a route that
    answers several methods keeps them in a *set of strings*. For the one route declared with
    ``methods=["GET", "HEAD"]`` the token is therefore ``_get`` in one process and ``_head`` in
    the next, from the hash seed alone. Only that token may differ here, only between method names
    the same path actually answers, and only when the rest of the id is identical.
    """
    if base == current:
        return True
    if not isinstance(base, str) or not isinstance(current, str):
        return False
    base_stem, _, base_token = base.rpartition("_")
    current_stem, _, current_token = current.rpartition("_")
    return base_stem == current_stem and base_token in methods and current_token in methods


def _operation_problems(
    base: object, current: object, where: str, root_security: object, methods: set[str],
) -> list[str]:
    if not isinstance(base, dict):
        return []
    if not isinstance(current, dict):
        return [f"{where}: the operation is gone"]
    problems: list[str] = []
    if not _same_operation_id(base.get("operationId"), current.get("operationId"), methods):
        problems.append(
            f"{where}: operationId {base.get('operationId')!r} became {current.get('operationId')!r}"
        )
    problems.extend(
        _security_problems(
            base.get("security", root_security),
            current.get("security", root_security),
            f"{where}/security",
        )
    )
    problems.extend(_parameter_problems(base.get("parameters"), current.get("parameters"), f"{where}/parameters"))
    if "requestBody" in base:
        problems.extend(_request_body_problems(base["requestBody"], current.get("requestBody"), f"{where}/requestBody"))
    problems.extend(
        _response_problems(base.get("responses"), current.get("responses"), f"{where}/responses")
    )
    return problems


def _reachable_refs(schema: object, schemas: dict, found: set[str] | None = None) -> set[str]:
    """Every component schema a node reaches, following refs transitively."""
    names = set() if found is None else found
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[-1]
            if name not in names:
                names.add(name)
                _reachable_refs(schemas.get(name, {}), schemas, names)
        for value in schema.values():
            _reachable_refs(value, schemas, names)
    elif isinstance(schema, list):
        for value in schema:
            _reachable_refs(value, schemas, names)
    return names


def component_sides(schema: dict) -> dict[str, str]:
    """Whether each component schema is reached from a request, a response, or both.

    A schema reached from a request gets the stricter request rules, because a client cannot
    send a field it has never heard of.
    """
    schemas = (schema.get("components") or {}).get("schemas") or {}
    request_refs: set[str] = set()
    response_refs: set[str] = set()
    for path_item in (schema.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            for carrier in ((operation.get("requestBody") or {}).get("content") or {}).values():
                _reachable_refs((carrier or {}).get("schema", {}), schemas, request_refs)
            for parameter in operation.get("parameters") or ():
                if not isinstance(parameter, dict):
                    continue
                _reachable_refs(parameter.get("schema", {}), schemas, request_refs)
                for carrier in (parameter.get("content") or {}).values():
                    _reachable_refs((carrier or {}).get("schema", {}), schemas, request_refs)
            for response in (operation.get("responses") or {}).values():
                if not isinstance(response, dict):
                    continue
                for carrier in (response.get("content") or {}).values():
                    _reachable_refs((carrier or {}).get("schema", {}), schemas, response_refs)
                for header in (response.get("headers") or {}).values():
                    _reachable_refs((header or {}).get("schema", {}), schemas, response_refs)
    return {
        name: REQUEST if name in request_refs else RESPONSE
        for name in schemas
    }


def _component_problems(base: dict, current: dict) -> list[str]:
    problems: list[str] = []
    base_components = base.get("components") or {}
    current_components = current.get("components") or {}
    base_schemas = base_components.get("schemas") or {}
    current_schemas = current_components.get("schemas") or {}
    sides = component_sides(base)
    for name, base_schema in base_schemas.items():
        if name not in current_schemas:
            problems.append(f"components.schemas.{name}: the schema is gone")
            continue
        problems.extend(
            _schema_problems(
                base_schema, current_schemas[name], f"components.schemas.{name}", sides[name],
            )
        )
    for name, base_scheme in (base_components.get("securitySchemes") or {}).items():
        found = (current_components.get("securitySchemes") or {}).get(name)
        if not isinstance(found, dict):
            problems.append(f"components.securitySchemes.{name}: the scheme is gone")
            continue
        for field in ("type", "scheme", "in", "name", "bearerFormat", "openIdConnectUrl", "flows"):
            if field in base_scheme and _norm(base_scheme[field]) != _norm(found.get(field)):
                problems.append(f"components.securitySchemes.{name}: {field} changed")
    return problems


def compatibility_problems(base: dict, current: dict) -> list[str]:
    """Every place where ``current`` no longer offers what ``base`` promised."""
    problems: list[str] = []
    current_paths = current.get("paths") or {}
    for path, base_item in (base.get("paths") or {}).items():
        if path not in current_paths:
            problems.append(f"paths{path}: the path is gone")
            continue
        current_item = current_paths[path]
        if not isinstance(base_item, dict) or not isinstance(current_item, dict):
            continue
        for method, base_operation in base_item.items():
            if method not in HTTP_METHODS:
                continue
            if method not in current_item:
                problems.append(f"paths{path}: the {method.upper()} operation is gone")
                continue
            answered = {
                name for name in (*base_item, *current_item) if name in HTTP_METHODS
            }
            problems.extend(
                _operation_problems(
                    base_operation, current_item[method],
                    f"{method.upper()} {path}", base.get("security"), answered,
                )
            )
    problems.extend(_component_problems(base, current))
    return problems


def test_the_snapshot_is_the_sorted_baseline() -> None:
    raw = FIXTURE.read_text(encoding="utf-8")
    schema = json.loads(raw)
    assert raw == json.dumps(schema, **DUMP) + "\n", "the snapshot must stay a sorted create_app().openapi()"
    assert schema["openapi"] == "3.1.0"
    assert schema["info"]["title"] == "Biflok"
    for path in ("/healthz", "/v1/info", "/v1/converse", "/v1/bridge/status"):
        assert path in schema["paths"], f"the frozen baseline lost {path}"


def test_the_current_schema_is_still_compatible() -> None:
    problems = compatibility_problems(load_fixture(), generated_schema())
    assert problems == [], "the public OpenAPI contract is no longer additive:\n" + "\n".join(problems)


def test_the_public_title_is_biflok() -> None:
    assert generated_schema()["info"]["title"] == "Biflok"


def test_the_snapshot_needs_no_lifespan_database_or_network() -> None:
    calls: list[object] = []

    def refuse(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("the OpenAPI snapshot must not reach a database or the network")

    missing_console = ROOT / "fixtures" / "openapi" / "no-console-here"
    with (
        patch.dict(os.environ, {"BIFLOK_WEB_ROOT": str(missing_console)}),
        patch.object(socket.socket, "connect", refuse),
        patch.object(socket, "create_connection", refuse),
        patch.object(socket, "getaddrinfo", refuse),
        patch("biflok.api.create_async_engine", refuse),
    ):
        app = create_app()
        schema = app.openapi()

    assert calls == []
    # The lifespan never ran, so no settings, engine or bridge cache were installed.
    assert not hasattr(app.state, "settings")
    assert not hasattr(app.state, "db")
    assert "/v1/converse" in schema["paths"]


def test_reformatting_the_document_does_not_change_the_comparison() -> None:
    baseline = load_fixture()
    reformatted = json.loads(json.dumps(baseline, indent=0, ensure_ascii=True, sort_keys=False))

    def reorder(node: object) -> object:
        if isinstance(node, dict):
            return {key: reorder(value) for key, value in reversed(list(node.items()))}
        if isinstance(node, list):
            return [reorder(value) for value in node]
        return node

    assert compatibility_problems(baseline, reorder(reformatted)) == []


def test_a_data_field_named_like_display_metadata_is_still_compared() -> None:
    baseline = load_fixture()
    worst = deepcopy(baseline)
    # ``ChangePersonSchedule`` really has a field called ``title``; stripping display metadata
    # must not swallow it.
    worst["components"]["schemas"]["ChangePersonSchedule"]["properties"]["title"]["type"] = "integer"
    assert compatibility_problems(baseline, worst)


# --- the documented breaks ---------------------------------------------------------------


def removing_a_path(schema: dict) -> None:
    del schema["paths"]["/v1/info"]


def removing_an_operation(schema: dict) -> None:
    del schema["paths"]["/v1/info"]["get"]


def renaming_a_response_field(schema: dict) -> None:
    reply = schema["components"]["schemas"]["Reply"]
    reply["properties"]["text_value"] = reply["properties"].pop("text")
    reply["required"] = ["text_value" if name == "text" else name for name in reply["required"]]


def changing_a_type(schema: dict) -> None:
    schema["components"]["schemas"]["Reply"]["properties"]["text"]["type"] = "integer"


def adding_a_required_request_field(schema: dict) -> None:
    turn = schema["components"]["schemas"]["Turn"]
    turn["properties"]["shout"] = {"title": "Shout", "type": "boolean"}
    turn["required"] = [*(turn.get("required") or ()), "shout"]


def adding_an_optional_request_field(schema: dict) -> None:
    turn = schema["components"]["schemas"]["Turn"]
    turn["properties"]["whisper"] = {"title": "Whisper", "type": "boolean"}


def adding_a_versioned_request_field(schema: dict) -> None:
    turn = schema["components"]["schemas"]["Turn"]
    turn["properties"]["whisper"] = {"title": "Whisper", "type": "boolean", VERSIONED: True}


def adding_a_required_response_field(schema: dict) -> None:
    reply = schema["components"]["schemas"]["Reply"]
    reply["properties"]["note"] = {"title": "Note", "type": "string"}
    reply["required"] = [*reply["required"], "note"]


def removing_a_security_requirement(schema: dict) -> None:
    del schema["paths"]["/v1/converse"]["post"]["security"]


def adding_a_security_scheme_to_an_existing_requirement(schema: dict) -> None:
    schema["paths"]["/v1/info"]["get"]["security"] = [{"HTTPBearer": [], "SessionCookie": []}]


def rewording_display_metadata(schema: dict) -> None:
    schema["info"]["description"] = "A different sentence."
    schema["paths"]["/v1/info"]["get"]["summary"] = "Something else"
    schema["paths"]["/v1/info"]["get"]["description"] = "Reworded."
    schema["components"]["schemas"]["Reply"]["title"] = "Answer"
    schema["components"]["schemas"]["Reply"]["properties"]["text"]["title"] = "The words"


def adding_a_path(schema: dict) -> None:
    schema["paths"]["/v1/branding"] = {
        "get": {"operationId": "branding_v1_branding_get", "responses": {"200": {"description": "ok"}}},
    }


def adding_an_optional_response_field(schema: dict) -> None:
    reply = schema["components"]["schemas"]["Reply"]
    reply["properties"]["note"] = {"title": "Note", "type": "string"}


def adding_a_schema(schema: dict) -> None:
    schema["components"]["schemas"]["Branding"] = {
        "properties": {"name": {"type": "string"}}, "required": ["name"], "type": "object",
    }


def removing_a_response_media_type(schema: dict) -> None:
    schema["paths"]["/v1/converse"]["post"]["responses"]["200"]["content"].pop("application/json")


def removing_a_path_parameter(schema: dict) -> None:
    schema["paths"]["/admin/api/accounts/{username}"]["put"].pop("parameters")


def renaming_an_operation_id(schema: dict) -> None:
    schema["paths"]["/v1/info"]["get"]["operationId"] = "info_v2_info_get"


def renaming_a_multi_method_operation_id_to_an_unserved_method(schema: dict) -> None:
    for operation in schema["paths"]["/assets/animal-sounds/{slug}.mp3"].values():
        operation["operationId"] = operation["operationId"][:-4] + "_post"


def flipping_a_multi_method_operation_id(schema: dict) -> None:
    for operation in schema["paths"]["/assets/animal-sounds/{slug}.mp3"].values():
        identifier = operation["operationId"]
        operation["operationId"] = identifier[:-4] + ("_head" if identifier.endswith("_get") else "_get")


def removing_an_enum_value(schema: dict) -> None:
    schema["components"]["schemas"]["AccountChange"]["properties"]["kind"]["anyOf"][0]["enum"].remove("imap")


def renaming_a_one_of_branch(schema: dict) -> None:
    definition = schema["components"]["schemas"]["ToolSource"]["properties"]["definition"]
    definition["oneOf"][0]["$ref"] = "#/components/schemas/OpenApiDefinitionV2"


def narrowing_a_free_form_map(schema: dict) -> None:
    schema["components"]["schemas"]["ConversationUpdate"]["properties"]["ambient_areas"][
        "additionalProperties"
    ] = {"type": "string"}


BREAKING_MUTATIONS = [
    ("removing a path", removing_a_path, "/v1/info: the path is gone"),
    ("removing an operation", removing_an_operation, "the GET operation is gone"),
    ("renaming a field", renaming_a_response_field, "Reply.text: the field is gone"),
    ("changing a type", changing_a_type, "Reply.text: type ('string',) became ('integer',)"),
    ("adding a required request field", adding_a_required_request_field, "required request field(s) added"),
    ("adding an optional request field", adding_an_optional_request_field, "a request field was added"),
    ("adding a required response field", adding_a_required_response_field, "a new field must be optional"),
    (
        "removing a security requirement",
        removing_a_security_requirement,
        'POST /v1/converse/security: security requirement {"HTTPBearer":[]} is gone',
    ),
    (
        "adding a scheme to an existing requirement",
        adding_a_security_scheme_to_an_existing_requirement,
        "security requirement",
    ),
    ("removing a response media type", removing_a_response_media_type, "media type application/json is gone"),
    ("removing a path parameter", removing_a_path_parameter, "parameter ('username', 'path') is gone"),
    ("renaming an operation id", renaming_an_operation_id, "operationId 'info_v1_info_get' became"),
    (
        "renaming a multi-method operation id to a method it does not serve",
        renaming_a_multi_method_operation_id_to_an_unserved_method,
        "operationId",
    ),
    ("removing an enum value", removing_an_enum_value, "the variant {\"enum\""),
    ("renaming a oneOf branch", renaming_a_one_of_branch, "the variant {\"$ref\":"),
    ("narrowing a free-form map", narrowing_a_free_form_map, "additionalProperties"),
]

ADDITIVE_MUTATIONS = [
    ("adding a path", adding_a_path),
    ("adding an optional response field", adding_an_optional_response_field),
    ("adding a versioned request field", adding_a_versioned_request_field),
    ("adding a schema", adding_a_schema),
    ("rewording display metadata", rewording_display_metadata),
]

# Not additive, but stable: the same route may name itself `_get` or `_head` depending only on
# the process it was generated in.
STABLE_MUTATIONS = [
    ("flipping a multi-method operation id", flipping_a_multi_method_operation_id),
]


# The four breaks SOL-8 names explicitly. They are proved twice: against the stored snapshot and
# against the document the app generates right now.
REQUIRED_PROOF_NAMES = (
    "removing a path",
    "renaming a field",
    "changing a type",
    "adding a required request field",
)
REQUIRED_PROOFS = [case for case in BREAKING_MUTATIONS if case[0] in REQUIRED_PROOF_NAMES]


@pytest.mark.parametrize(
    ("name", "mutation", "expected"),
    BREAKING_MUTATIONS,
    ids=[name for name, _, _ in BREAKING_MUTATIONS],
)
def test_a_breaking_change_fails_the_comparison(name: str, mutation, expected: str) -> None:
    baseline = load_fixture()
    mutated = deepcopy(baseline)
    mutation(mutated)
    problems = compatibility_problems(baseline, mutated)
    assert problems, f"{name} was not detected"
    assert any(expected in problem for problem in problems), f"{name}: expected {expected!r} in {problems}"


@pytest.mark.parametrize(
    ("name", "mutation"),
    ADDITIVE_MUTATIONS,
    ids=[name for name, _ in ADDITIVE_MUTATIONS],
)
def test_an_additive_change_passes_the_comparison(name: str, mutation) -> None:
    baseline = load_fixture()
    mutated = deepcopy(baseline)
    mutation(mutated)
    problems = compatibility_problems(baseline, mutated)
    assert problems == [], f"{name} was rejected:\n" + "\n".join(problems)


@pytest.mark.parametrize(
    ("name", "mutation"),
    STABLE_MUTATIONS,
    ids=[name for name, _ in STABLE_MUTATIONS],
)
def test_a_generated_method_token_may_move(name: str, mutation) -> None:
    baseline = load_fixture()
    mutated = deepcopy(baseline)
    mutation(mutated)
    assert mutated["paths"]["/assets/animal-sounds/{slug}.mp3"]["get"]["operationId"] != (
        baseline["paths"]["/assets/animal-sounds/{slug}.mp3"]["get"]["operationId"]
    ), "the mutation has to actually change the token"
    problems = compatibility_problems(baseline, mutated)
    assert problems == [], f"{name} was rejected:\n" + "\n".join(problems)


@pytest.mark.parametrize(
    ("name", "mutation", "expected"),
    REQUIRED_PROOFS,
    ids=[name.replace(" ", "-") for name, _, _ in REQUIRED_PROOFS],
)
def test_the_four_required_breaks_are_proved_against_the_live_document(
    name: str, mutation, expected: str,
) -> None:
    """The same four breaks, applied to the live document rather than to the stored snapshot."""
    live = generated_schema()
    mutated = deepcopy(live)
    mutation(mutated)
    problems = compatibility_problems(live, mutated)
    assert any(expected in problem for problem in problems), f"{name}: expected {expected!r} in {problems}"
