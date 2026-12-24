"""Teams as data: validation and repository helpers.

A team is a reusable advisory configuration stored in ``teams``: 2-5 member bees, each
with a stance and a protocol role, a protocol (``debate``, ``red_team``,
``parallel_reconcile`` or ``review_board``), a round limit and a per-team budget. Writes
are ``definition_revisions`` rows of kind ``team`` with optimistic ``base_rev``, just
like bees, automations and packs.

This module is data and validation only. The runner and the action routes arrive in
later wave-2 tickets and call the helpers here. Database lookups for bee existence and
enabled state happen in :func:`validate_team`; the Pydantic models validate shape,
protocol roles, member counts and the budget cap without touching the database.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
import json
import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import revisions
from .revisions import Conflict, Saved
from .schema import (
    BEE_ID_PATTERN,
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    MAX_SECONDS,
    MAX_TOOL_CALLS,
    PersonKey,
    SeededFrom,
    reject_secrets,
)

TEAM_FIELDS = (
    "id, name, description, protocol, members, rounds, budget, owner_person, "
    "seeded_from, rev, created_at, updated_at"
)
TEAM_RUN_FIELDS = (
    "id, team_id, team_rev, person_key, question, status, round, thread_id, answer, "
    "dissent, stats, created_at, finished_at"
)

TEAM_MIN_MEMBERS = 2
TEAM_MAX_MEMBERS = 5
TEAM_MIN_ROUNDS = 1
TEAM_MAX_ROUNDS = 4
TEAM_DEFAULT_ROUNDS = 2
TEAM_DEFAULT_MODEL_CALLS = 16
TEAM_DEFAULT_SECONDS = 600
TEAM_MAX_QUESTION_CHARS = 2000
TEAM_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
TEAM_STATUSES = frozenset({"queued", "running", "done", "partial", "failed", "cancelled"})

TeamRole = Literal[
    "side_a", "side_b", "judge", "author", "critic", "reviewer", "reconciler", "member"
]
Protocol = Literal["debate", "red_team", "parallel_reconcile", "review_board"]

# protocol -> (allowed roles, role -> (minimum, exact maximum or None))
PROTOCOL_RULES: dict[str, tuple[frozenset[str], dict[str, tuple[int, int | None]]]] = {
    "debate": (
        frozenset({"side_a", "side_b", "judge"}),
        {"side_a": (1, None), "side_b": (1, None), "judge": (1, 1)},
    ),
    "red_team": (
        frozenset({"author", "critic"}),
        {"author": (1, 1), "critic": (1, None)},
    ),
    "parallel_reconcile": (
        frozenset({"member", "reconciler"}),
        {"member": (2, None), "reconciler": (1, 1)},
    ),
    "review_board": (
        frozenset({"author", "reviewer"}),
        {"author": (1, 1), "reviewer": (2, None)},
    ),
}


# Built-in household teams seeded at fresh install. Each is owned by the household
# (``owner_person`` is NULL) and seeded_from is its own id. Members reference the
# built-in bee ids from W2-02; a bee may appear twice when its stances differ.
TEAM_SEEDS: tuple[dict[str, Any], ...] = (
    {
        "id": "research-debate",
        "name": "Research debate",
        "description": (
            "Researcher argues both readings of the evidence; Verifier judges which case "
            "is stronger and names what remains uncertain."
        ),
        "protocol": "debate",
        "members": [
            {
                "bee_id": "scout", "role": "side_a",
                "stance": "argue for the strongest reading of the evidence",
            },
            {
                "bee_id": "scout", "role": "side_b",
                "stance": "look for what's missing or overstated",
            },
            {
                "bee_id": "verifier", "role": "judge",
                "stance": "weigh both sides fairly and name what remains uncertain",
            },
        ],
        "rounds": TEAM_DEFAULT_ROUNDS,
        "budget": {"model_calls": TEAM_DEFAULT_MODEL_CALLS, "seconds": TEAM_DEFAULT_SECONDS},
    },
    {
        "id": "plan-review",
        "name": "Plan review",
        "description": (
            "Planner drafts the plan; Biflok asks whether it will actually happen and "
            "Verifier checks whether anything is wrong or missing."
        ),
        "protocol": "review_board",
        "members": [
            {
                "bee_id": "planner", "role": "author",
                "stance": "draft a concrete plan with steps and owners",
            },
            {
                "bee_id": "coordinator", "role": "reviewer",
                "stance": "will it actually happen?",
            },
            {
                "bee_id": "verifier", "role": "reviewer",
                "stance": "is anything wrong or missing?",
            },
        ],
        "rounds": TEAM_DEFAULT_ROUNDS,
        "budget": {"model_calls": TEAM_DEFAULT_MODEL_CALLS, "seconds": TEAM_DEFAULT_SECONDS},
    },
    {
        "id": "purchase-decision",
        "name": "Purchase decision",
        "description": (
            "Researcher argues the reasons to buy and Kitchen argues cost and clutter; "
            "Planner makes a budget-minded call."
        ),
        "protocol": "debate",
        "members": [
            {
                "bee_id": "scout", "role": "side_a",
                "stance": "reasons to buy",
            },
            {
                "bee_id": "kitchen", "role": "side_b",
                "stance": "reasons not to, cost and clutter",
            },
            {
                "bee_id": "planner", "role": "judge",
                "stance": "budget-minded",
            },
        ],
        "rounds": TEAM_DEFAULT_ROUNDS,
        "budget": {"model_calls": TEAM_DEFAULT_MODEL_CALLS, "seconds": TEAM_DEFAULT_SECONDS},
    },
    {
        "id": "config-review",
        "name": "Config review",
        "description": (
            "Homelab proposes a configuration change; Monitor asks what could break and "
            "Verifier asks whether it is reversible."
        ),
        "protocol": "red_team",
        "members": [
            {
                "bee_id": "homelab", "role": "author",
                "stance": "propose the configuration change step by step",
            },
            {
                "bee_id": "sentinel", "role": "critic",
                "stance": "what could break?",
            },
            {
                "bee_id": "verifier", "role": "critic",
                "stance": "is it reversible?",
            },
        ],
        "rounds": TEAM_DEFAULT_ROUNDS,
        "budget": {"model_calls": TEAM_DEFAULT_MODEL_CALLS, "seconds": TEAM_DEFAULT_SECONDS},
    },
)
DEFAULT_TEAM_ID = "research-debate"


class TeamNotFound(LookupError):
    pass


class TeamRunNotFound(LookupError):
    pass


class TeamConflict(ValueError):
    """Raised when a team row moved while a revision write was in flight."""


class TeamMember(BaseModel):
    """One member bee in a team with its stance and protocol role."""

    model_config = ConfigDict(extra="forbid")

    bee_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)
    ]
    stance: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    role: TeamRole

    @field_validator("bee_id")
    @classmethod
    def _bee_slug(cls, value: str) -> str:
        if not BEE_ID_PATTERN.fullmatch(value):
            raise ValueError("A team member bee id must be a lowercase slug such as 'scout'")
        return value


class TeamBudget(BaseModel):
    """The team's budget: model calls and wall-clock seconds across the whole run."""

    model_config = ConfigDict(extra="forbid")

    model_calls: int = Field(default=TEAM_DEFAULT_MODEL_CALLS, ge=1)
    seconds: int = Field(default=TEAM_DEFAULT_SECONDS, ge=1)


