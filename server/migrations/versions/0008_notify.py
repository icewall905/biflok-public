"""Record whether each delivered job reached a Home Assistant notify service."""

from alembic import op

revision = "0008_notify"
down_revision = "0007_settings"


def upgrade():
    op.execute("""
        ALTER TABLE jobs
            ADD COLUMN notify_status text
                CHECK (notify_status IN ('pending', 'sent', 'failed', 'uncertain', 'skipped')),
            ADD COLUMN notified_at timestamptz,
            ADD COLUMN notify_attempts integer NOT NULL DEFAULT 0 CHECK (notify_attempts >= 0),
            ADD COLUMN notify_error text
    """)
    op.execute("""
        CREATE INDEX jobs_notify_idx ON jobs (due_at, id)
        WHERE status = 'delivered'
    """)


def downgrade():
    op.execute("DROP INDEX jobs_notify_idx")
    op.execute("""
        ALTER TABLE jobs
            DROP COLUMN notify_error,
            DROP COLUMN notify_attempts,
            DROP COLUMN notified_at,
            DROP COLUMN notify_status
    """)
