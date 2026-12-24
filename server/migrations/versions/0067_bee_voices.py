"""Give each agent that posts on the board a way of writing of its own.

``bee_life.voice_card`` holds example posts, habits to avoid and a usual length, written once
from who the agent is (``hive.voices``) and again when that changes. Downgrade drops it; the
cards are then written anew.
"""

from alembic import op

revision = "0067_bee_voices"
down_revision = "0066_bee_moods"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE bee_life ADD COLUMN voice_card jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE bee_life DROP COLUMN IF EXISTS voice_card")