class TeamDef(BaseModel):
    """The complete editable definition of one team."""

    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=41)]
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME_CHARS)
    ]
    description: str = ""
    protocol: Protocol
    members: list[TeamMember] = Field(
        min_length=TEAM_MIN_MEMBERS, max_length=TEAM_MAX_MEMBERS
    )
    rounds: int = Field(default=TEAM_DEFAULT_ROUNDS, ge=TEAM_MIN_ROUNDS, le=TEAM_MAX_ROUNDS)
    budget: TeamBudget = Field(default_factory=TeamBudget)
    owner_person: PersonKey | None = None
    seeded_from: SeededFrom | None = None
    rev: int = Field(default=1, ge=1)

    @field_validator("id")
    @classmethod
    def _id_slug(cls, value: str) -> str:
        if not TEAM_ID_PATTERN.fullmatch(value):
            raise ValueError("A team id is a lowercase slug such as 'kitchen-debate'")
        return value

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) > MAX_DESCRIPTION_CHARS:
            raise ValueError(
                f"A team description may be at most {MAX_DESCRIPTION_CHARS} characters"
            )
        return cleaned

    @model_validator(mode="after")
    def _validate(self) -> TeamDef:
        reject_secrets(self.model_dump(mode="python"), label="team")
        pairs = [(member.bee_id, member.role) for member in self.members]
        if len(set(pairs)) != len(pairs):
            raise ValueError("Team member (bee_id, role) pairs may not repeat")
        validate_protocol_members(self.protocol, self.members)
        check_budget_cap(self.budget, len(self.members))
        return self


