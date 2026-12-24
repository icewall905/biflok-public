"""What a planner may send this server, and what happens to everything else (SOL-12, SW-C05).

Every document here is synthetic: fixture keys, fixture objectives, fixture capability ids and
counts of a dozen units. Nothing calls a provider, opens a socket, reads configuration or offers
a database, so no case here skips and none needs one.

The cases follow the contract of the spec: one standard JSON document of at most 16,384 UTF-8
bytes, closed objects at every level, strict scalars, repeated keys and non-finite numbers
refused, and the two generic error codes. Where a refusal could plausibly belong to SW-C04's
graph validator rather than to this parser — a repeated assignment key, a repeated, unknown or
self-referencing prerequisite — the test asserts that parsing *accepts* the plan, because the
validator's ``duplicate_assignment``, ``duplicate_dependency``, ``unknown_dependency`` and
``self_dependency`` reasons need a document that got this far.
"""

from __future__ import annotations

import copy
import json
from typing import Any, get_args

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from biflok.colony import budget as budget_module
from biflok.colony import planner_schema
from biflok.colony.planner_schema import (
    CAPABILITY_PATTERN,
    INVALID_PLAN_SCHEMA,
    MAX_ASSIGNMENTS,
    MAX_DOCUMENT_DEPTH,
    MAX_MODEL_CALLS,
    MAX_NEEDS,
    MAX_OBJECTIVE_CHARS,
    MAX_OUTPUT_TOKENS,
    MAX_PLAN_BYTES,
    MAX_TOOL_CALLS,
    PLAN_KEY_PATTERN,
    PLAN_TOO_LARGE,
    RESPONSE_FORMAT_NAME,
    AssignmentSpec,
    PlanDemand,
    PlanSchemaError,
    PlanSpec,
    parse_plan,
    planner_response_format,
)
from biflok.colony.schema import AssignmentRole

# A value that occurs nowhere in this file's fixtures, so finding it in an error message would
# mean the offending text leaked into it.
SENTINEL = "SENTINEL-a71f-do-not-echo"

# The spec's own example plan, with synthetic ids.
OBJECTIVE = "Look up the requested fixture facts."
BUDGET = {"model_calls": 1, "tool_calls": 1, "output_tokens": 240}

# Fields a planner must not be able to set, one per decision the spec keeps out of its hands:
# identifiers, owner, trust, tools, deadlines, endpoint, credentials, priority, retries, database
# links, delivery, action arguments and the server's own plan bookkeeping.
FORBIDDEN_ASSIGNMENT_FIELDS = [
    "assignment_id",
    "id",
    "uuid",
    "owner",
    "owner_id",
    "person_id",
    "initiator_trust",
    "trust",
    "tools",
    "tool",
    "allowed_tools",
    "deadline_at",
    "deadline",
    "expires_at",
    "endpoint",
    "url",
    "credentials",
    "credential",
    "api_key",
    "priority",
    "retries",
    "max_retries",
    "attempts",
    "db",
    "database_link",
    "connection",
    "delivery",
    "channel",
    "action",
    "action_args",
    "arguments",
    "function",
    "model",
    "persona_id",
    "scope",
    "status",
    "depends_on",
    "order",
]

FORBIDDEN_PLAN_FIELDS = [
    "mission_id",
    "plan_version",
    "id",
    "owner",
    "created_at",
    "mode",
    "budget",
    "capabilities",
    "trust",
    "assignments_by_key",
]


def assignment(**overrides: Any) -> dict[str, Any]:
    """One minimal assignment, with the named fields replaced."""
    base: dict[str, Any] = {
        "key": "find-fixture-facts",
        "role": "scout",
        "capability": "fixture-research",
        "objective": OBJECTIVE,
        "needs": [],
        "required": True,
        "budget": dict(BUDGET),
    }
    return {**base, **overrides}


def plan(**overrides: Any) -> dict[str, Any]:
    """One minimal version-1 plan, with the named fields replaced."""
    base: dict[str, Any] = {"schema_version": 1, "assignments": [assignment()]}
    return {**base, **overrides}


def text(document: dict[str, Any]) -> str:
    """The document as the one JSON text a planner would hand back."""
    return json.dumps(document)


def padded(document: dict[str, Any] | str, size: int) -> str:
    """The document grown to exactly ``size`` UTF-8 bytes with trailing JSON whitespace."""
    body = document if isinstance(document, str) else json.dumps(document)
    missing = size - len(body.encode("utf-8"))
    assert missing >= 0, "the body is already over the requested size"
    return body + " " * missing


def multibyte_text(count: int) -> str:
    """A plan whose objective carries ``count`` two-byte characters, left unescaped."""
    document = plan(assignments=[assignment(objective="é" * count)])
    return json.dumps(document, ensure_ascii=False)


def refusal(raw: object) -> PlanSchemaError:
    """The refusal of one input, or a failure that says which input got through."""
    with pytest.raises(PlanSchemaError) as caught:
        parse_plan(raw)  # type: ignore[arg-type]
    return caught.value


