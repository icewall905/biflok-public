"""The graph rules between a parsed plan and a mission that may run it (SOL-12, SW-C04).

Every plan here is synthetic and read through the real schema: ``fixture-*`` capabilities, a
handful of invented keys, budgets of a few dozen units and no household at all. Nothing calls a
provider, opens a socket, reads configuration or offers a database, so no case here skips and
none needs one.

What is under test is the spec's order: repeated keys and required-ness, then the capability
mapping, then edges node by node, then fan-out, cycles and depth, then the budget. Every reason
code has a case of its own and a case where a later fault is present too, because a reason is
only stable if the order that decides between two faults is stable as well. The order a valid
plan comes back in is part of that contract: prerequisites first, and among the nodes ready at
the same moment, the one the candidate wrote first.
"""

from __future__ import annotations

import ast
import copy
import inspect
import json
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, get_args

import pytest

from biflok.colony import dag
from biflok.colony.budget import DIMENSIONS, BudgetAmounts
from biflok.colony.dag import (
    MAX_DIRECT_DEPENDENTS,
    MAX_PATH_NODES,
    REASONS,
    PlanRejected,
    RejectionReason,
    validate_plan,
)
from biflok.colony.planner_schema import (
    MAX_ASSIGNMENTS,
    MAX_MODEL_CALLS,
    MAX_OUTPUT_TOKENS,
    MAX_TOOL_CALLS,
    AssignmentSpec,
    PlanSchemaError,
    PlanSpec,
    parse_plan,
)
from biflok.colony.schema import AssignmentRole

# A value that appears nowhere in the module under test, so finding it in a refusal would mean a
# plan value had been echoed into it.
SENTINEL = "SENTINEL-9c41-do-not-echo"

OBJECTIVE = "Work the fixture step."
# What one node asks for when a case does not care: one call of each kind and a short answer.
SMALL = {"model_calls": 1, "tool_calls": 1, "output_tokens": 240}
# The largest shape a node may carry, for the plan that fills the schema's own caps.
CAPS = {
    "model_calls": MAX_MODEL_CALLS,
    "tool_calls": MAX_TOOL_CALLS,
    "output_tokens": MAX_OUTPUT_TOKENS,
}
ZERO = {"model_calls": 0, "tool_calls": 0, "output_tokens": 0}

# A synthetic mission's allowlist: one or two roles for each capability its fixtures use.
ALLOWED: dict[str, set[AssignmentRole]] = {
    "fixture-research": {"scout"},
    "fixture-collate": {"archivist", "worker"},
    "fixture-check": {"verifier"},
    "fixture-watch": {"sentinel"},
}
# Each permitted pair, one case apiece.
ALLOWED_PAIRS: list[tuple[str, AssignmentRole]] = [
    ("fixture-research", "scout"),
    ("fixture-collate", "archivist"),
    ("fixture-collate", "worker"),
    ("fixture-check", "verifier"),
    ("fixture-watch", "sentinel"),
]
# The roles ``fixture-research`` does not permit, which is every role but ``scout``.
DENIED_ROLES: list[AssignmentRole] = [role for role in get_args(AssignmentRole) if role != "scout"]
# Eight nodes at every per-node cap: the most a plan can ask for, dimension by dimension.
ROOMY = BudgetAmounts(
    model_calls=MAX_ASSIGNMENTS * MAX_MODEL_CALLS,
    tool_calls=MAX_ASSIGNMENTS * MAX_TOOL_CALLS,
    output_tokens=MAX_ASSIGNMENTS * MAX_OUTPUT_TOKENS,
)


def demand(**counts: int) -> dict[str, int]:
    """A node budget: the named dimensions, and zero in the ones the case does not name."""
    return {**ZERO, **counts}


def node(key: str, needs: Sequence[str] = (), **overrides: Any) -> dict[str, Any]:
    """One assignment of the shape the parser accepts, with the named fields replaced."""
    base: dict[str, Any] = {
        "key": key,
        "role": "scout",
        "capability": "fixture-research",
        "objective": OBJECTIVE,
        "needs": list(needs),
        "required": True,
        "budget": dict(SMALL),
    }
    return {**base, **overrides}


def plan_of(*nodes: dict[str, Any]) -> PlanSpec:
    """The plan those nodes make, read through the schema the validator is handed."""
    return parse_plan(json.dumps({"schema_version": 1, "assignments": list(nodes)}))