class TeamPatch(BaseModel):
    """A partial team update; fields left unset keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME_CHARS)
    ] | None = None
    description: str | None = None
    protocol: Protocol | None = None
    members: list[TeamMember] | None = Field(
        default=None, min_length=TEAM_MIN_MEMBERS, max_length=TEAM_MAX_MEMBERS
    )
    rounds: int | None = Field(
        default=None, ge=TEAM_MIN_ROUNDS, le=TEAM_MAX_ROUNDS
    )
    budget: TeamBudget | None = None

    @field_validator("description")
    @classmethod
    def _description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) > MAX_DESCRIPTION_CHARS:
            raise ValueError(
                f"A team description may be at most {MAX_DESCRIPTION_CHARS} characters"
            )
        return cleaned

    @model_validator(mode="after")
    def _validate(self) -> TeamPatch:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} may not be null")
        reject_secrets(self.model_dump(exclude_unset=True, mode="python"), label="patch")
        return self

    def apply(self, base: TeamDef) -> TeamDef:
        return apply_team_patch(base, self)


def apply_team_patch(base: TeamDef, patch: TeamPatch | Mapping[str, Any]) -> TeamDef:
    """Merge a patch onto a team definition and validate the complete result."""
    update = patch if isinstance(patch, TeamPatch) else TeamPatch.model_validate(patch)
    changes = update.model_dump(exclude_unset=True, mode="python")
    merged = {**base.model_dump(mode="python"), **changes}
    return TeamDef.model_validate(merged)


def validate_protocol_members(protocol: str, members: list[TeamMember]) -> None:
    """Enforce the role mix each protocol needs."""
    if protocol not in PROTOCOL_RULES:
        raise ValueError(f"Unknown team protocol {protocol!r}")
    allowed, rules = PROTOCOL_RULES[protocol]
    counts = Counter(member.role for member in members)
    for role in counts:
        if role not in allowed:
            raise ValueError(f"Role {role!r} is not used by protocol {protocol!r}")
    for role, (minimum, maximum) in rules.items():
        found = counts.get(role, 0)
        if found < minimum:
            raise ValueError(
                f"Protocol {protocol!r} needs at least {minimum} {role} member(s)"
            )
        if maximum is not None and found > maximum:
            raise ValueError(
                f"Protocol {protocol!r} allows exactly {maximum} {role} member(s)"
            )


def check_budget_cap(
    budget: TeamBudget,
    member_count: int,
    *,
    max_seconds: int = MAX_SECONDS,
    max_model_calls: int = MAX_TOOL_CALLS,
) -> None:
    """Reject a budget above the hive's per-run limits times the number of members."""
    if budget.seconds > max_seconds * member_count:
        raise ValueError(
            f"Team budget seconds {budget.seconds} exceeds "
            f"{max_seconds} per run × {member_count} members"
        )
    if budget.model_calls > max_model_calls * member_count:
        raise ValueError(
            f"Team budget model_calls {budget.model_calls} exceeds "
            f"{max_model_calls} per run × {member_count} members"
        )


def _per_run_limits(hive_budget: Mapping[str, Any] | TeamBudget | None) -> tuple[int, int]:
    if hive_budget is None:
        return MAX_SECONDS, MAX_TOOL_CALLS
    if isinstance(hive_budget, TeamBudget):
        return hive_budget.seconds, hive_budget.model_calls
    if isinstance(hive_budget, Mapping):
        seconds = hive_budget.get("seconds", MAX_SECONDS)
        calls = hive_budget.get("model_calls", MAX_TOOL_CALLS)
        if (
            isinstance(seconds, int)
            and not isinstance(seconds, bool)
            and seconds > 0
            and isinstance(calls, int)
            and not isinstance(calls, bool)
            and calls > 0
        ):
            return seconds, calls
        raise ValueError("hive_budget needs positive integer seconds and model_calls")
    raise ValueError("hive_budget must be a mapping or TeamBudget")


