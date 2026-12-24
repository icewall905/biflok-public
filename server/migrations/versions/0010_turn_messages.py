"""Store optional Conversation Lab messages with the retained turn."""

from alembic import op

revision = "0010_turn_messages"
down_revision = "0009_assistants"


def upgrade():
    op.execute("ALTER TABLE turns ADD COLUMN messages json")


def downgrade():
    op.execute("ALTER TABLE turns DROP COLUMN messages")
