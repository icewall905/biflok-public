"""The graph rules a well-formed colony plan must still pass before it may run (SOL-12, SW-C04).

``planner_schema.parse_plan`` answers whether a candidate is *well formed*. This module answers
whether it is *possible*: keys that are unique, at least one assignment the mission requires,
capabilities this mission actually permits for the role that asked, edges that name this plan's
own keys once and never the node itself, at most three direct dependents per node, no cycle
anywhere — not even in a component nothing else depends on — a longest chain of at most four
nodes counting its root, and a total demand inside the budget the mission has left. The reason
codes are the spec's, in the spec's order, and the first one that applies is the one reported.

Nothing here writes, dispatches, calls a model, opens a connection, reads configuration or reads
a clock. :func:`validate_plan` is a pure function over the three values it is handed: the parsed
plan, the trusted capability-to-roles mapping for this mission, and the budget available to it.
It returns the plan's own :class:`~biflok.colony.planner_schema.AssignmentSpec` objects — those
objects, not replacements — in a deterministic topological order, and nothing else. A key stays
the candidate-local label the planner wrote: the server mints assignment ids and dependency
references itself after validation (SOL-12), so no value the model produced becomes an
identifier here. None of the three inputs is mutated; the plan, the allowlist and the budget
belong to the caller and are read only.

The check order is part of the contract rather than an accident of implementation. A candidate
unlikely to be a plan at all — repeated keys, nothing required — is refused before permissions
are consulted, so the reason a nonsense candidate produced says nothing about what this mission
permits. Permissions are settled before the graph, edges before its shape, shape before the
budget, and the budget last because it is the one check compared against a number that moves
during a mission's life. ``available`` is what the validation was offered; the runtime budget may
have shrunk since, and is authoritative at claim time.

Two readings the spec leaves to this module are settled here and tested beside it. Inside a
single node the three edge codes keep the spec's listed order, so a node whose ``needs`` name both
a key from nowhere and its own key reports ``unknown_dependency``; node order dominates reason
order, so an earlier node's self edge is reported before a later node's unknown key. And a
schedule has to be reproducible, so among the nodes whose prerequisites are all already placed,
the node earliest in the candidate's own list goes next: one plan produces one order, and that
order is the candidate's wherever the graph leaves the choice open.

The candidate's node cap is the schema's: an :class:`~biflok.colony.planner_schema.AssignmentSpec`
list of at most eight is what ``PlanSpec`` accepts, so a plan that reaches here cannot carry a
ninth step. The per-node budget caps are the schema's for the same reason.
"""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Final, Literal, get_args

from .budget import DIMENSIONS, BudgetAmounts
from .planner_schema import AssignmentSpec, PlanSpec
from .schema import AssignmentRole

__all__ = [
    "MAX_DIRECT_DEPENDENTS",
    "MAX_PATH_NODES",
    "REASONS",
    "PlanRejected",
    "RejectionReason",
    "validate_plan",
]

# A node may have at most three direct dependents. The schema already caps a node's own
# prerequisites at three; this is the other side of the same fan-out.
MAX_DIRECT_DEPENDENTS: Final = 3
# A longest dependency path may contain at most four nodes, counting the root: three edges.
MAX_PATH_NODES: Final = 4

