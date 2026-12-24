"""Synthetic household rows seeded at 0039 come through the upgrade to head, and a restore.

The upgrade path of an existing installation is the one path no test covered: the suite's
migration tests start from an empty database or from the current head, and never carry a
household's rows across a later revision. This test seeds the five tables a household's
identity, memory, reminders and console settings live in while the migration history stands at
`0039_package_history`, upgrades that database with the same `alembic upgrade` the `migrate`
service in deploy/docker-compose.yml runs, and holds Postgres to what it wrote: the whole
persisted row of every seeded table is read back column by column and fingerprinted, so a later
revision that rewrites, drops or orphans a row fails here instead of on an owner's installation.

`0039 -> head` used to be a no-op, and this file asserted it. Revision `0040_colony_missions`
supersedes that assertion deliberately rather than deleting it (see `SUPERSEDED_NO_OP`, which
records what the assertion said and why the reviewed step replaces it): `0039`'s only successor
is now `0040`, the upgrade that carries the seeded rows across is a reviewed step whose added
tables and columns are checked exactly, and the colony schema has cases of its own below — fresh
install, a synthetic rollback and re-upgrade, the column defaults and closed sets, a cross-mission
foreign key, the request key, the running-attempt partial unique rule, and cascade versus nullable
links. The seeded fingerprints have to be unchanged by every one of them.

The backup/restore half follows SOL-6's rehearsal: `pg_dump` the migrated database,
`pg_restore --exit-on-error --no-owner --no-acl` the archive into a second empty database on the
same disposable server, and compare the revision and the row fingerprints. The archive never
touches the filesystem: it is piped from `pg_dump` to `pg_restore` inside the fixture container.

Rollback is *not* an `alembic downgrade` of `0039`. That downgrade drops `package_events`, and
with it the parcel history an installation would lose on the way back (SOL-6). A rollback is the
previous image, and — when the schema moved — a restore of the `pg_dump` this test rehearses.
The test below records that; it never downgrades. `0040` is the other case: it adds tables and
touches nothing else, so `test_a_fresh_install_reaches_0040_and_a_synthetic_rollback_follows_it`
does downgrade it, re-upgrades it, and holds the schema of both ends.

Offering a server is explicit and local. `BIFLOK_FRESH_INSTALL_URL` — the variable the runner
already sets — names the `postgres` maintenance database of a disposable server on a loopback
address at port 5432, which is the port `biflok.db.database_url()` builds;
tools/fresh_install_db.py starts such a container, hands the URL to this file and removes the
container again. The two databases this test creates beside the offered one are its own and are
dropped again: the offered database is never migrated, written to or dropped. Without the
variable this file skips, like the rest of the database tests.

The guard, the database plumbing and the fingerprints are this file's own rather than the
fresh-install test's, so the two rehearsals stay independent (SOL-6): either can change without
weakening the other.
"""

import asyncio
from datetime import date, datetime, timezone
from hashlib import sha256
from ipaddress import IPv4Address, ip_address
import inspect
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from migration_head import migration_head

SERVER = Path(__file__).resolve().parents[1]
OFFERED = "BIFLOK_FRESH_INSTALL_URL"
SEEDED_REVISION = "0039_package_history"
UPGRADE_DATABASE = "bf_t14_upgrade_"
RESTORE_DATABASE = "bf_t14_restore_"
DATABASE_NAME = re.compile(r"bf_t14_(?:upgrade|restore)_[0-9a-f]{12}")
# The synthetic household this test carries across the upgrade. Every value is invented here:
# no household's person, reminder or setting is written, read or compared.
PERSON = "fixture-resident"
CONSOLE_USER = "fixture-console"
REMINDER_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000014")
REMINDER_DUE = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)
SETTINGS_KEY = "fixture_allowed"
# The settings biflok.db.database_url() reads: the ones the migrations connect with.
DB_SETTINGS = ("POSTGRES_USER", "POSTGRES_PASSWORD", "BIFLOK_DB_HOST", "POSTGRES_DB")
# The seeded tables, with the order their rows are fingerprinted in. Both names are literals of
# this file, never input.
SEEDED_TABLES = (
    ("people", "key"),
    ("person_identities", "kind, value"),
    ("memories", "id"),
    ("jobs", "id"),
    ("settings", "key"),
)
# The columns a fingerprint has to cover. A later migration that adds a column leaves this
# valid; one that takes the row apart without recreating it fails here.
EXPECTED_COLUMNS = {
    "people": {
        "key", "display_name", "kind", "birthday", "language", "timezone", "gender", "enabled",
        "created_at", "updated_at",
    },
    "person_identities": {"person_key", "kind", "value", "trust"},
    "memories": {
        "id", "assistant", "person", "category", "content", "importance", "embedding",
        "source_turn", "created_at", "updated_at", "deleted_at", "scope", "status",
        "confidence", "source", "source_turn_id", "sensitivity", "last_used_at", "use_count",
        "expires_at",
    },
    "jobs": {
        "id", "owner", "idempotency_key", "request_hash", "kind", "message", "created_at",
        "due_at", "status", "attempts", "lease_token", "lease_until", "delivered_at",
        "notify_status", "notified_at", "notify_attempts", "notify_error", "person_key",
        "schedule_id", "notify_channel", "acknowledged_at", "origin_satellite", "origin_area",
        "speaker_prompt_until", "speaker_fallback_at",
    },
    "settings": {"key", "value", "updated_at", "updated_by"},
}
ROLLBACK_PLAN = (
    "A rollback is the previous image on the additive schema, and a restore of the pg_dump "
    "this test rehearses when the schema moved; it is never a downgrade of 0039, whose "
    "downgrade drops package_events and with it the parcel history."
)
# What this file asserted until 0040 landed. Kept as a value, not deleted with the test that
# said it, so the change of head is a recorded decision instead of a quietly dropped assertion.
SUPERSEDED_NO_OP = (
    "Until 0040_colony_missions existed this file asserted that 0039 -> head is a no-op: 0039 "
    "was the single head, so `alembic upgrade head` applied no revision and every fingerprint "
    "had to be unchanged after it. The reviewed 0039 -> 0040 transition supersedes that "
    "assertion: the upgrade now applies the colony tables below, the head assertion names the "
    "new revision, and the seeded rows still have to come through untouched."
)

# --- The colony schema of SOL-10 ------------------------------------------------
# The eight tables revision 0040 adds, in the order it creates them, with every column the
# migration declares. A column added or lost by a later revision fails the comparison.
COLONY_REVISION = "0040_colony_missions"
CAPACITY_REVISION = "0042_colony_capacity"
STOCK_REVISION = "0043_biflok_stock_copy"
DEFAULTS_REVISION = "0044_biflok_defaults"
DATA_REVISION = "0045_biflok_identifier_cleanup"
HIVE_REVISION = "0046_hive_core"
AUTOMATIONS_REVISION = "0047_hive_automations"
TOKEN_AUDIT_REVISION = "0048_token_write_audit"
AGENT_CATALOG_REVISION = "0049_agent_catalog"
PROBES_REVISION = "0050_probes"
RESET_REVISION = "0051_revision_reset"
DIGEST_REVISION = "0052_digest_items"
BOARD_REVISION = "0053_board"
BOARD_TURN_REVISION = "0054_board_turn"
BEE_LIFE_REVISION = "0055_bee_life"
RESEARCH_REVISION = "0056_research"
TEAMS_REVISION = "0057_teams"
PETS_REVISION = "0058_pets"
PET_ACTIVITY_REVISION = "0059_pet_activity"
BOARD_FORUMS_REVISION = "0060_board_forums"
USAGE_STATS_REVISION = "0061_usage_stats"
# Later revisions are additive and are checked by test_migrations_fresh_install.py.
HEAD_REVISION = migration_head()
RUNTIME_TABLES = {"colony_capacity_pools", "colony_capacity_tickets"}
DATA_TABLES = {"biflok_migration_0045_provenance"}
HIVE_TABLES = {"bees", "definition_revisions", "prompt_overrides"}
AUTOMATION_TABLES = {"automations", "automation_runs", "run_steps"}
TOKEN_AUDIT_TABLES = {"api_token_audit"}
AGENT_CATALOG_TABLES = {"bee_roles", "tool_packs"}
PROBES_TABLES = {"probe_state"}
DIGEST_TABLES = {"digest_items"}
BOARD_TABLES = {"board_threads", "board_posts", "board_reactions", "board_forums"}
BEE_LIFE_TABLES = {"bee_life", "bee_journal"}
RESEARCH_TABLES = {"research_reports", "research_sources"}
TEAMS_TABLES = {"teams", "team_runs"}
PET_TABLES = {"pet_profiles", "pet_self_revisions"}
USAGE_TABLES = {"llm_calls", "api_calls"}
RUNTIME_COLUMNS = {
    "colony_missions": {"origin_session_ref"},
    "colony_assignments": {f"max_{name}" for name in ("model_calls", "tool_calls", "output_tokens")},
    "colony_attempts": {"work_started_at"} | {
        f"{prefix}_{name}" for prefix in ("reserved", "charged")
        for name in ("model_calls", "tool_calls", "output_tokens")
    },
}