async def _fetch_bee_rows(
    source: AsyncEngine | AsyncConnection, ids: list[str]
) -> list[Mapping[str, Any]]:
    statement = text("SELECT id, enabled, kind FROM bees WHERE id = ANY(:ids)")
    if isinstance(source, AsyncEngine):
        async with source.connect() as connection:
            rows = await connection.execute(statement, {"ids": ids})
            return list(rows.mappings().all())
    rows = await source.execute(statement, {"ids": ids})
    return list(rows.mappings().all())


async def validate_team(
    source: AsyncEngine | AsyncConnection,
    definition: TeamDef | Mapping[str, Any],
    *,
    hive_budget: Mapping[str, Any] | TeamBudget | None = None,
) -> TeamDef:
    """Validate a team definition and its bees (existence, enabled, not a pet).

    ``source`` may be an :class:`AsyncEngine` or an open :class:`AsyncConnection`.
    ``hive_budget`` optionally lowers the per-run budget caps (defaults to the schema's
    ``MAX_SECONDS`` and ``MAX_TOOL_CALLS`` per member).
    """
    if isinstance(definition, TeamDef):
        model = definition
    else:
        model = TeamDef.model_validate(dict(definition))
    if hive_budget is not None:
        seconds, calls = _per_run_limits(hive_budget)
        check_budget_cap(
            model.budget, len(model.members), max_seconds=seconds, max_model_calls=calls
        )
    ids = sorted({member.bee_id for member in model.members})
    rows = await _fetch_bee_rows(source, ids)
    bees = {str(row["id"]): row for row in rows}
    for member in model.members:
        bee = bees.get(member.bee_id)
        if bee is None:
            raise ValueError(f"Unknown bee {member.bee_id!r}")
        if str(bee.get("kind") or "") == "pet":
            raise ValueError("A pet can't be a team member.")
        if bee.get("enabled") is False:
            raise ValueError(f"Bee {member.bee_id!r} is disabled")
    return model


def definition_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """The TeamDef fields of one ``teams`` row."""
    return {
        "id": row.get("id"),
        "name": row.get("name"),
        "description": row.get("description", ""),
        "protocol": row.get("protocol"),
        "members": row.get("members") or [],
        "rounds": row.get("rounds", TEAM_DEFAULT_ROUNDS),
        "budget": row.get("budget") or {},
        "owner_person": row.get("owner_person"),
        "seeded_from": row.get("seeded_from"),
        "rev": row.get("rev", 1),
    }


def team_definition(row: Mapping[str, Any]) -> TeamDef:
    """Validate and return the definition stored in a team row."""
    return TeamDef.model_validate(definition_from_row(row))


def definition_body(definition: TeamDef, *, rev: int | None = None) -> dict[str, Any]:
    """The full definition stored in a ``definition_revisions`` body."""
    return {
        "id": definition.id,
        "name": definition.name,
        "description": definition.description,
        "protocol": definition.protocol,
        "members": [member.model_dump(mode="json") for member in definition.members],
        "rounds": definition.rounds,
        "budget": definition.budget.model_dump(mode="json"),
        "owner_person": definition.owner_person,
        "seeded_from": definition.seeded_from,
        "rev": definition.rev if rev is None else rev,
    }


def conflict_payload(team_id: str, conflict: Conflict) -> dict[str, Any]:
    """The stable conflict shape returned by team actions."""
    return {
        "conflict": True,
        "id": team_id,
        "rev": conflict.rev,
        "updated_by": conflict.updated_by,
    }


async def get_team(engine: AsyncEngine, team_id: str) -> dict[str, Any] | None:
    """One team row by id, or None."""
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {TEAM_FIELDS} FROM teams WHERE id = :id"
        ), {"id": team_id})).mappings().first()
    return dict(row) if row is not None else None