# The reason codes, in the order the checks run. The first applicable one is the one raised.
RejectionReason = Literal[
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
REASONS: Final[tuple[RejectionReason, ...]] = get_args(RejectionReason)

# One fixed sentence per code. None of them interpolates a plan key, an objective or any other
# value a model produced, so a refusal can be logged or returned without echoing the candidate.
_MESSAGES: Final[dict[RejectionReason, str]] = {
    "duplicate_assignment": "duplicate_assignment: two assignments in this plan share a key",
    "no_required_assignment": "no_required_assignment: every assignment in this plan is optional",
    "capability_denied": (
        "capability_denied: an assignment asks for a capability this mission does not allow "
        "its role"
    ),
    "duplicate_dependency": (
        "duplicate_dependency: an assignment lists the same prerequisite twice"
    ),
    "unknown_dependency": (
        "unknown_dependency: an assignment needs a key this plan does not carry"
    ),
    "self_dependency": "self_dependency: an assignment needs itself",
    "fanout_exceeded": (
        f"fanout_exceeded: an assignment has more than {MAX_DIRECT_DEPENDENTS} direct dependents"
    ),
    "cycle": "cycle: the dependencies of this plan are not acyclic",
    "depth_exceeded": (
        f"depth_exceeded: a dependency chain is longer than {MAX_PATH_NODES} nodes"
    ),
    "budget_exceeded": (
        "budget_exceeded: the plan's total demand exceeds the budget available to it"
    ),
}


class PlanRejected(ValueError):
    """A parsed plan this mission will not run, named by the one reason that stopped it.

    ``reason`` is one of :data:`REASONS` and is stable: two plans refused for the same fault
    carry the same string, and a caller may branch on it. The message is the fixed sentence for
    that reason, so nothing a model produced reaches a log through this exception. Being a
    ``ValueError``, it is what a caller of :func:`validate_plan` catches when a proposal is
    soundly shaped but not acceptable, as distinct from ``PlanSchemaError`` for output that was
    never a plan at all.
    """

    def __init__(self, reason: RejectionReason) -> None:
        self.reason: RejectionReason = reason
        super().__init__(_MESSAGES[reason])


def validate_plan(
    plan: PlanSpec,
    *,
    allowed: Mapping[str, AbstractSet[AssignmentRole]],
    available: BudgetAmounts,
) -> tuple[AssignmentSpec, ...]:
    """The plan's assignments in topological order, or the one reason it may not run.

    ``allowed`` is the trusted mapping of capability to the roles this mission permits for it,
    built from configuration and never from the candidate. An empty mapping allows nothing, and a
    capability that is absent denies every role that asks for it: there is no generic-worker
    fallback, because a capability nobody registered is not a capability any role may perform.

    ``available`` is the budget this validation was offered — the mission's remaining amount at
    the time it is read — and every node's demand counts against it, optional nodes included,
    because an optional assignment that does run still spends. What is returned is a proposal:
    a valid plan grants no tool, no scope and no action, and SOL-11's installation, SOL-14's
    revalidation and the claim-time budget decide what happens to it next.

    A refusal is a :class:`PlanRejected` carrying one of :data:`REASONS`, raised in the order
    that tuple lists them. Nothing is raised for a plan that passes, and nothing is modified on
    either path.
    """
    assignments = plan.assignments
    keys = _unique_keys(assignments)
    _require_one_required(assignments)
    _require_allowed(assignments, allowed)
    _require_edges(assignments, keys)
    dependents = _direct_dependents(assignments)
    _require_fanout(assignments, dependents)
    order = _topological_order(assignments, dependents)
    _require_depth(order)
    _require_budget(assignments, available)
    return tuple(order)


def _unique_keys(assignments: Sequence[AssignmentSpec]) -> frozenset[str]:
    """Every key once, or ``duplicate_assignment``. The keys are also the plan's whole namespace."""
    keys: set[str] = set()
    for node in assignments:
        if node.key in keys:
            raise PlanRejected("duplicate_assignment")
        keys.add(node.key)
    return frozenset(keys)


def _require_one_required(assignments: Sequence[AssignmentSpec]) -> None:
    """At least one assignment the mission needs, or ``no_required_assignment``.

    A plan of nothing but optional steps can finish having done nothing, which is a mission that
    should not have been admitted. The flag decides mission completion, not edge semantics.
    """
    if not any(node.required for node in assignments):
        raise PlanRejected("no_required_assignment")


def _require_allowed(
    assignments: Sequence[AssignmentSpec],
    allowed: Mapping[str, AbstractSet[AssignmentRole]],
) -> None:
    """Every ``(capability, role)`` pair permitted by this mission, or ``capability_denied``.

    A missing capability and a capability mapped to the wrong roles are the same refusal; the
    mapping is looked up, never extended, so an empty ``allowed`` denies the whole plan.
    """
    for node in assignments:
        roles = allowed.get(node.capability)
        if roles is None or node.role not in roles:
            raise PlanRejected("capability_denied")


def _require_edges(assignments: Sequence[AssignmentSpec], keys: AbstractSet[str]) -> None:
    """Edges inside this plan, unique and never the node itself, one node at a time.

    Nodes are visited in candidate order, and each node's edges are judged by the three codes in
    the spec's order: a repeated prerequisite, then one that names no node of this plan, then the
    node itself. Only keys from this candidate are accepted, so an edge into another plan or into
    a persisted assignment is an unknown key rather than a link.
    """
    for node in assignments:
        needs = node.needs
        if len(set(needs)) != len(needs):
            raise PlanRejected("duplicate_dependency")
        if any(need not in keys for need in needs):
            raise PlanRejected("unknown_dependency")
        if node.key in needs:
            raise PlanRejected("self_dependency")


def _direct_dependents(assignments: Sequence[AssignmentSpec]) -> dict[str, list[str]]:
    """Each node's direct dependents, in candidate order, for a plan whose edges are valid."""
    dependents: dict[str, list[str]] = {node.key: [] for node in assignments}
    for node in assignments:
        for need in node.needs:
            dependents[need].append(node.key)
    return dependents


def _require_fanout(
    assignments: Sequence[AssignmentSpec], dependents: Mapping[str, Sequence[str]]
) -> None:
    """At most three direct dependents per node, or ``fanout_exceeded``.

    Edges are unique by now, so each dependent is counted once. A node may be depended on by
    three siblings while those siblings have children of their own; only direct dependents count.
    """
    for node in assignments:
        if len(dependents[node.key]) > MAX_DIRECT_DEPENDENTS:
            raise PlanRejected("fanout_exceeded")


def _topological_order(
    assignments: Sequence[AssignmentSpec], dependents: Mapping[str, Sequence[str]]
) -> list[AssignmentSpec]:
    """The plan's own nodes, prerequisites first, ties going to candidate order.

    Kahn's algorithm with the ready set kept in a heap of candidate positions: of the nodes whose
    prerequisites are all placed, the one the planner wrote earliest is placed next. That is a
    total order over the ready nodes, so one plan always yields one schedule, and the schedule is
    the candidate's wherever the edges leave a choice. A node still waiting when the ready set
    empties sits on a cycle — its own component's, possibly one nothing else depends on — and is
    ``cycle``.
    """
    position = {node.key: index for index, node in enumerate(assignments)}
    waiting = {node.key: len(node.needs) for node in assignments}
    ready = [position[node.key] for node in assignments if not node.needs]
    heapq.heapify(ready)
    order: list[AssignmentSpec] = []
    while ready:
        node = assignments[heapq.heappop(ready)]
        order.append(node)
        for child in dependents[node.key]:
            waiting[child] -= 1
            if not waiting[child]:
                heapq.heappush(ready, position[child])
    if len(order) != len(assignments):
        raise PlanRejected("cycle")
    return order


def _require_depth(order: Sequence[AssignmentSpec]) -> None:
    """A longest chain of at most four nodes, or ``depth_exceeded``.

    Measured on a schedule that already proved acyclic, so every prerequisite of a node is
    earlier in the list: one pass gives each node the length of the longest chain that ends at
    it, and every component — the main one and each disconnected one — is covered because every
    node of every component is in the list. A four-node chain is inside the bound; a fifth node
    under it is not.
    """
    longest: dict[str, int] = {}
    for node in order:
        longest[node.key] = 1 + max((longest[need] for need in node.needs), default=0)
    if max(longest.values(), default=0) > MAX_PATH_NODES:
        raise PlanRejected("depth_exceeded")


def _require_budget(assignments: Sequence[AssignmentSpec], available: BudgetAmounts) -> None:
    """Every dimension summed over every node, within the budget, or ``budget_exceeded``.

    Optional nodes are summed like required ones: an optional step that runs spends from the same
    mission. A node's counts are lifetime ceilings for that assignment across its retries, so the
    sum is the whole plan's ceiling. Holds, reservation at dispatch and the claim-time recheck
    against the then-current budget belong to SOL-11.
    """
    totals: dict[str, int] = {
        "model_calls": sum(node.budget.model_calls for node in assignments),
        "tool_calls": sum(node.budget.tool_calls for node in assignments),
        "output_tokens": sum(node.budget.output_tokens for node in assignments),
    }
    for dimension in DIMENSIONS:
        if totals[dimension] > available.amount(dimension):
            raise PlanRejected("budget_exceeded")
