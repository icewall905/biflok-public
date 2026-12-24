"""Allow the ``board_turn`` automation kind.

Widens ``automations_kind_check`` with ``board_turn`` for the W2-22 board turn
automations seeded per built-in agent. Downgrade converts existing ``board_turn``
automations to ``routine`` (keeping the rows, schedules, runs and revisions instead of
deleting them) before narrowing the check constraint back to the old five values.
"""

from alembic import op

revision = "0054_board_turn"
down_revision = "0053_board"
branch_labels = None
depends_on = None

OLD_KINDS = "'watch', 'digest', 'routine', 'research', 'custom'"
NEW_KINDS = "'watch', 'digest', 'routine', 'research', 'custom', 'board_turn'"


def upgrade() -> None:
    op.execute("ALTER TABLE automations DROP CONSTRAINT IF EXISTS automations_kind_check")
    op.execute(f"""
        ALTER TABLE automations ADD CONSTRAINT automations_kind_check
            CHECK (kind IN ({NEW_KINDS}))
    """)


def downgrade() -> None:
    op.execute("UPDATE automations SET kind = 'routine' WHERE kind = 'board_turn'")
    op.execute("ALTER TABLE automations DROP CONSTRAINT IF EXISTS automations_kind_check")
    op.execute(f"""
        ALTER TABLE automations ADD CONSTRAINT automations_kind_check
            CHECK (kind IN ({OLD_KINDS}))
    """)
