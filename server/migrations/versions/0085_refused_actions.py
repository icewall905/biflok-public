"""A write a tool refused is recorded as refused, not as a change nobody could confirm."""

from alembic import op

revision = "0085_refused_actions"
down_revision = "0084_week_desk"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE tool_actions DROP CONSTRAINT IF EXISTS tool_actions_status_check")
    op.execute("""
        ALTER TABLE tool_actions ADD CONSTRAINT tool_actions_status_check
        CHECK (status IN ('running', 'applied', 'unverified', 'refused', 'uncertain'))
    """)


def downgrade() -> None:
    op.execute("UPDATE tool_actions SET status = 'unverified' WHERE status = 'refused'")
    op.execute("ALTER TABLE tool_actions DROP CONSTRAINT tool_actions_status_check")
    op.execute("""
        ALTER TABLE tool_actions ADD CONSTRAINT tool_actions_status_check
        CHECK (status IN ('running', 'applied', 'unverified', 'uncertain'))
    """)
