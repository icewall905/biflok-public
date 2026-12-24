"""The budget arithmetic of one colony mission: ceilings, holds, spend and the deadline (SOL-10).

Every value here is a synthetic fixture: instants in the past, counts of a dozen units, and a
stand-in limits object that carries the three attributes SW-C03's ``BudgetLimits`` will carry.
Nothing in this file imports ``biflok.colony.schema``, opens a connection or offers a database —
``budget`` is pure arithmetic, and these tests hold it to the formula, the refusals and the
defaults SOL-10 names rather than to a table. That the two agree is SW-C02's and SOL-17's case.
"""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import ast
import inspect
from types import SimpleNamespace
from uuid import UUID

import pytest

from biflok.colony import budget

# One synthetic mission, ninety seconds long: the spec's default window.
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
DEADLINE = NOW + timedelta(seconds=budget.DEFAULT_DEADLINE_SECONDS)
BEFORE_THE_DEADLINE = DEADLINE - timedelta(seconds=1)
AFTER_THE_DEADLINE = DEADLINE + timedelta(seconds=1)
# A settlement instant inside the window, and one long after the mission's clock ran out.
SETTLED_AT = NOW + timedelta(seconds=30)
LONG_AFTER_THE_DEADLINE = AFTER_THE_DEADLINE + timedelta(minutes=5)

# A hold's identity, as a lease token would supply one. Not a real token: a counter.
HOLD_ID = UUID(int=1)
OTHER_HOLD_ID = UUID(int=2)

# A spare ceiling on the dimensions a case does not vary, so each case isolates one dimension.
SPARE = 100


def default_state(**overrides: int) -> budget.BudgetState:
    """The state an owner who supplies no budget of their own gets: the four documented defaults."""
    ceilings = {
        "max_model_calls": budget.DEFAULT_MAX_MODEL_CALLS,
        "max_tool_calls": budget.DEFAULT_MAX_TOOL_CALLS,
        "max_output_tokens": budget.DEFAULT_MAX_OUTPUT_TOKENS,
    }
    ceilings.update(overrides)
    return budget.BudgetState(**ceilings)


def state_of(dimension: str, *, ceiling: int, spent: int = 0, reserved: int = 0) -> budget.BudgetState:
    """One dimension's ceiling, spend and hold; the other two stay out of the way."""
    counters = {f"max_{other}": SPARE for other in budget.DIMENSIONS}
    counters[f"max_{dimension}"] = ceiling
    counters[f"spent_{dimension}"] = spent
    counters[f"reserved_{dimension}"] = reserved
    return budget.BudgetState(**counters)


def admit(
    state: budget.BudgetState,
    want: budget.BudgetAmounts,
    *,
    now: datetime = NOW,
    deadline_at: datetime = DEADLINE,
    reservation_id: UUID = HOLD_ID,
) -> tuple[budget.BudgetState, budget.Reservation]:
    """Reserve with this file's fixture instants, so a case only spells out what it varies."""
    return budget.reserve(
        state, want, deadline_at=deadline_at, now=now, reservation_id=reservation_id,
    )


def amounts(**counts: int) -> budget.BudgetAmounts:
    return budget.BudgetAmounts(**counts)


class TestTheDefaults:
    def test_the_ceilings_are_the_four_the_spec_names(self):
        assert budget.DEFAULT_MAX_MODEL_CALLS == 12
        assert budget.DEFAULT_MAX_TOOL_CALLS == 16
        assert budget.DEFAULT_MAX_OUTPUT_TOKENS == 2_048
        assert budget.DEFAULT_DEADLINE_SECONDS == 90
        assert budget.DIMENSIONS == ("model_calls", "tool_calls", "output_tokens")

    def test_a_default_state_holds_nothing_spends_nothing_and_has_every_unit_left(self):
        state = default_state()
        for dimension in budget.DIMENSIONS:
            assert state.held(dimension) == 0
            assert state.spent(dimension) == 0
            assert budget.remaining(state, dimension) == state.ceiling(dimension)
        assert budget.remaining(state, "model_calls") == 12
        assert budget.remaining(state, "tool_calls") == 16
        assert budget.remaining(state, "output_tokens") == 2_048