async def list_teams(
    engine: AsyncEngine,
    *,
    person_key: str | None = None,
    include_household: bool = True,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Teams visible to a person (own plus household), or all teams without a person.

    ``owner_person IS NULL`` rows are household (seeded) teams. With ``person_key`` set,
    ``include_household`` adds those seeded teams to the person's own teams. Without a
    person, every team is listed when ``include_household`` is true and only owned teams
    otherwise.
    """
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if person_key is not None:
        params["person_key"] = person_key
        if include_household:
            clauses.append("(owner_person = :person_key OR owner_person IS NULL)")
        else:
            clauses.append("owner_person = :person_key")
    elif not include_household:
        clauses.append("owner_person IS NOT NULL")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    async with engine.connect() as connection:
        rows = await connection.execute(text(
            f"SELECT {TEAM_FIELDS} FROM teams{where} "
            "ORDER BY name ASC, id ASC LIMIT :limit"
        ), params)
        return [dict(row) for row in rows.mappings()]


async def create_team(
    engine: AsyncEngine,
    definition: TeamDef | Mapping[str, Any],
    *,
    author: Any,
    via: str,
    reason: str | None = None,
    turn_id: int | None = None,
) -> tuple[dict[str, Any], Saved]:
    """Create a team, its first row, and revision 1 of kind ``team``."""
    model = await validate_team(engine, definition)
    if await get_team(engine, model.id) is not None:
        raise TeamConflict(f"Team {model.id!r} already exists")
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO teams (
                id, name, description, protocol, members, rounds, budget,
                owner_person, seeded_from, rev
            ) VALUES (
                :id, :name, :description, :protocol, CAST(:members AS jsonb), :rounds,
                CAST(:budget AS jsonb), :owner_person, :seeded_from, 1
            )
            RETURNING {TEAM_FIELDS}
        """), {
            "id": model.id,
            "name": model.name,
            "description": model.description,
            "protocol": model.protocol,
            "members": _members_json(model),
            "rounds": model.rounds,
            "budget": model.budget.model_dump_json(),
            "owner_person": model.owner_person,
            "seeded_from": model.seeded_from,
        })).mappings().one()
    saved = await revisions.save(
        engine, "team", model.id, definition_body(model, rev=1), 0,
        author, via, reason, turn_id, op="create",
    )
    if isinstance(saved, Conflict):
        raise TeamConflict(f"Team {model.id!r} already has revision {saved.rev}")
    return dict(row), saved


def _members_json(model: TeamDef) -> str:
    return json.dumps([member.model_dump(mode="json") for member in model.members])


async def update_team(
    engine: AsyncEngine,
    team_id: str,
    patch: TeamPatch | Mapping[str, Any],
    *,
    base_rev: int,
    author: Any,
    via: str,
    reason: str | None = None,
    turn_id: int | None = None,
) -> tuple[dict[str, Any], Saved | Conflict]:
    """Apply a partial team patch with optimistic ``base_rev``.

    Returns the current row and either the saved revision or a :class:`Conflict`.
    """
    row = await get_team(engine, team_id)
    if row is None:
        raise TeamNotFound(f"Team {team_id!r} not found")
    update = patch if isinstance(patch, TeamPatch) else TeamPatch.model_validate(patch)
    merged = update.apply(team_definition(row))
    merged = merged.model_copy(update={
        "id": team_id,
        "owner_person": row.get("owner_person"),
        "seeded_from": row.get("seeded_from"),
        "rev": base_rev + 1,
    })
    model = await validate_team(engine, merged)
    saved = await revisions.save(
        engine, "team", team_id, definition_body(model, rev=base_rev + 1), base_rev,
        author, via, reason, turn_id, op="update",
    )
    if isinstance(saved, Conflict):
        return row, saved
    async with engine.begin() as connection:
        updated = (await connection.execute(text(f"""
            UPDATE teams SET
                name = :name, description = :description, protocol = :protocol,
                members = CAST(:members AS jsonb), rounds = :rounds,
                budget = CAST(:budget AS jsonb), rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING {TEAM_FIELDS}
        """), {
            "id": team_id,
            "base_rev": base_rev,
            "name": model.name,
            "description": model.description,
            "protocol": model.protocol,
            "members": _members_json(model),
            "rounds": model.rounds,
            "budget": model.budget.model_dump_json(),
            "rev": saved.rev,
        })).mappings().first()
    if updated is None:
        raise TeamConflict(f"Team {team_id!r} changed while it was being saved")
    return dict(updated), saved