COLONY_TABLES = (
    "colony_missions",
    "colony_assignments",
    "colony_dependencies",
    "colony_attempts",
    "colony_findings",
    "colony_events",
    "colony_proposals",
    "colony_budgets",
)
# What the reviewed steps from 0040 to 0061 add. Revisions after them may add more.
REVIEWED_TABLES = (
    set(COLONY_TABLES) | RUNTIME_TABLES | DATA_TABLES | HIVE_TABLES | AUTOMATION_TABLES
    | TOKEN_AUDIT_TABLES | AGENT_CATALOG_TABLES | PROBES_TABLES | DIGEST_TABLES | BOARD_TABLES
    | BEE_LIFE_TABLES | RESEARCH_TABLES | TEAMS_TABLES | PET_TABLES | USAGE_TABLES
)
COLONY_COLUMNS = {
    "colony_missions": {
        "id", "owner_key", "request_key", "request_hash", "initiator_trust", "scope",
        "persona_id", "config_revision", "origin_channel", "origin_turn_id", "trace_id",
        "job_id", "watch_run_id", "mode", "status", "goal", "result_summary", "plan_version",
        "created_at", "updated_at", "deadline_at", "expires_at", "cancel_requested_at",
        "finished_at",
    },
    "colony_assignments": {
        "mission_id", "id", "plan_version", "node_key", "role", "capability", "objective",
        "required", "priority", "status", "ready_at", "finished_at", "failure_code",
        "created_at", "updated_at",
    },
    "colony_dependencies": {"mission_id", "assignment_id", "needs_id"},
    "colony_attempts": {
        "mission_id", "assignment_id", "attempt_no", "lease_token", "lease_until",
        "heartbeat_at", "started_at", "finished_at", "endpoint_label", "status", "failure_code",
    },
    "colony_findings": {
        "mission_id", "id", "assignment_id", "attempt_no", "ordinal", "summary", "provenance",
        "created_at",
    },
    "colony_events": {"seq", "mission_id", "assignment_id", "kind", "details", "created_at"},
    "colony_proposals": {
        "mission_id", "id", "assignment_id", "idempotency_key", "tool_id", "arguments",
        "status", "ledger_id", "created_at", "updated_at",
    },
    "colony_budgets": {
        "mission_id", "max_model_calls", "max_tool_calls", "max_output_tokens",
        "reserved_model_calls", "spent_model_calls", "reserved_tool_calls", "spent_tool_calls",
        "reserved_output_tokens", "spent_output_tokens", "updated_at",
    },
}
# Every secondary index SOL-10 lists, plus the partial unique index on running attempts. The
# composite primary and unique keys index themselves, so they are not repeated here.
COLONY_INDEXES = (
    "colony_missions_owner_idx",
    "colony_missions_origin_turn_idx",
    "colony_missions_trace_idx",
    "colony_missions_job_idx",
    "colony_missions_watch_run_idx",
    "colony_missions_expiry_idx",
    "colony_assignments_ready_idx",
    "colony_dependencies_needs_idx",
    "colony_attempts_running_idx",
    "colony_attempts_lease_idx",
    "colony_events_mission_idx",
    "colony_proposals_assignment_idx",
)
# The named constraints that carry SOL-10's rules: composite keys and foreign keys, the uniques,
# and the checks a write has to satisfy. Names are part of the schema a later stage compiles
# against, so losing one fails here.
COLONY_CONSTRAINTS = (
    "colony_missions_pkey",
    "colony_missions_owner_fkey",
    "colony_missions_config_revision_fkey",
    "colony_missions_trace_fkey",
    "colony_missions_job_fkey",
    "colony_missions_watch_run_fkey",
    "colony_missions_request_unique",
    "colony_missions_request_hash_check",
    "colony_missions_initiator_trust_check",
    "colony_missions_scope_object_check",
    "colony_missions_scope_tool_ids_check",
    "colony_missions_persona_id_check",
    "colony_missions_origin_channel_check",
    "colony_missions_mode_check",
    "colony_missions_status_check",
    "colony_missions_goal_check",
    "colony_missions_result_summary_check",
    "colony_missions_plan_version_check",
    "colony_missions_single_source_check",
    "colony_missions_deadline_check",
    "colony_missions_expiry_check",
    "colony_missions_finished_check",
    "colony_assignments_pkey",
    "colony_assignments_mission_fkey",
    "colony_assignments_node_unique",
    "colony_assignments_plan_version_check",
    "colony_assignments_node_key_check",
    "colony_assignments_role_check",
    "colony_assignments_capability_check",
    "colony_assignments_objective_check",
    "colony_assignments_priority_check",
    "colony_assignments_status_check",
    "colony_assignments_ready_check",
    "colony_assignments_failure_code_check",
    "colony_assignments_finished_check",
    "colony_dependencies_pkey",
    "colony_dependencies_assignment_fkey",
    "colony_dependencies_needs_fkey",
    "colony_dependencies_distinct_check",
    "colony_attempts_pkey",
    "colony_attempts_assignment_fkey",
    "colony_attempts_lease_unique",
    "colony_attempts_attempt_no_check",
    "colony_attempts_status_check",
    "colony_attempts_finished_check",
    "colony_attempts_lease_window_check",
    "colony_attempts_endpoint_label_check",
    "colony_attempts_failure_code_check",
    "colony_findings_pkey",
    "colony_findings_attempt_fkey",
    "colony_findings_ordinal_unique",
    "colony_findings_ordinal_check",
    "colony_findings_summary_check",
    "colony_findings_provenance_check",
    "colony_events_pkey",
    "colony_events_mission_fkey",
    "colony_events_assignment_fkey",
    "colony_events_kind_check",
    "colony_events_details_check",
    "colony_proposals_pkey",
    "colony_proposals_assignment_fkey",
    "colony_proposals_ledger_fkey",
    "colony_proposals_idempotency_unique",
    "colony_proposals_ledger_unique",
    "colony_proposals_tool_id_check",
    "colony_proposals_arguments_check",
    "colony_proposals_status_check",
    "colony_budgets_pkey",
    "colony_budgets_mission_fkey",
    "colony_budgets_max_model_calls_check",
    "colony_budgets_max_tool_calls_check",
    "colony_budgets_max_output_tokens_check",
    "colony_budgets_reserved_model_calls_check",
    "colony_budgets_spent_model_calls_check",
    "colony_budgets_reserved_tool_calls_check",
    "colony_budgets_spent_tool_calls_check",
    "colony_budgets_reserved_output_tokens_check",
    "colony_budgets_spent_output_tokens_check",
)
# The synthetic colony rows every case in the module acts on. Invented here: no household's
# mission, scope or finding is written, read or compared.
COLONY_OWNER = "fixture-colony-owner"
COLONY_NEIGHBOUR = "fixture-colony-neighbour"
COLONY_CASCADE_OWNER = "fixture-colony-cascade"
MISSION_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000040")
NEIGHBOUR_MISSION_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000041")
ASSIGNMENT_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000042")
NEIGHBOUR_ASSIGNMENT_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000043")
REQUEST_KEY = uuid.UUID("4f14c0de-0000-4000-8000-000000000044")
NEIGHBOUR_REQUEST_KEY = uuid.UUID("4f14c0de-0000-4000-8000-000000000045")
LEASE_TOKEN = uuid.UUID("4f14c0de-0000-4000-8000-000000000046")
FINDING_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000047")
PROPOSAL_ID = uuid.UUID("4f14c0de-0000-4000-8000-000000000048")
IDEMPOTENCY_KEY = uuid.UUID("4f14c0de-0000-4000-8000-000000000049")
LEDGER_ID = "fixture-action-0001"
SCOPE = json.dumps({"tool_ids": ["fixture.light", "fixture.sensor"], "reason": "synthetic"})


def person_statement(key: str) -> tuple[str, dict]:
    return (
        "INSERT INTO people (key, display_name, kind) VALUES (:key, :display_name, 'adult')",
        {"key": key, "display_name": f"Fixture resident {key}"},
    )


def mission_statement(mission: uuid.UUID, *, owner: str = COLONY_OWNER,
                      request_key: uuid.UUID = REQUEST_KEY, mode: str = "read_only",
                      job_id: int | None = None,
                      watch_run_id: int | None = None) -> tuple[str, dict]:
    """One mission with only the columns an admission writes; everything else is a default."""
    return (
        """
        INSERT INTO colony_missions (id, owner_key, request_key, request_hash, initiator_trust,
            scope, persona_id, origin_channel, mode, job_id, watch_run_id, deadline_at, expires_at)
        VALUES (:id, :owner_key, :request_key, :request_hash, 'verified', CAST(:scope AS jsonb),
            'biflok', 'web', :mode, :job_id, :watch_run_id,
            now() + interval '90 seconds', now() + interval '30 days')
        """,
        {
            "id": mission,
            "owner_key": owner,
            "request_key": request_key,
            "request_hash": sha256(f"SW-C01 synthetic mission {mission}".encode()).digest(),
            "scope": SCOPE,
            "mode": mode,
            "job_id": job_id,
            "watch_run_id": watch_run_id,
        },
    )


def assignment_statement(mission: uuid.UUID, assignment: uuid.UUID, node_key: str,
                         *, plan_version: int = 1) -> tuple[str, dict]:
    return (
        """
        INSERT INTO colony_assignments (mission_id, id, plan_version, node_key, role, capability,
            objective)
        VALUES (:mission_id, :id, :plan_version, :node_key, 'scout', 'fixture.capability',
            'Record one synthetic observation.')
        """,
        {
            "mission_id": mission,
            "id": assignment,
            "plan_version": plan_version,
            "node_key": node_key,
        },
    )


def attempt_statement(mission: uuid.UUID, assignment: uuid.UUID, attempt_no: int,
                      lease: uuid.UUID, *, status: str = "running",
                      finished_at: datetime | None = None) -> tuple[str, dict]:
    return (
        """
        INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token,
            lease_until, heartbeat_at, started_at, finished_at, status)
        VALUES (:mission_id, :assignment_id, :attempt_no, :lease_token,
            now() + interval '30 seconds', now(), now(), :finished_at, :status)
        """,
        {
            "mission_id": mission,
            "assignment_id": assignment,
            "attempt_no": attempt_no,
            "lease_token": lease,
            "finished_at": finished_at,
            "status": status,
        },
    )


def finding_statement(mission: uuid.UUID, finding: uuid.UUID, *, attempt_no: int = 1,
                      ordinal: int = 1,
                      assignment: uuid.UUID = ASSIGNMENT_ID) -> tuple[str, dict]:
    return (
        """
        INSERT INTO colony_findings (mission_id, id, assignment_id, attempt_no, ordinal, summary,
            provenance)
        VALUES (:mission_id, :id, :assignment_id, :attempt_no, :ordinal,
            'Fixture resident reported the synthetic reading.', CAST(:provenance AS jsonb))
        """,
        {
            "mission_id": mission,
            "id": finding,
            "assignment_id": assignment,
            "attempt_no": attempt_no,
            "ordinal": ordinal,
            "provenance": json.dumps({"kind": "fixture", "reference": "fixture://finding/one"}),
        },
    )


def event_statement(mission: uuid.UUID, kind: str, *,
                    assignment: uuid.UUID | None = None,
                    details: dict | None = None) -> tuple[str, dict]:
    """One event row; a `details` of `None` leaves the column to its `'{}'` default."""
    if details is None:
        return (
            """
            INSERT INTO colony_events (mission_id, assignment_id, kind)
            VALUES (:mission_id, :assignment_id, :kind)
            """,
            {"mission_id": mission, "assignment_id": assignment, "kind": kind},
        )
    return (
        """
        INSERT INTO colony_events (mission_id, assignment_id, kind, details)
        VALUES (:mission_id, :assignment_id, :kind, CAST(:details AS jsonb))
        """,
        {
            "mission_id": mission,
            "assignment_id": assignment,
            "kind": kind,
            "details": json.dumps(details),
        },
    )


def proposal_statement(mission: uuid.UUID, proposal: uuid.UUID, *,
                       assignment: uuid.UUID = ASSIGNMENT_ID, key: uuid.UUID = IDEMPOTENCY_KEY,
                       ledger_id: str | None = None,
                       status: str = "proposed") -> tuple[str, dict]:
    return (
        """
        INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key, tool_id,
            arguments, status, ledger_id)
        VALUES (:mission_id, :id, :assignment_id, :idempotency_key, 'fixture.light',
            CAST(:arguments AS jsonb), :status, :ledger_id)
        """,
        {
            "mission_id": mission,
            "id": proposal,
            "assignment_id": assignment,
            "idempotency_key": key,
            "arguments": json.dumps({"entity_id": "fixture.light", "brightness": 1}),
            "status": status,
            "ledger_id": ledger_id,
        },
    )


def budget_statement(mission: uuid.UUID, *, model_calls: int = 12, tool_calls: int = 16,
                     output_tokens: int = 2048) -> tuple[str, dict]:
    return (
        """
        INSERT INTO colony_budgets (mission_id, max_model_calls, max_tool_calls, max_output_tokens)
        VALUES (:mission_id, :model_calls, :tool_calls, :output_tokens)
        """,
        {
            "mission_id": mission,
            "model_calls": model_calls,
            "tool_calls": tool_calls,
            "output_tokens": output_tokens,
        },
    )


