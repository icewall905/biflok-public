"""Budget arithmetic for one colony mission: three ceilings, their holds and their spend (SOL-10).

The persisted shape is the single ``colony_budgets`` row of
``migrations/versions/0040_colony_missions.py``: one ceiling per resource and, for each resource,
a ``reserved_`` hold and a ``spent_`` total. This module is the arithmetic over that row and
nothing else. It opens no connection, takes no row lock, writes no event and dispatches nothing.
The owner of the row (SOL-17) takes the lock, loads a :class:`BudgetState` from those counters,
admits with :func:`reserve`, records the outcome with :func:`settle` and writes the counters back
in the same transaction. Admission policy beyond the three ceilings — who may start a mission,
what it may act on, whether it was cancelled, how many attempts an assignment gets — is decided
by SOL-11/14/17 and is not decided here.

:func:`remaining` is the documented formula ``max(0, max - spent - reserved)`` for one dimension.
It is pure arithmetic and consults no clock; the wall-clock budget is the mission's
``deadline_at``, which :func:`reserve` is handed explicitly and compares with an explicit ``now``.
Nothing in this module reads ``datetime.now()``, so a test or a replay fixes the instant it
checks. Settlement is deliberately not refused once the deadline has passed: an attempt that ran
into the deadline still spent what it spent, and the row has to say so.

Every value is a non-negative integer, matching the ``bigint`` columns and their
``CHECK (... >= 0)``. ``bool`` is refused rather than read as ``1``, and so is a float that happens
to be whole, because the counters come from SQL and from trusted server code, never from a
truthiness test. Both :class:`BudgetState` and :class:`Reservation` are frozen: a refused
admission or settlement raises before a value is built, so the state the caller passed in is the
state it still has. Settlement releases a hold at most once — a repeated settlement finds no hold
to release, records no second charge and returns the state it was given — so a retried write
cannot drive ``reserved_*`` below zero.

The six counter field names are the ``colony_budgets`` column names, so the row, SW-C02's
``BudgetRecord`` and :class:`BudgetState` line up field for field. The three ceilings are taken
from any object that exposes them (:meth:`BudgetState.from_limits`), which binds this arithmetic
to SW-C03's ``BudgetLimits`` without importing it: this module imports no schema, no model and no
database, and nothing about ownership or atomicity lives here.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, Literal, TypeVar, cast
from uuid import UUID, uuid4

__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "DEFAULT_MAX_MODEL_CALLS",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MAX_TOOL_CALLS",
    "DIMENSIONS",
    "BudgetAmounts",
    "BudgetError",
    "BudgetExceeded",
    "BudgetExpired",
    "BudgetState",
    "InvalidBudgetInput",
    "Reservation",
    "remaining",
    "reserve",
    "settle",
]

# The three resources a mission spends, named exactly as the ``colony_budgets`` columns are.
Dimension = Literal["model_calls", "tool_calls", "output_tokens"]
DIMENSIONS: Final[tuple[Dimension, ...]] = ("model_calls", "tool_calls", "output_tokens")
# Every counter a row carries, in the order the columns are declared.
_COUNTER_FIELDS: Final[tuple[str, ...]] = tuple(
    f"{prefix}_{dimension}" for prefix in ("max", "reserved", "spent") for dimension in DIMENSIONS
)

# The default ceilings for one mission, as SOL-10 names them. They are ceilings, not allowances:
# a mission admitted under them can never spend more than a turn or a provider already allows, so
# they raise no existing per-turn or per-provider limit, and an owner who supplies no budget of
# their own gets the narrowest one the mission path can run with. ``DEFAULT_DEADLINE_SECONDS`` is
# the window length, not an instant: the caller derives ``deadline_at = now + that``, because
# nothing here reads a clock.
DEFAULT_MAX_MODEL_CALLS: Final[int] = 12
DEFAULT_MAX_TOOL_CALLS: Final[int] = 16
DEFAULT_MAX_OUTPUT_TOKENS: Final[int] = 2_048
DEFAULT_DEADLINE_SECONDS: Final[int] = 90

_Value = TypeVar("_Value")


class BudgetError(Exception):
    """A refusal. Raised before any value is built, so the caller's state is untouched."""