async def delete_team(
    engine: AsyncEngine,
    team_id: str,
    *,
    author: Any,
    via: str,
    reason: str | None = None,
    base_rev: int | None = None,
    turn_id: int | None = None,
) -> tuple[dict[str, Any], Saved | Conflict]:
    """Delete a team row and record a ``delete`` revision in its history."""
    row = await get_team(engine, team_id)
    if row is None:
        raise TeamNotFound(f"Team {team_id!r} not found")
    expected = int(row["rev"]) if base_rev is None else base_rev
    model = team_definition(row).model_copy(update={"rev": expected + 1})
    saved = await revisions.save(
        engine, "team", team_id, definition_body(model, rev=expected + 1), expected,
        author, via, reason or "Delete team", turn_id, op="delete",
    )
    if isinstance(saved, Conflict):
        return row, saved
    async with engine.begin() as connection:
        deleted = await connection.scalar(text(
            "DELETE FROM teams WHERE id = :id AND rev = :base_rev RETURNING id"
        ), {"id": team_id, "base_rev": expected})
    if deleted is None:
        raise TeamConflict(f"Team {team_id!r} changed while it was being deleted")
    return row, saved


async def revert_team(
    engine: AsyncEngine,
    team_id: str,
    to_rev: int,
    *,
    author: Any,
    via: str,
    reason: str | None = None,
    base_rev: int | None = None,
    turn_id: int | None = None,
) -> tuple[dict[str, Any], Saved | Conflict]:
    """Restore an older team revision as the next revision and update the row."""
    row = await get_team(engine, team_id)
    if row is None:
        raise TeamNotFound(f"Team {team_id!r} not found")
    current_rev = int(row["rev"]) if base_rev is None else base_rev
    target = await revisions.get_rev(engine, "team", team_id, to_rev)
    if target is None:
        raise ValueError(f"Revision {to_rev} of team {team_id!r} does not exist")
    target_def = TeamDef.model_validate(target["body"])
    await validate_team(engine, target_def.model_copy(update={"rev": current_rev + 1}))
    saved = await revisions.revert(
        engine, "team", team_id, to_rev, author, via,
        reason or f"Revert team to revision {to_rev}", turn_id, base_rev=current_rev,
    )
    if isinstance(saved, Conflict):
        return row, saved
    restored = TeamDef.model_validate(saved.body)
    async with engine.begin() as connection:
        updated = (await connection.execute(text(f"""
            UPDATE teams SET
                name = :name, description = :description, protocol = :protocol,
                members = CAST(:members AS jsonb), rounds = :rounds,
                budget = CAST(:budget AS jsonb), owner_person = :owner_person,
                seeded_from = :seeded_from, rev = :rev, updated_at = now()
            WHERE id = :id AND rev = :base_rev
            RETURNING {TEAM_FIELDS}
        """), {
            "id": team_id,
            "base_rev": current_rev,
            "name": restored.name,
            "description": restored.description,
            "protocol": restored.protocol,
            "members": _members_json(restored),
            "rounds": restored.rounds,
            "budget": restored.budget.model_dump_json(),
            "owner_person": restored.owner_person,
            "seeded_from": restored.seeded_from,
            "rev": saved.rev,
        })).mappings().first()
    if updated is None:
        raise TeamConflict(f"Team {team_id!r} changed while it was being reverted")
    return dict(updated), saved


async def team_history(
    engine: AsyncEngine, team_id: str, *, limit: int | None = None
) -> list[dict[str, Any]]:
    """Revision history for one team, newest first."""
    return await revisions.history(engine, "team", team_id, limit=limit)


