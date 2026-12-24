"""Record turns an administrator marked for a later look."""

from alembic import op

revision = "0014_turn_followups"
down_revision = "0013_heard"


def upgrade():
    op.execute("""
        CREATE TABLE turn_followups (
            turn_id bigint PRIMARY KEY REFERENCES turns ON DELETE CASCADE,
            comment text,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade():
    op.execute("DROP TABLE turn_followups")
