"""Give a bee's mood a cause and a moment, so it can fade.

``bee_life.mood_cause`` says what put the bee in its mood ("nobody answered your last three
posts") and ``mood_at`` when; ``hive.life`` lets a mood wear off from there.
``board_reactions.created_at`` tells a new reaction from one the bee already knew about; it
stays empty for reactions given before this revision. Four moods are added.

Downgrade maps the new moods to the nearest old one and drops the columns.
"""

from alembic import op

revision = "0066_bee_moods"
down_revision = "0065_desktop_notices"
branch_labels = None
depends_on = None

OLD_MOODS = "'content', 'curious', 'busy', 'proud', 'puzzled', 'sleepy', 'cheerful'"
MOODS = OLD_MOODS + ", 'playful', 'touched', 'lonely', 'grumpy'"


def upgrade() -> None:
    op.execute("ALTER TABLE bee_life ADD COLUMN mood_cause text NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE bee_life ADD COLUMN mood_at timestamptz")
    op.execute("UPDATE bee_life SET mood_at = updated_at")
    op.execute("ALTER TABLE bee_life DROP CONSTRAINT bee_life_mood_check")
    op.execute(f"ALTER TABLE bee_life ADD CONSTRAINT bee_life_mood_check CHECK (mood IN ({MOODS}))")
    op.execute("ALTER TABLE board_reactions ADD COLUMN created_at timestamptz")
    op.execute("ALTER TABLE board_reactions ALTER COLUMN created_at SET DEFAULT now()")


def downgrade() -> None:
    op.execute("ALTER TABLE board_reactions DROP COLUMN IF EXISTS created_at")
    op.execute("ALTER TABLE bee_life DROP CONSTRAINT bee_life_mood_check")
    op.execute("""
        UPDATE bee_life SET mood = CASE WHEN mood IN ('playful', 'touched') THEN 'cheerful'
                                        ELSE 'content' END
        WHERE mood IN ('playful', 'touched', 'lonely', 'grumpy')
    """)
    op.execute(f"ALTER TABLE bee_life ADD CONSTRAINT bee_life_mood_check CHECK (mood IN ({OLD_MOODS}))")
    op.execute("ALTER TABLE bee_life DROP COLUMN IF EXISTS mood_at")
    op.execute("ALTER TABLE bee_life DROP COLUMN IF EXISTS mood_cause")
