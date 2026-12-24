"""Core tables and typed records for colony missions (SOL-10).

This module is the typed description of the eight mission tables and nothing more: the
DDL is ``migrations/versions/0040_colony_missions.py``, so no code here creates a table,
opens a connection or takes part in admission. Records are trusted server-side shapes;
none of them is part of the public serialization layer and none carries a transcript, a
raw provider or tool response, or a secret.

Column and type choices follow the SOL-10 table definitions: ``uuid`` for identifiers,
``timestamptz`` for every timestamp, ``text`` with a ``char_length`` check for a
``text[n]`` bound (enforced only when present), ``smallint`` for bounded
sequence/priority fields and ``bigint`` for byte and budget counters. ``jsonb`` columns
carry the stated object and octet bounds.

Constraint names are explicit: single-column keys, checks and indexes use the names
Postgres itself assigns to the same inline constraint, so the migration can spell them
the same way. Composite foreign keys name every column they cover.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Identity,
    Index,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, JSONB, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID as PgUUID

# Closed sets, exactly as SOL-10 lists them.
MissionStatus = Literal[
    "queued", "running", "awaiting_approval", "succeeded", "partial", "failed", "cancelled", "timed_out",
]
AssignmentStatus = Literal[
    "queued", "ready", "running", "retryable", "blocked", "succeeded", "failed", "cancelled", "timed_out",
]
AttemptStatus = Literal["running", "succeeded", "failed", "expired", "cancelled"]
ProposalStatus = Literal[
    "proposed", "awaiting_approval", "denied", "applied", "uncertain", "failed", "cancelled",
]
InitiatorTrust = Literal["verified", "recognized"]
OriginChannel = Literal["web", "api", "voice", "matrix", "job", "watch"]
MissionMode = Literal["shadow", "read_only"]
AssignmentRole = Literal["scout", "worker", "archivist", "sentinel", "verifier"]

# ``finished_at`` is set iff the record is in one of these states.
MISSION_TERMINAL: frozenset[str] = frozenset({"succeeded", "partial", "failed", "cancelled", "timed_out"})
ASSIGNMENT_TERMINAL: frozenset[str] = frozenset({"blocked", "succeeded", "failed", "cancelled", "timed_out"})

# ``text[n]`` bounds: text with a char_length check of 1..n.
Text64 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Text128 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Text256 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
Text1000 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Text2000 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Text4000 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
# A ledger link is ``varchar(64)`` in the table; the bound is the same as a ``text[64]``.
LedgerId = Text64
# A smallint bound that is a number rather than a string: an attempt number or an ordinal.
SmallBound = Annotated[int, Field(ge=1, le=8)]
Counter = Annotated[int, Field(ge=0)]
Ceiling = Annotated[int, Field(gt=0)]

# jsonb object bounds, in UTF-8 bytes including separators used by PostgreSQL.
SCOPE_BYTES = 2048
PROVENANCE_BYTES = 2048
DETAILS_BYTES = 1024
ARGUMENTS_BYTES = 4096
MAX_SCOPE_TOOLS = 32
MAX_DETAIL_KEY_CHARS = 64

# One level of scalars only: a transition, a reason code or a metric per key.
DetailValue = str | int | float | bool


def compact_json(value: Any) -> bytes:
    """Serialize canonical compact UTF-8 JSON for request fingerprints."""
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")


def _within(value: Any, limit: int, field: str) -> None:
    """Check the JSON byte bound with the object and array separators PostgreSQL uses."""
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} is not valid JSON: {error}") from error
    if size > limit:
        raise ValueError(f"{field} is {size} bytes, over its {limit}-byte bound")


class MissionScope(BaseModel):
    """The ceiling a mission may act within.

    The allowed key set is closed to registry tool IDs, so a credential has nowhere to
    go. The owner's scope is revalidated at dispatch and delivery, and no model can
    widen it.
    """

    model_config = ConfigDict(extra="forbid")

    tool_ids: list[Text128] = Field(default_factory=list, max_length=MAX_SCOPE_TOOLS)

    @field_validator("tool_ids")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("tool_ids must be unique")
        return value

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        _within(self.model_dump(mode="json"), SCOPE_BYTES, "scope")
        return self


class Provenance(BaseModel):
    """Where an observation came from: a kind and an opaque reference, never a payload.

    A consumer resolves an internal reference through the same owner's existing scope.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Text64
    reference: Text256

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        _within(self.model_dump(mode="json"), PROVENANCE_BYTES, "provenance")
        return self


