"""Remember what each exchange recalled, so a correction can weaken what misled it."""

from alembic import op

revision = "0029_turn_recalled"
down_revision = "0028_episodes"


def upgrade():
    op.execute("ALTER TABLE conversation_turns ADD COLUMN recalled jsonb NOT NULL DEFAULT '[]'::jsonb")


def downgrade():
    op.execute("ALTER TABLE conversation_turns DROP COLUMN recalled")
