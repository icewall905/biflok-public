"""Store durable, owner-scoped colony missions and everything a mission plans and observes.

Eight new tables, one story (SOL-10). `colony_missions` is the record a household's request
becomes: who it belongs to, which hash identifies the request, which channel and trusted context
it came from, the authorized scope ceiling, and one optional link to the schedule or standing run
that produced it. `colony_assignments` is the plan a mission version divides into, keyed by
`(mission_id, id)` and unique per `(mission_id, plan_version, node_key)`.
`colony_dependencies` joins two assignments of the *same* mission, `colony_attempts` records each
bounded try at one assignment, `colony_findings` attributes an observation to one attempt,
`colony_events` is the append-only timeline, `colony_proposals` holds a proposed external effect
until the trusted dispatcher writes the ledger, and `colony_budgets` is the single budget row a
mission reserves against.

The revision is strictly additive: no existing table is altered and no existing row is touched,
so an installation that stops at `0039_package_history` keeps everything it had, and the
downgrade drops only these eight tables, in reverse dependency order. `jobs`, `watch_runs`,
`turns` and `tool_actions` stay the source of truth for their own facts: a mission carries a
nullable link to them (`ON DELETE SET NULL`) and never a copy, so pruning a job, a watch run or a
trace leaves the mission intact. `people` keeps its erasure policy: deleting a person cascades
their missions, plans, attempts, findings, events, proposals and budget in one transaction.

Readings taken where SOL-10's table leaves room, all chosen so that only documented behaviour is
enforced and nothing a later stage may need is forbidden:

* `updated_at` defaults to `now()` like every other table in this history, though the server sets
  it explicitly on an update; `created_at`/`updated_at` are `timestamptz NOT NULL DEFAULT now()`.
* "At most one source link" is the pair `job_id`/`watch_run_id` — the schedule and the standing
  run — not `origin_turn_id` (which predates `turns` and has no foreign key) nor `trace_id`.
* A JSON bound is `jsonb_typeof(...) = 'object'` plus `octet_length(...::text)` within the stated
  size. A JSON list is a `jsonb` array with at most the stated element count; element uniqueness
  (`scope.tool_ids`) and closed key sets are checked by the Pydantic records of SW-C02, because a
  CHECK cannot look inside an array without a helper function this additive revision must not add.
* A bounded nullable text column is bounded only when present (`x IS NULL OR char_length(...)`).
* `finished_at` follows the documented terminal sets: set exactly for `succeeded`, `partial`,
  `failed`, `cancelled`, `timed_out` on a mission and for `blocked`, `succeeded`, `failed`,
  `cancelled`, `timed_out` on an assignment; `ready` requires `ready_at`, and an attempt's
  `finished_at IS NULL` exactly while it is `running`.
* The budget row checks only what SOL-10 states: a positive maximum and non-negative reservations
  and spend. It does *not* check `spent + reserved <= max`, because settlement may record an
  overage; SOL-17 takes the row lock that keeps a reservation inside the remaining budget.
"""

from alembic import op

revision = "0040_colony_missions"
down_revision = "0039_package_history"

# The tables in creation order; the downgrade drops them in the reverse of this order.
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