class TestFromLimits:
    def test_it_takes_the_three_ceilings_swc03_will_expose(self):
        class StandInLimits:
            """SW-C03's BudgetLimits shape: three ceilings, nothing else that matters here."""

            max_model_calls = 7
            max_tool_calls = 9
            max_output_tokens = 300

        state = budget.BudgetState.from_limits(StandInLimits())
        assert state == budget.BudgetState(
            max_model_calls=7, max_tool_calls=9, max_output_tokens=300,
        )
        assert state.held("model_calls") == 0
        assert state.spent("output_tokens") == 0

    def test_it_binds_by_attribute_name_to_any_object_that_carries_them(self):
        namespace = SimpleNamespace(max_model_calls=1, max_tool_calls=2, max_output_tokens=3)
        assert budget.BudgetState.from_limits(namespace) == budget.BudgetState(1, 2, 3)

    def test_an_object_without_the_ceilings_is_refused_by_name(self):
        with pytest.raises(budget.InvalidBudgetInput, match="max_model_calls"):
            budget.BudgetState.from_limits(object())
        missing_one = SimpleNamespace(max_model_calls=1, max_tool_calls=2)
        with pytest.raises(budget.InvalidBudgetInput, match="max_output_tokens"):
            budget.BudgetState.from_limits(missing_one)

    @pytest.mark.parametrize("ceiling", [-1, 2.0, True, "12", None])
    def test_a_ceiling_that_is_not_a_whole_non_negative_number_is_refused(self, ceiling: object):
        limits = SimpleNamespace(max_model_calls=ceiling, max_tool_calls=2, max_output_tokens=3)
        with pytest.raises(budget.InvalidBudgetInput):
            budget.BudgetState.from_limits(limits)


class TestTheState:
    def test_it_is_frozen_so_arithmetic_cannot_rewrite_the_row(self):
        state = default_state()
        with pytest.raises(FrozenInstanceError):
            state.spent_model_calls = 1

    def test_two_states_with_the_same_counters_are_the_same_value(self):
        assert default_state() == default_state()
        assert default_state() != default_state(reserved_model_calls=1)

    @pytest.mark.parametrize("field", ["max_model_calls", "reserved_tool_calls", "spent_output_tokens"])
    @pytest.mark.parametrize("value", [-1, 1.5, True, "1", None])
    def test_every_counter_must_be_a_whole_non_negative_number(self, field: str, value: object):
        counters = {
            "max_model_calls": 12, "max_tool_calls": 16, "max_output_tokens": 2048,
        }
        counters[field] = value
        with pytest.raises(budget.InvalidBudgetInput, match=field):
            budget.BudgetState(**counters)


class TestRemaining:
    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_it_is_the_ceiling_minus_the_spend_minus_the_holds(self, dimension: str):
        state = state_of(dimension, ceiling=10, spent=3, reserved=2)
        assert budget.remaining(state, dimension) == 5
        # The other dimensions are untouched by that one's arithmetic.
        for other in budget.DIMENSIONS:
            if other != dimension:
                assert budget.remaining(state, other) == SPARE

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_it_clamps_at_zero_when_the_spend_alone_is_past_the_ceiling(self, dimension: str):
        assert budget.remaining(state_of(dimension, ceiling=10, spent=25), dimension) == 0
        assert budget.remaining(state_of(dimension, ceiling=10, spent=10, reserved=5), dimension) == 0

    def test_three_dimensions_with_different_counts_are_three_different_answers(self):
        state = budget.BudgetState(
            max_model_calls=12, max_tool_calls=16, max_output_tokens=2048,
            reserved_model_calls=4, spent_model_calls=1,
            reserved_tool_calls=5, spent_tool_calls=2,
            reserved_output_tokens=6, spent_output_tokens=3,
        )
        assert budget.remaining(state, "model_calls") == 7
        assert budget.remaining(state, "tool_calls") == 9
        assert budget.remaining(state, "output_tokens") == 2039

    @pytest.mark.parametrize("dimension", ["model_call", "max_model_calls", "", "output_tokens "])
    def test_an_unknown_dimension_is_refused(self, dimension: str):
        with pytest.raises(budget.InvalidBudgetInput, match="dimension"):
            budget.remaining(default_state(), dimension)

    def test_something_that_is_not_a_state_is_refused_as_input(self):
        with pytest.raises(budget.InvalidBudgetInput, match="state"):
            budget.remaining({"max_model_calls": 12}, "model_calls")


