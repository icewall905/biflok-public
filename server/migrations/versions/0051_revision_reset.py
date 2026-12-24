"""Allow ``reset`` as a Hive definition revision op.

Widens ``definition_revisions_op_check`` with ``reset`` so resetting a built-in agent to
its seeded definition can be recorded as its own revision op.

Downgrade converts every ``definition_revisions`` row with ``op = 'reset'`` to
``op = 'update'`` (the body, author, reason and other columns are kept), then restores the
old check constraint that does not allow ``reset``.
"""

from alembic import op

revision = "0051_revision_reset"
down_revision = "0050_probes"
branch_labels = None
depends_on = None

OLD_OPS = "'create', 'update', 'pause', 'resume', 'delete', 'revert', 'seed'"
NEW_OPS = OLD_OPS + ", 'reset'"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE definition_revisions "
        "DROP CONSTRAINT IF EXISTS definition_revisions_op_check"
    )
    op.execute(f"""
        ALTER TABLE definition_revisions ADD CONSTRAINT definition_revisions_op_check
            CHECK (op IN ({NEW_OPS}))
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE definition_revisions SET op = 'update' WHERE op = 'reset'
    """)
    op.execute(
        "ALTER TABLE definition_revisions "
        "DROP CONSTRAINT IF EXISTS definition_revisions_op_check"
    )
    op.execute(f"""
        ALTER TABLE definition_revisions ADD CONSTRAINT definition_revisions_op_check
            CHECK (op IN ({OLD_OPS}))
    """)
