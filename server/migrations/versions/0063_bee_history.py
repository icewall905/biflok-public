"""Give every bee a continuous history: decisions, considerations and a running story.

``bee_journal`` gains the kinds ``decided`` and ``considered`` and room for longer notes
(600 characters), so an ordinary automation run, a team turn or a pet chat can journal what
the bee did, decided or weighed. ``bee_life`` gains ``story``: a running first-person
account the bee keeps of everything older than its recent journal, with ``story_through``
naming the newest journal id already folded into it. ``threads`` is the bee's working
memory: up to eight open threads (intentions, things it is waiting on, unfinished work)
it carries from run to run until it closes them. ``bee_journal.importance`` (1–5) lets
recall weigh a note by how much it mattered, not only by how recent it is.

Downgrade deletes the ``decided`` and ``considered`` notes, cuts longer notes to 280
characters, restores the old checks and drops the importance, thread and story columns.
"""

from alembic import op

revision = "0063_bee_history"
down_revision = "0062_desktop_bee"
branch_labels = None
depends_on = None

OLD_KINDS = "('did', 'noticed', 'posted', 'learned', 'felt')"
NEW_KINDS = "('did', 'noticed', 'posted', 'learned', 'felt', 'decided', 'considered')"


def upgrade() -> None:
    op.execute("ALTER TABLE bee_journal DROP CONSTRAINT IF EXISTS bee_journal_kind_check")
    op.execute("ALTER TABLE bee_journal DROP CONSTRAINT IF EXISTS bee_journal_text_check")
    op.execute(f"""
        ALTER TABLE bee_journal
            ADD CONSTRAINT bee_journal_kind_check CHECK (kind IN {NEW_KINDS}),
            ADD CONSTRAINT bee_journal_text_check CHECK (char_length(text) <= 600),
            ADD COLUMN importance smallint NOT NULL DEFAULT 2
                CHECK (importance BETWEEN 1 AND 5)
    """)
    op.execute("""
        ALTER TABLE bee_life
            ADD COLUMN threads jsonb NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN story text NOT NULL DEFAULT ''
                CHECK (char_length(story) <= 2000),
            ADD COLUMN story_through bigint NOT NULL DEFAULT 0,
            ADD COLUMN story_updated_at timestamptz
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE bee_journal DROP COLUMN importance")
    op.execute("ALTER TABLE bee_life DROP COLUMN threads")
    op.execute("ALTER TABLE bee_life DROP COLUMN story_updated_at")
    op.execute("ALTER TABLE bee_life DROP COLUMN story_through")
    op.execute("ALTER TABLE bee_life DROP COLUMN story")
    op.execute("DELETE FROM bee_journal WHERE kind IN ('decided', 'considered')")
    op.execute("""
        UPDATE bee_journal SET text = left(text, 279) || '…'
        WHERE char_length(text) > 280
    """)
    op.execute("ALTER TABLE bee_journal DROP CONSTRAINT IF EXISTS bee_journal_kind_check")
    op.execute("ALTER TABLE bee_journal DROP CONSTRAINT IF EXISTS bee_journal_text_check")
    op.execute(f"""
        ALTER TABLE bee_journal
            ADD CONSTRAINT bee_journal_kind_check CHECK (kind IN {OLD_KINDS}),
            ADD CONSTRAINT bee_journal_text_check CHECK (char_length(text) <= 280)
    """)
