"""The one shape a colony plan may arrive in, and the parser that holds a model to it (SOL-12).

A planning call hands back text, and none of that text is trusted. This module reads it as a
single bounded standard JSON document, refuses everything a forgiving JSON reader would let
past — repeated keys, ``NaN``, a Markdown fence, trailing prose, a document deep enough to be
junk — and only then lets Pydantic build a :class:`PlanSpec`. A plan that parses is still only a
proposal: it names no database row, carries no permission and grants no action. SW-C04's graph
validator, SOL-11's installation and SOL-14's revalidation decide what may happen to it next,
and server-side validation stays authoritative whatever a provider claims to have enforced.

Nothing here calls a model, opens a connection, reads configuration, writes a mission or logs
the output it refused. :func:`parse_plan` reads what the server was handed and
:func:`planner_response_format` describes the shape a provider is asked for; neither is a
provider client.

Every model is ``extra="forbid"`` and every field is required, so a strict JSON-schema consumer
sees a closed object with no optional or defaulted field to guess at. The scalars are strict for
the same reason: ``true`` is not ``1``, ``"1"`` is not ``1`` and ``1.0`` is not ``1``. The set of
fields is exactly what a proposal needs, so a planner cannot set an assignment's identifier,
owner, trust, tools, deadline, endpoint, credentials, priority, retries, database link, delivery
or action arguments: a plan that tries carries a field this schema does not have, and
``extra="forbid"`` refuses it.

Two generic codes cover every refusal — ``plan_too_large`` and ``invalid_plan_schema`` — because
an error that quotes the offending value would put untrusted model output into a log or a
response. ``schema_version`` is the only version this server reads.
"""

from __future__ import annotations

import json
import math
from typing import Annotated, Any, Final, Literal, NoReturn

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    field_validator,
)

from .budget import BudgetAmounts
from .schema import AssignmentRole

__all__ = [
    "CAPABILITY_PATTERN",
    "INVALID_PLAN_SCHEMA",
    "MAX_ASSIGNMENTS",
    "MAX_DOCUMENT_DEPTH",
    "MAX_MODEL_CALLS",
    "MAX_NEEDS",
    "MAX_OBJECTIVE_CHARS",
    "MAX_OUTPUT_TOKENS",
    "MAX_PLAN_BYTES",
    "MAX_TOOL_CALLS",
    "PLAN_KEY_PATTERN",
    "PLAN_TOO_LARGE",
    "RESPONSE_FORMAT_NAME",
    "AssignmentSpec",
    "PlanCapability",
    "PlanDemand",
    "PlanErrorCode",
    "PlanKey",
    "PlanSchemaError",
    "PlanSpec",
    "parse_plan",
    "planner_response_format",
]

# --- Limits (SOL-12) ------------------------------------------------------------
# One plan document, measured in UTF-8 bytes including whitespace, before anything parses it.
MAX_PLAN_BYTES: Final = 16_384
# A candidate names between one and eight assignments, each with at most three prerequisites.
MAX_ASSIGNMENTS: Final = 8
MAX_NEEDS: Final = 3
# An objective is prose a human reads in a mission view, so it is bounded like ``text[1000]``.
MAX_OBJECTIVE_CHARS: Final = 1_000
# Per-node ceilings, across all of that node's retries. Zero is legal in every dimension.
MAX_MODEL_CALLS: Final = 12
MAX_TOOL_CALLS: Final = 16
MAX_OUTPUT_TOKENS: Final = 2_048
# A plan's own shape nests four containers: the plan, ``assignments``, one assignment and either
# its ``budget`` object or its ``needs`` list. Eight leaves room for a field a later version adds
# while still refusing a document padded with brackets.
MAX_DOCUMENT_DEPTH: Final = 8

PLAN_KEY_PATTERN: Final = r"^[a-z][a-z0-9_-]{0,63}$"
CAPABILITY_PATTERN: Final = r"^[a-z][a-z0-9_.-]{0,63}$"
RESPONSE_FORMAT_NAME: Final = "biflok_colony_plan_v1"

# --- Refusals -------------------------------------------------------------------
PLAN_TOO_LARGE: Final = "plan_too_large"
INVALID_PLAN_SCHEMA: Final = "invalid_plan_schema"

PlanErrorCode = Literal["plan_too_large", "invalid_plan_schema"]

# Fixed sentences, one per code. Neither interpolates the output or any value from it.
_MESSAGES: Final[dict[str, str]] = {
    PLAN_TOO_LARGE: f"{PLAN_TOO_LARGE}: the planner output must be at most {MAX_PLAN_BYTES} UTF-8 bytes",
    INVALID_PLAN_SCHEMA: f"{INVALID_PLAN_SCHEMA}: the planner output is not a valid plan for schema version 1",
}


