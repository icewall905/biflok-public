"""Remember which speaker asked for a timer or reminder.

A due job needs to know where it should be heard. The satellite is the entity id of
the Assist satellite that took the request; the area is the room it sits in, kept as
a fallback for when that entity no longer exists.
"""

from alembic import op

revision = "0025_job_origin"
down_revision = "0024_matrix_bot"


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD COLUMN origin_satellite text, ADD COLUMN origin_area text")
    op.execute("ALTER TABLE schedules ADD COLUMN origin_satellite text")


def downgrade() -> None:
    op.execute("ALTER TABLE schedules DROP COLUMN origin_satellite")
    op.execute("ALTER TABLE jobs DROP COLUMN origin_area, DROP COLUMN origin_satellite")
