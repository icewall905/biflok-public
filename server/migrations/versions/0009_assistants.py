"""Store independently editable conversation profiles."""

from alembic import op

revision = "0009_assistants"
down_revision = "0008_notify"


def upgrade():
    op.execute("""
        CREATE TABLE assistant_profiles (
            id text PRIMARY KEY,
            name text NOT NULL,
            system_prompt text NOT NULL,
            version integer NOT NULL CHECK (version > 0),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade():
    op.execute("DROP TABLE assistant_profiles")