class PlanSchemaError(ValueError):
    """Planner output this server will not read, named by one of two generic codes.

    ``code`` is ``plan_too_large`` or ``invalid_plan_schema`` and nothing else. The message is a
    fixed sentence for that code, so neither the text the model produced nor any value from it
    can reach a log or a response through this exception.
    """

    def __init__(self, code: PlanErrorCode) -> None:
        self.code: PlanErrorCode = code
        super().__init__(_MESSAGES[code])


# --- Closed scalars -------------------------------------------------------------
# Keys and capability ids are ASCII by construction: Python's ``[a-z0-9_-]`` matches those code
# points only, so a lookalike letter outside ASCII does not pass. The explicit ``max_length``
# restates the pattern's own bound so a consumer reading only the emitted schema has both.
PlanKey = Annotated[str, StringConstraints(pattern=PLAN_KEY_PATTERN, max_length=64)]
PlanCapability = Annotated[str, StringConstraints(pattern=CAPABILITY_PATTERN, max_length=64)]
# Trimmed, then one to a thousand characters. NUL is refused separately below.
ObjectiveText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_OBJECTIVE_CHARS)
]
ModelCallCount = Annotated[int, Field(strict=True, ge=0, le=MAX_MODEL_CALLS)]
ToolCallCount = Annotated[int, Field(strict=True, ge=0, le=MAX_TOOL_CALLS)]
OutputTokenCount = Annotated[int, Field(strict=True, ge=0, le=MAX_OUTPUT_TOKENS)]


# --- The plan -------------------------------------------------------------------


class PlanDemand(BaseModel):
    """What one assignment proposes to spend: three non-negative counts with per-node caps.

    A count is what the assignment may use over its lifetime, retries included, never a running
    total and never a grant. ``True``, ``1.0`` and ``"1"`` are not counts, and a count is not
    negative, so a node that asks for nothing says ``0`` in that dimension — all three zero is a
    deterministic step that needs no model and no tool.

    :meth:`to_amounts` is the conversion to the existing budget arithmetic, and it belongs to a
    node that has already parsed and validated rather than to the parser itself.
    """

    model_config = ConfigDict(extra="forbid")

    model_calls: ModelCallCount
    tool_calls: ToolCallCount
    output_tokens: OutputTokenCount

    def to_amounts(self) -> BudgetAmounts:
        """The same three counts as the budget module's value, for a plan already accepted."""
        return BudgetAmounts(
            model_calls=self.model_calls,
            tool_calls=self.tool_calls,
            output_tokens=self.output_tokens,
        )


class AssignmentSpec(BaseModel):
    """One proposed unit of work, as the planner described it and nothing more.

    A key is a candidate-local label, not a database identifier: the server mints assignment ids
    and dependency references itself after validation (SOL-12), so no field here can name a row.
    ``needs`` lists the keys of prerequisites and is left unreferenced on purpose — whether a
    key repeats, is unknown or names its own node is the graph validator's decision, and SW-C04
    reports those as ``duplicate_dependency``, ``unknown_dependency`` and ``self_dependency``.
    ``role`` is the existing colony role, so a plan cannot invent a sixth one.
    """

    model_config = ConfigDict(extra="forbid")

    key: PlanKey
    role: AssignmentRole
    capability: PlanCapability
    objective: ObjectiveText
    needs: Annotated[list[PlanKey], Field(max_length=MAX_NEEDS)]
    required: StrictBool
    budget: PlanDemand

    @field_validator("objective")
    @classmethod
    def _no_nul(cls, value: str) -> str:
        """Refuse a NUL in the objective, which is the one character the bound does not cover."""
        if "\x00" in value:
            raise ValueError("objective must not contain NUL")
        value.encode("utf-8")
        return value


