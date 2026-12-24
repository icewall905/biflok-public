"""The pure lifecycle decisions of a colony mission and the budget arithmetic behind them (SOL-11).

``biflok.colony.state`` decides what one assignment may become and when a mission is finished;
``biflok.colony.budget`` is the arithmetic over one mission's three ceilings. Neither opens a
connection, reads a clock, locks a row or calls a provider, so every case here is a synthetic
fixture: aware fixed UTC instants, invented counts, and hold identities that are counters rather
than lease tokens.

Two decisions are the caller's. Expiry is a comparison against ``deadline_at``, and the merged
code compares for itself in :func:`state.retry_ready_at` and :func:`budget.reserve`; both exclude
the instant the deadline names. Where the decision is handed in as ``expired=``, :func:`expired_at`
spells that same exclusive rule once so a case varies only its instants.

Nothing here needs a database, a mission row, a model, a device or a live action. SW-T20 owns
contention, recovery and stale completions once SOL-17's claim code lands.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from typing import get_args
from uuid import UUID

import pytest

from biflok.colony import budget, state
from biflok.colony.schema import (
    ASSIGNMENT_TERMINAL,
    MISSION_TERMINAL,
    AssignmentStatus,
    MissionStatus,
)

# One synthetic mission observed at a fixed instant, in SOL-10's ninety-second default window.
NOW = datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc)
DEADLINE = NOW + timedelta(seconds=budget.DEFAULT_DEADLINE_SECONDS)
A_MICROSECOND_BEFORE = DEADLINE - timedelta(microseconds=1)
A_MICROSECOND_AFTER = DEADLINE + timedelta(microseconds=1)
SETTLED_AT = NOW + timedelta(seconds=20)

# A hold's identity is an attempt's lease token in production; here it is a small counter.
FIRST_HOLD = UUID(int=21)
SECOND_HOLD = UUID(int=22)
THIRD_HOLD = UUID(int=23)

# A candidate's minimum demand is at least one unit of whatever dimension is short.
MINIMUM_DEMAND = budget.BudgetAmounts(model_calls=1)

ASSIGNMENT_STATUSES: tuple[AssignmentStatus, ...] = get_args(AssignmentStatus)
MISSION_STATUSES: tuple[MissionStatus, ...] = get_args(MissionStatus)
# The assignment states a persisted cancellation or a passed deadline may still change: not
# terminal (those are idempotent) and not running (a fence, not this decision, ends a run).
CHANGEABLE_ASSIGNMENT_STATUSES = tuple(
    status for status in ASSIGNMENT_STATUSES
    if status not in ASSIGNMENT_TERMINAL and status != "running"
)

# Keyword combinations a lifecycle decision has to survive, including all of them at once.
ASSIGNMENT_FLAG_SETS: tuple[dict[str, bool], ...] = (
    {},
    {"cancelled": True},
    {"expired": True},
    {"cancelled": True, "expired": True},
    {"retry_due": True},
)
MISSION_FLAG_SETS: tuple[dict[str, bool], ...] = (
    {},
    {"cancelled": True},
    {"expired": True},
    {"cancelled": True, "expired": True},
    {"has_usable_finding": True},
)


def expired_at(*, now: datetime, deadline_at: datetime) -> bool:
    """SOL-11's expiry is exclusive: at the instant the deadline names the clock has run out."""
    return now >= deadline_at


def readiness(
    status: AssignmentStatus,
    dependencies: Sequence[AssignmentStatus] = (),
    *,
    cancelled: bool = False,
    expired: bool = False,
    retry_due: bool = False,
) -> AssignmentStatus:
    """One call with this file's defaults, so a case spells out only what it varies."""
    return state.assignment_readiness(
        status, dependencies, cancelled=cancelled, expired=expired, retry_due=retry_due,
    )


def completion(
    status: MissionStatus,
    assignments: Sequence[tuple[bool, AssignmentStatus]] = (),
    *,
    cancelled: bool = False,
    expired: bool = False,
    has_usable_finding: bool = False,
) -> MissionStatus:
    """The same, for the mission-level decision."""
    return state.mission_completion(
        status,
        assignments,
        cancelled=cancelled,
        expired=expired,
        has_usable_finding=has_usable_finding,
    )


def amounts(**counts: int) -> budget.BudgetAmounts:
    return budget.BudgetAmounts(**counts)


