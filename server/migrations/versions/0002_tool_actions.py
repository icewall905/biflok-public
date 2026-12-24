"""Reserve an action before dispatch and retain its durable outcome."""

from alembic import op

revision = "0002_tool_actions"
down_revision = "0001_console"


def upgrade():
    op.execute("""
        CREATE TABLE tool_actions (
            id varchar(64) PRIMARY KEY,
            turn_id uuid NOT NULL,
            actor_id text NOT NULL,
            tool_id text NOT NULL,
            target text NOT NULL,
            status text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'applied', 'unverified', 'uncertain')),
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            CHECK ((status = 'running') = (finished_at IS NULL))
        )
    """)
    op.execute("CREATE INDEX tool_actions_turn_idx ON tool_actions (turn_id)")


def downgrade():
    op.drop_table("tool_actions")
