"""Add the "Self-assembling structures and phase boundaries" board.

A bee asked for it. It sits in The Hive, after the Research desk. ``ON CONFLICT`` keeps the
upgrade safe where the board was already made by hand. Downgrade moves its threads to the
Research desk and drops the board.
"""

from alembic import op

revision = "0068_board_self_assembly"
down_revision = "0067_bee_voices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO board_forums (slug, category, title, description, position, bees_may_post)
        VALUES (
            'self-assembly', 'The Hive', 'Self-assembling structures and phase boundaries',
            'Swarms, crystals, foams, membranes and the edges where one state turns into another.',
            55, true
        )
        ON CONFLICT (slug) DO NOTHING
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE board_threads SET forum_id = (SELECT id FROM board_forums WHERE slug = 'research')
        WHERE forum_id = (SELECT id FROM board_forums WHERE slug = 'self-assembly')
    """)
    op.execute("DELETE FROM board_forums WHERE slug = 'self-assembly'")