def budget_state(**overrides: int) -> budget.BudgetState:
    """The documented default ceilings, with this case's held and spent counters over them."""
    counters: dict[str, int] = {
        "max_model_calls": budget.DEFAULT_MAX_MODEL_CALLS,
        "max_tool_calls": budget.DEFAULT_MAX_TOOL_CALLS,
        "max_output_tokens": budget.DEFAULT_MAX_OUTPUT_TOKENS,
    }
    counters.update(overrides)
    return budget.BudgetState(**counters)


def admit(
    current: budget.BudgetState,
    want: budget.BudgetAmounts,
    *,
    now: datetime = NOW,
    deadline_at: datetime = DEADLINE,
    reservation_id: UUID = FIRST_HOLD,
) -> tuple[budget.BudgetState, budget.Reservation]:
    return budget.reserve(
        current, want, deadline_at=deadline_at, now=now, reservation_id=reservation_id,
    )


class TestTheExpiryRule:
    """The deadline is exclusive, and the two places that compare for themselves agree."""

    def test_the_instant_the_deadline_names_has_already_expired(self):
        assert expired_at(now=DEADLINE, deadline_at=DEADLINE) is True

    def test_a_microsecond_before_the_deadline_has_not_expired(self):
        assert expired_at(now=A_MICROSECOND_BEFORE, deadline_at=DEADLINE) is False

    def test_a_microsecond_after_the_deadline_has_expired(self):
        assert expired_at(now=A_MICROSECOND_AFTER, deadline_at=DEADLINE) is True

    def test_the_budget_admits_a_microsecond_before_and_refuses_at_the_deadline(self):
        admitted, _ = admit(budget_state(), amounts(model_calls=1), now=A_MICROSECOND_BEFORE)
        assert admitted.held("model_calls") == 1
        with pytest.raises(budget.BudgetExpired) as caught:
            admit(budget_state(), amounts(model_calls=1), now=DEADLINE)
        assert caught.value.deadline_at == DEADLINE
        assert caught.value.now == DEADLINE

    @pytest.mark.parametrize("status", CHANGEABLE_ASSIGNMENT_STATUSES)
    def test_an_expired_node_that_is_neither_terminal_nor_running_times_out(self, status):
        assert readiness(status, expired=True) == "timed_out"

    def test_an_expired_retry_times_out_rather_than_waiting_for_its_delay(self):
        assert readiness("retryable", ["succeeded"], retry_due=False, expired=True) == "timed_out"


class TestAssignmentReadiness:
    """One assignment's next state, from its own state and its dependencies' states (SOL-11 §1)."""

    def test_a_queued_root_with_no_dependencies_is_ready(self):
        assert readiness("queued", []) == "ready"

    def test_a_ready_root_with_no_dependencies_stays_ready(self):
        assert readiness("ready", []) == "ready"

    def test_dependencies_that_all_succeeded_make_the_node_ready(self):
        assert readiness("queued", ["succeeded", "succeeded"]) == "ready"

    @pytest.mark.parametrize("status", ("queued", "ready", "retryable"))
    @pytest.mark.parametrize("dependency", ("failed", "blocked", "cancelled", "timed_out"))
    def test_a_failed_blocked_cancelled_or_timed_out_dependency_blocks(self, status, dependency):
        assert readiness(status, ["succeeded", dependency]) == "blocked"

    @pytest.mark.parametrize("dependency", ASSIGNMENT_STATUSES)
    def test_only_a_terminal_non_success_blocks_a_dependency(self, dependency):
        outcome = readiness("queued", [dependency])
        if dependency in ASSIGNMENT_TERMINAL and dependency != "succeeded":
            assert outcome == "blocked"
        else:
            assert outcome != "blocked"

    def test_a_succeeded_dependency_is_terminal_and_not_a_blocker(self):
        # The one terminal state that is not a blocker: succeeded releases the dependents.
        assert readiness("queued", ["succeeded"]) == "ready"

    def test_an_unfinished_dependency_leaves_the_node_queued(self):
        assert readiness("queued", ["queued"]) == "queued"

    def test_a_running_dependency_leaves_the_node_queued(self):
        assert readiness("queued", ["running"]) == "queued"

    def test_one_unfinished_dependency_holds_a_node_with_one_finished(self):
        assert readiness("queued", ["succeeded", "queued"]) == "queued"

    def test_a_retry_whose_ready_at_has_not_arrived_stays_retryable(self):
        assert readiness("retryable", ["succeeded"], retry_due=False) == "retryable"

    def test_a_retry_whose_ready_at_has_arrived_is_ready(self):
        assert readiness("retryable", ["succeeded"], retry_due=True) == "ready"

    def test_a_due_retry_still_waits_for_an_unfinished_dependency(self):
        assert readiness("retryable", ["queued"], retry_due=True) == "queued"

    def test_a_due_retry_with_no_dependencies_is_ready(self):
        assert readiness("retryable", [], retry_due=True) == "ready"

    @pytest.mark.parametrize("status", CHANGEABLE_ASSIGNMENT_STATUSES)
    @pytest.mark.parametrize("expired", (True, False))
    def test_a_persisted_cancellation_wins_over_expiry(self, status, expired):
        assert readiness(status, ["succeeded"], cancelled=True, expired=expired) == "cancelled"

    def test_a_persisted_cancellation_wins_over_a_ready_plan(self):
        assert readiness("queued", [], cancelled=True) == "cancelled"

    def test_a_persisted_cancellation_wins_over_a_failed_dependency(self):
        # §3 finalizes every node as cancelled; the dependency failure is not re-reported.
        assert readiness("queued", ["failed"], cancelled=True) == "cancelled"

    @pytest.mark.parametrize("status", (*sorted(ASSIGNMENT_TERMINAL), "running"))
    @pytest.mark.parametrize("flags", ASSIGNMENT_FLAG_SETS)
    @pytest.mark.parametrize("dependencies", ((), ("failed",), ("succeeded",)))
    def test_terminal_and_running_nodes_are_left_unchanged(self, status, flags, dependencies):
        # Terminal idempotence, and a run that a fence, not this decision, has to end.
        assert readiness(status, dependencies, **flags) == status

    def test_the_order_of_the_dependencies_does_not_change_the_answer(self):
        assert readiness("queued", ["succeeded", "failed"]) == readiness(
            "queued", ["failed", "succeeded"],
        ) == "blocked"


