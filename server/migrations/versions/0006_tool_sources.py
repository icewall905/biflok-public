"""Store tool source definitions that the registry loads at startup."""

from alembic import op

revision = "0006_tool_sources"
down_revision = "0005_memory"


def upgrade():
    op.execute("""
        CREATE TABLE tool_sources (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL UNIQUE CHECK (name ~ '^[a-z0-9][a-z0-9_]{0,47}$'),
            enabled boolean NOT NULL DEFAULT true,
            definition jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CHECK (jsonb_typeof(definition) = 'object')
        )
    """)


def downgrade():
    op.drop_table("tool_sources")