class PlanSpec(BaseModel):
    """One candidate plan: the version it is written against and its ordered assignments.

    Version one is the only version, an integer rather than a string or a float, and the
    assignment list is one to eight entries. Order is preserved exactly as the planner wrote it,
    because the validator uses candidate order to break ties between nodes that are ready at the
    same moment.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    assignments: Annotated[list[AssignmentSpec], Field(min_length=1, max_length=MAX_ASSIGNMENTS)]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _strict_version(cls, value: object) -> object:
        """Hold the version to an integer: ``Literal[1]`` alone would read ``True`` and ``1.0``."""
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("schema_version must be an integer")
        return value


def planner_response_format() -> dict[str, Any]:
    """The structured-output request that asks a provider for this plan, built from the models.

    Derived from :meth:`PlanSpec.model_json_schema` rather than written by hand, so the shape a
    provider is asked for and the shape the server accepts cannot drift apart. A fresh document
    is built per call, so a caller that edits its copy cannot change the next request.
    """
    schema = PlanSpec.model_json_schema()
    schema.pop("description", None)
    for definition in schema.get("$defs", {}).values():
        definition.pop("description", None)
    return {
        "type": "json_schema",
        "json_schema": {
            "name": RESPONSE_FORMAT_NAME,
            "strict": True,
            "schema": schema,
        },
    }


# --- Reading one document -------------------------------------------------------


class _PlanDocumentError(ValueError):
    """Internal: the text is not one acceptable JSON document. Never escapes this module."""


def _closed_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build an object, refusing a name it has already seen at this depth.

    ``json`` keeps the last of two equal keys and says nothing, which would let a document mean
    two things depending on who read it. This hook sees every object the parser builds, so the
    refusal holds at any depth rather than only at the root.
    """
    seen: set[str] = set()
    for name, _ in pairs:
        if name in seen:
            raise _PlanDocumentError()
        seen.add(name)
    return dict(pairs)


def _reject_constant(_: str) -> NoReturn:
    """Refuse ``NaN``, ``Infinity`` and ``-Infinity``, which JSON has no value for."""
    raise _PlanDocumentError()


def _finite_float(token: str) -> float:
    """Read a JSON number, refusing one whose value is not finite (``1e999`` overflows to inf)."""
    value = float(token)
    if not math.isfinite(value):
        raise _PlanDocumentError()
    return value


def _too_deep(document: object) -> bool:
    """Whether any container nests deeper than a plan ever does, walked without recursion."""
    stack: list[tuple[object, int]] = [(document, 1)]
    while stack:
        node, depth = stack.pop()
        if not isinstance(node, (dict, list)):
            continue
        if depth > MAX_DOCUMENT_DEPTH:
            return True
        children = node.values() if isinstance(node, dict) else node
        stack.extend((child, depth + 1) for child in children)
    return False


def _read(payload: bytes) -> dict[str, Any]:
    """The document's root object, or ``_PlanDocumentError`` if the bytes are not one.

    Parser failures, recursion and every refusal above arrive as the one internal error, so the
    caller decides the public code in one place and no parser detail survives this function.
    """
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_closed_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError):
        raise _PlanDocumentError() from None
    if not isinstance(document, dict) or _too_deep(document):
        raise _PlanDocumentError()
    return document


def _payload(raw: object) -> bytes:
    """The output as UTF-8 bytes, refused before Pydantic or a parser touches it.

    A string over the character limit is necessarily over the byte limit. Strings within the
    character limit still need the exact UTF-8 count, and encoding can reject a lone surrogate.
    """
    if not isinstance(raw, str):
        raise PlanSchemaError(INVALID_PLAN_SCHEMA)
    if len(raw) > MAX_PLAN_BYTES:
        raise PlanSchemaError(PLAN_TOO_LARGE)
    payload: bytes | None
    try:
        payload = raw.encode("utf-8")
    except UnicodeEncodeError:
        payload = None
    if payload is None:
        raise PlanSchemaError(INVALID_PLAN_SCHEMA)
    if len(payload) > MAX_PLAN_BYTES:
        raise PlanSchemaError(PLAN_TOO_LARGE)
    return payload


def parse_plan(raw: str) -> PlanSpec:
    """Read one candidate plan, or refuse it with the one of two codes that applies.

    The output is treated as hostile from the first byte: it must be one standard JSON document
    of at most :data:`MAX_PLAN_BYTES` UTF-8 bytes, with no repeated key, no non-finite number, no
    pad of brackets and no field these models do not declare. Every failure — too large, not a
    string, not UTF-8, not JSON, too deep, not Pydantic's idea of a plan — leaves as
    :class:`PlanSchemaError`; the raw text and the values in it are never part of the message and
    never attached as a cause.

    Parsing says the plan is well formed, not that it is allowed. Capability permission, edges,
    depth, fan-out and the mission budget are SW-C04's and SOL-11's decisions, taken against
    trusted context this function does not have.
    """
    payload = _payload(raw)
    document: dict[str, Any] | None
    try:
        document = _read(payload)
    except _PlanDocumentError:
        document = None
    if document is None:
        raise PlanSchemaError(INVALID_PLAN_SCHEMA)
    plan: PlanSpec | None
    try:
        plan = PlanSpec.model_validate(document)
    except (ValidationError, RecursionError):
        plan = None
    if plan is None:
        raise PlanSchemaError(INVALID_PLAN_SCHEMA)
    return plan