def upgrade() -> None:
    op.execute("""
        CREATE TABLE colony_missions (
            id uuid NOT NULL,
            owner_key text NOT NULL,
            request_key uuid NOT NULL,
            request_hash bytea NOT NULL,
            initiator_trust text NOT NULL,
            scope jsonb NOT NULL,
            persona_id text NOT NULL,
            config_revision bigint,
            origin_channel text NOT NULL,
            origin_turn_id uuid,
            trace_id bigint,
            job_id bigint,
            watch_run_id bigint,
            mode text NOT NULL,
            status text NOT NULL DEFAULT 'queued',
            goal text,
            result_summary text,
            plan_version smallint NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            deadline_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL,
            cancel_requested_at timestamptz,
            finished_at timestamptz,
            CONSTRAINT colony_missions_pkey PRIMARY KEY (id),
            CONSTRAINT colony_missions_owner_fkey FOREIGN KEY (owner_key)
                REFERENCES people(key) ON DELETE CASCADE,
            CONSTRAINT colony_missions_config_revision_fkey FOREIGN KEY (config_revision)
                REFERENCES config_revisions(id) ON DELETE SET NULL,
            CONSTRAINT colony_missions_trace_fkey FOREIGN KEY (trace_id)
                REFERENCES turns(id) ON DELETE SET NULL,
            CONSTRAINT colony_missions_job_fkey FOREIGN KEY (job_id)
                REFERENCES jobs(id) ON DELETE SET NULL,
            CONSTRAINT colony_missions_watch_run_fkey FOREIGN KEY (watch_run_id)
                REFERENCES watch_runs(id) ON DELETE SET NULL,
            CONSTRAINT colony_missions_request_unique UNIQUE (owner_key, request_key),
            CONSTRAINT colony_missions_request_hash_check CHECK (octet_length(request_hash) = 32),
            CONSTRAINT colony_missions_initiator_trust_check
                CHECK (initiator_trust IN ('verified', 'recognized')),
            CONSTRAINT colony_missions_scope_object_check CHECK (jsonb_typeof(scope) = 'object'
                AND octet_length(scope::text) BETWEEN 2 AND 2048),
            CONSTRAINT colony_missions_scope_tool_ids_check CHECK (NOT (scope ? 'tool_ids')
                OR (jsonb_typeof(scope -> 'tool_ids') = 'array'
                    AND jsonb_array_length(scope -> 'tool_ids') <= 32)),
            CONSTRAINT colony_missions_persona_id_check
                CHECK (char_length(persona_id) BETWEEN 1 AND 128),
            CONSTRAINT colony_missions_origin_channel_check
                CHECK (origin_channel IN ('web', 'api', 'voice', 'matrix', 'job', 'watch')),
            CONSTRAINT colony_missions_mode_check CHECK (mode IN ('shadow', 'read_only')),
            CONSTRAINT colony_missions_status_check CHECK (status IN ('queued', 'running',
                'awaiting_approval', 'succeeded', 'partial', 'failed', 'cancelled', 'timed_out')),
            CONSTRAINT colony_missions_goal_check
                CHECK (goal IS NULL OR char_length(goal) BETWEEN 1 AND 2000),
            CONSTRAINT colony_missions_result_summary_check
                CHECK (result_summary IS NULL OR char_length(result_summary) BETWEEN 1 AND 4000),
            CONSTRAINT colony_missions_plan_version_check CHECK (plan_version BETWEEN 0 AND 2),
            CONSTRAINT colony_missions_single_source_check
                CHECK (job_id IS NULL OR watch_run_id IS NULL),
            CONSTRAINT colony_missions_deadline_check CHECK (deadline_at > created_at),
            CONSTRAINT colony_missions_expiry_check CHECK (expires_at >= deadline_at),
            CONSTRAINT colony_missions_finished_check
                CHECK ((finished_at IS NOT NULL) = (status IN ('succeeded', 'partial', 'failed',
                    'cancelled', 'timed_out')))
        )
    """)
    op.execute("""
        CREATE TABLE colony_assignments (
            mission_id uuid NOT NULL,
            id uuid NOT NULL,
            plan_version smallint NOT NULL,
            node_key text NOT NULL,
            role text NOT NULL,
            capability text NOT NULL,
            objective text NOT NULL,
            required boolean NOT NULL DEFAULT true,
            priority smallint NOT NULL DEFAULT 1,
            status text NOT NULL DEFAULT 'queued',
            ready_at timestamptz,
            finished_at timestamptz,
            failure_code text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT colony_assignments_pkey PRIMARY KEY (mission_id, id),
            CONSTRAINT colony_assignments_mission_fkey FOREIGN KEY (mission_id)
                REFERENCES colony_missions(id) ON DELETE CASCADE,
            CONSTRAINT colony_assignments_node_unique UNIQUE (mission_id, plan_version, node_key),
            CONSTRAINT colony_assignments_plan_version_check
                CHECK (plan_version BETWEEN 1 AND 2),
            CONSTRAINT colony_assignments_node_key_check
                CHECK (char_length(node_key) BETWEEN 1 AND 64),
            CONSTRAINT colony_assignments_role_check
                CHECK (role IN ('scout', 'worker', 'archivist', 'sentinel', 'verifier')),
            CONSTRAINT colony_assignments_capability_check
                CHECK (char_length(capability) BETWEEN 1 AND 64),
            CONSTRAINT colony_assignments_objective_check
                CHECK (char_length(objective) BETWEEN 1 AND 1000),
            CONSTRAINT colony_assignments_priority_check CHECK (priority BETWEEN 0 AND 2),
            CONSTRAINT colony_assignments_status_check CHECK (status IN ('queued', 'ready',
                'running', 'retryable', 'blocked', 'succeeded', 'failed', 'cancelled',
                'timed_out')),
            CONSTRAINT colony_assignments_ready_check
                CHECK (status <> 'ready' OR ready_at IS NOT NULL),
            CONSTRAINT colony_assignments_failure_code_check
                CHECK (failure_code IS NULL OR char_length(failure_code) BETWEEN 1 AND 64),
            CONSTRAINT colony_assignments_finished_check
                CHECK ((finished_at IS NOT NULL) = (status IN ('blocked', 'succeeded', 'failed',
                    'cancelled', 'timed_out')))
        )
    """)
    op.execute("""
        CREATE TABLE colony_dependencies (
            mission_id uuid NOT NULL,
            assignment_id uuid NOT NULL,
            needs_id uuid NOT NULL,
            CONSTRAINT colony_dependencies_pkey
                PRIMARY KEY (mission_id, assignment_id, needs_id),
            CONSTRAINT colony_dependencies_assignment_fkey
                FOREIGN KEY (mission_id, assignment_id)
                REFERENCES colony_assignments(mission_id, id) ON DELETE CASCADE,
            CONSTRAINT colony_dependencies_needs_fkey
                FOREIGN KEY (mission_id, needs_id)
                REFERENCES colony_assignments(mission_id, id) ON DELETE CASCADE,
            CONSTRAINT colony_dependencies_distinct_check CHECK (assignment_id <> needs_id)
        )
    """)
    op.execute("""
        CREATE TABLE colony_attempts (
            mission_id uuid NOT NULL,
            assignment_id uuid NOT NULL,
            attempt_no smallint NOT NULL,
            lease_token uuid NOT NULL,
            lease_until timestamptz NOT NULL,
            heartbeat_at timestamptz NOT NULL,
            started_at timestamptz NOT NULL,
            finished_at timestamptz,
            endpoint_label text,
            status text NOT NULL,
            failure_code text,
            CONSTRAINT colony_attempts_pkey
                PRIMARY KEY (mission_id, assignment_id, attempt_no),
            CONSTRAINT colony_attempts_assignment_fkey
                FOREIGN KEY (mission_id, assignment_id)
                REFERENCES colony_assignments(mission_id, id) ON DELETE CASCADE,
            CONSTRAINT colony_attempts_lease_unique UNIQUE (lease_token),
            CONSTRAINT colony_attempts_attempt_no_check CHECK (attempt_no BETWEEN 1 AND 8),
            CONSTRAINT colony_attempts_status_check CHECK (status IN ('running', 'succeeded',
                'failed', 'expired', 'cancelled')),
            CONSTRAINT colony_attempts_finished_check
                CHECK ((finished_at IS NULL) = (status = 'running')),
            CONSTRAINT colony_attempts_lease_window_check
                CHECK (lease_until >= heartbeat_at AND heartbeat_at >= started_at),
            CONSTRAINT colony_attempts_endpoint_label_check
                CHECK (endpoint_label IS NULL OR char_length(endpoint_label) BETWEEN 1 AND 64),
            CONSTRAINT colony_attempts_failure_code_check
                CHECK (failure_code IS NULL OR char_length(failure_code) BETWEEN 1 AND 64)
        )
    """)
    # One attempt at a time may be running for an assignment; the earlier ones stay as history.
    op.execute("CREATE UNIQUE INDEX colony_attempts_running_idx "
               "ON colony_attempts (mission_id, assignment_id) WHERE status = 'running'")
    op.execute("""
        CREATE TABLE colony_findings (
            mission_id uuid NOT NULL,
            id uuid NOT NULL,
            assignment_id uuid NOT NULL,
            attempt_no smallint NOT NULL,
            ordinal smallint NOT NULL,
            summary text NOT NULL,
            provenance jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT colony_findings_pkey PRIMARY KEY (mission_id, id),
            CONSTRAINT colony_findings_attempt_fkey
                FOREIGN KEY (mission_id, assignment_id, attempt_no)
                REFERENCES colony_attempts(mission_id, assignment_id, attempt_no)
                ON DELETE CASCADE,
            CONSTRAINT colony_findings_ordinal_unique
                UNIQUE (mission_id, assignment_id, attempt_no, ordinal),
            CONSTRAINT colony_findings_ordinal_check CHECK (ordinal BETWEEN 1 AND 8),
            CONSTRAINT colony_findings_summary_check
                CHECK (char_length(summary) BETWEEN 1 AND 2000),
            CONSTRAINT colony_findings_provenance_check CHECK (jsonb_typeof(provenance) = 'object'
                AND octet_length(provenance::text) BETWEEN 2 AND 2048
                AND jsonb_typeof(provenance -> 'kind') IS NOT DISTINCT FROM 'string'
                AND COALESCE(char_length(provenance ->> 'kind'), 0) BETWEEN 1 AND 64
                AND jsonb_typeof(provenance -> 'reference') IS NOT DISTINCT FROM 'string'
                AND COALESCE(char_length(provenance ->> 'reference'), 0) BETWEEN 1 AND 256)
        )
    """)
    op.execute("""
        CREATE TABLE colony_events (
            seq bigint GENERATED ALWAYS AS IDENTITY,
            mission_id uuid NOT NULL,
            assignment_id uuid,
            kind text NOT NULL,
            details jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT colony_events_pkey PRIMARY KEY (seq),
            CONSTRAINT colony_events_mission_fkey FOREIGN KEY (mission_id)
                REFERENCES colony_missions(id) ON DELETE CASCADE,
            CONSTRAINT colony_events_assignment_fkey
                FOREIGN KEY (mission_id, assignment_id)
                REFERENCES colony_assignments(mission_id, id) ON DELETE CASCADE,
            CONSTRAINT colony_events_kind_check CHECK (char_length(kind) BETWEEN 1 AND 64),
            CONSTRAINT colony_events_details_check CHECK (jsonb_typeof(details) = 'object'
                AND octet_length(details::text) BETWEEN 2 AND 1024)
        )
    """)
    op.execute("""
        CREATE TABLE colony_proposals (
            mission_id uuid NOT NULL,
            id uuid NOT NULL,
            assignment_id uuid NOT NULL,
            idempotency_key uuid NOT NULL,
            tool_id text NOT NULL,
            arguments jsonb NOT NULL,
            status text NOT NULL,
            ledger_id varchar(64),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT colony_proposals_pkey PRIMARY KEY (mission_id, id),
            CONSTRAINT colony_proposals_assignment_fkey
                FOREIGN KEY (mission_id, assignment_id)
                REFERENCES colony_assignments(mission_id, id) ON DELETE CASCADE,
            CONSTRAINT colony_proposals_ledger_fkey FOREIGN KEY (ledger_id)
                REFERENCES tool_actions(id) ON DELETE SET NULL,
            CONSTRAINT colony_proposals_idempotency_unique
                UNIQUE (mission_id, idempotency_key),
            CONSTRAINT colony_proposals_ledger_unique UNIQUE (ledger_id),
            CONSTRAINT colony_proposals_tool_id_check
                CHECK (char_length(tool_id) BETWEEN 1 AND 128),
            CONSTRAINT colony_proposals_arguments_check CHECK (jsonb_typeof(arguments) = 'object'
                AND octet_length(arguments::text) BETWEEN 2 AND 4096),
            CONSTRAINT colony_proposals_status_check CHECK (status IN ('proposed',
                'awaiting_approval', 'denied', 'applied', 'uncertain', 'failed', 'cancelled'))
        )
    """)
    op.execute("""
        CREATE TABLE colony_budgets (
            mission_id uuid NOT NULL,
            max_model_calls bigint NOT NULL,
            max_tool_calls bigint NOT NULL,
            max_output_tokens bigint NOT NULL,
            reserved_model_calls bigint NOT NULL DEFAULT 0,
            spent_model_calls bigint NOT NULL DEFAULT 0,
            reserved_tool_calls bigint NOT NULL DEFAULT 0,
            spent_tool_calls bigint NOT NULL DEFAULT 0,
            reserved_output_tokens bigint NOT NULL DEFAULT 0,
            spent_output_tokens bigint NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT colony_budgets_pkey PRIMARY KEY (mission_id),
            CONSTRAINT colony_budgets_mission_fkey FOREIGN KEY (mission_id)
                REFERENCES colony_missions(id) ON DELETE CASCADE,
            CONSTRAINT colony_budgets_max_model_calls_check CHECK (max_model_calls > 0),
            CONSTRAINT colony_budgets_max_tool_calls_check CHECK (max_tool_calls > 0),
            CONSTRAINT colony_budgets_max_output_tokens_check CHECK (max_output_tokens > 0),
            CONSTRAINT colony_budgets_reserved_model_calls_check
                CHECK (reserved_model_calls >= 0),
            CONSTRAINT colony_budgets_spent_model_calls_check CHECK (spent_model_calls >= 0),
            CONSTRAINT colony_budgets_reserved_tool_calls_check CHECK (reserved_tool_calls >= 0),
            CONSTRAINT colony_budgets_spent_tool_calls_check CHECK (spent_tool_calls >= 0),
            CONSTRAINT colony_budgets_reserved_output_tokens_check
                CHECK (reserved_output_tokens >= 0),
            CONSTRAINT colony_budgets_spent_output_tokens_check CHECK (spent_output_tokens >= 0)
        )
    """)

    # A household reads its own missions newest first, one keyset page at a time.
    op.execute("CREATE INDEX colony_missions_owner_idx "
               "ON colony_missions (owner_key, created_at DESC, id DESC)")
    # Each present link is looked up on its own; pruned sources leave the mission behind.
    op.execute("CREATE INDEX colony_missions_origin_turn_idx "
               "ON colony_missions (origin_turn_id) WHERE origin_turn_id IS NOT NULL")
    op.execute("CREATE INDEX colony_missions_trace_idx "
               "ON colony_missions (trace_id) WHERE trace_id IS NOT NULL")
    op.execute("CREATE INDEX colony_missions_job_idx "
               "ON colony_missions (job_id) WHERE job_id IS NOT NULL")
    op.execute("CREATE INDEX colony_missions_watch_run_idx "
               "ON colony_missions (watch_run_id) WHERE watch_run_id IS NOT NULL")
    # Retention only prunes missions that have already finished.
    op.execute("CREATE INDEX colony_missions_expiry_idx ON colony_missions (expires_at, id) "
               "WHERE status IN ('succeeded', 'partial', 'failed', 'cancelled', 'timed_out')")
    # The claim query takes ready assignments across missions, cheapest priority first.
    op.execute("CREATE INDEX colony_assignments_ready_idx "
               "ON colony_assignments (priority, ready_at, mission_id, id) WHERE status = 'ready'")
    op.execute("CREATE INDEX colony_dependencies_needs_idx "
               "ON colony_dependencies (mission_id, needs_id)")
    # Lease expiry sweeps the running attempts only; the partial unique index is above.
    op.execute("CREATE INDEX colony_attempts_lease_idx "
               "ON colony_attempts (lease_until, mission_id, assignment_id) "
               "WHERE status = 'running'")
    op.execute("CREATE INDEX colony_events_mission_idx ON colony_events (mission_id, seq)")
    op.execute("CREATE INDEX colony_proposals_assignment_idx "
               "ON colony_proposals (mission_id, assignment_id)")


def downgrade() -> None:
    # Reverse dependency order: nothing here is referenced by a table that outlives this revision.
    for table in reversed(COLONY_TABLES):
        op.drop_table(table)