async def create_team_run(
    engine: AsyncEngine,
    team_id: str,
    person_key: str,
    question: str,
    *,
    team_rev: int | None = None,
) -> dict[str, Any]:
    """Insert a queued ``team_runs`` row at round 0 for one team question."""
    if not isinstance(question, str):
        raise ValueError("A team question must be text")
    cleaned = question.strip()
    if not 1 <= len(cleaned) <= TEAM_MAX_QUESTION_CHARS:
        raise ValueError(
            f"A team question must be 1..{TEAM_MAX_QUESTION_CHARS} characters"
        )
    if team_rev is None:
        async with engine.connect() as connection:
            team_rev = await connection.scalar(
                text("SELECT rev FROM teams WHERE id = :id"), {"id": team_id}
            )
        if team_rev is None:
            raise TeamNotFound(f"Team {team_id!r} not found")
        team_rev = int(team_rev)
    elif not isinstance(team_rev, int) or team_rev < 1:
        raise ValueError("team_rev must be a positive integer")
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            INSERT INTO team_runs (team_id, team_rev, person_key, question, status, round)
            VALUES (:team_id, :team_rev, :person_key, :question, 'queued', 0)
            RETURNING {TEAM_RUN_FIELDS}
        """), {
            "team_id": team_id, "team_rev": team_rev, "person_key": person_key,
            "question": cleaned,
        })).mappings().one()
    return dict(row)


async def get_team_run(engine: AsyncEngine, run_id: int) -> dict[str, Any] | None:
    """One ``team_runs`` row by id, or None."""
    async with engine.connect() as connection:
        row = (await connection.execute(text(
            f"SELECT {TEAM_RUN_FIELDS} FROM team_runs WHERE id = :id"
        ), {"id": run_id})).mappings().first()
    return dict(row) if row is not None else None


async def list_team_runs(engine: AsyncEngine, *, limit: int = 10) -> list[dict[str, Any]]:
    """Recent team runs, running ones first, each with its team's name (Overview widget)."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT r.id, r.team_id, t.name AS team_name, r.question, r.status, r.round,
                   r.created_at, r.finished_at
            FROM team_runs r LEFT JOIN teams t ON t.id = r.team_id
            ORDER BY (r.status IN ('queued', 'running')) DESC, r.id DESC
            LIMIT :limit
        """), {"limit": limit})).mappings().all()
    return [dict(row) for row in rows]


_TEAM_RUN_UPDATABLE = frozenset({
    "status", "round", "thread_id", "answer", "dissent", "stats", "finished_at",
})


async def update_team_run(
    engine: AsyncEngine, run_id: int, changes: Mapping[str, Any]
) -> dict[str, Any]:
    """Update mutable progress fields of a ``team_runs`` row."""
    unknown = set(changes) - _TEAM_RUN_UPDATABLE
    if unknown:
        raise ValueError(f"Unknown team run field(s): {sorted(unknown)}")
    assignments: list[str] = []
    params: dict[str, Any] = {"id": run_id}
    for key, value in changes.items():
        if key == "status":
            if value not in TEAM_STATUSES:
                raise ValueError(f"Unknown team run status {value!r}")
            assignments.append("status = :status")
            params["status"] = value
        elif key == "round":
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("A team run round must be a non-negative integer")
            assignments.append("round = :round")
            params["round"] = value
        elif key == "stats":
            assignments.append("stats = CAST(:stats AS jsonb)")
            params["stats"] = json.dumps(value)
        else:
            assignments.append(f"{key} = :{key}")
            params[key] = value
    if not assignments:
        row = await get_team_run(engine, run_id)
        if row is None:
            raise TeamRunNotFound(f"Team run {run_id} not found")
        return row
    async with engine.begin() as connection:
        row = (await connection.execute(text(f"""
            UPDATE team_runs SET {", ".join(assignments)}
            WHERE id = :id RETURNING {TEAM_RUN_FIELDS}
        """), params)).mappings().first()
    if row is None:
        raise TeamRunNotFound(f"Team run {run_id} not found")
    return dict(row)


# ---------------------------------------------------------------------------
# Chat wording and presentation shapes.
# ---------------------------------------------------------------------------

# English and Danish wording that asks the coordinator to put a question to a team.
TEAM_REQUEST_PATTERN = re.compile(
    r"""
    (?:
        \b(?:have|get|ask|let|start|run|use|put)\s+(?:a\s+|the\s+|our\s+|it\s+to\s+)?(?:team|panel)\b
      | \b(?:team|panel)\s+(?:debate|discuss|discussion|argue|argues|decide|weigh|review|red[-\s]?team)\b
      | \b(?:argue|debate)\s+(?:it|this|whether|if)\b
      | \b(?:lad|få|fa|sæt|saet|start|brug)\s+(?:et\s+|en\s+)?(?:hold|team|panel)\b
      | \b(?:hold|team|panel)\s+(?:diskutere|diskutér|diskuter|debattere|debat|vurdere|gennemgå)\b
      | \b(?:diskuter|diskutér|debatter)\s+om\b
    )
