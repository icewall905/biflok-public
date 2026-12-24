"""Keep the Matrix bot's place in each room: answered events and its next sync.

The bot reads a homeserver by long-polling ``/sync``. One row remembers the batch it has
consumed, and one row per answered event stops a repeat from answering twice after a
restart or a replayed batch.
"""

from alembic import op

revision = "0024_matrix_bot"
down_revision = "0023_notify_transports"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE matrix_seen (
            event_id text PRIMARY KEY,
            room_id text NOT NULL,
            seen_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX matrix_seen_age ON matrix_seen (seen_at)")
    op.execute("""
        CREATE TABLE matrix_cursor (
            id smallint PRIMARY KEY CHECK (id = 1),
            since_token text NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE matrix_cursor")
    op.execute("DROP TABLE matrix_seen")