def accepted(raw: str) -> PlanSpec:
    """The plan one accepted input parses to."""
    return parse_plan(raw)


# --- The accepted shape ---------------------------------------------------------


class TestAcceptedShape:
    """The shape the spec shows parses into the models the rest of the colony reads."""

    def test_the_spec_example_is_a_plan(self):
        parsed = accepted(text(plan()))
        assert isinstance(parsed, PlanSpec)
        assert parsed.schema_version == 1
        assert len(parsed.assignments) == 1
        one = parsed.assignments[0]
        assert isinstance(one, AssignmentSpec)
        assert one.key == "find-fixture-facts"
        assert one.role == "scout"
        assert one.capability == "fixture-research"
        assert one.objective == OBJECTIVE
        assert one.needs == []
        assert one.required is True
        assert isinstance(one.budget, PlanDemand)
        assert one.budget.model_calls == 1
        assert one.budget.tool_calls == 1
        assert one.budget.output_tokens == 240

    def test_the_role_is_the_existing_colony_enum(self):
        assert planner_schema.AssignmentRole is AssignmentRole
        emitted = PlanSpec.model_json_schema()["$defs"]["AssignmentSpec"]["properties"]["role"]
        assert set(emitted["enum"]) == set(get_args(AssignmentRole))
        assert emitted["enum"] == list(get_args(AssignmentRole))

    def test_every_role_of_the_enum_is_accepted(self):
        for role in get_args(AssignmentRole):
            assert accepted(text(plan(assignments=[assignment(role=role)]))).assignments[0].role == role

    def test_the_candidate_assignment_order_is_preserved(self):
        keys = ["root", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth"]
        parsed = accepted(text(plan(assignments=[assignment(key=key) for key in keys])))
        assert [one.key for one in parsed.assignments] == keys

    def test_an_assignment_order_the_planner_reversed_stays_reversed(self):
        keys = ["zulu", "yankee", "x-ray", "whiskey"]
        parsed = accepted(text(plan(assignments=[assignment(key=key) for key in keys])))
        assert [one.key for one in parsed.assignments] == keys

    def test_the_minimal_shape_has_one_assignment_with_an_empty_needs_list(self):
        parsed = accepted(text(plan(assignments=[assignment(needs=[])])))
        assert parsed.assignments[0].needs == []

    def test_an_all_zero_budget_is_deterministic_work_and_is_accepted(self):
        zero = {"model_calls": 0, "tool_calls": 0, "output_tokens": 0}
        parsed = accepted(text(plan(assignments=[assignment(budget=zero)])))
        assert parsed.assignments[0].budget.to_amounts() == budget_module.BudgetAmounts()

    def test_an_optional_assignment_is_accepted(self):
        parsed = accepted(text(plan(assignments=[assignment(required=False)])))
        assert parsed.assignments[0].required is False

    def test_the_maximal_shape_inside_every_cap_is_accepted(self):
        # Sixty-four characters exactly: the index replaces the last padding character.
        long_key = "k" + "x" * 62
        long_capability = "c" + "y" * 63
        long_objective = "o" * MAX_OBJECTIVE_CHARS
        capped = {
            "model_calls": MAX_MODEL_CALLS,
            "tool_calls": MAX_TOOL_CALLS,
            "output_tokens": MAX_OUTPUT_TOKENS,
        }
        nodes = [
            assignment(
                key=f"{long_key}{index}",
                capability=long_capability,
                objective=long_objective,
                needs=[f"needs-{index}-a", f"needs-{index}-b", f"needs-{index}-c"],
                budget=capped,
            )
            for index in range(MAX_ASSIGNMENTS)
        ]
        raw = text(plan(assignments=nodes))
        assert len(raw.encode("utf-8")) <= MAX_PLAN_BYTES
        parsed = accepted(raw)
        assert len(parsed.assignments) == MAX_ASSIGNMENTS
        for index, one in enumerate(parsed.assignments):
            assert one.key == f"{long_key}{index}"
            assert len(one.key) == 64
            assert one.objective == long_objective
            assert one.capability == long_capability
            assert one.needs == [f"needs-{index}-a", f"needs-{index}-b", f"needs-{index}-c"]
            assert one.budget.to_amounts() == budget_module.BudgetAmounts(
                model_calls=MAX_MODEL_CALLS,
                tool_calls=MAX_TOOL_CALLS,
                output_tokens=MAX_OUTPUT_TOKENS,
            )

    def test_the_largest_key_and_capability_are_accepted_at_the_bound(self):
        parsed = accepted(
            text(plan(assignments=[assignment(key="a" * 64, capability="b" * 64)]))
        )
        assert parsed.assignments[0].key == "a" * 64
        assert parsed.assignments[0].capability == "b" * 64

    def test_the_shortest_key_and_capability_are_accepted(self):
        parsed = accepted(text(plan(assignments=[assignment(key="a", capability="b")])))
        assert (parsed.assignments[0].key, parsed.assignments[0].capability) == ("a", "b")

    def test_a_capability_may_use_the_separators_a_key_may_not(self):
        parsed = accepted(text(plan(assignments=[assignment(capability="fixture.research-v2")])))
        assert parsed.assignments[0].capability == "fixture.research-v2"

    @pytest.mark.parametrize("count", [0, 1, 2, MAX_NEEDS])
    def test_needs_accepts_up_to_the_cap(self, count: int):
        needs = [f"node-{index}" for index in range(count)]
        parsed = accepted(text(plan(assignments=[assignment(needs=needs)])))
        assert parsed.assignments[0].needs == needs

    def test_the_objective_is_trimmed(self):
        padded_objective = f"\n\t  {OBJECTIVE}  \r\n"
        parsed = accepted(text(plan(assignments=[assignment(objective=padded_objective)])))
        assert parsed.assignments[0].objective == OBJECTIVE

    def test_plain_whitespace_around_the_document_is_accepted(self):
        document = "\n\t " + text(plan()) + " \n"
        assert accepted(document).schema_version == 1

    def test_duplicate_assignment_keys_parse_because_the_validator_owns_them(self):
        both = [assignment(key="twice", needs=[]), assignment(key="twice", needs=[])]
        parsed = accepted(text(plan(assignments=both)))
        assert [one.key for one in parsed.assignments] == ["twice", "twice"]

    def test_a_repeated_prerequisite_parses_because_the_validator_owns_it(self):
        needs = ["root", "root"]
        parsed = accepted(text(plan(assignments=[assignment(needs=needs)])))
        assert parsed.assignments[0].needs == needs

    def test_a_self_reference_parses_because_the_validator_owns_it(self):
        parsed = accepted(text(plan(assignments=[assignment(key="self", needs=["self"])])))
        assert parsed.assignments[0].needs == ["self"]

    def test_an_unknown_prerequisite_parses_because_the_validator_owns_it(self):
        parsed = accepted(text(plan(assignments=[assignment(needs=["not-in-this-plan"])])))
        assert parsed.assignments[0].needs == ["not-in-this-plan"]

    def test_parsing_the_same_output_twice_gives_equal_plans(self):
        raw = text(plan())
        assert accepted(raw) == accepted(raw)

    def test_the_conversion_carries_the_three_counts(self):
        parsed = accepted(text(plan()))
        assert parsed.assignments[0].budget.to_amounts() == budget_module.BudgetAmounts(
            model_calls=1, tool_calls=1, output_tokens=240
        )

    def test_the_conversion_of_a_capped_budget_is_the_budget_value(self):
        demand = PlanDemand(
            model_calls=MAX_MODEL_CALLS, tool_calls=MAX_TOOL_CALLS, output_tokens=MAX_OUTPUT_TOKENS
        )
        assert demand.to_amounts() == budget_module.BudgetAmounts(
            model_calls=MAX_MODEL_CALLS, tool_calls=MAX_TOOL_CALLS, output_tokens=MAX_OUTPUT_TOKENS
        )


# --- The byte bound -------------------------------------------------------------


class TestByteBound:
    """One document, at most 16,384 UTF-8 bytes, counted before anything parses it."""

    def test_the_exact_byte_bound_is_accepted(self):
        body = text(plan())
        raw = padded(body, MAX_PLAN_BYTES)
        # The padding is JSON whitespace, which the bound counts: the document itself is smaller.
        assert len(body.encode("utf-8")) < MAX_PLAN_BYTES
        assert len(raw.encode("utf-8")) == MAX_PLAN_BYTES
        assert raw.rstrip() == body
        assert accepted(raw).schema_version == 1

    def test_one_byte_over_the_bound_is_refused(self):
        raw = padded(text(plan()), MAX_PLAN_BYTES + 1)
        assert len(raw.encode("utf-8")) == MAX_PLAN_BYTES + 1
        assert refusal(raw).code == PLAN_TOO_LARGE

    def test_a_multibyte_document_at_the_byte_bound_is_accepted(self):
        body = multibyte_text(400)
        assert len(body.encode("utf-8")) > len(body)
        raw = padded(body, MAX_PLAN_BYTES)
        assert len(raw) == MAX_PLAN_BYTES - 400
        assert len(raw.encode("utf-8")) == MAX_PLAN_BYTES
        assert accepted(raw).assignments[0].objective == "é" * 400

    def test_a_multibyte_document_inside_the_bound_in_characters_is_refused_in_bytes(self):
        body = multibyte_text(1)
        raw = body + " " * (MAX_PLAN_BYTES - len(body))
        # 16,384 characters and 16,385 bytes: the character count is exactly the bound and the
        # document is still over it, which is only true if the bound counts bytes.
        assert len(raw) == MAX_PLAN_BYTES
        assert len(raw.encode("utf-8")) == MAX_PLAN_BYTES + 1
        assert refusal(raw).code == PLAN_TOO_LARGE

    def test_a_far_oversized_output_is_refused_without_being_read(self):
        assert refusal("{" + " " * (MAX_PLAN_BYTES * 4)).code == PLAN_TOO_LARGE

    def test_size_is_decided_before_well_formedness(self):
        raw = padded("not json at all", MAX_PLAN_BYTES + 1)
        assert refusal(raw).code == PLAN_TOO_LARGE

    def test_a_document_inside_the_bound_that_is_not_json_is_refused_for_its_content(self):
        raw = padded("not json at all", MAX_PLAN_BYTES)
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    def test_an_output_that_does_not_encode_as_utf8_is_refused_generically(self):
        # A lone surrogate survives as a Python string and has no UTF-8 encoding, so a provider
        # that produced one must be refused rather than raise UnicodeEncodeError outwards.
        assert refusal('{"schema_version": 1, "assignments": "\ud800"}').code == INVALID_PLAN_SCHEMA

    def test_an_escaped_lone_surrogate_is_refused_generically(self):
        raw = text(plan(assignments=[assignment(objective="sentinel-objective")]))
        assert refusal(raw.replace("sentinel-objective", r"\ud800")).code == INVALID_PLAN_SCHEMA

    def test_a_non_string_output_is_refused_generically(self):
        assert refusal(None).code == INVALID_PLAN_SCHEMA
        assert refusal(b'{"schema_version": 1}').code == INVALID_PLAN_SCHEMA


# --- Refused documents ----------------------------------------------------------


class TestRefusedDocuments:
    """Text a JSON reader might forgive is not text this server accepts."""

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "{",
            '{"schema_version": 1,}',
            '{"schema_version": 1, "assignments": [}]',
            "{'schema_version': 1, 'assignments': []}",
            "\ufeff" + text(plan()),
            text(plan()) + " trailing text",
            text(plan()) + text(plan()),
            "```json\n" + text(plan()) + "\n```",
            "```\n" + text(plan()) + "\n```",
            "Here is the plan:\n" + text(plan()),
            "null",
            "true",
            '"plan"',
            "[]",
            "[1, 2, 3]",
            "{}",
        ],
        ids=repr,
    )
    def test_malformed_and_fenced_output_is_refused(self, raw: str):
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    def test_ansi_or_control_padding_around_the_document_is_refused(self):
        assert refusal("\x00" + text(plan())).code == INVALID_PLAN_SCHEMA

    # Each document below repeats one name with the value it already had, so the same document
    # without the second copy is the accepted example exactly. The repeated name is the only
    # fault, and a reader that silently kept the last copy would accept the document.
    @pytest.mark.parametrize(
        "raw",
        [
            text(plan())[:-1] + ', "schema_version": 1}',
            text(plan())[:-1] + ', "assignments": ' + json.dumps([assignment()]) + "}",
            text(plan()).replace(
                '"key": "find-fixture-facts"',
                '"key": "find-fixture-facts", "key": "find-fixture-facts"',
                1,
            ),
            text(plan()).replace('"model_calls": 1', '"model_calls": 1, "model_calls": 1', 1),
            text(plan()).replace('"tool_calls": 1', '"tool_calls": 1, "tool_calls": 1', 1),
            text(plan()).replace(
                '"output_tokens": 240',
                '"output_tokens": 240, "output_tokens": 240, "output_tokens": 240',
                1,
            ),
        ],
        ids=["root", "assignments", "assignment-key", "budget-model", "budget-tool", "budget-triple"],
    )
    def test_a_repeated_object_key_is_refused_at_any_depth(self, raw: str):
        # The document without its repetition is the example this file parses everywhere else.
        assert accepted(text(plan())).schema_version == 1
        assert raw != text(plan())
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    def test_a_repeated_key_in_an_unknown_nested_object_is_refused(self):
        raw = text(plan())[:-1] + ', "note": {"inner": {"deep": 1, "deep": 2}}}'
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize(
        "raw",
        [
            '{"schema_version": 1, "assignments": [{"budget": {"model_calls": NaN}}]}',
            '{"schema_version": 1, "assignments": [{"budget": {"model_calls": Infinity}}]}',
            '{"schema_version": 1, "assignments": [{"budget": {"model_calls": -Infinity}}]}',
            '{"schema_version": 1, "assignments": [{"budget": {"model_calls": 1e999}}]}',
            '{"schema_version": 1, "assignments": [{"objective": 1e400}]}',
        ],
        ids=["NaN", "Infinity", "-Infinity", "overflow-float", "objective-overflow"],
    )
    def test_a_nonstandard_numeric_value_is_refused(self, raw: str):
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("raw", ['{"schema_version": 01}', '{"schema_version": +1}', '{"a": .5}'])
    def test_a_python_numeric_literal_that_json_does_not_allow_is_refused(self, raw: str):
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize(
        ("depth", "code"),
        [
            (9, INVALID_PLAN_SCHEMA),
            (40, INVALID_PLAN_SCHEMA),
            (5_000, INVALID_PLAN_SCHEMA),
            (8_000, INVALID_PLAN_SCHEMA),
            # Sixty times the byte bound: refused for its size before a parser meets the brackets.
            (100_000, PLAN_TOO_LARGE),
        ],
    )
    def test_recursive_junk_is_refused_rather_than_walked(self, depth: int, code: str):
        junk = "[" * depth + "]" * depth
        raw = (
            '{"schema_version": 1, "assignments": [{"key": "a", "role": "scout", '
            '"capability": "c", "objective": "o", "needs": ' + junk + ', "required": true, '
            '"budget": {"model_calls": 0, "tool_calls": 0, "output_tokens": 0}}]}'
        )
        assert refusal(raw).code == code

    def test_a_document_deeper_than_the_plan_shape_is_refused_as_a_document(self):
        # The deepest a valid plan goes is four containers, so the parser's own bound of eight
        # refuses a document padded with brackets before Pydantic is asked to walk it.
        assert MAX_DOCUMENT_DEPTH > 4
        assert planner_schema._too_deep(json.loads(text(plan()))) is False
        nested: object = "leaf"
        for _ in range(MAX_DOCUMENT_DEPTH + 1):
            nested = {"inner": nested}
        assert planner_schema._too_deep(nested) is True

    def test_an_integer_too_long_to_read_is_refused_generically(self):
        assert refusal('{"schema_version": ' + "9" * 5_000 + '}').code == INVALID_PLAN_SCHEMA

    def test_the_parser_refuses_a_non_finite_number_before_pydantic_sees_it(self):
        # No field of this schema is a float, so the strict scalars would refuse these values as
        # well; the parser hook is what keeps them out of any document a later field might allow.
        for token in ("NaN", "Infinity", "-Infinity"):
            with pytest.raises(planner_schema._PlanDocumentError):
                planner_schema._reject_constant(token)
        for token in ("1e999", "-1e999", "1e400"):
            with pytest.raises(planner_schema._PlanDocumentError):
                planner_schema._finite_float(token)
        assert planner_schema._finite_float("240") == 240.0