def _event_details(value: dict[str, DetailValue]) -> dict[str, DetailValue]:
    """Keep events to transitions, reason codes and metrics: bounded scalar values only."""
    if any(not key or len(key) > MAX_DETAIL_KEY_CHARS for key in value):
        raise ValueError(f"details keys are bounded to 1..{MAX_DETAIL_KEY_CHARS} characters")
    _within(value, DETAILS_BYTES, "details")
    return value


def _proposal_arguments(value: dict[str, Any]) -> dict[str, Any]:
    """A bounded object; the dedicated trusted dispatcher schema validates it before use."""
    _within(value, ARGUMENTS_BYTES, "arguments")
    return value


class MissionRecord(BaseModel):
    """One admitted mission: the owner's request, its ceiling and its lifecycle."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    owner_key: str
    request_key: UUID
    request_hash: Annotated[bytes, Field(min_length=32, max_length=32)]
    initiator_trust: InitiatorTrust
    scope: MissionScope
    persona_id: Text128
    config_revision: int | None = None
    origin_channel: OriginChannel
    origin_turn_id: UUID | None = None
    trace_id: int | None = None
    job_id: int | None = None
    watch_run_id: int | None = None
    mode: MissionMode
    status: MissionStatus = "queued"
    goal: Text2000 | None = None
    result_summary: Text4000 | None = None
    plan_version: Annotated[int, Field(ge=0, le=2)] = 0
    created_at: AwareDatetime
    updated_at: AwareDatetime
    deadline_at: AwareDatetime
    expires_at: AwareDatetime
    cancel_requested_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _lifecycle(self) -> Self:
        if self.job_id is not None and self.watch_run_id is not None:
            raise ValueError("a mission can link to a job or a watch run")
        if self.deadline_at <= self.created_at:
            raise ValueError("deadline_at must be after created_at")
        if self.expires_at < self.deadline_at:
            raise ValueError("expires_at must not precede deadline_at")
        if (self.status in MISSION_TERMINAL) != (self.finished_at is not None):
            raise ValueError("finished_at is set iff the mission is terminal")
        return self


class AssignmentRecord(BaseModel):
    """One node of a plan version: what an assignment is for, and how far it got."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    id: UUID
    plan_version: Annotated[int, Field(ge=1, le=2)]
    node_key: Text64
    role: AssignmentRole
    capability: Text64
    objective: Text1000
    required: bool = True
    priority: Annotated[int, Field(ge=0, le=2)] = 1
    status: AssignmentStatus = "queued"
    ready_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    failure_code: Text64 | None = None
    max_model_calls: Counter = 0
    max_tool_calls: Counter = 0
    max_output_tokens: Counter = 0
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def _lifecycle(self) -> Self:
        if self.status == "ready" and self.ready_at is None:
            raise ValueError("a ready assignment needs ready_at")
        if (self.status in ASSIGNMENT_TERMINAL) != (self.finished_at is not None):
            raise ValueError("finished_at is set iff the assignment is terminal")
        return self


class DependencyRecord(BaseModel):
    """One edge: ``assignment_id`` waits for ``needs_id`` in the same mission."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    assignment_id: UUID
    needs_id: UUID

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if self.assignment_id == self.needs_id:
            raise ValueError("an assignment cannot depend on itself")
        return self


class AttemptRecord(BaseModel):
    """One lease on one assignment. An attempt is kept after it expires or fails."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    assignment_id: UUID
    attempt_no: SmallBound
    lease_token: UUID
    lease_until: AwareDatetime
    heartbeat_at: AwareDatetime
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    endpoint_label: Text64 | None = None
    status: AttemptStatus
    failure_code: Text64 | None = None
    work_started_at: AwareDatetime | None = None
    reserved_model_calls: Counter = 0
    reserved_tool_calls: Counter = 0
    reserved_output_tokens: Counter = 0
    charged_model_calls: Counter = 0
    charged_tool_calls: Counter = 0
    charged_output_tokens: Counter = 0

    @model_validator(mode="after")
    def _lifecycle(self) -> Self:
        if (self.status == "running") != (self.finished_at is None):
            raise ValueError("finished_at is null iff the attempt is running")
        if self.lease_until < self.heartbeat_at:
            raise ValueError("lease_until must not precede heartbeat_at")
        if self.work_started_at is not None and self.work_started_at < self.started_at:
            raise ValueError("work may not start before the lease is granted")
        if self.heartbeat_at < self.started_at:
            raise ValueError("heartbeat_at must not precede started_at")
        return self