def keys_of(assignments: Sequence[AssignmentSpec]) -> list[str]:
    """The keys of one schedule, in the order it placed them."""
    return [one.key for one in assignments]


def validated(
    plan: PlanSpec,
    *,
    allowed: Mapping[str, AbstractSet[AssignmentRole]] | None = None,
    available: BudgetAmounts | None = None,
) -> tuple[AssignmentSpec, ...]:
    """The schedule of an accepted plan, with this file's allowlist and budget unless given."""
    return validate_plan(
        plan,
        allowed=ALLOWED if allowed is None else allowed,
        available=ROOMY if available is None else available,
    )


def rejection(
    plan: PlanSpec,
    *,
    allowed: Mapping[str, AbstractSet[AssignmentRole]] | None = None,
    available: BudgetAmounts | None = None,
) -> RejectionReason:
    """The reason that plan was refused for, or a failure naming the plan that got through."""
    with pytest.raises(PlanRejected) as caught:
        validated(plan, allowed=allowed, available=available)
    return caught.value.reason


# --- Accepted shapes ------------------------------------------------------------


class TestAccepted:
    """Plans inside every limit come back as their own nodes, in a runnable order."""

    def test_one_assignment_comes_back_as_the_plans_own_object(self):
        plan = plan_of(node("only"))
        result = validated(plan)
        assert isinstance(result, tuple)
        assert len(result) == 1
        assert result[0] is plan.assignments[0]
        # The same fields, no identifier minted and no field added on the way through.
        assert result[0].model_dump() == plan.assignments[0].model_dump()

    def test_a_forward_reference_is_accepted_and_ordered(self):
        plan = plan_of(node("third", ["second"]), node("second", ["first"]), node("first"))
        assert keys_of(validated(plan)) == ["first", "second", "third"]

    def test_two_roots_keep_the_candidates_order(self):
        plan = plan_of(node("zulu"), node("yankee"))
        assert keys_of(validated(plan)) == ["zulu", "yankee"]

    @pytest.mark.parametrize("capability, role", ALLOWED_PAIRS)
    def test_each_permitted_capability_and_role_is_accepted(
        self, capability: str, role: AssignmentRole
    ):
        plan = plan_of(node("only", capability=capability, role=role))
        assert keys_of(validated(plan)) == ["only"]

    def test_one_required_assignment_is_enough(self):
        plan = plan_of(node("needed"), node("optional", required=False))
        assert keys_of(validated(plan)) == ["needed", "optional"]

    def test_the_four_node_chain_is_the_depth_boundary(self):
        plan = plan_of(node("a"), node("b", ["a"]), node("c", ["b"]), node("d", ["c"]))
        assert keys_of(validated(plan)) == ["a", "b", "c", "d"]

    def test_three_direct_dependents_is_the_fanout_boundary(self):
        plan = plan_of(
            node("root"), node("a", ["root"]), node("b", ["root"]), node("c", ["root"])
        )
        assert keys_of(validated(plan)) == ["root", "a", "b", "c"]

    def test_eight_nodes_at_every_cap_fit_the_budget_exactly(self):
        # The most a plan may carry: eight nodes, each at the per-node cap, a broad and shallow
        # graph so depth and fan-out stay inside their own bounds, and exactly ROOMY in total.
        plan = plan_of(
            node("root", budget=dict(CAPS)),
            node("left", ["root"], budget=dict(CAPS)),
            node("right", ["root"], budget=dict(CAPS)),
            node("tail", ["root"], budget=dict(CAPS)),
            node("left-1", ["left"], budget=dict(CAPS)),
            node("left-2", ["left"], budget=dict(CAPS)),
            node("left-3", ["left"], budget=dict(CAPS)),
            node("right-1", ["right"], budget=dict(CAPS)),
        )
        assert len(plan.assignments) == MAX_ASSIGNMENTS
        assert keys_of(validated(plan, available=ROOMY)) == [
            "root", "left", "right", "tail", "left-1", "left-2", "left-3", "right-1",
        ]

    def test_an_all_zero_plan_is_deterministic_work(self):
        plan = plan_of(node("only", budget=demand()))
        assert keys_of(validated(plan, available=BudgetAmounts())) == ["only"]

    def test_two_components_are_measured_apart(self):
        # Four nodes chained in one component would be the boundary; here the chains are two and
        # three nodes long, and neither is a fifth.
        plan = plan_of(
            node("a"), node("b", ["a"]), node("c"), node("d", ["c"]), node("e", ["d"])
        )
        assert keys_of(validated(plan)) == ["a", "b", "c", "d", "e"]