class TestAdmission:
    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_a_hold_moves_exactly_what_was_asked_for_out_of_remaining(self, dimension: str):
        held, reservation = admit(default_state(), amounts(**{dimension: 3}))
        assert held.held(dimension) == 3
        assert held.spent(dimension) == 0
        assert budget.remaining(held, dimension) == default_state().ceiling(dimension) - 3
        assert reservation.amount(dimension) == 3
        # Rebuilt from the counters, the value is the row: the hold survived the round trip.
        assert budget.BudgetState(**{
            field: getattr(held, field) for field in budget.BudgetState.__dataclass_fields__
        }) == held

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_reserving_exactly_what_is_left_leaves_nothing(self, dimension: str):
        state = state_of(dimension, ceiling=5)
        held, reservation = admit(state, amounts(**{dimension: 5}))
        assert budget.remaining(held, dimension) == 0
        assert reservation.amount(dimension) == 5
        with pytest.raises(budget.BudgetExceeded) as refused:
            admit(held, amounts(**{dimension: 1}), reservation_id=OTHER_HOLD_ID)
        assert refused.value.dimension == dimension
        assert refused.value.requested == 1
        assert refused.value.available == 0

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_a_hold_that_does_not_fit_names_the_shortfall(self, dimension: str):
        state = state_of(dimension, ceiling=5, spent=2)
        with pytest.raises(budget.BudgetExceeded) as refused:
            admit(state, amounts(**{dimension: 4}))
        assert refused.value.dimension == dimension
        assert refused.value.requested == 4
        assert refused.value.available == 3
        assert str(refused.value).endswith("3 left in that dimension")

    def test_a_hold_is_admitted_when_every_dimension_fits(self):
        held, _ = admit(default_state(), amounts(model_calls=12, tool_calls=16, output_tokens=2048))
        for dimension in budget.DIMENSIONS:
            assert budget.remaining(held, dimension) == 0

    @pytest.mark.parametrize("now", [DEADLINE, AFTER_THE_DEADLINE, LONG_AFTER_THE_DEADLINE])
    def test_the_deadline_is_exclusive(self, now: datetime):
        with pytest.raises(budget.BudgetExpired) as refused:
            admit(default_state(), amounts(model_calls=1), now=now)
        assert refused.value.deadline_at == DEADLINE
        assert refused.value.now == now

    def test_a_hold_one_second_before_the_deadline_is_admitted(self):
        held, reservation = admit(default_state(), amounts(model_calls=1), now=BEFORE_THE_DEADLINE)
        assert reservation.reserved_at == BEFORE_THE_DEADLINE
        assert held.held("model_calls") == 1

    def test_a_hold_carries_its_identity_its_amounts_and_its_instants(self):
        held, reservation = admit(default_state(), amounts(model_calls=2, tool_calls=3, output_tokens=64))
        assert reservation.reservation_id == HOLD_ID
        assert reservation.amounts == amounts(model_calls=2, tool_calls=3, output_tokens=64)
        assert reservation.reserved_at == NOW
        assert reservation.deadline_at == DEADLINE
        assert held.held("model_calls") == 2

    def test_a_hold_without_an_identity_is_given_one(self):
        _, reservation = budget.reserve(
            default_state(), amounts(model_calls=1), deadline_at=DEADLINE, now=NOW,
        )
        assert isinstance(reservation.reservation_id, UUID)

    def test_a_zero_hold_is_admitted_and_occupies_nothing(self):
        held, reservation = admit(default_state(), amounts())
        assert held.reservations == (reservation,)
        for dimension in budget.DIMENSIONS:
            assert reservation.amount(dimension) == held.held(dimension) == 0

    def test_two_holds_are_counted_together(self):
        first, _ = admit(default_state(), amounts(model_calls=1, tool_calls=1, output_tokens=10))
        second, _ = admit(first, amounts(model_calls=1, tool_calls=1, output_tokens=10),
                          reservation_id=OTHER_HOLD_ID)
        assert second.held("model_calls") == 2
        assert second.held("tool_calls") == 2
        assert second.held("output_tokens") == 20
        assert budget.remaining(second, "output_tokens") == 2048 - 20

    def test_a_refused_admission_leaves_the_state_it_was_given(self):
        state = state_of("tool_calls", ceiling=5, spent=4)
        for want, kwargs in (
            (amounts(tool_calls=2), {}),
            (amounts(tool_calls=1), {"now": DEADLINE}),
        ):
            with pytest.raises(budget.BudgetError):
                admit(state, want, **kwargs)
            assert state == state_of("tool_calls", ceiling=5, spent=4)
            assert state.held("tool_calls") == 0


