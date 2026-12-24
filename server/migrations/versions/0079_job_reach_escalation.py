"""Reach plan escalation: which step of the person's reach plan a job is on, and when the next runs.

``reach_step`` is the next step of the person's reach plan for the job's kind; a delivered
timer or reminder that nobody answers moves to that step at ``reach_next_at``. A job with no
plan keeps ``reach_step = 0`` and ``reach_next_at`` NULL, so older routing is untouched.
``IF NOT EXISTS`` keeps a second run harmless.
"""

from alembic import op

revision = "0079_job_reach_escalation"
down_revision = "0078_health_about_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reach_step smallint NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reach_next_at timestamptz")
    op.execute(
        "CREATE INDEX IF NOT EXISTS jobs_reach_next_idx ON jobs (reach_next_at) "
        "WHERE reach_next_at IS NOT NULL AND acknowledged_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS jobs_reach_next_idx")
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS reach_next_at")
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS reach_step")