""",
    re.IGNORECASE | re.VERBOSE,
)

TEAM_MENTION_HINT = re.compile(
    r"\b(?:team|panel|hold|debate|argue|diskutere|diskuter|diskussion|debattere)\b",
    re.IGNORECASE,
)

TEAM_REQUEST_VERB = re.compile(
    r"\b(?:have|get|ask|let|start|run|use|put|lad|få|fa|sæt|saet|brug|start)\b",
    re.IGNORECASE,
)

_TEAM_NAME_ALIASES: dict[str, str] = {
    "research-debate": "research-debate",
    "research debate": "research-debate",
    "plan-review": "plan-review",
    "plan review": "plan-review",
    "purchase-decision": "purchase-decision",
    "purchase decision": "purchase-decision",
    "config-review": "config-review",
    "config review": "config-review",
}


def named_team_id(text: str | None) -> str | None:
    """The built-in team a turn names by id or display name, if any."""
    lowered = " ".join(str(text or "").casefold().split())
    if not lowered:
        return None
    for alias, team_id in _TEAM_NAME_ALIASES.items():
        if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", lowered):
            return team_id
    for entry in TEAM_SEEDS:
        team_name = str(entry["name"]).casefold()
        if team_name in _TEAM_NAME_ALIASES:
            continue
        if re.search(
            r"(?<![a-z0-9])" + re.escape(team_name) + r"(?![a-z0-9])",
            lowered,
        ):
            return str(entry["id"])
    return None


def team_request_default(text: str | None) -> str | None:
    """The team id a chat turn asks for, or None when the wording is not a team request.

    Generic wording ("have a team argue whether...", "lad et hold diskutere...")
    defaults to the research-debate team; naming another built-in team uses it.
    """
    value = str(text or "")
    if not value.strip():
        return None
    named = named_team_id(value)
    if TEAM_REQUEST_PATTERN.search(value):
        return named or DEFAULT_TEAM_ID
    if named is not None and (
        TEAM_MENTION_HINT.search(value) or TEAM_REQUEST_VERB.search(value)
    ):
        return named
    return None


def team_view(
    row: Mapping[str, Any], bee_rows: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The public team shape: members resolved with bee name and avatar."""
    bees = bee_rows or {}
    members: list[dict[str, Any]] = []
    for raw in row.get("members") or []:
        if not isinstance(raw, Mapping):
            continue
        bee_id = str(raw.get("bee_id") or "")
        bee = bees.get(bee_id) or {}
        members.append({
            "bee_id": bee_id,
            "role": raw.get("role"),
            "stance": raw.get("stance"),
            "name": bee.get("name") or bee_id,
            "avatar": bee.get("avatar"),
        })
    budget = row.get("budget")
    if isinstance(budget, str):
        try:
            budget = json.loads(budget)
        except ValueError:
            budget = {}
    return {
        "id": row.get("id"),
        "name": row.get("name"),
        "description": row.get("description") or "",
        "protocol": row.get("protocol"),
        "members": members,
        "rounds": int(row.get("rounds") or TEAM_DEFAULT_ROUNDS),
        "budget": budget or {},
        "rev": int(row.get("rev") or 1),
        "seeded": bool(row.get("seeded_from")),
    }


async def resolve_bee_rows(
    engine: AsyncEngine, team_rows: list[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Bee names and avatars for every member bee id in ``team_rows``."""
    ids: set[str] = set()
    for row in team_rows:
        for raw in row.get("members") or []:
            if isinstance(raw, Mapping) and raw.get("bee_id"):
                ids.add(str(raw["bee_id"]))
    if not ids:
        return {}
    async with engine.connect() as connection:
        rows = (await connection.execute(text(
            "SELECT id, name, avatar FROM bees WHERE id = ANY(:ids)"
        ), {"ids": sorted(ids)})).mappings().all()
    return {str(row["id"]): dict(row) for row in rows}
