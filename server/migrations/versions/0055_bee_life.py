"""Add the per-bee life row and activity journal for W2-24.

``bee_life`` holds each bee's current mood and the interests it cares about;
``bee_journal`` keeps its recent notes, capped at twenty rows per bee by the life
repository. Downgrade drops the journal index and both tables.
"""

from alembic import op

revision = "0055_bee_life"
down_revision = "0054_board_turn"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE bee_life (
            bee_id text PRIMARY KEY REFERENCES bees(id) ON DELETE CASCADE,
            interests text[] NOT NULL DEFAULT '{}',
            mood text NOT NULL DEFAULT 'content'
                CHECK (mood IN ('content', 'curious', 'busy', 'proud', 'puzzled',
                                'sleepy', 'cheerful')),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE bee_journal (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            bee_id text NOT NULL REFERENCES bees(id) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('did', 'noticed', 'posted', 'learned', 'felt')),
            text text NOT NULL CHECK (char_length(text) <= 280),
            run_id bigint REFERENCES automation_runs(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX bee_journal_bee_idx ON bee_journal (bee_id, id DESC)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS bee_journal_bee_idx")
    op.execute("DROP TABLE bee_journal")
    op.execute("DROP TABLE bee_life")