class TestRetryReadyAt:
    """SOL-11 §2: one second after the first attempt, three after the second, three at most."""

    def test_the_first_retry_is_one_second_after_the_failure(self):
        assert state.retry_ready_at(failed_attempt=1, now=NOW, deadline_at=DEADLINE) == (
            NOW + timedelta(seconds=1)
        )

    def test_the_second_retry_is_three_seconds_after_the_failure(self):
        assert state.retry_ready_at(failed_attempt=2, now=NOW, deadline_at=DEADLINE) == (
            NOW + timedelta(seconds=3)
        )

    def test_the_offset_keeps_the_instant_aware(self):
        ready = state.retry_ready_at(failed_attempt=1, now=NOW, deadline_at=DEADLINE)
        assert ready is not None
        assert ready.utcoffset() == timedelta(0)

    def test_a_third_attempt_is_not_scheduled(self):
        assert state.retry_ready_at(failed_attempt=3, now=NOW, deadline_at=DEADLINE) is None

    @pytest.mark.parametrize("failed_attempt", (0, 4, -1))
    def test_an_attempt_the_ceiling_does_not_name_is_not_scheduled(self, failed_attempt):
        assert (
            state.retry_ready_at(failed_attempt=failed_attempt, now=NOW, deadline_at=DEADLINE)
            is None
        )

    @pytest.mark.parametrize("failed_attempt,seconds", ((1, 1), (2, 3)))
    def test_a_retry_that_would_land_past_the_deadline_is_not_scheduled(
        self, failed_attempt, seconds,
    ):
        now = DEADLINE - timedelta(seconds=seconds) + timedelta(microseconds=1)
        assert (
            state.retry_ready_at(failed_attempt=failed_attempt, now=now, deadline_at=DEADLINE)
            is None
        )

    @pytest.mark.parametrize("failed_attempt,seconds", ((1, 1), (2, 3)))
    def test_a_retry_that_would_land_on_the_deadline_is_not_scheduled(
        self, failed_attempt, seconds,
    ):
        now = DEADLINE - timedelta(seconds=seconds)
        assert (
            state.retry_ready_at(failed_attempt=failed_attempt, now=now, deadline_at=DEADLINE)
            is None
        )

    @pytest.mark.parametrize("failed_attempt,seconds", ((1, 1), (2, 3)))
    def test_a_retry_a_microsecond_inside_the_deadline_is_scheduled(
        self, failed_attempt, seconds,
    ):
        now = DEADLINE - timedelta(seconds=seconds, microseconds=1)
        assert state.retry_ready_at(
            failed_attempt=failed_attempt, now=now, deadline_at=DEADLINE,
        ) == now + timedelta(seconds=seconds)

    def test_the_arguments_are_keyword_only(self):
        # SOL-11 names the call with keyword arguments, so the contract is keyword-only.
        with pytest.raises(TypeError):
            state.retry_ready_at(1, NOW, DEADLINE)  # type: ignore[misc]