class InvalidBudgetInput(BudgetError, ValueError):
    """A value that is not a non-negative integer, an aware instant or a known dimension."""


class BudgetExceeded(BudgetError):
    """A reservation larger than what one dimension has left."""

    def __init__(self, dimension: Dimension, requested: int, available: int) -> None:
        super().__init__(
            f"reserving {requested} {dimension} exceeds the {available} left in that dimension"
        )
        self.dimension = dimension
        self.requested = requested
        self.available = available


class BudgetExpired(BudgetError):
    """An admission attempted at or after the mission's deadline."""

    def __init__(self, deadline_at: datetime, now: datetime) -> None:
        super().__init__(
            f"the deadline {deadline_at.isoformat()} had passed at {now.isoformat()}"
        )
        self.deadline_at = deadline_at
        self.now = now


def _count(value: object, field: str) -> int:
    """A whole, non-negative number of units, or a refusal that names the field."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidBudgetInput(f"{field} must be a whole number of units, not {value!r}")
    if value < 0:
        raise InvalidBudgetInput(f"{field} must not be negative, not {value}")
    return value


def _instant(value: object, field: str) -> datetime:
    """A timezone-aware instant. A naive one is refused, as the ``timestamptz`` columns are."""
    if not isinstance(value, datetime):
        raise InvalidBudgetInput(f"{field} must be a datetime, not {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidBudgetInput(f"{field} must be timezone-aware, not a naive {value!r}")
    return value


def _dimension(value: object) -> Dimension:
    """One of the three names, or a refusal that lists them."""
    if value not in DIMENSIONS:
        raise InvalidBudgetInput(
            f"unknown budget dimension {value!r}; expected one of {DIMENSIONS}"
        )
    return cast(Dimension, value)


def _typed(value: object, expected: type[_Value], field: str) -> _Value:
    """The value when it is the expected kind, so a refusal is ours, not an ``AttributeError``."""
    if not isinstance(value, expected):
        raise InvalidBudgetInput(
            f"{field} must be a {expected.__name__}, not {type(value).__name__}"
        )
    return value


@dataclass(frozen=True, slots=True)
class BudgetAmounts:
    """How much of each dimension one admission asks for, or one attempt actually used."""

    model_calls: int = 0
    tool_calls: int = 0
    output_tokens: int = 0

    def __post_init__(self) -> None:
        for dimension in DIMENSIONS:
            _count(getattr(self, dimension), dimension)

    def amount(self, dimension: Dimension) -> int:
        """The count this holds for one dimension."""
        return cast(int, getattr(self, _dimension(dimension)))


@dataclass(frozen=True, slots=True)
class BudgetState:
    """One mission's budget row: three ceilings, their holds and their spend.

    ``reservations`` identifies active holds. Rehydrate it from the durable attempt records
    alongside the aggregate counters before settling against a loaded database row.

    Frozen, so ``reserve`` and ``settle`` return a new value and a refusal leaves the caller's
    value exactly as it was. ``reserved_*`` is what outstanding admissions hold, ``spent_*`` is
    what settled attempts actually used; a settlement may push ``spent_* + reserved_*`` past
    ``max_*`` (an overage is charged, never refused), which is why the row's checks stop at
    ``>= 0`` and why :func:`remaining` clamps at zero.
    """

    max_model_calls: int
    max_tool_calls: int
    max_output_tokens: int
    reserved_model_calls: int = 0
    spent_model_calls: int = 0
    reserved_tool_calls: int = 0
    spent_tool_calls: int = 0
    reserved_output_tokens: int = 0
    spent_output_tokens: int = 0
    reservations: tuple[Reservation, ...] = ()

    def __post_init__(self) -> None:
        for field in _COUNTER_FIELDS:
            _count(getattr(self, field), field)

    @classmethod
    def from_limits(cls, limits: object) -> BudgetState:
        """The three ceilings of any object that exposes them, with nothing held or spent.

        The object is duck-typed on purpose: SW-C03's ``BudgetLimits`` carries exactly
        ``max_model_calls``, ``max_tool_calls`` and ``max_output_tokens``, and so does the
        ``colony_budgets`` row they become, so this binds to it by attribute name once it lands
        without either module importing the other. A missing attribute is a refusal, not a
        default, because a silently zeroed ceiling would admit nothing and look like a budget.
        """
        ceilings: dict[str, int] = {}
        for dimension in DIMENSIONS:
            field = f"max_{dimension}"
            try:
                value = getattr(limits, field)
            except AttributeError:
                raise InvalidBudgetInput(
                    f"{type(limits).__name__} has no {field}; a limits object exposes "
                    "max_model_calls, max_tool_calls and max_output_tokens"
                ) from None
            ceilings[field] = _count(value, field)
        return cls(
            max_model_calls=ceilings["max_model_calls"],
            max_tool_calls=ceilings["max_tool_calls"],
            max_output_tokens=ceilings["max_output_tokens"],
        )

    def ceiling(self, dimension: Dimension) -> int:
        """The maximum of one dimension."""
        return cast(int, getattr(self, f"max_{_dimension(dimension)}"))

    def held(self, dimension: Dimension) -> int:
        """What outstanding admissions hold of one dimension."""
        return cast(int, getattr(self, f"reserved_{_dimension(dimension)}"))

    def spent(self, dimension: Dimension) -> int:
        """What settled attempts used of one dimension."""
        return cast(int, getattr(self, f"spent_{_dimension(dimension)}"))


@dataclass(frozen=True, slots=True)
class Reservation:
    """One admission's hold, kept until it is settled against a loaded state.

    ``amounts`` is what the state gained in ``reserved_*``. ``reservation_id`` is the caller's
    identity for the hold — an attempt's lease token, for instance — and is the only value here
    that :func:`reserve` can mint on its own. ``reserved_at`` and ``deadline_at`` are the instants
    the admission was decided under, so a settlement can be checked against the instant it claims
    and a later stage can tell a hold that predates the deadline from one taken after it.
    """

    reservation_id: UUID
    amounts: BudgetAmounts
    reserved_at: datetime
    deadline_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.reservation_id, UUID):
            raise InvalidBudgetInput(
                f"reservation_id must be a UUID, not {type(self.reservation_id).__name__}"
            )
        if not isinstance(self.amounts, BudgetAmounts):
            raise InvalidBudgetInput(
                f"amounts must be a BudgetAmounts, not {type(self.amounts).__name__}"
            )
        _instant(self.reserved_at, "reserved_at")
        _instant(self.deadline_at, "deadline_at")
        if self.reserved_at >= self.deadline_at:
            raise InvalidBudgetInput(
                "a reservation is taken before the deadline it was admitted under, "
                f"not at {self.reserved_at.isoformat()} against {self.deadline_at.isoformat()}"
            )

    def amount(self, dimension: Dimension) -> int:
        """What this hold occupies of one dimension."""
        return self.amounts.amount(dimension)


def remaining(state: BudgetState, dimension: Dimension) -> int:
    """``max(0, max - spent - reserved)`` for one dimension.

    Pure arithmetic: no clock, no connection, no policy. It is deliberately not given an instant,
    because the formula in SOL-10 has none and the wall-clock question is answered by
    :func:`reserve`; asking ``remaining`` after a deadline returns the same number, and admission
    at that instant is what :class:`BudgetExpired` refuses.
    """
    state = _typed(state, BudgetState, "state")
    dimension = _dimension(dimension)
    return max(0, state.ceiling(dimension) - state.spent(dimension) - state.held(dimension))


def reserve(
    state: BudgetState,
    want: BudgetAmounts,
    *,
    deadline_at: datetime,
    now: datetime,
    reservation_id: UUID | None = None,
) -> tuple[BudgetState, Reservation]:
    """Admit ``want`` against ``state`` and return the held state with the reservation.

    Refused, leaving ``state`` untouched, when any dimension asks for more than
    :func:`remaining` reports for it, when ``now`` is at or after ``deadline_at``, or when an
    input is not a non-negative whole number of units. All three checks run before a value is
    built, so a refusal costs the caller nothing. The deadline is exclusive: at the deadline the
    mission's wall clock has run out, so nothing more is admitted.

    A zero request is admitted and holds nothing, which lets a caller record a decision without
    inventing a count. ``reservation_id`` is minted when omitted; pass one to keep the call
    replayable.
    """
    state = _typed(state, BudgetState, "state")
    want = _typed(want, BudgetAmounts, "want")
    deadline_at = _instant(deadline_at, "deadline_at")
    now = _instant(now, "now")
    if now >= deadline_at:
        raise BudgetExpired(deadline_at, now)
    for dimension in DIMENSIONS:
        available = remaining(state, dimension)
        requested = want.amount(dimension)
        if requested > available:
            raise BudgetExceeded(dimension, requested, available)
    reservation = Reservation(
        reservation_id=uuid4() if reservation_id is None else reservation_id,
        amounts=want,
        reserved_at=now,
        deadline_at=deadline_at,
    )
    if any(item.reservation_id == reservation.reservation_id for item in state.reservations):
        raise InvalidBudgetInput("reservation ID is already active")
    held = replace(
        state,
        reservations=(*state.reservations, reservation),
        **{
            f"reserved_{dimension}": state.held(dimension) + want.amount(dimension)
            for dimension in DIMENSIONS
        },
    )
    return held, reservation


def settle(
    state: BudgetState,
    reservation: Reservation,
    *,
    started: bool,
    now: datetime,
    usage: BudgetAmounts | None = None,
) -> BudgetState:
    """Release ``reservation`` from ``state`` and charge what the attempt used.

    ``started`` is the caller's assertion about the attempt and has no default, because the three
    cases differ and only the caller knows which one it is:

    * ``started=True, usage=BudgetAmounts(...)`` — the attempt ran and its use is known. The hold
      is released and the actual use is charged, including use above the hold: an overage is
      charged, never refused, and it leaves :func:`remaining` at zero.
    * ``started=True, usage=None`` — the attempt ran and its use is unknown. The full hold is
      charged: the units were spent, and releasing them unspent would hand them out twice.
    * ``started=False, usage=None`` — the attempt never started, and the caller asserts it. The
      hold is released with nothing charged.

    ``usage`` with ``started=False`` is a contradiction and is refused: use cannot be known for an
    attempt that did not start. A settlement may arrive after the deadline, and must: the spend
    already happened, so it is recorded. ``now`` must not precede ``reservation.reserved_at``.

    Settling a reservation whose hold the state no longer carries releases nothing and charges
    nothing — the settlement, or a release, already happened — and returns ``state`` unchanged.
    That is what keeps a retried settlement from driving ``reserved_*`` below zero or charging a
    second time. A different hold with the same amounts is left alone. Persist and rehydrate the
    identities under SOL-17's row lock.
    """
    state = _typed(state, BudgetState, "state")
    reservation = _typed(reservation, Reservation, "reservation")
    if not isinstance(started, bool):
        raise InvalidBudgetInput(f"started must be True or False, not {started!r}")
    now = _instant(now, "now")
    if usage is not None:
        usage = _typed(usage, BudgetAmounts, "usage")
        if not started:
            raise InvalidBudgetInput("use cannot be known for an attempt that never started")
    if now < reservation.reserved_at:
        raise InvalidBudgetInput(
            f"a settlement at {now.isoformat()} precedes its reservation at "
            f"{reservation.reserved_at.isoformat()}"
        )
    active = next((item for item in state.reservations if item.reservation_id == reservation.reservation_id), None)
    if active is None:
        return state
    if active != reservation:
        raise InvalidBudgetInput("reservation does not match the recorded hold")
    if any(state.held(dimension) < active.amount(dimension) for dimension in DIMENSIONS):
        raise InvalidBudgetInput("recorded hold exceeds reserved counters")
    counters: dict[str, int] = {}
    for dimension in DIMENSIONS:
        held = reservation.amount(dimension)
        if usage is not None:
            charged = usage.amount(dimension)
        elif started:
            charged = held
        else:
            charged = 0
        counters[f"reserved_{dimension}"] = state.held(dimension) - held
        counters[f"spent_{dimension}"] = state.spent(dimension) + charged
    return replace(state, reservations=tuple(item for item in state.reservations if item != active), **counters)
