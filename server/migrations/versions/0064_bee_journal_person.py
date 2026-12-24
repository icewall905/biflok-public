"""Scope a bee's journal notes to the person they concern.

``bee_journal.person_key`` names the person a note belongs to: the owner of the
automation it came from, the person who started a team run, the person who chatted with
a pet or with Biflok itself. NULL means the whole household (board turns, pet activity,
every note written before this revision). A run or a chat is shown household notes plus
its own person's notes, never anyone else's, and only household notes are folded into the
bee's story. An open thread in ``bee_life.threads`` may carry the same ``person`` key.

Downgrade drops the column (and with it the scoping; the notes themselves stay).
"""

from alembic import op

revision = "0064_bee_journal_person"
down_revision = "0063_bee_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE bee_journal ADD COLUMN person_key text")
    op.execute(
        "CREATE INDEX bee_journal_bee_person_idx ON bee_journal (bee_id, person_key, id DESC)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS bee_journal_bee_person_idx")
    op.execute("ALTER TABLE bee_journal DROP COLUMN person_key")