class TestMissionCompletion:
    """When a mission is finished, and as what, from its current plan (SOL-11 §4)."""

    @pytest.mark.parametrize("status", ("queued", "running"))
    def test_a_live_running_assignment_defers_finalization(self, status):
        assert completion(status, [(True, "running")]) == "running"

    @pytest.mark.parametrize("status", ("queued", "running"))
    def test_a_live_running_assignment_defers_a_cancellation_too(self, status):
        assert completion(status, [(True, "running")], cancelled=True) == "running"

    def test_a_live_running_assignment_defers_an_expiry_too(self):
        assert completion("running", [(True, "running")], expired=True) == "running"

    def test_a_running_assignment_defers_even_beside_a_finished_sibling(self):
        assert completion("running", [(True, "succeeded"), (False, "running")]) == "running"

    def test_all_required_assignments_succeeded_is_succeeded(self):
        assert completion("running", [(True, "succeeded"), (True, "succeeded")]) == "succeeded"

    def test_a_finished_all_optional_plan_fails_closed(self):
        assert completion("running", [(False, "succeeded")], has_usable_finding=True) == "failed"

    def test_an_optional_failure_does_not_stop_a_success(self):
        assert completion("running", [(True, "succeeded"), (False, "failed")]) == "succeeded"

    @pytest.mark.parametrize("failure", ("failed", "blocked", "cancelled", "timed_out"))
    def test_a_required_failure_with_usable_evidence_is_partial(self, failure):
        assert completion("running", [(True, failure)], has_usable_finding=True) == "partial"

    @pytest.mark.parametrize("failure", ("failed", "blocked", "cancelled", "timed_out"))
    def test_a_required_failure_without_usable_evidence_is_failed(self, failure):
        assert completion("running", [(True, failure)], has_usable_finding=False) == "failed"

    def test_an_unusable_finding_does_not_make_a_partial(self):
        # A successful attempt wrote something, but it is not validated evidence for the
        # original request: the caller says so by leaving has_usable_finding false.
        assert completion("running", [(True, "failed")], has_usable_finding=False) == "failed"

    def test_usable_evidence_still_needs_a_required_non_success(self):
        assert completion(
            "running", [(True, "succeeded"), (True, "failed")], has_usable_finding=True,
        ) == "partial"

    def test_a_plan_with_nothing_left_running_after_cancellation_is_cancelled(self):
        assert completion("running", [(True, "cancelled")], cancelled=True) == "cancelled"

    def test_a_plan_with_nothing_left_running_after_expiry_times_out(self):
        assert completion("running", [(True, "succeeded")], expired=True) == "timed_out"

    def test_cancellation_wins_when_the_deadline_passed_too(self):
        assert completion(
            "running", [(True, "timed_out")], cancelled=True, expired=True,
        ) == "cancelled"

    def test_a_finished_plan_is_cancelled_rather_than_succeeded_after_a_request(self):
        assert completion("running", [(True, "succeeded")], cancelled=True) == "cancelled"

    @pytest.mark.parametrize("status", ("queued", "running", "awaiting_approval"))
    def test_a_plan_that_still_has_work_keeps_its_state(self, status):
        assert completion(status, [(True, "queued"), (True, "succeeded")]) == status

    @pytest.mark.parametrize("status", ("queued", "running", "awaiting_approval"))
    def test_an_empty_plan_keeps_its_state(self, status):
        assert completion(status, []) == status

    def test_awaiting_approval_keeps_its_state_whatever_the_plan_did(self):
        assert completion("awaiting_approval", [(True, "failed")]) == "awaiting_approval"

    def test_awaiting_approval_is_not_decided_by_usable_evidence(self):
        assert completion(
            "awaiting_approval", [(True, "succeeded")], has_usable_finding=True,
        ) == "awaiting_approval"

    def test_a_cancellation_request_terminalizes_an_awaiting_approval_mission(self):
        # §3 terminalizes on cancellation; §4 keeps awaiting_approval until SOL-15 resolves the
        # approval. The merged order terminalizes first, and this pins that order.
        assert completion("awaiting_approval", [], cancelled=True) == "cancelled"

    def test_an_expiry_terminalizes_an_empty_plan(self):
        # The same order at the deadline: an expired mission does not wait for a plan.
        assert completion("running", [], expired=True) == "timed_out"

    @pytest.mark.parametrize("status", sorted(MISSION_TERMINAL))
    @pytest.mark.parametrize("flags", MISSION_FLAG_SETS)
    @pytest.mark.parametrize("assignments", (((True, "running"),), ((True, "failed"),)))
    def test_a_terminal_mission_is_immutable(self, status, flags, assignments):
        assert completion(status, assignments, **flags) == status