def colony_stage() -> list[tuple[str, dict]]:
    """The two synthetic missions, their plans and one row of every child table, in order."""
    return [
        person_statement(COLONY_OWNER),
        person_statement(COLONY_NEIGHBOUR),
        mission_statement(MISSION_ID),
        mission_statement(NEIGHBOUR_MISSION_ID, owner=COLONY_NEIGHBOUR,
                          request_key=NEIGHBOUR_REQUEST_KEY),
        budget_statement(MISSION_ID),
        budget_statement(NEIGHBOUR_MISSION_ID),
        assignment_statement(MISSION_ID, ASSIGNMENT_ID, "plan.node.one"),
        assignment_statement(NEIGHBOUR_MISSION_ID, NEIGHBOUR_ASSIGNMENT_ID, "plan.node.two"),
        attempt_statement(MISSION_ID, ASSIGNMENT_ID, 1, LEASE_TOKEN),
        finding_statement(MISSION_ID, FINDING_ID),
        event_statement(MISSION_ID, "mission.queued"),
        event_statement(MISSION_ID, "attempt.started", assignment=ASSIGNMENT_ID,
                        details={"reason": "synthetic"}),
        # The migration itself writes nothing here: SOL-10 keeps this table empty until SOL-15.
        # One synthetic proposal in a throwaway database is what proves its constraints hold.
        proposal_statement(MISSION_ID, PROPOSAL_ID, ledger_id=None),
    ]


requires_database = pytest.mark.skipif(
    os.getenv(OFFERED) is None,
    reason=f"set {OFFERED} to a disposable PostgreSQL server (tools/fresh_install_db.py offers one)",
)


def is_disposable_address(host: str | None) -> bool:
    try:
        address = ip_address(host or "")
    except ValueError:
        return False
    return isinstance(address, IPv4Address) and IPv4Address("127.0.0.5") <= address <= IPv4Address("127.0.0.59")


def upgrade_url(offered: str) -> URL:
    """The offered URL with the asyncpg driver, checked to be a disposable local server.

    The upgrade test creates its own two databases beside the offered one, so the URL must name
    the `postgres` maintenance database of a server this swarm may throw away — never the
    household's database and never a container the host keeps. The migrations take their address
    from biflok.db.database_url(), which reads a host but no port, so the server has to publish
    port 5432 on the fixture loopback range.
    """
    try:
        url = make_url(offered)
    except (ArgumentError, ValueError):
        raise AssertionError(f"{OFFERED} must name a disposable PostgreSQL server") from None
    complaints = []
    if url.get_backend_name() != "postgresql":
        complaints.append("a PostgreSQL URL")
    if not is_disposable_address(url.host):
        complaints.append("the fixture loopback range (127.0.0.5 to 127.0.0.59)")
    if url.query:
        complaints.append("no connection URL query parameters")
    if url.port != 5432:
        complaints.append("port 5432, the port biflok.db.database_url() connects to")
    if url.database != "postgres":
        complaints.append("the 'postgres' maintenance database, never an application database")
    if not url.username or not url.password:
        complaints.append("a user and a password")
    assert not complaints, (
        f"{OFFERED} must name a disposable PostgreSQL server: " + ", ".join(complaints) + "."
    )
    return url.set(drivername="postgresql+asyncpg")


def script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(SERVER / "alembic.ini")))


def head_revisions() -> list[str]:
    return script_directory().get_heads()