# --- The schedule ---------------------------------------------------------------


class TestTopologicalOrder:
    """Prerequisites first, and candidate order wherever the graph leaves a choice."""

    def test_a_node_ready_earlier_in_the_plan_goes_ahead(self):
        # ``sibling`` is ready from the start and ``child`` only becomes ready once ``root`` is
        # placed, yet the child is written first and so is placed first: readiness does not
        # outrank candidate order.
        plan = plan_of(node("child", ["root"]), node("root"), node("sibling"))
        assert keys_of(validated(plan)) == ["root", "child", "sibling"]

    def test_the_same_edges_in_another_candidate_order_give_another_schedule(self):
        child_first = plan_of(node("child", ["root"]), node("root"), node("sibling"))
        sibling_first = plan_of(node("root"), node("sibling"), node("child", ["root"]))
        assert keys_of(validated(child_first)) == ["root", "child", "sibling"]
        assert keys_of(validated(sibling_first)) == ["root", "sibling", "child"]

    def test_a_diamond_places_the_root_first_and_the_join_last(self):
        plan = plan_of(
            node("join", ["left", "right"]),
            node("left", ["root"]),
            node("right", ["root"]),
            node("root"),
        )
        assert keys_of(validated(plan)) == ["root", "left", "right", "join"]

    def test_eight_roots_keep_the_candidate_order(self):
        keys = ["zulu", "yankee", "x-ray", "whiskey", "victor", "uniform", "tango", "sierra"]
        plan = plan_of(*(node(key) for key in keys))
        assert keys_of(validated(plan)) == keys

    def test_no_dependent_is_placed_before_a_prerequisite(self):
        plan = plan_of(
            node("root"),
            node("left", ["root"]),
            node("right", ["root"]),
            node("tail", ["root"]),
            node("left-1", ["left"]),
            node("left-2", ["left"]),
            node("left-3", ["left"]),
            node("right-1", ["right"]),
        )
        placed = keys_of(validated(plan))
        position = {key: index for index, key in enumerate(placed)}
        for one in plan.assignments:
            for need in one.needs:
                assert position[need] < position[one.key]

    def test_the_same_plan_is_scheduled_the_same_way_twice(self):
        plan = plan_of(
            node("join", ["right", "left"]), node("left"), node("right"), node("spare")
        )
        assert keys_of(validated(plan)) == keys_of(validated(plan))


# --- 1. Keys and required-ness --------------------------------------------------


class TestDuplicateAssignment:
    """One key, one node: the rest of the graph reads keys, so a repeat has no meaning."""

    def test_a_repeated_key_is_refused(self):
        assert rejection(plan_of(node("twice"), node("twice"))) == "duplicate_assignment"

    def test_it_beats_a_denied_capability(self):
        plan = plan_of(node("twice"), node("twice", capability="not-registered"))
        assert rejection(plan) == "duplicate_assignment"

    def test_it_beats_an_all_optional_plan(self):
        plan = plan_of(node("twice", required=False), node("twice", required=False))
        assert rejection(plan) == "duplicate_assignment"

    def test_it_beats_a_graph_fault(self):
        plan = plan_of(node("twice", ["ghost"]), node("twice"))
        assert rejection(plan) == "duplicate_assignment"


class TestNoRequiredAssignment:
    """A mission has to need something, or it can finish having done nothing."""

    def test_every_node_optional_is_refused(self):
        plan = plan_of(node("a", required=False), node("b", required=False))
        assert rejection(plan) == "no_required_assignment"

    def test_it_beats_a_denied_capability(self):
        plan = plan_of(node("a", required=False, capability="not-registered"))
        assert rejection(plan) == "no_required_assignment"
        assert rejection(plan, allowed={}) == "no_required_assignment"

    def test_it_beats_a_duplicate_dependency(self):
        plan = plan_of(
            node("root", required=False), node("child", ["root", "root"], required=False)
        )
        assert rejection(plan) == "no_required_assignment"


# --- 2. Capabilities ------------------------------------------------------------