class TestTheBudgetHelpers:
    """The arithmetic over one mission's row: ceilings, holds, spend and the three refusals."""

    def test_remaining_is_the_ceiling_minus_the_spend_minus_the_holds(self):
        current = budget_state(max_model_calls=10, spent_model_calls=3, reserved_model_calls=2)
        assert budget.remaining(current, "model_calls") == 5

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_remaining_is_the_whole_ceiling_when_nothing_is_held_or_spent(self, dimension):
        current = budget_state()
        assert budget.remaining(current, dimension) == current.ceiling(dimension)

    def test_remaining_clamps_at_zero_once_the_spend_is_past_the_ceiling(self):
        over = budget_state(max_model_calls=4, spent_model_calls=9, reserved_model_calls=2)
        assert budget.remaining(over, "model_calls") == 0

    @pytest.mark.parametrize("dimension", ("calls", "", "model_call", "spent_model_calls"))
    def test_an_unknown_dimension_is_refused(self, dimension):
        with pytest.raises(budget.InvalidBudgetInput):
            budget.remaining(budget_state(), dimension)

    def test_an_amounts_object_defaults_to_nothing(self):
        empty = budget.BudgetAmounts()
        assert (empty.model_calls, empty.tool_calls, empty.output_tokens) == (0, 0, 0)

    @pytest.mark.parametrize("field", budget.DIMENSIONS)
    @pytest.mark.parametrize("value", (-1, 1.0, True, "1", None))
    def test_an_amount_must_be_a_whole_non_negative_number(self, field, value):
        with pytest.raises(budget.InvalidBudgetInput):
            budget.BudgetAmounts(**{field: value})

    @pytest.mark.parametrize(
        "field", ("max_model_calls", "reserved_tool_calls", "spent_output_tokens"),
    )
    def test_every_counter_must_be_a_whole_non_negative_number(self, field):
        with pytest.raises(budget.InvalidBudgetInput):
            budget_state(**{field: -1})

    def test_a_state_and_its_amounts_are_frozen_values(self):
        current = budget_state()
        with pytest.raises(FrozenInstanceError):
            current.spent_model_calls = 1  # type: ignore[misc]
        with pytest.raises(FrozenInstanceError):
            amounts(model_calls=1).model_calls = 2  # type: ignore[misc]
        assert budget_state() == budget_state()

    def test_the_three_refusals_are_budget_errors(self):
        assert issubclass(budget.BudgetError, Exception)
        assert issubclass(budget.InvalidBudgetInput, budget.BudgetError)
        assert issubclass(budget.InvalidBudgetInput, ValueError)
        assert issubclass(budget.BudgetExceeded, budget.BudgetError)
        assert issubclass(budget.BudgetExpired, budget.BudgetError)

    def test_an_exceeded_refusal_names_the_dimension_and_the_shortfall(self):
        current = budget_state(max_model_calls=2, spent_model_calls=1)
        with pytest.raises(budget.BudgetExceeded) as caught:
            admit(current, amounts(model_calls=2), reservation_id=SECOND_HOLD)
        assert caught.value.dimension == "model_calls"
        assert caught.value.requested == 2
        assert caught.value.available == 1
        assert "model_calls" in str(caught.value)

    def test_an_expired_refusal_names_both_instants_it_compared(self):
        with pytest.raises(budget.BudgetExpired) as caught:
            admit(budget_state(), amounts(model_calls=1), now=A_MICROSECOND_AFTER)
        assert caught.value.deadline_at == DEADLINE
        assert caught.value.now == A_MICROSECOND_AFTER

    def test_an_invalid_input_refusal_names_the_value_it_refused(self):
        with pytest.raises(budget.InvalidBudgetInput) as caught:
            budget.remaining(budget_state(), "calls")
        assert "calls" in str(caught.value)


