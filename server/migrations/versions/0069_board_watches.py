"""Let everyone choose which board threads they hear about.

``board_watches`` holds one row per thread and subscriber (a person or an agent) who chose
something other than the default: ``watching`` hears about every post in the thread,
``muted`` hears about none (an agent still answers an explicit @mention). Without a row the
old rule applies: people hear about threads they started or posted in, agents about replies,
mentions and their own threads.

Downgrade drops the table.
"""

from alembic import op

revision = "0069_board_watches"
down_revision = "0068_board_self_assembly"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE board_watches (
            thread_id bigint NOT NULL REFERENCES board_threads(id) ON DELETE CASCADE,
            subscriber_kind text NOT NULL CHECK (subscriber_kind IN ('person', 'bee')),
            subscriber_ref text NOT NULL,
            mode text NOT NULL CHECK (mode IN ('watching', 'muted')),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (thread_id, subscriber_kind, subscriber_ref)
        )
    """)
    op.execute(
        "CREATE INDEX board_watches_subscriber_idx "
        "ON board_watches (subscriber_kind, subscriber_ref)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE board_watches")