class TestCapabilityDenied:
    """The mission's mapping decides who may do what, and nothing here widens it."""

    @pytest.mark.parametrize("role", DENIED_ROLES)
    def test_a_role_the_capability_does_not_permit(self, role: AssignmentRole):
        plan = plan_of(node("only", role=role))
        assert rejection(plan) == "capability_denied"

    def test_a_capability_the_mission_does_not_name(self):
        assert rejection(plan_of(node("only", capability="not-registered"))) == "capability_denied"

    def test_a_capability_mapped_to_no_roles(self):
        plan = plan_of(node("only"))
        assert rejection(plan, allowed={"fixture-research": set()}) == "capability_denied"

    def test_an_empty_allowlist_allows_nothing(self):
        assert rejection(plan_of(node("only")), allowed={}) == "capability_denied"

    def test_an_unregistered_capability_does_not_fall_back_to_a_worker(self):
        # ``worker`` is a permitted role, but only for the capability the mission registered it
        # for: no capability's role list makes some other capability doable.
        plan = plan_of(node("only", capability="not-registered", role="worker"))
        assert "worker" in ALLOWED["fixture-collate"]
        assert rejection(plan) == "capability_denied"

    def test_it_beats_a_duplicate_dependency(self):
        plan = plan_of(
            node("root"), node("child", ["root", "root"], capability="not-registered")
        )
        assert rejection(plan) == "capability_denied"

    def test_it_beats_a_fanout_fault(self):
        plan = plan_of(
            node("root"),
            node("a", ["root"]),
            node("b", ["root"]),
            node("c", ["root"]),
            node("d", ["root"], capability="not-registered"),
        )
        assert rejection(plan) == "capability_denied"

    def test_it_beats_a_cycle(self):
        plan = plan_of(node("a", ["b"], capability="not-registered"), node("b", ["a"]))
        assert rejection(plan) == "capability_denied"


# --- 3. Edges, node by node -----------------------------------------------------


class TestDuplicateDependency:
    """A prerequisite listed twice is one edge written twice, and is refused as such."""

    def test_a_repeated_prerequisite_is_refused(self):
        plan = plan_of(node("root"), node("child", ["root", "root"]))
        assert rejection(plan) == "duplicate_dependency"

    def test_it_beats_an_unknown_prerequisite(self):
        plan = plan_of(node("root"), node("child", ["ghost", "ghost"]))
        assert rejection(plan) == "duplicate_dependency"

    def test_it_beats_a_self_prerequisite(self):
        assert rejection(plan_of(node("self", ["self", "self"]))) == "duplicate_dependency"

    def test_the_first_node_with_a_fault_is_the_one_reported(self):
        plan = plan_of(
            node("root"), node("first", ["root", "root"]), node("second", ["ghost"])
        )
        assert rejection(plan) == "duplicate_dependency"


class TestUnknownDependency:
    """An edge names a key of this candidate or it names nothing at all."""

    def test_a_prerequisite_outside_the_plan_is_refused(self):
        assert rejection(plan_of(node("only", ["elsewhere"]))) == "unknown_dependency"

    def test_an_edge_into_another_plans_root_is_unknown(self):
        plan = plan_of(node("root"), node("child", ["other-plan-root"]))
        assert rejection(plan) == "unknown_dependency"

    def test_it_beats_a_self_edge_in_the_same_node(self):
        # The spec lists the three edge codes in this order, and a node keeps that order.
        plan = plan_of(node("self", ["ghost", "self"]))
        assert rejection(plan) == "unknown_dependency"

    def test_an_earlier_nodes_edge_is_reported_before_a_later_nodes(self):
        plan = plan_of(node("first", ["ghost"]), node("second", ["second"]))
        assert rejection(plan) == "unknown_dependency"


class TestSelfDependency:
    """A node that needs itself can never start, and no other check may hide that."""

    def test_a_node_that_needs_itself_is_refused(self):
        assert rejection(plan_of(node("self", ["self"]))) == "self_dependency"

    def test_it_beats_a_fanout_fault(self):
        plan = plan_of(
            node("selfish", ["selfish"]),
            node("root"),
            node("a", ["root"]),
            node("b", ["root"]),
            node("c", ["root"]),
            node("d", ["root"]),
        )
        assert rejection(plan) == "self_dependency"

    def test_it_beats_a_cycle(self):
        plan = plan_of(node("selfish", ["selfish"]), node("x", ["y"]), node("y", ["x"]))
        assert rejection(plan) == "self_dependency"

    def test_a_later_unknown_key_does_not_overtake_an_earlier_self_edge(self):
        plan = plan_of(node("first", ["first"]), node("second", ["ghost"]))
        assert rejection(plan) == "self_dependency"


