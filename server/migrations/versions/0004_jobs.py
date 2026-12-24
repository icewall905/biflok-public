"""Store scheduled jobs and their durable inbox entries."""

from alembic import op

revision = "0004_jobs"
down_revision = "0003_routing_revisions"


def upgrade():
    op.execute("""
        CREATE TABLE jobs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            owner text NOT NULL,
            idempotency_key uuid NOT NULL,
            request_hash bytea NOT NULL,
            kind text NOT NULL CHECK (kind IN ('timer', 'reminder', 'intention')),
            message text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            due_at timestamptz NOT NULL,
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'leased', 'delivered', 'cancelled')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            lease_token uuid,
            lease_until timestamptz,
            delivered_at timestamptz,
            UNIQUE (owner, idempotency_key),
            CHECK ((status = 'leased') = (lease_token IS NOT NULL)),
            CHECK ((status = 'leased') = (lease_until IS NOT NULL)),
            CHECK ((status = 'delivered') = (delivered_at IS NOT NULL))
        )
    """)
    op.execute("CREATE INDEX jobs_due_idx ON jobs (due_at, id) WHERE status IN ('queued', 'leased')")
    op.execute("CREATE INDEX jobs_owner_idx ON jobs (owner, id DESC)")


def downgrade():
    op.drop_table("jobs")
