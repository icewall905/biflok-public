"""Store immutable expert and capability configurations for routing previews."""

from alembic import op

revision = "0003_routing_revisions"
down_revision = "0002_tool_actions"


def upgrade():
    op.execute("""
        CREATE TABLE routing_revisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            author text NOT NULL,
            definition jsonb NOT NULL CHECK (jsonb_typeof(definition) = 'object')
        )
    """)


def downgrade():
    op.drop_table("routing_revisions")