# --- 4. Shape -------------------------------------------------------------------


class TestFanoutExceeded:
    """No node hands work to more than three direct dependents."""

    def test_four_direct_dependents_is_refused(self):
        plan = plan_of(
            node("root"),
            node("a", ["root"]),
            node("b", ["root"]),
            node("c", ["root"]),
            node("d", ["root"]),
        )
        assert rejection(plan) == "fanout_exceeded"

    def test_four_dependents_deeper_in_the_plan_are_refused(self):
        plan = plan_of(
            node("root"),
            node("branch", ["root"]),
            node("a", ["branch"]),
            node("b", ["branch"]),
            node("c", ["branch"]),
            node("d", ["branch"]),
        )
        assert rejection(plan) == "fanout_exceeded"

    def test_a_width_of_three_is_not_exceeded_by_grandchildren(self):
        plan = plan_of(
            node("root"),
            node("a", ["root"]),
            node("b", ["root"]),
            node("c", ["root"]),
            node("a-1", ["a"]),
            node("a-2", ["a"]),
            node("a-3", ["a"]),
        )
        assert keys_of(validated(plan)) == ["root", "a", "b", "c", "a-1", "a-2", "a-3"]

    def test_it_beats_a_cycle(self):
        plan = plan_of(
            node("root"),
            node("a", ["root"]),
            node("b", ["root"]),
            node("c", ["root"]),
            node("d", ["root"]),
            node("x", ["y"]),
            node("y", ["x"]),
        )
        assert rejection(plan) == "fanout_exceeded"

    def test_it_beats_a_chain_that_is_too_long(self):
        plan = plan_of(
            node("root"),
            node("a", ["root"]),
            node("b", ["root"]),
            node("c", ["root"]),
            node("d", ["root"]),
            node("x", ["a"]),
            node("y", ["x"]),
            node("z", ["y"]),
        )
        assert rejection(plan) == "fanout_exceeded"


class TestCycle:
    """A cycle anywhere is refused, including in a component nothing else depends on."""

    def test_a_two_node_cycle_is_refused(self):
        assert rejection(plan_of(node("a", ["b"]), node("b", ["a"]))) == "cycle"

    def test_a_three_node_cycle_is_refused(self):
        plan = plan_of(node("a", ["c"]), node("b", ["a"]), node("c", ["b"]))
        assert rejection(plan) == "cycle"

    def test_a_disconnected_cycle_is_refused(self):
        plan = plan_of(node("a"), node("b", ["a"]), node("x", ["y"]), node("y", ["x"]))
        assert rejection(plan) == "cycle"

    def test_a_cycle_with_a_node_hanging_off_it_is_refused(self):
        plan = plan_of(node("a", ["b"]), node("b", ["a"]), node("c", ["a"]))
        assert rejection(plan) == "cycle"

    def test_it_beats_a_chain_that_is_too_long(self):
        plan = plan_of(
            node("a", ["e"]),
            node("b", ["a"]),
            node("c", ["b"]),
            node("d", ["c"]),
            node("e", ["d"]),
        )
        assert rejection(plan) == "cycle"

    def test_it_beats_the_budget(self):
        plan = plan_of(node("a", ["b"]), node("b", ["a"]))
        assert rejection(plan, available=BudgetAmounts()) == "cycle"


class TestDepthExceeded:
    """A longest chain is at most four nodes counting its root, per component."""

    def test_five_nodes_in_a_chain_is_refused(self):
        plan = plan_of(
            node("a"), node("b", ["a"]), node("c", ["b"]), node("d", ["c"]), node("e", ["d"])
        )
        assert rejection(plan) == "depth_exceeded"

    def test_the_longest_chain_of_a_disconnected_component_counts(self):
        plan = plan_of(
            node("a"),
            node("b", ["a"]),
            node("c"),
            node("d", ["c"]),
            node("e", ["d"]),
            node("f", ["e"]),
            node("g", ["f"]),
        )
        assert rejection(plan) == "depth_exceeded"

    def test_it_beats_the_budget(self):
        plan = plan_of(
            node("a"), node("b", ["a"]), node("c", ["b"]), node("d", ["c"]), node("e", ["d"])
        )
        assert rejection(plan, available=BudgetAmounts()) == "depth_exceeded"