def canonical(value):
    """One column value as JSON can carry it, so two fingerprints compare like for like."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def fingerprint(row: dict) -> str:
    """A digest of every column of one row, independent of the order they come back in."""
    body = json.dumps(
        {name: canonical(value) for name, value in row.items()}, sort_keys=True, default=str,
    )
    return sha256(body.encode()).hexdigest()


def seed_statements() -> list[tuple[str, str, dict]]:
    """The one synthetic row of every seeded table, every value bound as a parameter."""
    return [
        ("people", """
            INSERT INTO people (key, display_name, kind, birthday, language, timezone, gender, enabled)
            VALUES (:key, :display_name, :kind, :birthday, :language, :timezone, :gender, :enabled)
        """, {
            "key": PERSON,
            "display_name": "Fixture Resident",
            "kind": "adult",
            "birthday": date(1979, 4, 1),
            "language": "en",
            "timezone": "UTC",
            "gender": "nonbinary",
            "enabled": True,
        }),
        ("person_identities", """
            INSERT INTO person_identities (person_key, kind, value, trust)
            VALUES (:person_key, :kind, :value, :trust)
        """, {
            "person_key": PERSON,
            "kind": "console_user",
            "value": CONSOLE_USER,
            "trust": "verified",
        }),
        ("memories", """
            INSERT INTO memories (person, category, content, importance, scope, status, confidence,
                source, sensitivity)
            VALUES (:person, :category, :content, :importance, :scope, :status, :confidence,
                :source, :sensitivity)
        """, {
            "person": PERSON,
            "category": "fact",
            "content": "Fixture resident keeps the synthetic library card in the blue drawer.",
            "importance": 0.5,
            "scope": "person",
            "status": "active",
            "confidence": 1.0,
            "source": "explicit",
            "sensitivity": "private",
        }),
        ("jobs", """
            INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, status,
                person_key)
            VALUES (:owner, CAST(:idempotency_key AS uuid), :request_hash, :kind, :message,
                :due_at, :status, :person_key)
        """, {
            "owner": PERSON,
            "idempotency_key": str(REMINDER_ID),
            "request_hash": sha256(b"SW-T14 synthetic reminder").digest(),
            "kind": "reminder",
            "message": "Fixture reminder: the synthetic library book is due.",
            "due_at": REMINDER_DUE,
            "status": "queued",
            "person_key": PERSON,
        }),
        ("settings", """
            INSERT INTO settings (key, value, updated_by)
            VALUES (:key, CAST(:value AS jsonb), :updated_by)
        """, {
            "key": SETTINGS_KEY,
            "value": json.dumps({
                "fixture_resident": {"enabled": True, "label": "Synthetic fixture"},
                "source": "sw-t14",
            }),
            "updated_by": CONSOLE_USER,
        }),
    ]


async def admin_call(url: URL, *statements: tuple[str, dict | None]) -> list:
    """Run statements on the offered server; CREATE and DROP DATABASE need autocommit."""
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            return [
                await connection.scalar(text(statement), values) if values is not None
                else await connection.execute(text(statement))
                for statement, values in statements
            ]
    finally:
        await engine.dispose()


def create_empty_database(url: URL, name: str) -> None:
    assert DATABASE_NAME.fullmatch(name), f"unexpected database name {name!r}"
    # template0 holds no user objects at all, so the new database is empty rather than
    # "empty except for what a previous run left in template1".
    asyncio.run(admin_call(url, (f'CREATE DATABASE "{name}" TEMPLATE template0', None)))


def drop_database(url: URL, name: str) -> None:
    # WITH (FORCE) is PostgreSQL 13 and newer, as the image in deploy/ is.
    remaining = asyncio.run(admin_call(
        url,
        (f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', None),
        ("SELECT count(*) FROM pg_database WHERE datname = :name", {"name": name}),
    ))
    assert remaining[-1] == 0, f"the disposable database {name} was not removed"


def alembic(url: URL, database: str, *command: str) -> subprocess.CompletedProcess:
    """`alembic <command>` against one database, as the deploy's migrate service runs it.

    The child gets the database settings and nothing else, so a migration run cannot see a model
    endpoint, a provider key or any other application setting.
    """
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "BIFLOK_DB_HOST": url.host or "",
        "POSTGRES_DB": database,
    }
    assert set(DB_SETTINGS) <= set(environment)
    return subprocess.run(
        [sys.executable, "-m", "alembic", *command],
        cwd=SERVER, env=environment, capture_output=True, text=True, timeout=300,
    )


def alembic_upgrade(url: URL, database: str, target: str = "head") -> subprocess.CompletedProcess:
    return alembic(url, database, "upgrade", target)


def alembic_downgrade(url: URL, database: str, target: str) -> subprocess.CompletedProcess:
    return alembic(url, database, "downgrade", target)


async def seed(url: URL) -> dict[str, int]:
    """Write the synthetic rows and report how many rows each statement inserted."""
    inserted = {}
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            for table, statement, values in seed_statements():
                result = await connection.execute(text(statement), values)
                inserted[table] = result.rowcount
                assert result.rowcount == 1, f"seeding {table} inserted {result.rowcount} rows"
    finally:
        await engine.dispose()
    return inserted


async def read_snapshot(url: URL) -> dict:
    """The revision, the tables and every seeded row as a fingerprint of all its columns."""
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            revision = [row[0] for row in await connection.execute(text(
                "SELECT version_num FROM alembic_version"))]
            tables = sorted(row[0] for row in await connection.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
            rows = {}
            for table, order in SEEDED_TABLES:
                columns = [row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :table "
                    "ORDER BY ordinal_position"), {"table": table})]
                stored = [dict(row) for row in (await connection.execute(text(
                    f"SELECT * FROM {table} ORDER BY {order}"))).mappings()]
                rows[table] = {
                    "columns": columns,
                    "count": len(stored),
                    "fingerprints": [fingerprint(row) for row in stored],
                }
            return {"revision": revision, "tables": tables, "rows": rows}
    finally:
        await engine.dispose()


async def read_schema(url: URL) -> dict:
    """The revision, every table, the colony columns, and the index and constraint names."""
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            revision = [row[0] for row in await connection.execute(text(
                "SELECT version_num FROM alembic_version"))]
            tables = {row[0] for row in await connection.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))}
            columns = {
                table: {row[0] for row in await connection.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :table"), {"table": table})}
                for table in COLONY_TABLES
            }
            indexes = {row[0] for row in await connection.execute(text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"))}
            constraints = {row[0] for row in await connection.execute(text(
                "SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace"))}
            return {
                "revision": revision,
                "tables": tables,
                "colony_columns": {table: columns[table] for table in COLONY_TABLES
                                   if table in tables},
                "indexes": indexes,
                "constraints": constraints,
            }
    finally:
        await engine.dispose()


async def write(url: URL, statement: str, values: dict | None = None):
    """Run one statement and hand back its RETURNING value, committed."""
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            return await connection.scalar(text(statement), values)
    finally:
        await engine.dispose()


async def execute(url: URL, *statements: tuple[str, dict | None]) -> None:
    """Run statements in one transaction and commit them together."""
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            for statement, values in statements:
                await connection.execute(text(statement), values)
    finally:
        await engine.dispose()


async def refused(url: URL, *statements: tuple[str, dict | None]) -> str:
    """Run statements in one rolled-back transaction; report the SQLSTATE that refused them.

    Nothing is left behind: the transaction is rolled back, so the same case can run again and no
    other case sees a half-written row.
    """
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            for statement, values in statements:
                await connection.execute(text(statement), values)
    except SQLAlchemyError as error:
        return getattr(getattr(error, "orig", None), "sqlstate", "")
    finally:
        await engine.dispose()
    raise AssertionError("the database accepted a write SOL-10 says it has to refuse")


async def read_all(url: URL, statement: str, values: dict | None = None) -> list[dict]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return [dict(row) for row in
                    (await connection.execute(text(statement), values)).mappings()]
    finally:
        await engine.dispose()


async def read_scalar(url: URL, statement: str, values: dict | None = None):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return await connection.scalar(text(statement), values)
    finally:
        await engine.dispose()


def client_command(address: str | None) -> Callable[[str], list[str]]:
    """How to start pg_dump or pg_restore against the disposable server: with the programs that came
    with it, or inside the exact container that the disposable runner started on the local daemon."""
    if programs := os.environ.get("BIFLOK_FRESH_INSTALL_BIN"):
        return lambda program: [f"{programs}/{program}", "-h", address or ""]
    host = os.environ.get("BIFLOK_FRESH_INSTALL_DOCKER_HOST", "")
    name = os.environ.get("BIFLOK_FRESH_INSTALL_CONTAINER", "")
    assert host.startswith("unix:///") and "\n" not in host, "use tools/fresh_install_db.py with local Docker"
    assert re.fullmatch(r"bf-t13-[0-9a-f]{8}", name), "use the container from tools/fresh_install_db.py"
    listed = subprocess.run(
        ["docker", "--host", host, "port", name, "5432/tcp"],
        capture_output=True, text=True, timeout=60,
    )
    assert listed.returncode == 0 and listed.stdout.strip() == f"{address}:5432", (
        "the fixture container does not own the offered database port"
    )
    return lambda program: ["docker", "--host", host, "exec", "-i", name, program]


def pg_dump(url: URL, client: Callable[[str], list[str]], database: str) -> bytes:
    """A custom-format archive of one disposable database, streamed out of the fixture."""
    assert DATABASE_NAME.fullmatch(database), f"unexpected database name {database!r}"
    completed = subprocess.run(
        [*client("pg_dump"), "-Fc", "-U", url.username or "", database],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=300,
    )
    assert completed.returncode == 0, (
        f"pg_dump of the synthetic database {database} failed: "
        f"{completed.stderr.decode(errors='replace').strip()}")
    assert completed.stdout.startswith(b"PGDMP"), "pg_dump did not write a custom-format archive"
    return completed.stdout


def pg_restore(url: URL, client: Callable[[str], list[str]], database: str, archive: bytes) -> None:
    """`pg_restore --exit-on-error --no-owner --no-acl` of that archive into an empty database."""
    assert DATABASE_NAME.fullmatch(database), f"unexpected database name {database!r}"
    assert archive.startswith(b"PGDMP"), "the archive is not a custom-format pg_dump"
    completed = subprocess.run(
        [*client("pg_restore"), "--exit-on-error", "--no-owner", "--no-acl", "-U", url.username or "", "-d", database],
        input=archive, capture_output=True, timeout=300,
    )
    assert completed.returncode == 0, (
        f"pg_restore into the second disposable database {database} failed: "
        f"{completed.stderr.decode(errors='replace').strip()}")


@pytest.mark.parametrize("offered", [
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@db.example.invalid:5432/postgres",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/biflok",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:6543/postgres",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.5:5432/postgres?host=placeholder-not-a-secret",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.1:5432/postgres",
    "postgresql+asyncpg://fixture:placeholder-not-a-secret@127.0.0.60:5432/postgres",
    "postgresql+asyncpg://fixture@127.0.0.5:5432/postgres",
    "sqlite+aiosqlite:///tmp/biflok.sqlite",
    "placeholder-not-a-secret",
])
def test_only_a_disposable_local_maintenance_database_is_accepted(offered):
    with pytest.raises(AssertionError) as refused:
        upgrade_url(offered)
    assert OFFERED in str(refused.value)
    # The URL is named back in the failure, but never with its password in it.
    assert "placeholder-not-a-secret" not in str(refused.value)


def test_the_reviewed_0039_to_0040_transition_supersedes_the_no_op_assertion():
    """This assertion replaces the one that said `0039 -> head` is a no-op; it is not dropped.

    `SUPERSEDED_NO_OP` keeps what the old assertion claimed and why the reviewed step replaces
    it, so the change of head is a decision recorded in the file rather than a deleted test.
    """
    heads = head_revisions()
    assert len(heads) == 1, f"the migration directory has more than one head: {heads}"
    assert heads == [HEAD_REVISION]
    scripts = script_directory()
    assert USAGE_STATS_REVISION in {
        revision.revision for revision in scripts.iterate_revisions(HEAD_REVISION, BOARD_FORUMS_REVISION)}
    assert scripts.get_revision(USAGE_STATS_REVISION).down_revision == BOARD_FORUMS_REVISION
    assert scripts.get_revision(BOARD_FORUMS_REVISION).down_revision == PET_ACTIVITY_REVISION
    assert scripts.get_revision(PETS_REVISION).down_revision == TEAMS_REVISION
    assert scripts.get_revision(TEAMS_REVISION).down_revision == RESEARCH_REVISION
    assert scripts.get_revision(RESEARCH_REVISION).down_revision == BEE_LIFE_REVISION
    assert scripts.get_revision(BEE_LIFE_REVISION).down_revision == BOARD_TURN_REVISION
    assert scripts.get_revision(BOARD_TURN_REVISION).down_revision == BOARD_REVISION
    assert scripts.get_revision(BOARD_REVISION).down_revision == DIGEST_REVISION
    assert scripts.get_revision(DIGEST_REVISION).down_revision == RESET_REVISION
    assert scripts.get_revision(RESET_REVISION).down_revision == PROBES_REVISION
    assert scripts.get_revision(PROBES_REVISION).down_revision == AGENT_CATALOG_REVISION
    assert scripts.get_revision(AGENT_CATALOG_REVISION).down_revision == TOKEN_AUDIT_REVISION
    assert scripts.get_revision(TOKEN_AUDIT_REVISION).down_revision == AUTOMATIONS_REVISION
    assert scripts.get_revision(AUTOMATIONS_REVISION).down_revision == HIVE_REVISION
    assert scripts.get_revision(HIVE_REVISION).down_revision == DATA_REVISION
    assert scripts.get_revision(DATA_REVISION).down_revision == DEFAULTS_REVISION
    assert scripts.get_revision(DEFAULTS_REVISION).down_revision == STOCK_REVISION
    assert scripts.get_revision(STOCK_REVISION).down_revision == CAPACITY_REVISION
    assert scripts.get_revision(CAPACITY_REVISION).down_revision == "0041_colony_attempt_budget"
    assert scripts.get_revision("0041_colony_attempt_budget").down_revision == COLONY_REVISION
    assert "0039 -> head is a no-op" in SUPERSEDED_NO_OP
    assert "supersedes" in SUPERSEDED_NO_OP
    successor = script_directory().get_revision(SEEDED_REVISION).nextrev
    assert successor == frozenset({COLONY_REVISION}), (
        f"{SEEDED_REVISION} now leads to {sorted(successor)}, not only to {COLONY_REVISION}: an "
        f"upgrade from {SEEDED_REVISION} applies more than the reviewed colony step")
    colony = script_directory().get_revision(COLONY_REVISION)
    assert colony.down_revision == SEEDED_REVISION, (
        f"{COLONY_REVISION} declares down_revision {colony.down_revision!r}, not "
        f"{SEEDED_REVISION!r}: it is not the additive step SOL-10 reserves")


def test_the_colony_revision_creates_and_drops_exactly_the_eight_tables():
    """The upgrade adds the eight tables; the downgrade drops those eight and nothing else."""
    revision = script_directory().get_revision(COLONY_REVISION)
    upgrade_sql = inspect.getsource(revision.module.upgrade)
    downgrade_sql = inspect.getsource(revision.module.downgrade)
    for table in COLONY_TABLES:
        assert f"CREATE TABLE {table}" in upgrade_sql, (
            f"{COLONY_REVISION} does not create {table}")
    assert "ALTER TABLE" not in upgrade_sql and "DROP TABLE" not in upgrade_sql, (
        "the colony revision is additive: it may not alter or drop an existing table")
    assert "for table in reversed(COLONY_TABLES)" in downgrade_sql, (
        "the downgrade does not drop the colony tables in reverse creation order")
    assert tuple(reversed(COLONY_TABLES)) == (
        "colony_budgets", "colony_proposals", "colony_events", "colony_findings",
        "colony_attempts", "colony_dependencies", "colony_assignments", "colony_missions",
    ), "COLONY_TABLES is not in dependency order, so its reverse is not a safe drop order"
    assert set(COLONY_TABLES) == set(re.findall(r'CREATE TABLE (\w+)', upgrade_sql)), (
        "the revision creates a table this file does not know about, or misses one it does")



def test_the_recorded_rollback_plan_is_the_previous_image_and_a_restore_not_a_0039_downgrade():
    assert SEEDED_REVISION == "0039_package_history"
    assert "previous image" in ROLLBACK_PLAN
    assert "pg_dump" in ROLLBACK_PLAN
    assert "package_events" in ROLLBACK_PLAN and "parcel history" in ROLLBACK_PLAN


def test_the_seed_writes_one_row_into_every_fingerprinted_table():
    assert [table for table, _, _ in seed_statements()] == [table for table, _ in SEEDED_TABLES]
    assert all(values for _, _, values in seed_statements())


def test_every_seeded_row_is_synthetic_and_linked_to_the_fixture_person():
    rows = {table: values for table, _, values in seed_statements()}
    assert rows["people"]["key"] == PERSON
    assert PERSON.startswith("fixture-")
    assert rows["person_identities"]["person_key"] == rows["people"]["key"]
    assert rows["person_identities"]["value"].startswith("fixture-")
    assert "synthetic" in rows["memories"]["content"]
    assert rows["memories"]["person"] == rows["people"]["key"]
    assert rows["jobs"]["person_key"] == rows["people"]["key"]
    assert rows["jobs"]["idempotency_key"] == str(REMINDER_ID)
    assert (REMINDER_ID.version, REMINDER_ID.variant) == (4, uuid.RFC_4122)
    assert rows["settings"]["key"] == SETTINGS_KEY
    assert rows["settings"]["updated_by"] == CONSOLE_USER


def test_a_fingerprint_covers_every_column_of_a_row():
    row = {
        "id": 1,
        "content": "synthetic fact",
        "importance": 0.5,
        "created_at": datetime(2030, 1, 1, tzinfo=timezone.utc),
        "request_hash": b"\x00\x01",
    }
    assert fingerprint(row) == fingerprint(dict(reversed(list(row.items()))))
    for column in row:
        changed = {**row, column: None}
        assert fingerprint(changed) != fingerprint(row), f"a change to {column} kept the fingerprint"


@requires_database
def test_synthetic_rows_seeded_at_0039_survive_upgrade_to_head_and_a_restore():
    server = upgrade_url(os.environ[OFFERED])
    client = client_command(server.host)
    upgraded = UPGRADE_DATABASE + uuid.uuid4().hex[:12]
    restored = RESTORE_DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, upgraded)
    try:
        source = server.set(database=upgraded)
        seeded_at = alembic_upgrade(server, upgraded, SEEDED_REVISION)
        assert seeded_at.returncode == 0, (
            f"alembic upgrade {SEEDED_REVISION} failed on an empty database ({upgraded}):\n"
            f"{seeded_at.stdout}\n{seeded_at.stderr}")
        reachable = asyncio.run(read_snapshot(source))
        assert reachable["revision"] == [SEEDED_REVISION], (
            f"the database stopped at {reachable['revision']}, not at {SEEDED_REVISION}: the rows "
            f"would be seeded somewhere other than the revision the upgrade starts from")
        assert {"config_revisions", "people", "package_events"} <= set(reachable["tables"]), (
            "a table of the first, the person registry or the last revision up to 0039 is "
            f"missing, so the history did not run to {SEEDED_REVISION}: {reachable['tables']}")

        counts = asyncio.run(seed(source))
        assert counts == dict.fromkeys([table for table, _ in SEEDED_TABLES], 1), counts
        before = asyncio.run(read_snapshot(source))
        rows_before = {table: asyncio.run(read_all(source, f"SELECT * FROM {table} ORDER BY {order}"))
                       for table, order in SEEDED_TABLES}
        # 0045 renames the default assistant; nothing else in a seeded row may move.
        rows_before["memories"][0]["assistant"] = "biflok"
        assert {table: values["count"] for table, values in before["rows"].items()} == (
            dict.fromkeys([table for table, _ in SEEDED_TABLES], 1)), "a seeded row is missing"
        for table, expected in EXPECTED_COLUMNS.items():
            covered = set(before["rows"][table]["columns"])
            assert expected <= covered, (
                f"{table}: the fingerprint does not cover {sorted(expected - covered)}, so the "
                f"comparison would pass over a column the upgrade dropped")

        reached = {}
        for attempt in ("the first", "a second"):
            upgraded_to_head = alembic_upgrade(server, upgraded)
            assert upgraded_to_head.returncode == 0, (
                f"alembic upgrade head failed on the database seeded at {SEEDED_REVISION} "
                f"({attempt} run):\n{upgraded_to_head.stdout}\n{upgraded_to_head.stderr}")
            after = asyncio.run(read_snapshot(source))
            assert after["revision"] == [HEAD_REVISION], (
                f"{attempt} upgrade to head left the revision at {after['revision']}, not at {HEAD_REVISION}")
            assert set(before["tables"]) <= set(after["tables"]), (
                f"{attempt} upgrade to head dropped {sorted(set(before['tables']) - set(after['tables']))}")
            added = set(after["tables"]) - set(before["tables"])
            assert REVIEWED_TABLES <= added, (
                f"{attempt} upgrade to head did not add {sorted(REVIEWED_TABLES - added)}")
            for table, order in SEEDED_TABLES:
                rows = asyncio.run(read_all(source, f"SELECT * FROM {table} ORDER BY {order}"))
                # A later revision may add a column. Every column the row was seeded with keeps its value.
                kept = [{column: row.get(column, "<dropped>") for column in rows_before[table][0]} for row in rows]
                assert kept == rows_before[table], f"{attempt} upgrade to head changed the seeded row in {table}"
            reached[attempt] = after
        assert reached["a second"] == reached["the first"], (
            "the second upgrade to head changed the schema or a row: once it is at "
            f"{HEAD_REVISION}, upgrading again has to be the no-op the migration promises")

        # The backup/restore rehearsal of SOL-6: dump the upgraded database and restore the
        # archive into a second, empty database beside it.
        create_empty_database(server, restored)
        archive = pg_dump(server, client, upgraded)
        pg_restore(server, client, restored, archive)
        recovered = asyncio.run(read_snapshot(server.set(database=restored)))
        assert recovered["revision"] == [HEAD_REVISION], (
            f"the restore landed at {recovered['revision']}, not {HEAD_REVISION}")
        moved = [table for table, values in reached["a second"]["rows"].items()
                 if values != recovered["rows"][table]]
        assert recovered == reached["a second"], (
            f"the restored database does not hold the rows, columns and revision of the upgraded "
            f"one: {moved}")
    finally:
        drop_database(server, upgraded)
        drop_database(server, restored)


# --- The colony schema cases of SOL-10 -----------------------------------------
# Every case below runs against a disposable database that the runner offers; none of them needs
# a household's server, and the rows they write are invented in this file.
DEFAULT_DETAILS_EVENT = "mission.queued"
# A write that breaks one rule, the values it needs, and the SQLSTATE that has to refuse it.
COLONY_REFUSALS = [
    ("a mission status outside the closed set",
     "UPDATE colony_missions SET status = 'paused' WHERE id = :id", {"id": MISSION_ID}, "23514"),
    ("a mission mode outside the closed set",
     "UPDATE colony_missions SET mode = 'live' WHERE id = :id", {"id": MISSION_ID}, "23514"),
    ("an initiator trust outside the closed set",
     "UPDATE colony_missions SET initiator_trust = 'probable' WHERE id = :id",
     {"id": MISSION_ID}, "23514"),
    ("an origin channel outside the closed set",
     "UPDATE colony_missions SET origin_channel = 'sms' WHERE id = :id",
     {"id": MISSION_ID}, "23514"),
    ("a plan version above the ceiling",
     "UPDATE colony_missions SET plan_version = 3 WHERE id = :id", {"id": MISSION_ID}, "23514"),
    ("a negative plan version",
     "UPDATE colony_missions SET plan_version = -1 WHERE id = :id", {"id": MISSION_ID}, "23514"),
    ("a request hash that is not a sha-256 digest",
     "UPDATE colony_missions SET request_hash = :value WHERE id = :id",
     {"id": MISSION_ID, "value": b"placeholder-not-a-digest"}, "23514"),
    ("a persona id over its bound",
     "UPDATE colony_missions SET persona_id = :value WHERE id = :id",
     {"id": MISSION_ID, "value": "p" * 129}, "23514"),
    ("a scope that is not a JSON object",
     "UPDATE colony_missions SET scope = CAST(:value AS jsonb) WHERE id = :id",
     {"id": MISSION_ID, "value": "[]"}, "23514"),
    ("a scope over its 2 KiB bound",
     "UPDATE colony_missions SET scope = CAST(:value AS jsonb) WHERE id = :id",
     {"id": MISSION_ID, "value": json.dumps({"reason": "s" * 2100})}, "23514"),
    ("more tool ids than the scope allows",
     "UPDATE colony_missions SET scope = CAST(:value AS jsonb) WHERE id = :id",
     {"id": MISSION_ID, "value": json.dumps({"tool_ids": [f"fixture.{n}" for n in range(33)]})},
     "23514"),
    ("tool ids that are not a list",
     "UPDATE colony_missions SET scope = CAST(:value AS jsonb) WHERE id = :id",
     {"id": MISSION_ID, "value": json.dumps({"tool_ids": "fixture.light"})}, "23514"),
    ("an empty goal",
     "UPDATE colony_missions SET goal = '' WHERE id = :id", {"id": MISSION_ID}, "23514"),
    ("a goal over its bound",
     "UPDATE colony_missions SET goal = :value WHERE id = :id",
     {"id": MISSION_ID, "value": "g" * 2001}, "23514"),
    ("a result summary over its bound",
     "UPDATE colony_missions SET result_summary = :value WHERE id = :id",
     {"id": MISSION_ID, "value": "r" * 4001}, "23514"),
    ("a deadline that does not follow the creation time",
     "UPDATE colony_missions SET deadline_at = created_at WHERE id = :id",
     {"id": MISSION_ID}, "23514"),
    ("an expiry before the deadline",
     "UPDATE colony_missions SET expires_at = deadline_at - interval '1 second' WHERE id = :id",
     {"id": MISSION_ID}, "23514"),
    ("a finish time on a queued mission",
     "UPDATE colony_missions SET finished_at = now() WHERE id = :id", {"id": MISSION_ID},
     "23514"),
    ("a succeeded mission without a finish time",
     "UPDATE colony_missions SET status = 'succeeded' WHERE id = :id", {"id": MISSION_ID},
     "23514"),
    ("an assignment role outside the closed set",
     "UPDATE colony_assignments SET role = 'navigator' WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("an assignment status outside the closed set",
     "UPDATE colony_assignments SET status = 'paused' WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("an assignment priority above the ceiling",
     "UPDATE colony_assignments SET priority = 3 WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("an assignment plan version below the floor",
     "UPDATE colony_assignments SET plan_version = 0 WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("a node key over its bound",
     "UPDATE colony_assignments SET node_key = :value WHERE id = :id",
     {"id": ASSIGNMENT_ID, "value": "n" * 65}, "23514"),
    ("an objective over its bound",
     "UPDATE colony_assignments SET objective = :value WHERE id = :id",
     {"id": ASSIGNMENT_ID, "value": "o" * 1001}, "23514"),
    ("a capability with no length",
     "UPDATE colony_assignments SET capability = '' WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("a ready assignment without a ready time",
     "UPDATE colony_assignments SET status = 'ready' WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("a terminal assignment without a finish time",
     "UPDATE colony_assignments SET status = 'succeeded' WHERE id = :id", {"id": ASSIGNMENT_ID},
     "23514"),
    ("an attempt status outside the closed set",
     "UPDATE colony_attempts SET status = 'paused' WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID}, "23514"),
    ("an attempt number above the ceiling",
     "INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token, "
     "lease_until, heartbeat_at, started_at, status) VALUES (:mission_id, :assignment_id, 9, "
     ":lease, now() + interval '30 seconds', now(), now(), 'running')",
     {"mission_id": NEIGHBOUR_MISSION_ID, "assignment_id": NEIGHBOUR_ASSIGNMENT_ID,
      "lease": uuid.UUID("4f14c0de-0000-4000-8000-000000000050")}, "23514"),
    ("an attempt without a status",
     "INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token, "
     "lease_until, heartbeat_at, started_at) VALUES (:mission_id, :assignment_id, 5, :lease, "
     "now() + interval '30 seconds', now(), now())",
     {"mission_id": NEIGHBOUR_MISSION_ID, "assignment_id": NEIGHBOUR_ASSIGNMENT_ID,
      "lease": uuid.UUID("4f14c0de-0000-4000-8000-000000000051")}, "23502"),
    ("a running attempt with a finish time",
     "UPDATE colony_attempts SET finished_at = now() WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID}, "23514"),
    ("a finished attempt without a finish time",
     "UPDATE colony_attempts SET status = 'failed' WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID}, "23514"),
    ("a lease that expires before its heartbeat",
     "UPDATE colony_attempts SET lease_until = heartbeat_at - interval '1 second' "
     "WHERE mission_id = :mission_id", {"mission_id": MISSION_ID}, "23514"),
    ("a heartbeat before the attempt started",
     "UPDATE colony_attempts SET heartbeat_at = started_at - interval '1 second' "
     "WHERE mission_id = :mission_id", {"mission_id": MISSION_ID}, "23514"),
    ("an endpoint label over its bound",
     "UPDATE colony_attempts SET endpoint_label = :value WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID, "value": "e" * 65}, "23514"),
    ("a finding ordinal below the floor",
     "UPDATE colony_findings SET ordinal = 0 WHERE id = :id", {"id": FINDING_ID}, "23514"),
    ("a finding summary over its bound",
     "UPDATE colony_findings SET summary = :value WHERE id = :id",
     {"id": FINDING_ID, "value": "f" * 2001}, "23514"),
    ("provenance that is not a JSON object",
     "UPDATE colony_findings SET provenance = CAST(:value AS jsonb) WHERE id = :id",
     {"id": FINDING_ID, "value": "[]"}, "23514"),
    ("provenance without a kind",
     "UPDATE colony_findings SET provenance = CAST(:value AS jsonb) WHERE id = :id",
     {"id": FINDING_ID, "value": json.dumps({"reference": "fixture://finding/one"})}, "23514"),
    ("a provenance reference over its bound",
     "UPDATE colony_findings SET provenance = CAST(:value AS jsonb) WHERE id = :id",
     {"id": FINDING_ID, "value": json.dumps({"kind": "fixture", "reference": "r" * 257})},
     "23514"),
    ("an event kind over its bound",
     "UPDATE colony_events SET kind = :value WHERE kind = :existing",
     {"value": "k" * 65, "existing": DEFAULT_DETAILS_EVENT}, "23514"),
    ("event details that are not a JSON object",
     "UPDATE colony_events SET details = CAST(:value AS jsonb) WHERE kind = :existing",
     {"value": "[]", "existing": DEFAULT_DETAILS_EVENT}, "23514"),
    ("event details over their 1 KiB bound",
     "UPDATE colony_events SET details = CAST(:value AS jsonb) WHERE kind = :existing",
     {"value": json.dumps({"reason": "d" * 1025}), "existing": DEFAULT_DETAILS_EVENT}, "23514"),
    ("proposal arguments that are not a JSON object",
     "UPDATE colony_proposals SET arguments = CAST(:value AS jsonb) WHERE id = :id",
     {"id": PROPOSAL_ID, "value": "[]"}, "23514"),
    ("proposal arguments over their 4 KiB bound",
     "UPDATE colony_proposals SET arguments = CAST(:value AS jsonb) WHERE id = :id",
     {"id": PROPOSAL_ID, "value": json.dumps({"value": "a" * 4100})}, "23514"),
    ("a proposal status outside the closed set",
     "UPDATE colony_proposals SET status = 'drafted' WHERE id = :id", {"id": PROPOSAL_ID},
     "23514"),
    ("a tool id over its bound",
     "UPDATE colony_proposals SET tool_id = :value WHERE id = :id",
     {"id": PROPOSAL_ID, "value": "t" * 129}, "23514"),
    ("a proposal without a status",
     "INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key, tool_id, "
     "arguments) VALUES (:mission_id, :id, :assignment_id, :key, 'fixture.light', '{}')",
     {"mission_id": MISSION_ID, "id": uuid.UUID("4f14c0de-0000-4000-8000-000000000052"),
      "assignment_id": ASSIGNMENT_ID,
      "key": uuid.UUID("4f14c0de-0000-4000-8000-000000000053")}, "23502"),
    ("a budget maximum that is not positive",
     "UPDATE colony_budgets SET max_model_calls = 0 WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID}, "23514"),
    ("a negative tool reservation",
     "UPDATE colony_budgets SET reserved_tool_calls = -1 WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID}, "23514"),
    ("a negative output spend",
     "UPDATE colony_budgets SET spent_output_tokens = -1 WHERE mission_id = :mission_id",
     {"mission_id": MISSION_ID}, "23514"),
]
# A child row that names an assignment of another mission. The composite foreign keys make each
# of them unwritable, which is what keeps an assignment id scoped to its own mission.
COLONY_CROSS_MISSION = [
    ("an attempt",
     "INSERT INTO colony_attempts (mission_id, assignment_id, attempt_no, lease_token, "
     "lease_until, heartbeat_at, started_at, status) VALUES (:mission_id, :assignment_id, 2, "
     ":lease, now() + interval '30 seconds', now(), now(), 'running')",
     {"mission_id": NEIGHBOUR_MISSION_ID, "assignment_id": ASSIGNMENT_ID,
      "lease": uuid.UUID("4f14c0de-0000-4000-8000-000000000054")}),
    ("a finding",
     "INSERT INTO colony_findings (mission_id, id, assignment_id, attempt_no, ordinal, summary, "
     "provenance) VALUES (:mission_id, :id, :assignment_id, 1, 2, 'Synthetic finding.', "
     "CAST(:provenance AS jsonb))",
     {"mission_id": NEIGHBOUR_MISSION_ID, "id": uuid.UUID("4f14c0de-0000-4000-8000-000000000055"),
      "assignment_id": ASSIGNMENT_ID,
      "provenance": json.dumps({"kind": "fixture", "reference": "fixture://finding/two"})}),
    ("a dependency on another mission's assignment",
     "INSERT INTO colony_dependencies (mission_id, assignment_id, needs_id) "
     "VALUES (:mission_id, :assignment_id, :needs_id)",
     {"mission_id": MISSION_ID, "assignment_id": ASSIGNMENT_ID,
      "needs_id": NEIGHBOUR_ASSIGNMENT_ID}),
    ("a dependency of another mission's assignment",
     "INSERT INTO colony_dependencies (mission_id, assignment_id, needs_id) "
     "VALUES (:mission_id, :assignment_id, :needs_id)",
     {"mission_id": MISSION_ID, "assignment_id": NEIGHBOUR_ASSIGNMENT_ID,
      "needs_id": ASSIGNMENT_ID}),
    ("an event",
     "INSERT INTO colony_events (mission_id, assignment_id, kind) "
     "VALUES (:mission_id, :assignment_id, 'mission.queued')",
     {"mission_id": MISSION_ID, "assignment_id": NEIGHBOUR_ASSIGNMENT_ID}),
    ("a proposal",
     "INSERT INTO colony_proposals (mission_id, id, assignment_id, idempotency_key, tool_id, "
     "arguments, status) VALUES (:mission_id, :id, :assignment_id, :key, 'fixture.light', '{}', "
     "'proposed')",
     {"mission_id": MISSION_ID, "id": uuid.UUID("4f14c0de-0000-4000-8000-000000000056"),
      "assignment_id": NEIGHBOUR_ASSIGNMENT_ID,
      "key": uuid.UUID("4f14c0de-0000-4000-8000-000000000057")}),
]


def json_of(value):
    """A jsonb column as the mapping it holds, whichever form the driver hands back."""
    return json.loads(value) if isinstance(value, str) else value


@pytest.fixture(scope="module")
def colony_database():
    """A disposable database at head holding the synthetic colony rows the cases act on."""
    if os.getenv(OFFERED) is None:
        pytest.skip(f"set {OFFERED} to a disposable PostgreSQL server")
    server = upgrade_url(os.environ[OFFERED])
    name = UPGRADE_DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        applied = alembic_upgrade(server, name)
        assert applied.returncode == 0, (
            f"alembic upgrade head failed on the colony database ({name}):\n"
            f"{applied.stdout}\n{applied.stderr}")
        database = server.set(database=name)
        asyncio.run(execute(database, *colony_stage()))
        yield database
    finally:
        drop_database(server, name)


def test_colony_record_bounds_match_the_migration():
    from pydantic import ValidationError

    from biflok.colony.schema import Provenance

    assert Provenance(kind="fixture", reference="x" * 256).reference == "x" * 256
    with pytest.raises(ValidationError, match="256"):
        Provenance(kind="fixture", reference="x" * 257)


@requires_database
def test_colony_core_constraints_match_the_migrated_tables(colony_database):
    from biflok.colony.schema import METADATA

    live = asyncio.run(read_schema(colony_database))
    assert set(METADATA.tables) == set(live["colony_columns"])
    for name, table in METADATA.tables.items():
        assert set(table.c.keys()) == live["colony_columns"][name]
    assert {constraint.name for table in METADATA.tables.values() for constraint in table.constraints} == {
        name for name in live["constraints"] if name.startswith("colony_")
        and not name.startswith("colony_capacity_")
    }


@requires_database
def test_a_fresh_install_reaches_scheduler_head_and_a_synthetic_rollback_follows_it():
    """Fresh install, rollback to 0039 and re-upgrade: every later table comes and goes, nothing else."""
    server = upgrade_url(os.environ[OFFERED])
    name = UPGRADE_DATABASE + uuid.uuid4().hex[:12]
    reference = UPGRADE_DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        create_empty_database(server, reference)
        at_seeded = alembic_upgrade(server, reference, SEEDED_REVISION)
        assert at_seeded.returncode == 0, at_seeded.stderr
        seeded = asyncio.run(read_schema(server.set(database=reference)))
        fresh = server.set(database=name)
        applied = alembic_upgrade(server, name)
        assert applied.returncode == 0, (
            f"alembic upgrade head failed on a fresh database ({name}):\n"
            f"{applied.stdout}\n{applied.stderr}")
        installed = asyncio.run(read_schema(fresh))
        assert installed["revision"] == [HEAD_REVISION]
        assert RUNTIME_TABLES <= installed["tables"]
        assert set(installed["colony_columns"]) == set(COLONY_TABLES), (
            f"the fresh install has {sorted(installed['colony_columns'])}, not the eight "
            f"colony tables")
        for table, columns in COLONY_COLUMNS.items():
            columns = columns | RUNTIME_COLUMNS.get(table, set())
            assert installed["colony_columns"][table] == columns, (
                f"{table}: missing {sorted(columns - installed['colony_columns'][table])}, "
                f"unexpected {sorted(installed['colony_columns'][table] - columns)}")
        assert set(COLONY_INDEXES) <= installed["indexes"], (
            f"indexes missing: {sorted(set(COLONY_INDEXES) - installed['indexes'])}")
        assert set(COLONY_CONSTRAINTS) <= installed["constraints"], (
            f"constraints missing: {sorted(set(COLONY_CONSTRAINTS) - installed['constraints'])}")
        assert {"people", "jobs", "watch_runs", "turns", "tool_actions", "config_revisions"} <= (
            installed["tables"]), "the fresh install lost a table the history created before 0040"

        to_storage = alembic_downgrade(server, name, COLONY_REVISION)
        assert to_storage.returncode == 0, to_storage.stderr
        storage_schema = asyncio.run(read_schema(fresh))
        assert not RUNTIME_TABLES & storage_schema["tables"]
        assert storage_schema["colony_columns"] == COLONY_COLUMNS

        rolled_back = alembic_downgrade(server, name, SEEDED_REVISION)
        assert rolled_back.returncode == 0, (
            f"alembic downgrade {SEEDED_REVISION} failed on the colony database:\n"
            f"{rolled_back.stdout}\n{rolled_back.stderr}")
        rolled = asyncio.run(read_schema(fresh))
        assert rolled["revision"] == [SEEDED_REVISION], (
            f"the rollback stopped at {rolled['revision']}, not {SEEDED_REVISION}")
        assert rolled["colony_columns"] == {}, (
            f"the rollback left {sorted(rolled['colony_columns'])} behind")
        assert rolled["tables"] == seeded["tables"], (
            f"the rollback to {SEEDED_REVISION} does not leave the tables an install of that revision "
            f"has: {sorted(rolled['tables'] ^ seeded['tables'])}")
        assert not set(COLONY_INDEXES) & rolled["indexes"], "the rollback left a colony index"
        assert not set(COLONY_CONSTRAINTS) & rolled["constraints"], (
            "the rollback left a colony constraint")

        again = alembic_upgrade(server, name)
        assert again.returncode == 0, (
            f"the re-upgrade to head failed:\n{again.stdout}\n{again.stderr}")
        assert asyncio.run(read_schema(fresh)) == installed, (
            "the re-upgrade did not restore the schema the fresh install had")
    finally:
        drop_database(server, name)
        drop_database(server, reference)


@requires_database
def test_the_colony_columns_hold_the_defaults_sol_10_states(colony_database):
    """The stage rows were written with the fewest columns an admission writes; read them back."""
    mission = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_missions WHERE id = :id", {"id": MISSION_ID}))[0]
    assert mission["status"] == "queued", mission["status"]
    assert mission["plan_version"] == 0, mission["plan_version"]
    assert mission["created_at"] == mission["updated_at"], (
        "updated_at does not default to the creation time")
    assert mission["finished_at"] is None and mission["cancel_requested_at"] is None
    assert mission["goal"] is None and mission["result_summary"] is None
    assert mission["job_id"] is None and mission["watch_run_id"] is None
    assert mission["trace_id"] is None and mission["origin_turn_id"] is None
    assert mission["config_revision"] is None

    assignment = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_assignments WHERE mission_id = :mission_id "
        "AND id = :id", {"mission_id": MISSION_ID, "id": ASSIGNMENT_ID}))[0]
    assert assignment["required"] is True, assignment["required"]
    assert assignment["priority"] == 1, assignment["priority"]
    assert assignment["status"] == "queued", assignment["status"]
    assert assignment["ready_at"] is None and assignment["finished_at"] is None
    assert assignment["failure_code"] is None
    assert assignment["created_at"] == assignment["updated_at"]

    attempt = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_attempts WHERE mission_id = :mission_id",
        {"mission_id": MISSION_ID}))[0]
    assert attempt["status"] == "running" and attempt["finished_at"] is None
    assert attempt["endpoint_label"] is None and attempt["failure_code"] is None
    assert attempt["started_at"] <= attempt["heartbeat_at"] <= attempt["lease_until"]

    event = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_events WHERE kind = :kind",
        {"kind": DEFAULT_DETAILS_EVENT}))[0]
    assert json_of(event["details"]) == {}, (
        f"details did not default to an empty object: {event['details']!r}")
    assert event["assignment_id"] is None and event["created_at"] is not None
    assert event["seq"] >= 1

    budget = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_budgets WHERE mission_id = :mission_id",
        {"mission_id": MISSION_ID}))[0]
    assert (budget["max_model_calls"], budget["max_tool_calls"], budget["max_output_tokens"]) == (
        12, 16, 2048), budget
    for resource in ("model_calls", "tool_calls", "output_tokens"):
        assert budget[f"reserved_{resource}"] == 0, resource
        assert budget[f"spent_{resource}"] == 0, resource
    assert budget["updated_at"] is not None

    proposal = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_proposals WHERE id = :id", {"id": PROPOSAL_ID}))[0]
    assert proposal["ledger_id"] is None, "the stage proposal must not claim a ledger action"
    assert json_of(proposal["arguments"])["entity_id"] == "fixture.light"
    assert proposal["created_at"] == proposal["updated_at"]

    finding = asyncio.run(read_all(
        colony_database, "SELECT * FROM colony_findings WHERE id = :id", {"id": FINDING_ID}))[0]
    provenance = json_of(finding["provenance"])
    assert provenance["kind"] == "fixture" and provenance["reference"]
    assert finding["ordinal"] == 1 and finding["attempt_no"] == 1


@requires_database
@pytest.mark.parametrize("label, statement, values, sqlstate", COLONY_REFUSALS,
                         ids=[case[0] for case in COLONY_REFUSALS])
def test_a_write_that_breaks_a_colony_rule_is_refused(colony_database, label, statement, values,
                                                      sqlstate):
    assert asyncio.run(refused(colony_database, (statement, values))) == sqlstate, label


@requires_database
@pytest.mark.parametrize("label, statement, values", COLONY_CROSS_MISSION,
                         ids=[case[0] for case in COLONY_CROSS_MISSION])
def test_a_cross_mission_assignment_reference_is_refused(colony_database, label, statement,
                                                         values):
    assert asyncio.run(refused(colony_database, (statement, values))) == "23503", label


@requires_database
def test_the_colony_unique_keys_are_scoped_the_way_sol_10_states(colony_database):
    """A key is unique inside its scope, and the same value is free outside it."""
    # An independent owner may reuse the request key: mission idempotency is per owner.
    asyncio.run(execute(colony_database, mission_statement(
        uuid.UUID("4f14c0de-0000-4000-8000-000000000058"), owner=COLONY_NEIGHBOUR,
        request_key=REQUEST_KEY)))
    reused = asyncio.run(read_scalar(
        colony_database, "SELECT count(*) FROM colony_missions WHERE request_key = :key",
        {"key": REQUEST_KEY}))
    assert reused == 2, f"a second owner's mission with the same request key did not survive: {reused}"
    assert asyncio.run(refused(colony_database, mission_statement(
        uuid.UUID("4f14c0de-0000-4000-8000-000000000059")))) == "23505", (
        "a repeated request key for the same owner was accepted")

    # A node key is unique per plan version, so the next plan may reuse the name.
    assert asyncio.run(refused(colony_database, assignment_statement(
        MISSION_ID, uuid.UUID("4f14c0de-0000-4000-8000-00000000005a"),
        "plan.node.one"))) == "23505", "a repeated node key was accepted"
    asyncio.run(execute(colony_database, assignment_statement(
        MISSION_ID, uuid.UUID("4f14c0de-0000-4000-8000-00000000005b"), "plan.node.one",
        plan_version=2)))

    # A finding ordinal is unique per attempt, and a proposal key per mission.
    assert asyncio.run(refused(colony_database, finding_statement(
        MISSION_ID, uuid.UUID("4f14c0de-0000-4000-8000-00000000005c")))) == "23505", (
        "a repeated finding ordinal was accepted")
    assert asyncio.run(refused(colony_database, proposal_statement(
        MISSION_ID, uuid.UUID("4f14c0de-0000-4000-8000-00000000005d")))) == "23505", (
        "a repeated proposal idempotency key was accepted")

    # A lease token identifies one attempt.
    assert asyncio.run(refused(colony_database, attempt_statement(
        MISSION_ID, ASSIGNMENT_ID, 2, LEASE_TOKEN, status="failed",
        finished_at=datetime.now(timezone.utc)))) == "23505", "a repeated lease token was accepted"

    # One ledger action belongs to one proposal, and the action outlives the proposal.
    for ledger, proposal, key in (
        (LEDGER_ID, uuid.UUID("4f14c0de-0000-4000-8000-000000000061"),
         uuid.UUID("4f14c0de-0000-4000-8000-000000000071")),
        ("fixture-action-a0002", uuid.UUID("4f14c0de-0000-4000-8000-000000000062"),
         uuid.UUID("4f14c0de-0000-4000-8000-000000000072")),
    ):
        asyncio.run(execute(colony_database, (
            "INSERT INTO tool_actions (id, turn_id, actor_id, tool_id, target, status, finished_at) "
            "VALUES (:id, :turn_id, 'fixture', 'fixture.light', 'fixture.light', 'applied', now())",
            {"id": ledger, "turn_id": uuid.UUID("4f14c0de-0000-4000-8000-000000000080")})))
        asyncio.run(execute(colony_database, proposal_statement(
            MISSION_ID, proposal, key=key, ledger_id=ledger, status="applied")))
    assert asyncio.run(refused(colony_database, proposal_statement(
        MISSION_ID, uuid.UUID("4f14c0de-0000-4000-8000-000000000063"),
        key=uuid.UUID("4f14c0de-0000-4000-8000-000000000073"),
        ledger_id=LEDGER_ID, status="applied"))) == "23505", (
        "two proposals claimed the same ledger action")


@requires_database
def test_only_one_running_attempt_survives_per_assignment(colony_database):
    """The partial unique rule lets a finished attempt sit beside a running one, not two running."""
    assignment = uuid.UUID("4f14c0de-0000-4000-8000-000000000090")
    asyncio.run(execute(colony_database,
                        assignment_statement(MISSION_ID, assignment, "plan.node.running")))
    asyncio.run(execute(colony_database, attempt_statement(
        MISSION_ID, assignment, 1, uuid.UUID("4f14c0de-0000-4000-8000-000000000091"))))
    assert asyncio.run(refused(colony_database, attempt_statement(
        MISSION_ID, assignment, 2,
        uuid.UUID("4f14c0de-0000-4000-8000-000000000092")))) == "23505", (
        "a second running attempt was accepted for one assignment")

    # A finished attempt does not count: the unique index only covers the running ones.
    asyncio.run(execute(colony_database, attempt_statement(
        MISSION_ID, assignment, 2, uuid.UUID("4f14c0de-0000-4000-8000-000000000092"),
        status="failed", finished_at=datetime.now(timezone.utc))))
    asyncio.run(execute(colony_database, attempt_statement(
        MISSION_ID, assignment, 3, uuid.UUID("4f14c0de-0000-4000-8000-000000000093"),
        status="expired", finished_at=datetime.now(timezone.utc))))
    attempts = asyncio.run(read_scalar(
        colony_database, "SELECT count(*) FROM colony_attempts WHERE mission_id = :mission_id "
        "AND assignment_id = :assignment_id",
        {"mission_id": MISSION_ID, "assignment_id": assignment}))
    assert attempts == 3, f"the finished attempts are not stored: {attempts}"

    # Once the running attempt is finished, the next one may claim the assignment.
    asyncio.run(execute(colony_database,
                        ("UPDATE colony_attempts SET status = 'expired', finished_at = now() "
                         "WHERE mission_id = :mission_id AND assignment_id = :assignment_id "
                         "AND status = 'running'",
                         {"mission_id": MISSION_ID, "assignment_id": assignment}),
                        attempt_statement(MISSION_ID, assignment, 4,
                                          uuid.UUID("4f14c0de-0000-4000-8000-000000000094"))))
    running = asyncio.run(read_all(
        colony_database, "SELECT attempt_no FROM colony_attempts WHERE mission_id = :mission_id "
        "AND assignment_id = :assignment_id AND status = 'running'",
        {"mission_id": MISSION_ID, "assignment_id": assignment}))
    assert [row["attempt_no"] for row in running] == [4], running


@requires_database
def test_a_deleted_person_cascades_mission_rows_and_a_pruned_source_only_nulls_the_link(
        colony_database):
    """`DELETE people` takes a mission and its children; a lost job, watch run or action does not."""
    person = COLONY_CASCADE_OWNER
    asyncio.run(execute(colony_database, person_statement(person)))
    job = asyncio.run(write(
        colony_database,
        "INSERT INTO jobs (owner, idempotency_key, request_hash, kind, message, due_at, status, "
        "person_key) VALUES (:owner, CAST(:key AS uuid), :hash, 'reminder', 'Synthetic source.', "
        "now() + interval '1 hour', 'queued', :person) RETURNING id",
        {"owner": person, "key": str(uuid.UUID("4f14c0de-0000-4000-8000-0000000000a0")),
         "hash": sha256(b"SW-C01 synthetic job").digest(), "person": person}))
    asyncio.run(execute(colony_database, (
        "INSERT INTO watches (person_key, title, instruction) VALUES (:person, 'Synthetic "
        "watch', 'Record the synthetic reading.')", {"person": person})))
    watch = asyncio.run(read_scalar(
        colony_database, "SELECT id FROM watches WHERE person_key = :person", {"person": person}))
    watch_run = asyncio.run(write(
        colony_database,
        "INSERT INTO watch_runs (watch_id, outcome) VALUES (:watch_id, 'success') RETURNING id",
        {"watch_id": watch}))
    kept_action, pruned_action = "fixture-action-kept", "fixture-action-pruned"
    for action in (kept_action, pruned_action):
        asyncio.run(execute(colony_database, (
            "INSERT INTO tool_actions (id, turn_id, actor_id, tool_id, target, status, finished_at) "
            "VALUES (:id, :turn_id, 'fixture', 'fixture.light', 'fixture.light', 'applied', now())",
            {"id": action, "turn_id": uuid.UUID("4f14c0de-0000-4000-8000-0000000000a1")})))

    # A mission may link to one source only, so the schedule and the standing run get their own.
    job_mission = uuid.UUID("4f14c0de-0000-4000-8000-0000000000a2")
    run_mission = uuid.UUID("4f14c0de-0000-4000-8000-0000000000a3")
    assignment = uuid.UUID("4f14c0de-0000-4000-8000-0000000000a4")
    asyncio.run(execute(colony_database,
                        mission_statement(job_mission, owner=person,
                                          request_key=uuid.UUID(
                                              "4f14c0de-0000-4000-8000-0000000000a5"),
                                          job_id=job),
                        mission_statement(run_mission, owner=person,
                                          request_key=uuid.UUID(
                                              "4f14c0de-0000-4000-8000-0000000000a6"),
                                          watch_run_id=watch_run),
                        budget_statement(job_mission), budget_statement(run_mission),
                        assignment_statement(job_mission, assignment, "plan.node.cascade"),
                        attempt_statement(job_mission, assignment, 1,
                                          uuid.UUID("4f14c0de-0000-4000-8000-0000000000a7")),
                        finding_statement(job_mission, uuid.UUID(
                            "4f14c0de-0000-4000-8000-0000000000a8"), assignment=assignment),
                        event_statement(job_mission, "mission.queued", assignment=assignment),
                        proposal_statement(job_mission, uuid.UUID(
                            "4f14c0de-0000-4000-8000-0000000000a9"), assignment=assignment,
                            key=uuid.UUID("4f14c0de-0000-4000-8000-0000000000aa"),
                            ledger_id=pruned_action, status="applied")))

    # Both source links at once is not a mission the schema stores.
    assert asyncio.run(refused(colony_database, (
        "UPDATE colony_missions SET job_id = :job, watch_run_id = :run WHERE id = :id",
        {"job": job, "run": watch_run, "id": job_mission}))) == "23514", (
        "a mission with two source links was accepted")

    # Pruning the schedule leaves the mission; only the link goes.
    asyncio.run(execute(colony_database, ("DELETE FROM jobs WHERE id = :id", {"id": job})))
    surviving = asyncio.run(read_all(
        colony_database, "SELECT id, job_id FROM colony_missions WHERE id = :id",
        {"id": job_mission}))
    assert [row["id"] for row in surviving] == [job_mission], (
        "deleting a job took its mission with it")
    assert surviving[0]["job_id"] is None, "the mission kept a link to a deleted job"

    # The same for a standing run.
    asyncio.run(execute(colony_database,
                        ("DELETE FROM watch_runs WHERE id = :id", {"id": watch_run})))
    surviving = asyncio.run(read_all(
        colony_database, "SELECT watch_run_id FROM colony_missions WHERE id = :id",
        {"id": run_mission}))
    assert [row["watch_run_id"] for row in surviving] == [None], (
        "deleting a watch run changed its mission instead of only the link")

    # A pruned ledger action only clears the proposal's link, it never deletes the proposal.
    asyncio.run(execute(colony_database,
                        ("DELETE FROM tool_actions WHERE id = :id", {"id": pruned_action})))
    proposal = asyncio.run(read_all(
        colony_database, "SELECT ledger_id FROM colony_proposals WHERE mission_id = :mission_id "
        "AND assignment_id = :assignment_id",
        {"mission_id": job_mission, "assignment_id": assignment}))
    assert [row["ledger_id"] for row in proposal] == [None], (
        "deleting a ledger action did not only clear the proposal's link")

    # Erasing the person cascades the mission and every child row, in one transaction.
    asyncio.run(execute(colony_database, ("DELETE FROM people WHERE key = :key", {"key": person})))
    for table, column in (
        ("colony_missions", "id"), ("colony_budgets", "mission_id"),
        ("colony_assignments", "mission_id"), ("colony_attempts", "mission_id"),
        ("colony_findings", "mission_id"), ("colony_events", "mission_id"),
        ("colony_proposals", "mission_id"),
    ):
        left = asyncio.run(read_scalar(
            colony_database,
            f"SELECT count(*) FROM {table} WHERE {column} IN (:job_mission, :run_mission)",
            {"job_mission": job_mission, "run_mission": run_mission}))
        assert left == 0, f"{table} kept {left} rows of an erased person's mission"
    assert asyncio.run(read_scalar(
        colony_database, "SELECT count(*) FROM tool_actions WHERE id = :id", {"id": kept_action}
    )) == 1, "erasing a person removed a ledger action, which is not the mission's to delete"
    assert asyncio.run(read_scalar(
        colony_database, "SELECT count(*) FROM colony_missions WHERE id = :id",
        {"id": MISSION_ID})) == 1, "erasing one person removed another person's mission"


@requires_database
def test_0045_normalizes_legacy_identifiers_preserves_custom_data_and_rolls_back():
    """The retirement data migration rewrites only known legacy product identifiers."""
    from cryptography.fernet import Fernet
    from biflok.settings_store import SecretBox

    server = upgrade_url(os.environ[OFFERED])
    name = UPGRADE_DATABASE + uuid.uuid4().hex[:12]
    create_empty_database(server, name)
    try:
        source = server.set(database=name)
        completed = alembic_upgrade(server, name, DEFAULTS_REVISION)
        assert completed.returncode == 0, completed.stderr
        key = Fernet.generate_key().decode()
        secret = SecretBox(key).encrypt("fixture-secret-value")
        statements = [
            ("""INSERT INTO people (key, display_name, kind) VALUES
                ('fixture-retire', 'Fixture Retire', 'adult')""", None),
            ("""INSERT INTO memories (assistant, person, category, content, importance, source) VALUES
                ('retinue', 'fixture-retire', 'fact', 'Synthetic legacy memory.', 0.5, 'explicit'),
                ('mycroft', 'fixture-retire', 'fact', 'Synthetic custom memory.', 0.5, 'explicit')""", None),
            ("""INSERT INTO conversation_turns (turn_id, assistant_id, person_key, trust, thread_key,
                    channel, source, user_text) VALUES
                ('4f14c0de-0000-4000-8000-000000000101', 'retinue', 'fixture-retire', 'verified',
                 'p:fixture-retire:retinue', 'console', 'fixture', 'Legacy turn.'),
                ('4f14c0de-0000-4000-8000-000000000102', 'mycroft', 'fixture-retire', 'verified',
                 'p:fixture-retire:mycroft', 'console', 'fixture', 'Custom turn.')""", None),
            ("""INSERT INTO episodes (assistant_id, person_key, thread_key, turn_count) VALUES
                ('retinue', 'fixture-retire', 'p:fixture-retire:retinue', 1)""", None),
            ("""INSERT INTO open_loops (person_key, assistant_id, text, due_after) VALUES
                ('fixture-retire', 'retinue', 'Synthetic open loop.', now() + interval '1 day')""", None),
            ("""INSERT INTO assistant_modes (assistant_id, mode) VALUES ('retinue', 'static')""", None),
            ("""INSERT INTO assistant_self (assistant_id, section, text, source) VALUES
                ('retinue', 'identity', 'Synthetic legacy trait.', 'admin')""", None),
            ("""INSERT INTO assistant_self_events (assistant_id, action, actor) VALUES
                ('retinue', 'add', 'fixture-admin')""", None),
            ("""INSERT INTO colony_missions (id, owner_key, request_key, request_hash,
                    initiator_trust, scope, persona_id, origin_channel, mode, deadline_at, expires_at)
                VALUES ('4f14c0de-0000-4000-8000-000000000103', 'fixture-retire',
                    '4f14c0de-0000-4000-8000-000000000104', decode(repeat('00', 32), 'hex'), 'verified',
                    '{}'::jsonb, 'retinue', 'web', 'shadow', now() + interval '1 day',
                    now() + interval '2 days')""", None),
            ("""INSERT INTO person_preferences (person_key, key, value, source, confidence) VALUES
                ('fixture-retire', 'assistant', '"retinue"'::jsonb, 'explicit', 1),
                ('fixture-retire', 'assistant_name', '"Retinue"'::jsonb, 'explicit', 1)""", None),
            ("""INSERT INTO settings (key, value, updated_by) VALUES
                ('conversation', '{"lab_assistant":"retinue","weather_city":"Synthetic"}'::jsonb, 'fixture'),
                ('fixture_secret', CAST(:secret AS jsonb), 'fixture')""",
             {"secret": json.dumps({"token": secret})}),
            ("""INSERT INTO animal_sound_overrides (slug, audio) VALUES ('retinue', decode('01', 'hex'))""", None),
            ("""INSERT INTO config_revisions (author, assistant_name, system_prompt) VALUES
                ('fixture', 'Retinue', 'Custom household prompt stays.')""", None),
        ]
        asyncio.run(execute(source, *statements))

        upgraded = alembic_upgrade(server, name)
        assert upgraded.returncode == 0, upgraded.stderr
        checks = {
            "memories": asyncio.run(read_all(source, "SELECT assistant FROM memories ORDER BY id")),
            "turns": asyncio.run(read_all(source, "SELECT assistant_id, thread_key FROM conversation_turns ORDER BY id")),
            "episodes": asyncio.run(read_all(source, "SELECT assistant_id, thread_key FROM episodes")),
            "loops": asyncio.run(read_all(source, "SELECT assistant_id FROM open_loops")),
            "modes": asyncio.run(read_all(source, "SELECT assistant_id FROM assistant_modes")),
            "self": asyncio.run(read_all(source, "SELECT assistant_id FROM assistant_self")),
            "events": asyncio.run(read_all(source, "SELECT assistant_id FROM assistant_self_events")),
            "missions": asyncio.run(read_all(source, "SELECT persona_id FROM colony_missions")),
            "prefs": asyncio.run(read_all(source, "SELECT key, value FROM person_preferences ORDER BY key")),
            "settings": asyncio.run(read_all(source, "SELECT key, value FROM settings ORDER BY key")),
            "sounds": asyncio.run(read_all(source, "SELECT slug FROM animal_sound_overrides")),
            "config": asyncio.run(read_all(source, "SELECT assistant_name, system_prompt FROM config_revisions ORDER BY id")),
        }
        assert checks["memories"] == [{"assistant": "biflok"}, {"assistant": "mycroft"}]
        assert checks["turns"] == [
            {"assistant_id": "biflok", "thread_key": "p:fixture-retire:biflok"},
            {"assistant_id": "mycroft", "thread_key": "p:fixture-retire:mycroft"},
        ]
        assert checks["episodes"] == [{"assistant_id": "biflok", "thread_key": "p:fixture-retire:biflok"}]
        assert checks["loops"] == [{"assistant_id": "biflok"}]
        assert checks["modes"] == [{"assistant_id": "biflok"}]
        assert checks["self"] == [{"assistant_id": "biflok"}]
        assert checks["events"] == [{"assistant_id": "biflok"}]
        assert checks["missions"] == [{"persona_id": "biflok"}]
        prefs = {row["key"]: row["value"] for row in checks["prefs"]}
        assert prefs == {"assistant": "biflok", "assistant_name": "Retinue"}
        settings = {row["key"]: row["value"] for row in checks["settings"]}
        assert settings["conversation"] == {"lab_assistant": "biflok", "weather_city": "Synthetic"}
        assert SecretBox(key).decrypt(settings["fixture_secret"]["token"]) == "fixture-secret-value"
        assert checks["sounds"] == [{"slug": "biflok"}]
        assert checks["config"][-1] == {
            "assistant_name": "Retinue", "system_prompt": "Custom household prompt stays.",
        }

        downgraded = alembic_downgrade(server, name, DEFAULTS_REVISION)
        assert downgraded.returncode == 0, downgraded.stderr
        assert asyncio.run(read_scalar(source, "SELECT assistant FROM memories WHERE content LIKE 'Synthetic legacy%'")) == "retinue"
        assert asyncio.run(read_scalar(source, "SELECT thread_key FROM conversation_turns WHERE assistant_id = 'retinue'")) == "p:fixture-retire:retinue"
        assert asyncio.run(read_scalar(source, "SELECT slug FROM animal_sound_overrides")) == "retinue"
        assert asyncio.run(read_scalar(source, "SELECT value #>> '{}' FROM person_preferences WHERE person_key='fixture-retire' AND key='assistant_name'")) == "Retinue"

        again = alembic_upgrade(server, name)
        assert again.returncode == 0, again.stderr
        assert asyncio.run(read_scalar(source, "SELECT assistant FROM memories WHERE content LIKE 'Synthetic legacy%'")) == "biflok"
    finally:
        drop_database(server, name)
