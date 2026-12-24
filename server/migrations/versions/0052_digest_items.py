"""Add per-run ping decisions and the pending agent digest queue.

Creates ``digest_items`` (one pending or delivered line per agent notification for a
person, oldest first, with a partial index on pending rows) and adds ``automation_runs.ping``
(checked in ``now``, ``digest``, ``log``) and ``automation_runs.ping_reason``.

Downgrade deletes every ``digest_items`` row (both pending and delivered) by dropping the
table and its partial index, and drops ``automation_runs.ping`` and
``automation_runs.ping_reason`` (which also removes their check constraint and every
stored ping decision). No existing rows are converted because both columns and the table
are new in this revision.
"""

from alembic import op

revision = "0052_digest_items"
down_revision = "0051_revision_reset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE digest_items (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            automation_id bigint REFERENCES automations(id) ON DELETE SET NULL,
            run_id bigint REFERENCES automation_runs(id) ON DELETE SET NULL,
            bee_id text,
            text text NOT NULL CHECK (char_length(text) <= 400),
            created_at timestamptz NOT NULL DEFAULT now(),
            delivered_at timestamptz
        )
    """)
    op.execute("""
        CREATE INDEX digest_items_pending_idx ON digest_items (person_key)
            WHERE delivered_at IS NULL
    """)
    op.execute("""
        ALTER TABLE automation_runs ADD COLUMN ping text
            CHECK (ping IN ('now', 'digest', 'log'))
    """)
    op.execute("ALTER TABLE automation_runs ADD COLUMN ping_reason text")


def downgrade() -> None:
    op.execute("ALTER TABLE automation_runs DROP COLUMN IF EXISTS ping_reason")
    op.execute("ALTER TABLE automation_runs DROP COLUMN IF EXISTS ping")
    op.execute("DROP INDEX IF EXISTS digest_items_pending_idx")
    op.execute("DROP TABLE digest_items")