# --- 5. Budget ------------------------------------------------------------------


class TestBudgetExceeded:
    """Every dimension is summed over every node, optional ones included, and compared."""

    @pytest.mark.parametrize("dimension", DIMENSIONS)
    def test_exactly_the_available_amount_is_accepted(self, dimension: str):
        plan = plan_of(node("only", budget=demand(**{dimension: 4})))
        assert keys_of(validated(plan, available=BudgetAmounts(**{dimension: 4}))) == ["only"]

    @pytest.mark.parametrize("dimension", DIMENSIONS)
    def test_one_over_the_available_amount_is_refused(self, dimension: str):
        plan = plan_of(node("only", budget=demand(**{dimension: 4})))
        assert rejection(plan, available=BudgetAmounts(**{dimension: 3})) == "budget_exceeded"

    @pytest.mark.parametrize("dimension", DIMENSIONS)
    def test_the_sum_of_several_nodes_is_what_is_compared(self, dimension: str):
        plan = plan_of(
            node("a", budget=demand(**{dimension: 2})),
            node("b", budget=demand(**{dimension: 2})),
            node("c", budget=demand(**{dimension: 2})),
        )
        assert rejection(plan, available=BudgetAmounts(**{dimension: 5})) == "budget_exceeded"
        assert keys_of(validated(plan, available=BudgetAmounts(**{dimension: 6}))) == [
            "a", "b", "c",
        ]

    def test_optional_nodes_are_summed_too(self):
        plan = plan_of(
            node("root", budget=demand(model_calls=2)),
            node("extra", ["root"], required=False, budget=demand(model_calls=2)),
        )
        assert rejection(plan, available=BudgetAmounts(model_calls=3)) == "budget_exceeded"
        assert keys_of(validated(plan, available=BudgetAmounts(model_calls=4))) == [
            "root", "extra",
        ]

    def test_it_is_the_last_reason_a_plan_can_get(self):
        # Same over-budget plan twice: the one with a structural fault reports that fault, and
        # only the plan that passes every earlier check reports the budget.
        faulty = plan_of(node("a"), node("b", ["a", "a"]))
        sound = plan_of(node("a"), node("b", ["a"]))
        assert rejection(faulty, available=BudgetAmounts()) == "duplicate_dependency"
        assert rejection(sound, available=BudgetAmounts()) == "budget_exceeded"


# --- The refusal itself ---------------------------------------------------------


class TestRejectionFacts:
    """The reason is one stable string, in the spec's order, and it quotes nothing."""

    def test_the_reason_codes_are_the_specs_order(self):
        assert list(REASONS) == [
            "duplicate_assignment",
            "no_required_assignment",
            "capability_denied",
            "duplicate_dependency",
            "unknown_dependency",
            "self_dependency",
            "fanout_exceeded",
            "cycle",
            "depth_exceeded",
            "budget_exceeded",
        ]
        assert get_args(RejectionReason) == REASONS

    def test_a_rejection_is_a_value_error_carrying_its_reason(self):
        with pytest.raises(PlanRejected) as caught:
            validated(plan_of(node("a", ["b"]), node("b", ["a"])))
        assert isinstance(caught.value, ValueError)
        assert caught.value.reason == "cycle"
        assert str(caught.value).startswith("cycle:")

    @pytest.mark.parametrize("reason", REASONS)
    def test_every_reason_has_one_fixed_sentence(self, reason: RejectionReason):
        rejected = PlanRejected(reason)
        assert rejected.reason == reason
        assert str(rejected).startswith(f"{reason}:")
        assert SENTINEL not in str(rejected)

    def test_no_value_a_model_produced_reaches_the_message(self):
        sentinel_node = node(
            "sentinel-key",
            ["sentinel-key", "sentinel-key"],
            objective=f"{OBJECTIVE} {SENTINEL}",
        )
        plan = plan_of(sentinel_node)
        with pytest.raises(PlanRejected) as caught:
            validated(plan)
        message = str(caught.value)
        assert caught.value.reason == "duplicate_dependency"
        assert SENTINEL not in message
        assert "sentinel-key" not in message
        assert OBJECTIVE not in message


# --- Nothing changes ------------------------------------------------------------


