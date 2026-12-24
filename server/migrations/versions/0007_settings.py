"""Store console settings once each and keep every saved snapshot."""

from alembic import op

revision = "0007_settings"
down_revision = "0006_tool_sources"


def upgrade():
    op.execute("""
        CREATE TABLE settings (
            key text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{0,63}$'),
            value jsonb NOT NULL CHECK (jsonb_typeof(value) = 'object'),
            updated_at timestamptz NOT NULL DEFAULT now(),
            updated_by text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE settings_revisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            author text NOT NULL,
            section text NOT NULL,
            snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'object')
        )
    """)


def downgrade():
    op.drop_table("settings_revisions")
    op.drop_table("settings")
