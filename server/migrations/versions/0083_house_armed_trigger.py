"""Remember which trigger a house rule was armed by, so an edited rule does not keep the old wait.

``armed_trigger`` is the automation's trigger without its message when ``armed_at`` was set. A rule
that is waiting during the upgrade forgets its wait and is armed again by the next change.
"""

from alembic import op

revision = "0083_house_armed_trigger"
down_revision = "0082_house_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE house_trigger_state ADD COLUMN armed_trigger jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE house_trigger_state DROP COLUMN armed_trigger")