class FindingRecord(BaseModel):
    """An attributed observation: a summary and where it came from, not a raw response."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    id: UUID
    assignment_id: UUID
    attempt_no: SmallBound
    ordinal: SmallBound
    summary: Text2000
    provenance: Provenance
    created_at: AwareDatetime


class MissionEventRecord(BaseModel):
    """One append-only transition or metric. Free-text diagnostics do not belong here."""

    model_config = ConfigDict(extra="forbid")

    seq: Annotated[int, Field(ge=1)]
    mission_id: UUID
    assignment_id: UUID | None = None
    kind: Text64
    details: dict[str, DetailValue] = Field(default_factory=dict)
    created_at: AwareDatetime

    @field_validator("details")
    @classmethod
    def _bounded_details(cls, value: dict[str, DetailValue]) -> dict[str, DetailValue]:
        return _event_details(value)


class ProposalRecord(BaseModel):
    """A proposed external effect, waiting for the trusted dispatcher and the ledger."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    id: UUID
    assignment_id: UUID
    idempotency_key: UUID
    tool_id: Text128
    arguments: dict[str, Any]
    status: ProposalStatus
    ledger_id: LedgerId | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("arguments")
    @classmethod
    def _bounded_arguments(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _proposal_arguments(value)


class BudgetRecord(BaseModel):
    """The one shared budget row per mission: three ceilings, their holds and their spend."""

    model_config = ConfigDict(extra="forbid")

    mission_id: UUID
    max_model_calls: Ceiling
    max_tool_calls: Ceiling
    max_output_tokens: Ceiling
    reserved_model_calls: Counter = 0
    spent_model_calls: Counter = 0
    reserved_tool_calls: Counter = 0
    spent_tool_calls: Counter = 0
    reserved_output_tokens: Counter = 0
    spent_output_tokens: Counter = 0
    updated_at: AwareDatetime


METADATA = MetaData()
TIMESTAMPTZ = TIMESTAMP(timezone=True)


colony_missions = Table(
    "colony_missions",
    METADATA,
    Column("id", PgUUID(as_uuid=True), primary_key=True),
    Column("owner_key", Text(), nullable=False),
    Column("origin_session_ref", BYTEA(), nullable=True),
    Column("request_key", PgUUID(as_uuid=True), nullable=False),
    Column("request_hash", BYTEA(), nullable=False),
    Column("initiator_trust", Text(), nullable=False),
    Column("scope", JSONB(), nullable=False),
    Column("persona_id", Text(), nullable=False),
    Column("config_revision", BigInteger(), nullable=True),
    Column("origin_channel", Text(), nullable=False),
    Column("origin_turn_id", PgUUID(as_uuid=True), nullable=True),
    Column("trace_id", BigInteger(), nullable=True),
    Column("job_id", BigInteger(), nullable=True),
    Column("watch_run_id", BigInteger(), nullable=True),
    Column("mode", Text(), nullable=False),
    Column("status", Text(), nullable=False, server_default=text("'queued'")),
    Column("goal", Text(), nullable=True),
    Column("result_summary", Text(), nullable=True),
    Column("plan_version", SmallInteger(), nullable=False, server_default=text("0")),
    Column("created_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    Column("deadline_at", TIMESTAMPTZ, nullable=False),
    Column("expires_at", TIMESTAMPTZ, nullable=False),
    Column("cancel_requested_at", TIMESTAMPTZ, nullable=True),
    Column("finished_at", TIMESTAMPTZ, nullable=True),
    PrimaryKeyConstraint("id", name="colony_missions_pkey"),
    CheckConstraint("octet_length(origin_session_ref) = 32", name="colony_missions_origin_session_ref_check"),
    ForeignKeyConstraint(
        ["owner_key"], ["people.key"],
        name="colony_missions_owner_fkey", ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["config_revision"], ["config_revisions.id"],
        name="colony_missions_config_revision_fkey", ondelete="SET NULL",
    ),
    ForeignKeyConstraint(
        ["trace_id"], ["turns.id"],
        name="colony_missions_trace_fkey", ondelete="SET NULL",
    ),
    ForeignKeyConstraint(
        ["job_id"], ["jobs.id"],
        name="colony_missions_job_fkey", ondelete="SET NULL",
    ),
    ForeignKeyConstraint(
        ["watch_run_id"], ["watch_runs.id"],
        name="colony_missions_watch_run_fkey", ondelete="SET NULL",
    ),
    UniqueConstraint("owner_key", "request_key",
                     name="colony_missions_request_unique"),
    CheckConstraint("octet_length(request_hash) = 32", name="colony_missions_request_hash_check"),
    CheckConstraint(
        "initiator_trust IN ('verified', 'recognized')",
        name="colony_missions_initiator_trust_check",
    ),
    CheckConstraint(
        "jsonb_typeof(scope) = 'object' AND octet_length(scope::text) BETWEEN 2 AND 2048",
        name="colony_missions_scope_object_check",
    ),
    CheckConstraint(
        "NOT (scope ? 'tool_ids') OR (jsonb_typeof(scope -> 'tool_ids') = 'array' AND "
        "jsonb_array_length(scope -> 'tool_ids') <= 32)",
        name="colony_missions_scope_tool_ids_check",
    ),
    CheckConstraint("char_length(persona_id) BETWEEN 1 AND 128", name="colony_missions_persona_id_check"),
    CheckConstraint(
        "origin_channel IN ('web', 'api', 'voice', 'matrix', 'job', 'watch')",
        name="colony_missions_origin_channel_check",
    ),
    CheckConstraint("mode IN ('shadow', 'read_only')", name="colony_missions_mode_check"),
    CheckConstraint(
        "status IN ('queued', 'running', 'awaiting_approval', 'succeeded', 'partial', 'failed', "
        "'cancelled', 'timed_out')",
        name="colony_missions_status_check",
    ),
    CheckConstraint(
        "goal IS NULL OR char_length(goal) BETWEEN 1 AND 2000",
        name="colony_missions_goal_check",
    ),
    CheckConstraint(
        "result_summary IS NULL OR char_length(result_summary) BETWEEN 1 AND 4000",
        name="colony_missions_result_summary_check",
    ),
    CheckConstraint("plan_version BETWEEN 0 AND 2", name="colony_missions_plan_version_check"),
    CheckConstraint("job_id IS NULL OR watch_run_id IS NULL", name="colony_missions_single_source_check"),
    CheckConstraint("deadline_at > created_at", name="colony_missions_deadline_check"),
    CheckConstraint("expires_at >= deadline_at", name="colony_missions_expiry_check"),
    CheckConstraint(
        "(finished_at IS NOT NULL) = (status IN ('succeeded', 'partial', 'failed', 'cancelled', "
        "'timed_out'))",
        name="colony_missions_finished_check",
    ),
)
Index(
    "colony_missions_owner_idx", colony_missions.c.owner_key,
    colony_missions.c.created_at.desc(), colony_missions.c.id.desc(),
)
# Each present source link, so a linked job or watch can find its mission.
Index("colony_missions_origin_turn_idx", colony_missions.c.origin_turn_id,
      postgresql_where=text("origin_turn_id IS NOT NULL"))
Index("colony_missions_trace_idx", colony_missions.c.trace_id,
      postgresql_where=text("trace_id IS NOT NULL"))
Index("colony_missions_job_idx", colony_missions.c.job_id,
      postgresql_where=text("job_id IS NOT NULL"))
Index("colony_missions_watch_run_idx", colony_missions.c.watch_run_id,
      postgresql_where=text("watch_run_id IS NOT NULL"))
# The retention pass prunes terminal missions by expiry.
Index(
    "colony_missions_expiry_idx", colony_missions.c.expires_at, colony_missions.c.id,
    postgresql_where=text(
        "status IN ('succeeded', 'partial', 'failed', 'cancelled', 'timed_out')"
    ),
)


colony_assignments = Table(
    "colony_assignments",
    METADATA,
    Column("mission_id", PgUUID(as_uuid=True), primary_key=True),
    Column("id", PgUUID(as_uuid=True), primary_key=True),
    Column("plan_version", SmallInteger(), nullable=False),
    Column("node_key", Text(), nullable=False),
    Column("role", Text(), nullable=False),
    Column("capability", Text(), nullable=False),
    Column("objective", Text(), nullable=False),
    Column("required", Boolean(), nullable=False, server_default=text("true")),
    Column("priority", SmallInteger(), nullable=False, server_default=text("1")),
    Column("status", Text(), nullable=False, server_default=text("'queued'")),
    Column("ready_at", TIMESTAMPTZ, nullable=True),
    Column("finished_at", TIMESTAMPTZ, nullable=True),
    Column("failure_code", Text(), nullable=True),
    Column("created_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    *(Column(f"max_{dimension}", BigInteger(), nullable=False, server_default=text("0"))
      for dimension in ("model_calls", "tool_calls", "output_tokens")),
    *(CheckConstraint(f"max_{dimension} >= 0", name=f"colony_assignments_max_{dimension}_check")
      for dimension in ("model_calls", "tool_calls", "output_tokens")),
    PrimaryKeyConstraint("mission_id", "id", name="colony_assignments_pkey"),
    ForeignKeyConstraint(
        ["mission_id"], ["colony_missions.id"],
        name="colony_assignments_mission_fkey", ondelete="CASCADE",
    ),
    UniqueConstraint("mission_id", "plan_version", "node_key",
                     name="colony_assignments_node_unique"),
    CheckConstraint("plan_version BETWEEN 1 AND 2", name="colony_assignments_plan_version_check"),
    CheckConstraint("char_length(node_key) BETWEEN 1 AND 64", name="colony_assignments_node_key_check"),
    CheckConstraint(
        "role IN ('scout', 'worker', 'archivist', 'sentinel', 'verifier')",
        name="colony_assignments_role_check",
    ),
    CheckConstraint("char_length(capability) BETWEEN 1 AND 64", name="colony_assignments_capability_check"),
    CheckConstraint("char_length(objective) BETWEEN 1 AND 1000", name="colony_assignments_objective_check"),
    CheckConstraint("priority BETWEEN 0 AND 2", name="colony_assignments_priority_check"),
    CheckConstraint(
        "status IN ('queued', 'ready', 'running', 'retryable', 'blocked', 'succeeded', 'failed', "
        "'cancelled', 'timed_out')",
        name="colony_assignments_status_check",
    ),
    CheckConstraint("status <> 'ready' OR ready_at IS NOT NULL", name="colony_assignments_ready_check"),
    CheckConstraint(
        "failure_code IS NULL OR char_length(failure_code) BETWEEN 1 AND 64",
        name="colony_assignments_failure_code_check",
    ),
    CheckConstraint(
        "(finished_at IS NOT NULL) = (status IN ('blocked', 'succeeded', 'failed', 'cancelled', "
        "'timed_out'))",
        name="colony_assignments_finished_check",
    ),
)
Index(
    "colony_assignments_ready_idx", colony_assignments.c.priority, colony_assignments.c.ready_at,
    colony_assignments.c.mission_id, colony_assignments.c.id,
    postgresql_where=text("status = 'ready'"),
)


colony_dependencies = Table(
    "colony_dependencies",
    METADATA,
    Column("mission_id", PgUUID(as_uuid=True), primary_key=True),
    Column("assignment_id", PgUUID(as_uuid=True), primary_key=True),
    Column("needs_id", PgUUID(as_uuid=True), primary_key=True),
    PrimaryKeyConstraint("mission_id", "assignment_id", "needs_id", name="colony_dependencies_pkey"),
    ForeignKeyConstraint(
        ["mission_id", "assignment_id"], ["colony_assignments.mission_id", "colony_assignments.id"],
        name="colony_dependencies_assignment_fkey", ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["mission_id", "needs_id"], ["colony_assignments.mission_id", "colony_assignments.id"],
        name="colony_dependencies_needs_fkey", ondelete="CASCADE",
    ),
    CheckConstraint("assignment_id <> needs_id", name="colony_dependencies_distinct_check"),
)
# The service side of each edge; (mission_id, assignment_id) is covered by the primary key.
Index("colony_dependencies_needs_idx", colony_dependencies.c.mission_id, colony_dependencies.c.needs_id)


colony_attempts = Table(
    "colony_attempts",
    METADATA,
    Column("mission_id", PgUUID(as_uuid=True), primary_key=True),
    Column("assignment_id", PgUUID(as_uuid=True), primary_key=True),
    Column("attempt_no", SmallInteger(), primary_key=True),
    Column("lease_token", PgUUID(as_uuid=True), nullable=False),
    Column("lease_until", TIMESTAMPTZ, nullable=False),
    Column("heartbeat_at", TIMESTAMPTZ, nullable=False),
    Column("started_at", TIMESTAMPTZ, nullable=False),
    Column("finished_at", TIMESTAMPTZ, nullable=True),
    Column("endpoint_label", Text(), nullable=True),
    Column("status", Text(), nullable=False),
    Column("failure_code", Text(), nullable=True),
    Column("work_started_at", TIMESTAMPTZ, nullable=True),
    *(Column(f"{prefix}_{dimension}", BigInteger(), nullable=False, server_default=text("0"))
      for prefix in ("reserved", "charged") for dimension in ("model_calls", "tool_calls", "output_tokens")),
    *(CheckConstraint(f"{prefix}_{dimension} >= 0", name=f"colony_attempts_{prefix}_{dimension}_check")
      for prefix in ("reserved", "charged") for dimension in ("model_calls", "tool_calls", "output_tokens")),
    CheckConstraint("work_started_at >= started_at", name="colony_attempts_work_started_check"),
    PrimaryKeyConstraint("mission_id", "assignment_id", "attempt_no", name="colony_attempts_pkey"),
    ForeignKeyConstraint(
        ["mission_id", "assignment_id"], ["colony_assignments.mission_id", "colony_assignments.id"],
        name="colony_attempts_assignment_fkey", ondelete="CASCADE",
    ),
    UniqueConstraint("lease_token",
                     name="colony_attempts_lease_unique"),
    CheckConstraint("attempt_no BETWEEN 1 AND 8", name="colony_attempts_attempt_no_check"),
    CheckConstraint(
        "status IN ('running', 'succeeded', 'failed', 'expired', 'cancelled')",
        name="colony_attempts_status_check",
    ),
    CheckConstraint("(finished_at IS NULL) = (status = 'running')", name="colony_attempts_finished_check"),
    CheckConstraint(
        "lease_until >= heartbeat_at AND heartbeat_at >= started_at",
        name="colony_attempts_lease_window_check",
    ),
    CheckConstraint(
        "endpoint_label IS NULL OR char_length(endpoint_label) BETWEEN 1 AND 64",
        name="colony_attempts_endpoint_label_check",
    ),
    CheckConstraint(
        "failure_code IS NULL OR char_length(failure_code) BETWEEN 1 AND 64",
        name="colony_attempts_failure_code_check",
    ),
)
# One live attempt per assignment; expired attempts stay and are not "running".
Index(
    "colony_attempts_running_idx", colony_attempts.c.mission_id, colony_attempts.c.assignment_id,
    unique=True, postgresql_where=text("status = 'running'"),
)
# Expired leases are swept in lease order.
Index(
    "colony_attempts_lease_idx", colony_attempts.c.lease_until,
    colony_attempts.c.mission_id, colony_attempts.c.assignment_id,
    postgresql_where=text("status = 'running'"),
)


colony_findings = Table(
    "colony_findings",
    METADATA,
    Column("mission_id", PgUUID(as_uuid=True), primary_key=True),
    Column("id", PgUUID(as_uuid=True), primary_key=True),
    Column("assignment_id", PgUUID(as_uuid=True), nullable=False),
    Column("attempt_no", SmallInteger(), nullable=False),
    Column("ordinal", SmallInteger(), nullable=False),
    Column("summary", Text(), nullable=False),
    Column("provenance", JSONB(), nullable=False),
    Column("created_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    PrimaryKeyConstraint("mission_id", "id", name="colony_findings_pkey"),
    ForeignKeyConstraint(
        ["mission_id", "assignment_id", "attempt_no"], ["colony_attempts.mission_id", "colony_attempts.assignment_id", "colony_attempts.attempt_no"],
        name="colony_findings_attempt_fkey", ondelete="CASCADE",
    ),
    UniqueConstraint("mission_id", "assignment_id", "attempt_no", "ordinal",
                     name="colony_findings_ordinal_unique"),
    CheckConstraint("ordinal BETWEEN 1 AND 8", name="colony_findings_ordinal_check"),
    CheckConstraint("char_length(summary) BETWEEN 1 AND 2000", name="colony_findings_summary_check"),
    CheckConstraint(
        "jsonb_typeof(provenance) = 'object' AND octet_length(provenance::text) BETWEEN 2 AND 2048 "
        "AND jsonb_typeof(provenance -> 'kind') IS NOT DISTINCT FROM 'string' AND "
        "COALESCE(char_length(provenance ->> 'kind'), 0) BETWEEN 1 AND 64 AND jsonb_typeof(provenance "
        "-> 'reference') IS NOT DISTINCT FROM 'string' AND COALESCE(char_length(provenance ->> "
        "'reference'), 0) BETWEEN 1 AND 256",
        name="colony_findings_provenance_check",
    ),
)


colony_events = Table(
    "colony_events",
    METADATA,
    Column("seq", BigInteger(), Identity(always=True), primary_key=True),
    Column("mission_id", PgUUID(as_uuid=True), nullable=False),
    Column("assignment_id", PgUUID(as_uuid=True), nullable=True),
    Column("kind", Text(), nullable=False),
    Column("details", JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    Column("created_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    PrimaryKeyConstraint("seq", name="colony_events_pkey"),
    ForeignKeyConstraint(
        ["mission_id"], ["colony_missions.id"],
        name="colony_events_mission_fkey", ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["mission_id", "assignment_id"], ["colony_assignments.mission_id", "colony_assignments.id"],
        name="colony_events_assignment_fkey", ondelete="CASCADE",
    ),
    CheckConstraint("char_length(kind) BETWEEN 1 AND 64", name="colony_events_kind_check"),
    CheckConstraint(
        "jsonb_typeof(details) = 'object' AND octet_length(details::text) BETWEEN 2 AND 1024",
        name="colony_events_details_check",
    ),
)
Index("colony_events_mission_idx", colony_events.c.mission_id, colony_events.c.seq)


colony_proposals = Table(
    "colony_proposals",
    METADATA,
    Column("mission_id", PgUUID(as_uuid=True), primary_key=True),
    Column("id", PgUUID(as_uuid=True), primary_key=True),
    Column("assignment_id", PgUUID(as_uuid=True), nullable=False),
    Column("idempotency_key", PgUUID(as_uuid=True), nullable=False),
    Column("tool_id", Text(), nullable=False),
    Column("arguments", JSONB(), nullable=False),
    Column("status", Text(), nullable=False),
    Column("ledger_id", String(64), nullable=True),
    Column("created_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    PrimaryKeyConstraint("mission_id", "id", name="colony_proposals_pkey"),
    ForeignKeyConstraint(
        ["mission_id", "assignment_id"], ["colony_assignments.mission_id", "colony_assignments.id"],
        name="colony_proposals_assignment_fkey", ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["ledger_id"], ["tool_actions.id"],
        name="colony_proposals_ledger_fkey", ondelete="SET NULL",
    ),
    UniqueConstraint("mission_id", "idempotency_key",
                     name="colony_proposals_idempotency_unique"),
    UniqueConstraint("ledger_id",
                     name="colony_proposals_ledger_unique"),
    CheckConstraint("char_length(tool_id) BETWEEN 1 AND 128", name="colony_proposals_tool_id_check"),
    CheckConstraint(
        "jsonb_typeof(arguments) = 'object' AND octet_length(arguments::text) BETWEEN 2 AND 4096",
        name="colony_proposals_arguments_check",
    ),
    CheckConstraint(
        "status IN ('proposed', 'awaiting_approval', 'denied', 'applied', 'uncertain', 'failed', "
        "'cancelled')",
        name="colony_proposals_status_check",
    ),
)
Index("colony_proposals_assignment_idx", colony_proposals.c.mission_id, colony_proposals.c.assignment_id)


colony_budgets = Table(
    "colony_budgets",
    METADATA,
    Column("mission_id", PgUUID(as_uuid=True), primary_key=True),
    Column("max_model_calls", BigInteger(), nullable=False),
    Column("max_tool_calls", BigInteger(), nullable=False),
    Column("max_output_tokens", BigInteger(), nullable=False),
    Column("reserved_model_calls", BigInteger(), nullable=False, server_default=text("0")),
    Column("spent_model_calls", BigInteger(), nullable=False, server_default=text("0")),
    Column("reserved_tool_calls", BigInteger(), nullable=False, server_default=text("0")),
    Column("spent_tool_calls", BigInteger(), nullable=False, server_default=text("0")),
    Column("reserved_output_tokens", BigInteger(), nullable=False, server_default=text("0")),
    Column("spent_output_tokens", BigInteger(), nullable=False, server_default=text("0")),
    Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=text("now()")),
    PrimaryKeyConstraint("mission_id", name="colony_budgets_pkey"),
    ForeignKeyConstraint(
        ["mission_id"], ["colony_missions.id"],
        name="colony_budgets_mission_fkey", ondelete="CASCADE",
    ),
    CheckConstraint("max_model_calls > 0", name="colony_budgets_max_model_calls_check"),
    CheckConstraint("max_tool_calls > 0", name="colony_budgets_max_tool_calls_check"),
    CheckConstraint("max_output_tokens > 0", name="colony_budgets_max_output_tokens_check"),
    CheckConstraint("reserved_model_calls >= 0", name="colony_budgets_reserved_model_calls_check"),
    CheckConstraint("spent_model_calls >= 0", name="colony_budgets_spent_model_calls_check"),
    CheckConstraint("reserved_tool_calls >= 0", name="colony_budgets_reserved_tool_calls_check"),
    CheckConstraint("spent_tool_calls >= 0", name="colony_budgets_spent_tool_calls_check"),
    CheckConstraint("reserved_output_tokens >= 0", name="colony_budgets_reserved_output_tokens_check"),
    CheckConstraint("spent_output_tokens >= 0", name="colony_budgets_spent_output_tokens_check"),
)


# --- Trusted create inputs (SW-C03) ---------------------------------------------
# The two records a creation path hands the repository: what the originating trusted context
# decided, and the ceilings its one budget row starts with. Both are append-only additions to
# the eight records above; no table changes with them.


class MissionCreate(BaseModel):
    """What an admission hands the repository: the trusted inputs of one new mission.

    Only the columns an originating context has any business deciding — the principal's trust,
    the authorized scope ceiling, the effective persona, the channel with its one optional
    source link, the mode, the goal and the two bounds on how long the mission may run. The id,
    the request key and its hash, the status, the plan version and the remaining timestamps are
    server-assigned, so a caller cannot name them and ``extra="forbid"`` says so out loud.

    The correlated trace writer attaches the trace link after creation.
    """

    model_config = ConfigDict(extra="forbid")

    initiator_trust: InitiatorTrust
    scope: MissionScope
    persona_id: Text128
    config_revision: int | None = None
    origin_channel: OriginChannel
    origin_turn_id: UUID | None = None
    job_id: int | None = None
    watch_run_id: int | None = None
    mode: MissionMode
    goal: Text2000 | None = None
    deadline_at: AwareDatetime
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def _lifecycle(self) -> Self:
        """Hold the rules a create can check: one source, and the deadline inside the expiry.

        ``deadline_at > created_at`` is the table's own check rather than this model's, because
        ``created_at`` is the server's ``now()`` and not something a caller supplies.
        """
        if self.job_id is not None and self.watch_run_id is not None:
            raise ValueError("a mission can link to a job or a watch run")
        if self.expires_at < self.deadline_at:
            raise ValueError("expires_at must not precede deadline_at")
        return self


class BudgetLimits(BaseModel):
    """The three positive ceilings a new mission's single budget row starts with.

    Only the maxima: the reservations and the spend start at zero, and the row lock that keeps
    a reservation inside the remaining budget belongs to SOL-17.
    """

    model_config = ConfigDict(extra="forbid")

    max_model_calls: Ceiling
    max_tool_calls: Ceiling
    max_output_tokens: Ceiling
