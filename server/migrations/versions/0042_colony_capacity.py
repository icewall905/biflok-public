"""Share provider admission capacity across Bifolk processes."""

from alembic import op

revision = "0042_colony_capacity"
down_revision = "0041_colony_attempt_budget"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE colony_capacity_pools (
            pool_key text PRIMARY KEY CHECK (pool_key ~ '^[a-zA-Z0-9_-]{1,64}$'),
            capacity smallint NOT NULL CHECK (capacity BETWEEN 0 AND 16),
            revision bigint NOT NULL CHECK (revision >= 0),
            last_owner text,
            foreground_streak smallint NOT NULL DEFAULT 0 CHECK (foreground_streak BETWEEN 0 AND 4)
        )
    """)
    op.execute("""
        CREATE TABLE colony_capacity_tickets (
            token uuid PRIMARY KEY,
            pool_key text NOT NULL REFERENCES colony_capacity_pools(pool_key),
            lane text NOT NULL CHECK (lane IN ('foreground', 'background')),
            owner_key text NOT NULL,
            mission_id uuid,
            assignment_id uuid,
            mission_created_at timestamptz,
            assignment_priority smallint,
            assignment_ready_at timestamptz,
            created_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL,
            state text NOT NULL CHECK (state IN ('waiting', 'granted', 'sent', 'quarantined')),
            revision bigint NOT NULL,
            attempt_token uuid UNIQUE,
            CHECK ((mission_id IS NULL) = (assignment_id IS NULL)),
            CHECK ((mission_id IS NULL) = (mission_created_at IS NULL)),
            CHECK ((mission_id IS NULL) = (assignment_priority IS NULL)),
            CHECK ((mission_id IS NULL) = (assignment_ready_at IS NULL)),
            CHECK (mission_id IS NULL OR lane = 'background'),
            CHECK (attempt_token IS NULL OR (mission_id IS NOT NULL AND state <> 'waiting')),
            CHECK (expires_at > created_at)
        )
    """)
    op.execute("CREATE INDEX colony_capacity_tickets_pool_idx ON colony_capacity_tickets (pool_key, state)")
    op.execute("""
        CREATE UNIQUE INDEX colony_capacity_tickets_assignment_idx
        ON colony_capacity_tickets (mission_id, assignment_id) WHERE mission_id IS NOT NULL
            AND state IN ('waiting', 'granted')
    """)


def downgrade() -> None:
    op.execute("DROP TABLE colony_capacity_tickets")
    op.execute("DROP TABLE colony_capacity_pools")