class TestBudgetExhaustion:
    """SOL-11 §2: a candidate short only because another attempt holds the units waits for the
    hold to settle, and is denied permanently only when its minimum demand still does not fit."""

    def test_a_hold_that_takes_every_last_unit_leaves_nothing(self):
        current, _ = admit(budget_state(max_model_calls=2), amounts(model_calls=2))
        assert current.held("model_calls") == 2
        assert budget.remaining(current, "model_calls") == 0

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_reserving_exactly_what_is_left_empties_that_dimension(self, dimension):
        current = budget_state(**{f"max_{dimension}": 5, f"spent_{dimension}": 2})
        held, _ = admit(current, amounts(**{dimension: 3}))
        assert budget.remaining(held, dimension) == 0
        with pytest.raises(budget.BudgetExceeded) as caught:
            admit(held, amounts(**{dimension: 1}), reservation_id=SECOND_HOLD)
        assert caught.value.available == 0

    def test_a_shortfall_while_another_attempt_holds_the_units_is_not_yet_a_refusal(self):
        current, first = admit(budget_state(max_model_calls=6), amounts(model_calls=4))
        current, second = admit(current, amounts(model_calls=2), reservation_id=SECOND_HOLD)
        assert budget.remaining(current, "model_calls") == 0
        with pytest.raises(budget.BudgetExceeded) as caught:
            admit(current, amounts(model_calls=3), reservation_id=THIRD_HOLD)
        assert caught.value.available == 0
        # The first attempt used one of the four calls it held; the rest comes back.
        after = budget.settle(
            current, first, started=True, now=SETTLED_AT, usage=amounts(model_calls=1),
        )
        assert after.spent("model_calls") == 1
        assert after.held("model_calls") == 2
        assert budget.remaining(after, "model_calls") == 3
        admitted, third = admit(after, amounts(model_calls=3), reservation_id=THIRD_HOLD)
        assert third.amounts == amounts(model_calls=3)
        assert admitted.held("model_calls") == 5
        assert budget.remaining(admitted, "model_calls") == 0
        assert second in admitted.reservations

    def test_budget_actually_spent_refuses_even_the_minimum_demand(self):
        current, first = admit(budget_state(max_model_calls=6), amounts(model_calls=4))
        current, second = admit(current, amounts(model_calls=2), reservation_id=SECOND_HOLD)
        after_first = budget.settle(
            current, first, started=True, now=SETTLED_AT, usage=amounts(model_calls=4),
        )
        spent = budget.settle(
            after_first, second, started=True, now=SETTLED_AT, usage=amounts(model_calls=2),
        )
        assert (spent.spent("model_calls"), spent.held("model_calls")) == (6, 0)
        assert budget.remaining(spent, "model_calls") == 0
        with pytest.raises(budget.BudgetExceeded) as caught:
            admit(spent, MINIMUM_DEMAND, reservation_id=THIRD_HOLD)
        assert (caught.value.requested, caught.value.available) == (1, 0)
        # Permanent, and the refusal costs nothing.
        assert spent.held("model_calls") == 0
        assert budget.remaining(spent, "model_calls") == 0

    def test_a_minimum_demand_that_still_fits_after_the_settle_is_admitted(self):
        current, first = admit(budget_state(max_model_calls=4), amounts(model_calls=3))
        after = budget.settle(
            current, first, started=True, now=SETTLED_AT, usage=amounts(model_calls=3),
        )
        assert budget.remaining(after, "model_calls") == 1
        admitted, _ = admit(after, MINIMUM_DEMAND, reservation_id=SECOND_HOLD)
        assert budget.remaining(admitted, "model_calls") == 0

    def test_an_overage_settlement_leaves_nothing_for_the_next_candidate(self):
        current, first = admit(budget_state(max_model_calls=3), amounts(model_calls=2))
        after = budget.settle(
            current, first, started=True, now=SETTLED_AT, usage=amounts(model_calls=5),
        )
        assert after.spent("model_calls") == 5
        assert budget.remaining(after, "model_calls") == 0
        with pytest.raises(budget.BudgetExceeded):
            admit(after, MINIMUM_DEMAND, reservation_id=SECOND_HOLD)