class TestSettlement:
    def test_actual_use_is_charged_and_the_hold_comes_back(self):
        held, reservation = admit(
            default_state(), amounts(model_calls=3, tool_calls=4, output_tokens=200),
        )
        settled = budget.settle(
            held, reservation, started=True, now=SETTLED_AT,
            usage=amounts(model_calls=2, tool_calls=4, output_tokens=150),
        )
        assert settled.spent("model_calls") == 2
        assert settled.spent("tool_calls") == 4
        assert settled.spent("output_tokens") == 150
        assert settled.held("model_calls") == 0
        assert budget.remaining(settled, "model_calls") == 10
        assert budget.remaining(settled, "tool_calls") == 12
        assert budget.remaining(settled, "output_tokens") == 1898

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_an_overage_is_charged_and_never_refused(self, dimension: str):
        state = state_of(dimension, ceiling=10)
        held, reservation = admit(state, amounts(**{dimension: 4}))
        over = budget.settle(
            held, reservation, started=True, now=SETTLED_AT, usage=amounts(**{dimension: 9}),
        )
        assert over.spent(dimension) == 9
        assert over.held(dimension) == 0
        assert budget.remaining(over, dimension) == 1
        # Past the ceiling entirely: the spend stands, and nothing further is admitted.
        past = budget.settle(
            held, reservation, started=True, now=SETTLED_AT, usage=amounts(**{dimension: 15}),
        )
        assert past.spent(dimension) == 15
        assert budget.remaining(past, dimension) == 0
        with pytest.raises(budget.BudgetExceeded):
            admit(past, amounts(**{dimension: 1}), reservation_id=OTHER_HOLD_ID)

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_unknown_use_charges_the_whole_hold(self, dimension: str):
        state = state_of(dimension, ceiling=10)
        held, reservation = admit(state, amounts(**{dimension: 6}))
        settled = budget.settle(held, reservation, started=True, now=SETTLED_AT)
        assert settled.spent(dimension) == 6
        assert settled.held(dimension) == 0
        assert budget.remaining(settled, dimension) == 4

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_an_attempt_that_never_started_comes_back_unspent(self, dimension: str):
        state = state_of(dimension, ceiling=10)
        held, reservation = admit(state, amounts(**{dimension: 6}))
        released = budget.settle(held, reservation, started=False, now=SETTLED_AT)
        assert released.spent(dimension) == 0
        assert released.held(dimension) == 0
        assert budget.remaining(released, dimension) == 10

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_zero_use_is_charged_as_zero(self, dimension: str):
        state = state_of(dimension, ceiling=10)
        held, reservation = admit(state, amounts(**{dimension: 6}))
        settled = budget.settle(held, reservation, started=True, now=SETTLED_AT, usage=amounts())
        assert settled.spent(dimension) == 0
        assert settled.held(dimension) == 0

    @pytest.mark.parametrize("dimension", budget.DIMENSIONS)
    def test_settling_twice_releases_once_and_charges_once(self, dimension: str):
        state = state_of(dimension, ceiling=10)
        held, reservation = admit(state, amounts(**{dimension: 5}))
        once = budget.settle(
            held, reservation, started=True, now=SETTLED_AT, usage=amounts(**{dimension: 2}),
        )
        # The same settlement run twice against the same held state is the same value, once.
        again = budget.settle(
            held, reservation, started=True, now=SETTLED_AT, usage=amounts(**{dimension: 2}),
        )
        assert again == once
        assert again.spent(dimension) == 2
        assert again.held(dimension) == 0
        assert budget.remaining(again, dimension) == 8
        # Against the state it already produced, the hold is gone: nothing is released or charged.
        assert budget.settle(
            once, reservation, started=True, now=SETTLED_AT, usage=amounts(**{dimension: 2}),
        ) is once

    def test_two_holds_settle_back_to_back_without_underflow(self):
        first_state, first = admit(
            default_state(), amounts(model_calls=2, tool_calls=2, output_tokens=100),
        )
        second_state, second = admit(
            first_state, amounts(model_calls=3, tool_calls=1, output_tokens=50),
            reservation_id=OTHER_HOLD_ID,
        )
        after_second = budget.settle(
            second_state, second, started=True, now=SETTLED_AT,
            usage=amounts(model_calls=3, tool_calls=1, output_tokens=50),
        )
        after_first = budget.settle(
            after_second, first, started=True, now=SETTLED_AT,
            usage=amounts(model_calls=2, tool_calls=2, output_tokens=100),
        )
        for dimension in budget.DIMENSIONS:
            assert after_first.held(dimension) == 0
        assert after_first.spent("model_calls") == 5
        assert after_first.spent("tool_calls") == 3
        assert after_first.spent("output_tokens") == 150

    def test_retry_cannot_release_another_identically_sized_hold(self):
        want = amounts(model_calls=2, tool_calls=1, output_tokens=20)
        state, first = admit(default_state(), want)
        state, second = admit(state, want, reservation_id=OTHER_HOLD_ID)
        settled = budget.settle(state, first, started=True, now=SETTLED_AT)
        assert budget.settle(settled, first, started=True, now=SETTLED_AT) is settled
        assert settled.reservations == (second,)
        assert settled.held("model_calls") == 2
        assert settled.spent("model_calls") == 2
        with pytest.raises(budget.InvalidBudgetInput, match="already active"):
            admit(settled, want, reservation_id=OTHER_HOLD_ID)

    def test_a_settlement_after_the_deadline_still_records_the_spend(self):
        held, reservation = admit(default_state(), amounts(model_calls=1, output_tokens=40))
        settled = budget.settle(
            held, reservation, started=True, now=LONG_AFTER_THE_DEADLINE,
            usage=amounts(model_calls=1, output_tokens=40),
        )
        assert settled.spent("model_calls") == 1
        assert settled.spent("output_tokens") == 40
        assert settled.held("model_calls") == 0

    def test_use_cannot_be_known_for_an_attempt_that_never_started(self):
        held, reservation = admit(default_state(), amounts(model_calls=2))
        with pytest.raises(budget.InvalidBudgetInput, match="never started"):
            budget.settle(held, reservation, started=False, now=SETTLED_AT, usage=amounts())
        assert held.held("model_calls") == 2

    def test_a_settlement_cannot_precede_its_own_reservation(self):
        held, reservation = admit(default_state(), amounts(model_calls=2), now=SETTLED_AT)
        with pytest.raises(budget.InvalidBudgetInput, match="precedes"):
            budget.settle(held, reservation, started=True, now=NOW)
        assert held.held("model_calls") == 2

    def test_a_refused_settlement_leaves_the_hold_settleable(self):
        held, reservation = admit(default_state(), amounts(model_calls=2, output_tokens=10))
        counters = {field: getattr(held, field) for field in budget.BudgetState.__dataclass_fields__}
        for kwargs in (
            {"started": False, "usage": amounts(model_calls=1)},
            {"started": True, "now": NOW - timedelta(seconds=1)},
            {"started": 1},
        ):
            with pytest.raises(budget.InvalidBudgetInput):
                budget.settle(held, reservation, **{"now": SETTLED_AT, **kwargs})
            assert {field: getattr(held, field) for field in counters} == counters
        settled = budget.settle(held, reservation, started=True, now=SETTLED_AT)
        assert settled.spent("model_calls") == 2
        assert settled.spent("output_tokens") == 10
        assert settled.held("model_calls") == 0