# --- Closed objects -------------------------------------------------------------


class TestClosedObjects:
    """Every object is closed and every field is required, at every level."""

    @pytest.mark.parametrize("field", FORBIDDEN_ASSIGNMENT_FIELDS)
    def test_a_planner_cannot_set_a_field_the_server_owns(self, field: str):
        raw = text(plan(assignments=[assignment(**{field: "SENTINEL"})]))
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("field", FORBIDDEN_PLAN_FIELDS)
    def test_a_planner_cannot_set_a_plan_level_field_the_server_owns(self, field: str):
        assert refusal(text(plan(**{field: "SENTINEL"}))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("field", ["max_calls", "reserve", "remaining", "lifetime", "spent"])
    def test_a_planner_cannot_set_a_budget_field_beyond_the_three_counts(self, field: str):
        budget = {**BUDGET, field: 1}
        assert refusal(text(plan(assignments=[assignment(budget=budget)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize(
        "field",
        ["schema_version", "assignments"],
    )
    def test_a_missing_plan_field_is_refused(self, field: str):
        document = plan()
        del document[field]
        assert refusal(text(document)).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize(
        "field", ["key", "role", "capability", "objective", "needs", "required", "budget"]
    )
    def test_a_missing_assignment_field_is_refused(self, field: str):
        one = assignment()
        del one[field]
        assert refusal(text(plan(assignments=[one]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("field", ["model_calls", "tool_calls", "output_tokens"])
    def test_a_missing_budget_field_is_refused(self, field: str):
        budget = dict(BUDGET)
        del budget[field]
        assert refusal(text(plan(assignments=[assignment(budget=budget)]))).code == INVALID_PLAN_SCHEMA

    def test_the_models_refuse_an_extra_field_directly(self):
        with pytest.raises(ValidationError):
            PlanSpec(schema_version=1, assignments=[], extra=1)

    @pytest.mark.parametrize("version", [0, 2, -1, 1_000])
    def test_only_version_one_is_read(self, version: int):
        assert refusal(text(plan(schema_version=version))).code == INVALID_PLAN_SCHEMA

    def test_an_assignment_is_an_object_and_not_a_string(self):
        assert refusal(text(plan(assignments=["find-fixture-facts"]))).code == INVALID_PLAN_SCHEMA

    def test_a_budget_is_an_object_and_not_a_list(self):
        assert refusal(text(plan(assignments=[assignment(budget=[1, 1, 240])]))).code == INVALID_PLAN_SCHEMA


# --- Strict scalars -------------------------------------------------------------


class TestStrictScalars:
    """A string or a bool never stands in for a version, a count or a list."""

    @pytest.mark.parametrize(
        "version", ["1", "1.0", 1.0, 1.5, True, False, None, [], {}], ids=repr
    )
    def test_a_non_integer_version_is_refused(self, version: Any):
        assert refusal(text(plan(schema_version=version))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", ["1", 1.0, True, False, None, [], {}], ids=repr)
    @pytest.mark.parametrize("dimension", ["model_calls", "tool_calls", "output_tokens"])
    def test_a_non_integer_budget_count_is_refused(self, dimension: str, value: Any):
        budget = {**BUDGET, dimension: value}
        assert refusal(text(plan(assignments=[assignment(budget=budget)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize(
        ("dimension", "cap"),
        [("model_calls", MAX_MODEL_CALLS), ("tool_calls", MAX_TOOL_CALLS),
         ("output_tokens", MAX_OUTPUT_TOKENS)],
    )
    def test_each_budget_dimension_is_capped_at_its_own_bound(self, dimension: str, cap: int):
        at_cap = {**BUDGET, dimension: cap}
        assert accepted(text(plan(assignments=[assignment(budget=at_cap)]))) is not None
        over = {**BUDGET, dimension: cap + 1}
        assert refusal(text(plan(assignments=[assignment(budget=over)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", [-1, -240], ids=repr)
    @pytest.mark.parametrize("dimension", ["model_calls", "tool_calls", "output_tokens"])
    def test_a_negative_budget_count_is_refused(self, dimension: str, value: int):
        budget = {**BUDGET, dimension: value}
        assert refusal(text(plan(assignments=[assignment(budget=budget)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", [0, 1, "true", "false", None, 2], ids=repr)
    def test_required_is_a_strict_bool(self, value: Any):
        assert refusal(text(plan(assignments=[assignment(required=value)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", ["find-fixture-facts", {"a": 1}, 1, True, None], ids=repr)
    def test_needs_is_a_list_and_not_a_stand_in(self, value: Any):
        assert refusal(text(plan(assignments=[assignment(needs=value)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", [{}, "find-fixture-facts", 1, None], ids=repr)
    def test_assignments_is_a_list_and_not_a_stand_in(self, value: Any):
        assert refusal(text(plan(assignments=value))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", [7, 1.0, True, None, [], {}], ids=repr)
    def test_the_objective_is_text_and_not_a_stand_in(self, value: Any):
        assert refusal(text(plan(assignments=[assignment(objective=value)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("value", [7, None, ["a"]], ids=repr)
    def test_the_role_is_one_of_the_enum_values(self, value: Any):
        assert refusal(text(plan(assignments=[assignment(role=value)]))).code == INVALID_PLAN_SCHEMA

    def test_a_role_outside_the_enum_is_refused(self):
        assert refusal(text(plan(assignments=[assignment(role="orchestrator")]))).code == INVALID_PLAN_SCHEMA


# --- The bounded text -----------------------------------------------------------


class TestBoundedText:
    """Keys, capability ids and objectives are held to the patterns and lengths the spec gives."""

    @pytest.mark.parametrize("key", ["a", "a0", "a-b_c", "k" * 64, "find-fixture-facts"], ids=repr)
    def test_a_well_formed_key_is_accepted(self, key: str):
        assert accepted(text(plan(assignments=[assignment(key=key)]))).assignments[0].key == key

    @pytest.mark.parametrize(
        "key",
        ["", "1a", "A", "aB", "-a", "_a", "a b", "a/b", "k" * 65, "é", "a.b", "a\n"],
        ids=repr,
    )
    def test_a_malformed_key_is_refused(self, key: str):
        assert refusal(text(plan(assignments=[assignment(key=key)]))).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize(
        "capability", ["c", "c0", "c-d_e", "c.d", "c" * 64, "fixture.research-v2"], ids=repr
    )
    def test_a_well_formed_capability_is_accepted(self, capability: str):
        parsed = accepted(text(plan(assignments=[assignment(capability=capability)])))
        assert parsed.assignments[0].capability == capability

    @pytest.mark.parametrize(
        "capability", ["", "1c", "C", "c d", "c" * 65, "é", "c/d", "c\n"], ids=repr
    )
    def test_a_malformed_capability_is_refused(self, capability: str):
        assert refusal(text(plan(assignments=[assignment(capability=capability)]))).code == (
            INVALID_PLAN_SCHEMA
        )

    def test_the_emitted_patterns_are_the_ones_the_module_states(self):
        properties = PlanSpec.model_json_schema()["$defs"]["AssignmentSpec"]["properties"]
        assert properties["key"]["pattern"] == PLAN_KEY_PATTERN
        assert properties["capability"]["pattern"] == CAPABILITY_PATTERN
        assert properties["needs"]["items"]["pattern"] == PLAN_KEY_PATTERN

    @pytest.mark.parametrize("length", [1, 2, MAX_OBJECTIVE_CHARS])
    def test_an_objective_inside_the_bound_is_accepted(self, length: int):
        parsed = accepted(text(plan(assignments=[assignment(objective="o" * length)])))
        assert len(parsed.assignments[0].objective) == length

    def test_an_objective_one_character_over_the_bound_is_refused(self):
        raw = text(plan(assignments=[assignment(objective="o" * (MAX_OBJECTIVE_CHARS + 1))]))
        assert refusal(raw).code == INVALID_PLAN_SCHEMA

    @pytest.mark.parametrize("objective", ["", "   ", "\n\t ", " \r\n"], ids=repr)
    def test_an_objective_that_trims_to_nothing_is_refused(self, objective: str):
        assert refusal(text(plan(assignments=[assignment(objective=objective)]))).code == (
            INVALID_PLAN_SCHEMA
        )

    def test_a_trimmed_bounded_objective_keeps_its_inner_spacing(self):
        objective = "  Look up the  requested\tfixture facts.  "
        parsed = accepted(text(plan(assignments=[assignment(objective=objective)])))
        assert parsed.assignments[0].objective == "Look up the  requested\tfixture facts."

    @pytest.mark.parametrize("objective", ["has\x00nul", "\x00", "tail\x00"], ids=repr)
    def test_an_objective_with_a_nul_is_refused(self, objective: str):
        assert refusal(text(plan(assignments=[assignment(objective=objective)]))).code == (
            INVALID_PLAN_SCHEMA
        )

    def test_a_nul_outside_the_objective_is_refused_as_syntax(self):
        # The NUL rule is about the objective; a NUL anywhere else is not JSON whitespace, so the
        # document is refused for its syntax instead.
        raw = text(plan()) + "\x00"
        assert refusal(raw).code == INVALID_PLAN_SCHEMA


# --- How many nodes -------------------------------------------------------------


class TestNodeCounts:
    """One to eight assignments, and a prerequisites list of at most three keys."""

    @pytest.mark.parametrize("count", [1, 2, MAX_ASSIGNMENTS])
    def test_one_to_eight_assignments_are_accepted(self, count: int):
        nodes = [assignment(key=f"node-{index}") for index in range(count)]
        assert len(accepted(text(plan(assignments=nodes))).assignments) == count

    def test_no_assignments_is_refused(self):
        assert refusal(text(plan(assignments=[]))).code == INVALID_PLAN_SCHEMA

    def test_nine_assignments_are_refused(self):
        nodes = [assignment(key=f"node-{index}") for index in range(MAX_ASSIGNMENTS + 1)]
        assert refusal(text(plan(assignments=nodes))).code == INVALID_PLAN_SCHEMA

    def test_four_prerequisites_are_refused(self):
        needs = [f"node-{index}" for index in range(MAX_NEEDS + 1)]
        assert refusal(text(plan(assignments=[assignment(needs=needs)]))).code == INVALID_PLAN_SCHEMA

    def test_a_prerequisite_is_a_key_and_not_free_text(self):
        assert refusal(text(plan(assignments=[assignment(needs=["Not A Key"])]))).code == (
            INVALID_PLAN_SCHEMA
        )


# --- The refusal contract -------------------------------------------------------


class TestRefusalContract:
    """Two generic codes, fixed messages, and no trace of the output in either."""

    def test_the_error_is_a_value_error(self):
        assert issubclass(PlanSchemaError, ValueError)
        assert isinstance(refusal(""), ValueError)

    def test_only_two_codes_exist(self):
        assert set(get_args(planner_schema.PlanErrorCode)) == {PLAN_TOO_LARGE, INVALID_PLAN_SCHEMA}
        assert {PLAN_TOO_LARGE, INVALID_PLAN_SCHEMA} == {"plan_too_large", "invalid_plan_schema"}

    def test_a_message_names_its_code(self):
        assert PLAN_TOO_LARGE in str(refusal("{" + " " * (MAX_PLAN_BYTES + 1)))
        assert INVALID_PLAN_SCHEMA in str(refusal(""))

    def test_the_message_is_fixed_for_each_code(self):
        first = str(refusal(""))
        second = str(refusal("[]"))
        too_large = str(refusal("{" + " " * (MAX_PLAN_BYTES + 1)))
        assert first == second
        assert first != too_large

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "[]",
            '{"schema_version": "SENTINEL"}',
            text(plan(assignments=[assignment(**{"owner": SENTINEL})])),
            text(plan(assignments=[assignment(objective=SENTINEL * 400)])),
            text(plan(assignments=[assignment(budget={**BUDGET, "model_calls": 13})])),
            text(plan(assignments=[assignment(objective="o" * 2_000 + SENTINEL)])),
            '{"schema_version": 1, "schema_version": 2, "sentinel": "' + SENTINEL + '"}',
            "SENTINEL " * (MAX_PLAN_BYTES // 4),
        ],
        ids=[
            "empty", "array", "version", "extra-field", "long-objective", "over-cap",
            "over-long-objective", "duplicate-key", "oversized",
        ],
    )
    def test_neither_the_message_nor_its_cause_echoes_the_output(self, raw: str):
        error = refusal(raw)
        assert SENTINEL not in str(error)
        assert SENTINEL not in repr(error)
        assert error.__cause__ is None
        assert error.__context__ is None

    def test_the_error_carries_no_structured_detail(self):
        error = refusal("")
        assert error.args == (str(error),)
        assert not hasattr(error, "detail")
        assert not hasattr(error, "value")

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "null",
            "{}",
            "[]",
            "not json",
            '{"schema_version": 1}',
            '{"schema_version": 1, "assignments": [{}]}',
            '{"schema_version": true, "assignments": []}',
            "[" * 2_000,
            '{"a": NaN}',
            '{"a": 1, "a": 2}',
            '{"schema_version": 1, "assignments": [{"budget": {"model_calls": 1e999}}]}',
        ],
        ids=repr,
    )
    def test_parse_plan_raises_only_its_own_error(self, raw: str):
        # A leaking JSONDecodeError, RecursionError, UnicodeError or ValidationError would fail
        # here, because none of those is a PlanSchemaError.
        with pytest.raises(PlanSchemaError):
            parse_plan(raw)

    def test_an_accepted_plan_is_returned_and_not_only_validated(self):
        assert isinstance(parse_plan(text(plan())), PlanSpec)


# --- The emitted schema ---------------------------------------------------------


def object_schemas(node: Any) -> list[dict[str, Any]]:
    """Every object schema in a JSON-schema document, nested definitions included."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append(node)
        for value in node.values():
            found.extend(object_schemas(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(object_schemas(value))
    return found


class TestEmittedSchema:
    """The request a provider is handed, and the closed shape it describes."""

    def test_the_response_format_is_the_structured_output_envelope(self):
        emitted = planner_response_format()
        assert set(emitted) == {"type", "json_schema"}
        assert emitted["type"] == "json_schema"
        assert set(emitted["json_schema"]) == {"name", "strict", "schema"}
        assert emitted["json_schema"]["name"] == RESPONSE_FORMAT_NAME == "biflok_colony_plan_v1"
        assert emitted["json_schema"]["strict"] is True

    def test_the_provider_schema_preserves_structure_without_internal_docstrings(self):
        emitted = planner_response_format()["json_schema"]["schema"]
        expected = PlanSpec.model_json_schema()
        assert expected.pop("description")
        for definition in expected["$defs"].values():
            assert definition.pop("description")
        assert emitted == expected

    def test_the_schema_is_a_fresh_document_per_call(self):
        first = planner_response_format()
        first["json_schema"]["schema"]["title"] = "tampered"
        assert planner_response_format()["json_schema"]["schema"]["title"] == "PlanSpec"

    def test_every_object_is_closed(self):
        objects = object_schemas(planner_response_format()["json_schema"]["schema"])
        assert len(objects) == 3
        for node in objects:
            assert node["additionalProperties"] is False, node.get("title")

    def test_every_object_requires_every_one_of_its_properties(self):
        for node in object_schemas(planner_response_format()["json_schema"]["schema"]):
            assert sorted(node["required"]) == sorted(node["properties"]), node.get("title")

    def test_the_three_models_are_named_in_the_schema(self):
        schema = planner_response_format()["json_schema"]["schema"]
        titles = {node.get("title") for node in object_schemas(schema)}
        assert titles == {"PlanSpec", "AssignmentSpec", "PlanDemand"}
        assert set(schema["$defs"]) == {"AssignmentSpec", "PlanDemand"}

    def test_the_root_closed_shape_names_version_and_assignments(self):
        schema = planner_response_format()["json_schema"]["schema"]
        assert schema["required"] == ["schema_version", "assignments"]
        assert schema["properties"]["schema_version"] == {
            "const": 1, "type": "integer", "title": "Schema Version"
        }
        assignments = schema["properties"]["assignments"]
        assert (assignments["minItems"], assignments["maxItems"]) == (1, MAX_ASSIGNMENTS)

    def test_the_nested_assignment_shape_carries_the_caps(self):
        defs = planner_response_format()["json_schema"]["schema"]["$defs"]
        one = defs["AssignmentSpec"]
        assert one["properties"]["needs"]["maxItems"] == MAX_NEEDS
        assert one["properties"]["required"] == {"type": "boolean", "title": "Required"}
        demand = defs["PlanDemand"]["properties"]
        assert demand["model_calls"]["maximum"] == MAX_MODEL_CALLS
        assert demand["tool_calls"]["maximum"] == MAX_TOOL_CALLS
        assert demand["output_tokens"]["maximum"] == MAX_OUTPUT_TOKENS
        for count in demand.values():
            assert count["minimum"] == 0
            assert count["type"] == "integer"

    def test_the_schema_accepts_what_the_parser_accepts(self):
        validator = Draft202012Validator(planner_response_format()["json_schema"]["schema"])
        assert validator.is_valid(plan())
        assert validator.is_valid(
            plan(assignments=[assignment(budget={"model_calls": 0, "tool_calls": 0, "output_tokens": 0})])
        )

    def test_the_schema_refuses_what_the_parser_refuses(self):
        validator = Draft202012Validator(planner_response_format()["json_schema"]["schema"])
        assert not validator.is_valid(plan(schema_version=2))
        assert not validator.is_valid(plan(assignments=[]))
        nine = [assignment(key=f"node-{index}") for index in range(MAX_ASSIGNMENTS + 1)]
        assert not validator.is_valid(plan(assignments=nine))
        assert not validator.is_valid(plan(assignments=[assignment(budget={**BUDGET, "model_calls": 13})]))
        assert not validator.is_valid(plan(assignments=[{**assignment(), "owner": "someone"}]))
        assert not validator.is_valid(plan(assignments=[assignment(required="true")]))

    def test_the_schema_is_a_plain_json_document(self):
        emitted = planner_response_format()
        assert json.loads(json.dumps(emitted)) == emitted
        assert copy.deepcopy(emitted) == emitted