class TestSettlementIdentity:
    """A settlement releases the hold it names, and only that one.

    Holds are identified by their reservation ID, never by their amounts, so a settlement retry
    that arrives after its hold is gone releases nothing. It cannot release an identically sized
    hold belonging to another attempt, and it cannot charge twice.
    """

    def two_identical_holds(self) -> tuple[
        budget.BudgetState, budget.Reservation, budget.Reservation,
    ]:
        want = amounts(model_calls=2, tool_calls=1, output_tokens=20)
        once, first = admit(budget_state(), want)
        twice, second = admit(once, want, reservation_id=SECOND_HOLD)
        return twice, first, second

    def test_two_identical_holds_are_counted_separately(self):
        held, first, second = self.two_identical_holds()
        assert held.reservations == (first, second)
        assert first.amounts == second.amounts
        assert first.reservation_id != second.reservation_id
        assert held.held("model_calls") == 4
        assert budget.remaining(held, "model_calls") == budget.DEFAULT_MAX_MODEL_CALLS - 4

    def test_settling_one_hold_leaves_the_identical_other_untouched(self):
        held, first, second = self.two_identical_holds()
        after = budget.settle(held, first, started=True, now=SETTLED_AT, usage=amounts())
        assert after.reservations == (second,)
        assert after.held("model_calls") == second.amount("model_calls") == 2
        assert after.held("tool_calls") == second.amount("tool_calls") == 1
        assert after.held("output_tokens") == second.amount("output_tokens") == 20

    def test_remaining_is_exact_after_settling_one_of_two_identical_holds(self):
        held, first, second = self.two_identical_holds()
        after = budget.settle(held, first, started=True, now=SETTLED_AT, usage=amounts())
        # Nothing was charged, and the only units gone from each dimension are the surviving hold.
        for dimension in budget.DIMENSIONS:
            assert after.spent(dimension) == 0
            assert budget.remaining(after, dimension) == (
                after.ceiling(dimension) - second.amount(dimension)
            )
        assert budget.remaining(after, "model_calls") == budget.DEFAULT_MAX_MODEL_CALLS - 2
        assert budget.remaining(after, "tool_calls") == budget.DEFAULT_MAX_TOOL_CALLS - 1
        assert budget.remaining(after, "output_tokens") == budget.DEFAULT_MAX_OUTPUT_TOKENS - 20

    def test_only_the_settled_attempts_own_usage_is_charged(self):
        held, first, _ = self.two_identical_holds()
        after = budget.settle(
            held, first, started=True, now=SETTLED_AT,
            usage=amounts(model_calls=1, tool_calls=1, output_tokens=5),
        )
        assert after.spent("model_calls") == 1
        assert after.held("model_calls") == 2
        assert budget.remaining(after, "model_calls") == budget.DEFAULT_MAX_MODEL_CALLS - 1 - 2

    def test_the_retried_settlement_releases_nothing_and_charges_nothing_more(self):
        held, first, second = self.two_identical_holds()
        once = budget.settle(
            held, first, started=True, now=SETTLED_AT, usage=amounts(model_calls=1),
        )
        again = budget.settle(
            once, first, started=True, now=SETTLED_AT, usage=amounts(model_calls=1),
        )
        assert again is once
        assert again.reservations == (second,)
        assert (again.held("model_calls"), again.spent("model_calls")) == (2, 1)

    def test_the_untouched_hold_still_settles_its_own_amounts(self):
        held, first, second = self.two_identical_holds()
        after = budget.settle(held, first, started=True, now=SETTLED_AT, usage=amounts())
        last = budget.settle(after, second, started=True, now=SETTLED_AT, usage=second.amounts)
        assert last.reservations == ()
        assert last.held("model_calls") == 0
        assert last.spent("model_calls") == 2
        assert budget.remaining(last, "model_calls") == budget.DEFAULT_MAX_MODEL_CALLS - 2

    def test_an_identity_that_is_already_active_cannot_be_reserved_again(self):
        held, _, _ = self.two_identical_holds()
        with pytest.raises(budget.InvalidBudgetInput, match="already active"):
            admit(held, amounts(model_calls=1), reservation_id=SECOND_HOLD)

    def test_a_hold_that_disagrees_with_the_recorded_one_is_refused(self):
        held, first, _ = self.two_identical_holds()
        impostor = budget.Reservation(
            reservation_id=FIRST_HOLD,
            amounts=amounts(model_calls=1),
            reserved_at=NOW,
            deadline_at=DEADLINE,
        )
        with pytest.raises(budget.InvalidBudgetInput, match="does not match"):
            budget.settle(held, impostor, started=True, now=SETTLED_AT)
        # The hold it tried to stand in for is still settleable, and still worth its own size.
        assert budget.settle(held, first, started=True, now=SETTLED_AT).held("model_calls") == 2


