"""Let a speaker channel wait until a person is home before it speaks."""

from alembic import op

revision = "0016_speaker_presence"
down_revision = "0015_schedules"


def upgrade():
    op.execute("ALTER TABLE person_channels ADD COLUMN presence_entity text")


def downgrade():
    op.execute("ALTER TABLE person_channels DROP COLUMN presence_entity")