class TestNonMutation:
    """The plan, the allowlist and the budget come back as they went in, either way."""

    def test_a_successful_validation_leaves_its_inputs_untouched(self):
        plan = plan_of(node("b", ["a"]), node("a"))
        assignments = plan.assignments
        needs = plan.assignments[0].needs
        allowed: dict[str, set[AssignmentRole]] = {"fixture-research": {"scout"}}
        available = BudgetAmounts(model_calls=2, tool_calls=2, output_tokens=480)
        plan_snapshot = copy.deepcopy(plan.model_dump())
        allowed_snapshot = copy.deepcopy(allowed)
        available_snapshot = copy.deepcopy(available)

        validated(plan, allowed=allowed, available=available)

        assert plan.model_dump() == plan_snapshot
        assert plan.assignments is assignments
        assert plan.assignments[0].needs is needs
        assert allowed == allowed_snapshot
        assert available == available_snapshot

    def test_a_refusal_leaves_its_inputs_untouched(self):
        plan = plan_of(node("a", ["b"]), node("b", ["a"]))
        allowed: dict[str, set[AssignmentRole]] = {"fixture-research": {"scout"}}
        available = BudgetAmounts(model_calls=2, tool_calls=2, output_tokens=480)
        plan_snapshot = copy.deepcopy(plan.model_dump())
        allowed_snapshot = copy.deepcopy(allowed)

        assert rejection(plan, allowed=allowed, available=available) == "cycle"

        assert plan.model_dump() == plan_snapshot
        assert allowed == allowed_snapshot
        assert available == BudgetAmounts(model_calls=2, tool_calls=2, output_tokens=480)

    def test_a_needs_list_keeps_its_order(self):
        # The candidate's order is meaningful and must not be sorted in place on the way through.
        plan = plan_of(node("left"), node("right"), node("join", ["right", "left"]))
        needs = plan.assignments[2].needs
        validated(plan)
        assert plan.assignments[2].needs is needs
        assert needs == ["right", "left"]

    def test_the_allowlist_is_not_extended_by_a_denial(self):
        allowed: dict[str, set[AssignmentRole]] = {"fixture-research": {"scout"}}
        denied = plan_of(node("only", capability="not-registered"))
        assert rejection(denied, allowed=allowed) == "capability_denied"
        assert allowed == {"fixture-research": {"scout"}}

    def test_the_returned_nodes_are_the_plans_own_objects(self):
        plan = plan_of(node("child", ["root"]), node("root"), node("sibling"))
        result = validated(plan)
        assert {id(one) for one in result} == {id(one) for one in plan.assignments}
        # And the schedule moved them: the first result is the plan's second assignment.
        assert result[0] is plan.assignments[1]
        assert result[1] is plan.assignments[0]


# --- The module itself ----------------------------------------------------------


class TestTheModuleItself:
    """The purity and the signature the spec asks for, checked on the module."""

    def test_nothing_here_reads_a_clock(self):
        tree = ast.parse(inspect.getsource(dag))
        clock_reads = [
            call.func.attr for call in ast.walk(tree)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr in {"now", "utcnow", "today", "time", "monotonic"}
        ]
        assert clock_reads == []

    def test_nothing_here_imports_a_client_a_driver_or_a_database(self):
        tree = ast.parse(inspect.getsource(dag))
        imported = {
            alias.name.split(".")[0]
            for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
        } | {
            node.module.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
        }
        assert imported == {"__future__", "collections", "heapq", "typing"}

    def test_the_signature_is_the_specs(self):
        parameters = inspect.signature(validate_plan).parameters
        assert list(parameters) == ["plan", "allowed", "available"]
        assert parameters["plan"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
        assert parameters["allowed"].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters["available"].kind is inspect.Parameter.KEYWORD_ONLY

    def test_the_spec_numbers_are_the_constants(self):
        assert dag.MAX_DIRECT_DEPENDENTS == MAX_DIRECT_DEPENDENTS == 3
        assert dag.MAX_PATH_NODES == MAX_PATH_NODES == 4

    def test_the_schema_is_what_caps_the_number_of_tasks(self):
        # A ninth step never reaches the validator: the parsed plan cannot carry one.
        with pytest.raises(PlanSchemaError):
            plan_of(*(node(f"step-{index}") for index in range(MAX_ASSIGNMENTS + 1)))