class TestSettlementCharges:
    """What a settlement charges, and what a refusal leaves behind (SOL-10's zero and overage)."""

    def test_zero_usage_returns_the_whole_hold(self):
        held, reservation = admit(
            budget_state(), amounts(model_calls=3, tool_calls=2, output_tokens=50),
        )
        after = budget.settle(held, reservation, started=True, now=SETTLED_AT, usage=amounts())
        for dimension in budget.DIMENSIONS:
            assert after.held(dimension) == 0
            assert after.spent(dimension) == 0
            assert budget.remaining(after, dimension) == budget_state().ceiling(dimension)

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_an_overage_is_charged_past_the_ceiling(self, dimension):
        current = budget_state(**{f"max_{dimension}": 5})
        held, reservation = admit(current, amounts(**{dimension: 4}))
        after = budget.settle(
            held, reservation, started=True, now=SETTLED_AT, usage=amounts(**{dimension: 9}),
        )
        assert after.spent(dimension) == 9
        assert after.held(dimension) == 0
        assert budget.remaining(after, dimension) == 0

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_an_unknown_usage_charges_the_whole_hold(self, dimension):
        current = budget_state(**{f"max_{dimension}": 5})
        held, reservation = admit(current, amounts(**{dimension: 3}))
        after = budget.settle(held, reservation, started=True, now=SETTLED_AT)
        assert after.spent(dimension) == 3
        assert after.held(dimension) == 0

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_an_attempt_that_never_started_returns_its_hold(self, dimension):
        current = budget_state(**{f"max_{dimension}": 5})
        held, reservation = admit(current, amounts(**{dimension: 3}))
        after = budget.settle(held, reservation, started=False, now=SETTLED_AT)
        assert after.spent(dimension) == 0
        assert after.held(dimension) == 0
        assert budget.remaining(after, dimension) == 5

    def test_a_refused_admission_leaves_the_state_untouched(self):
        current = budget_state(max_model_calls=2)
        with pytest.raises(budget.BudgetExceeded):
            admit(current, amounts(model_calls=3))
        assert current.reservations == ()
        assert current.held("model_calls") == 0
        assert budget.remaining(current, "model_calls") == 2
        # The same value still admits what fits.
        admitted, _ = admit(current, amounts(model_calls=2))
        assert admitted.held("model_calls") == 2

    def test_a_refused_expired_admission_leaves_the_state_untouched(self):
        current = budget_state()
        with pytest.raises(budget.BudgetExpired):
            admit(current, amounts(model_calls=1), now=DEADLINE)
        assert current.reservations == ()
        for dimension in budget.DIMENSIONS:
            assert current.held(dimension) == 0
            assert budget.remaining(current, dimension) == current.ceiling(dimension)
        # A microsecond earlier the same request is admitted.
        admitted, _ = admit(current, amounts(model_calls=1), now=A_MICROSECOND_BEFORE)
        assert admitted.held("model_calls") == 1

    def test_a_refused_settlement_leaves_the_hold_settleable(self):
        held, reservation = admit(budget_state(max_model_calls=2), amounts(model_calls=2))
        with pytest.raises(budget.InvalidBudgetInput):
            budget.settle(
                held, reservation, started=False, now=SETTLED_AT, usage=amounts(model_calls=1),
            )
        assert held.held("model_calls") == 2
        settled = budget.settle(held, reservation, started=True, now=SETTLED_AT)
        assert settled.held("model_calls") == 0

    def test_a_settlement_that_precedes_its_own_hold_is_refused(self):
        held, reservation = admit(budget_state(), amounts(model_calls=1), now=SETTLED_AT)
        with pytest.raises(budget.InvalidBudgetInput):
            budget.settle(held, reservation, started=True, now=NOW)
        assert held.held("model_calls") == 1

    def test_a_settlement_after_the_deadline_still_records_the_spend(self):
        held, reservation = admit(budget_state(max_model_calls=2), amounts(model_calls=2))
        late = DEADLINE + timedelta(minutes=5)
        after = budget.settle(
            held, reservation, started=True, now=late, usage=amounts(model_calls=2),
        )
        assert after.spent("model_calls") == 2
        assert budget.remaining(after, "model_calls") == 0


def test_the_status_sets_this_file_reads_are_the_merged_ones() -> None:
    """A guard on the fixtures: the lifecycle sets are the schema's, not a copy of them."""
    assert set(MISSION_STATUSES) == {
        "queued", "running", "awaiting_approval", "succeeded", "partial", "failed",
        "cancelled", "timed_out",
    }
    assert set(ASSIGNMENT_STATUSES) == {
        "queued", "ready", "running", "retryable", "blocked", "succeeded", "failed",
        "cancelled", "timed_out",
    }
    assert MISSION_TERMINAL == {"succeeded", "partial", "failed", "cancelled", "timed_out"}
    assert ASSIGNMENT_TERMINAL == {"blocked", "succeeded", "failed", "cancelled", "timed_out"}