class TestRefusedInput:
    @pytest.mark.parametrize("counts", [
        {"model_calls": -1}, {"tool_calls": -1}, {"output_tokens": -1},
        {"model_calls": 1.5}, {"tool_calls": True}, {"output_tokens": "1"},
    ])
    def test_an_amount_must_be_whole_and_non_negative(self, counts: dict):
        with pytest.raises(budget.InvalidBudgetInput):
            amounts(**counts)

    def test_zero_is_a_whole_non_negative_number(self):
        assert amounts(model_calls=0, tool_calls=0, output_tokens=0) == amounts()

    @pytest.mark.parametrize("naive", [
        datetime(2026, 12, 14, 12, 0),
        datetime(2026, 12, 14, 12, 1, 30),
    ])
    def test_a_naive_instant_is_refused_on_the_way_in_and_on_the_way_out(self, naive: datetime):
        with pytest.raises(budget.InvalidBudgetInput, match="timezone-aware"):
            admit(default_state(), amounts(model_calls=1), now=naive)
        with pytest.raises(budget.InvalidBudgetInput, match="timezone-aware"):
            admit(default_state(), amounts(model_calls=1), deadline_at=naive)
        held, reservation = admit(default_state(), amounts(model_calls=1))
        with pytest.raises(budget.InvalidBudgetInput, match="timezone-aware"):
            budget.settle(held, reservation, started=True, now=naive)

    @pytest.mark.parametrize("value", ["2026-12-14T12:00:00+00:00", 0, None])
    def test_an_instant_that_is_not_a_datetime_is_refused(self, value: object):
        with pytest.raises(budget.InvalidBudgetInput, match="datetime"):
            admit(default_state(), amounts(model_calls=1), now=value)

    @pytest.mark.parametrize("want", [1, None, {"model_calls": 1}, (1, 2, 3)])
    def test_a_request_that_is_not_an_amounts_is_refused(self, want: object):
        with pytest.raises(budget.InvalidBudgetInput, match="want"):
            admit(default_state(), want)

    @pytest.mark.parametrize("reservation", ["a hold", None, {"model_calls": 1}])
    def test_a_settlement_of_something_that_is_not_a_reservation_is_refused(self, reservation: object):
        with pytest.raises(budget.InvalidBudgetInput, match="reservation"):
            budget.settle(default_state(), reservation, started=True, now=SETTLED_AT)

    @pytest.mark.parametrize("started", [1, 0, "true", None])
    def test_the_started_assertion_must_be_a_boolean(self, started: object):
        held, reservation = admit(default_state(), amounts(model_calls=1))
        with pytest.raises(budget.InvalidBudgetInput, match="started"):
            budget.settle(held, reservation, started=started, now=SETTLED_AT)

    def test_a_hand_built_hold_cannot_predate_the_deadline_it_was_taken_under(self):
        with pytest.raises(budget.InvalidBudgetInput, match="deadline"):
            budget.Reservation(
                reservation_id=HOLD_ID, amounts=amounts(model_calls=1),
                reserved_at=DEADLINE, deadline_at=DEADLINE,
            )

    @pytest.mark.parametrize("reservation_id", ["a-lease-token", 1, None])
    def test_a_hold_identity_that_is_not_a_uuid_is_refused(self, reservation_id: object):
        with pytest.raises(budget.InvalidBudgetInput, match="reservation_id"):
            budget.Reservation(
                reservation_id=reservation_id, amounts=amounts(model_calls=1),
                reserved_at=NOW, deadline_at=DEADLINE,
            )


class TestTheModuleItself:
    """The purity the spec asks for, checked on the module rather than promised in a docstring."""

    def test_nothing_here_reads_a_clock(self):
        tree = ast.parse(inspect.getsource(budget))
        clock_reads = [
            node.func.attr for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"now", "utcnow", "today", "time", "monotonic"}
        ]
        assert clock_reads == []

    def test_nothing_here_reaches_a_database_or_a_schema(self):
        tree = ast.parse(inspect.getsource(budget))
        imported = {
            alias.name.split(".")[0]
            for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
        } | {
            node.module.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
        }
        assert imported == {"__future__", "dataclasses", "datetime", "typing", "uuid"}
