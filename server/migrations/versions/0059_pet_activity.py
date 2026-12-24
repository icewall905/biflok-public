"""Allow the ``pet_activity`` automation kind for W2-52.

Widens ``automations_kind_check`` with ``pet_activity`` for the per-pet activity
automations seeded and maintained by the pet actions. Downgrade converts existing
``pet_activity`` automations to ``routine`` and pauses them (and disables their
schedules), keeping the rows, runs and revisions instead of deleting them, before
narrowing the check constraint back to the previous six values.
"""

from alembic import op

revision = "0059_pet_activity"
down_revision = "0058_pets"
branch_labels = None
depends_on = None

OLD_KINDS = "'watch', 'digest', 'routine', 'research', 'custom', 'board_turn'"
NEW_KINDS = "'watch', 'digest', 'routine', 'research', 'custom', 'board_turn', 'pet_activity'"


def upgrade() -> None:
    op.execute("ALTER TABLE automations DROP CONSTRAINT IF EXISTS automations_kind_check")
    op.execute(f"""
        ALTER TABLE automations ADD CONSTRAINT automations_kind_check
            CHECK (kind IN ({NEW_KINDS}))
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE schedules SET enabled = false, updated_at = now()
        WHERE id IN (
            SELECT schedule_id FROM automations
            WHERE kind = 'pet_activity' AND schedule_id IS NOT NULL
        )
    """)
    op.execute("""
        UPDATE automations SET status = 'paused', kind = 'routine', updated_at = now()
        WHERE kind = 'pet_activity'
    """)
    op.execute("ALTER TABLE automations DROP CONSTRAINT IF EXISTS automations_kind_check")
    op.execute(f"""
        ALTER TABLE automations ADD CONSTRAINT automations_kind_check
            CHECK (kind IN ({OLD_KINDS}))
    """)
