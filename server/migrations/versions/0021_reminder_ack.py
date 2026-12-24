"""Persist acknowledgements of spoken reminders."""

from alembic import op

revision = "0021_reminder_ack"
down_revision = "0020_packages"


def upgrade():
    op.execute("ALTER TABLE jobs ADD COLUMN acknowledged_at timestamptz")


def downgrade():
    op.execute("ALTER TABLE jobs DROP COLUMN acknowledged_at")
