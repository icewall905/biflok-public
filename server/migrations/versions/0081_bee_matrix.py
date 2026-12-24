"""Agents on Matrix: one homeserver account per bee, its direct rooms and their messages.

``bee_matrix_accounts`` says which Matrix ID a bee holds and which name and portrait it was last
given. ``bee_matrix_rooms`` is one direct room between a bee and one person's Matrix account;
``greeted`` is true once something was sent there or the person opened it, so no hello is due.
``bee_matrix_messages`` is what was said there: a person's message waits as ``pending`` until the
bee has answered it, so a restart loses nothing, and a bee's row keeps what it wrote, which private
message or job it came from included. ``jobs.bee_id`` names the bee whose automation asked for a
notification, so that bee can deliver it itself.
"""

from alembic import op

revision = "0081_bee_matrix"
down_revision = "0080_news_desk"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS bee_matrix_accounts (
            bee_id text PRIMARY KEY REFERENCES bees(id) ON DELETE CASCADE,
            user_id text NOT NULL UNIQUE CHECK (char_length(user_id) BETWEEN 4 AND 255),
            registered_at timestamptz,
            shown_name text,
            shown_avatar text,
            problem text,
            checked_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS bee_matrix_rooms (
            room_id text PRIMARY KEY CHECK (char_length(room_id) BETWEEN 2 AND 255),
            bee_id text NOT NULL REFERENCES bees(id) ON DELETE CASCADE,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            mxid text NOT NULL,
            state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'left', 'encrypted')),
            greeted boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS bee_matrix_rooms_pair_idx ON bee_matrix_rooms (bee_id, mxid, created_at DESC)")
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS bee_matrix_messages (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            room_id text NOT NULL REFERENCES bee_matrix_rooms(room_id) ON DELETE CASCADE,
            event_id text UNIQUE,
            author text NOT NULL CHECK (author IN ('person', 'bee')),
            body text NOT NULL DEFAULT '',
            image text,
            board_message_id bigint REFERENCES board_messages(id) ON DELETE SET NULL,
            state text NOT NULL DEFAULT 'done' CHECK (state IN ('pending', 'working', 'done', 'failed')),
            attempts smallint NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS bee_matrix_messages_room_idx ON bee_matrix_messages (room_id, id DESC)")
    op.execute("""
        CREATE INDEX IF NOT EXISTS bee_matrix_messages_waiting_idx ON bee_matrix_messages (id)
        WHERE state IN ('pending', 'working')
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS bee_matrix_messages_board_idx ON bee_matrix_messages (board_message_id)
        WHERE board_message_id IS NOT NULL
    """)
    op.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS bee_id text REFERENCES bees(id) ON DELETE SET NULL")


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS bee_id")
    op.execute("DROP TABLE IF EXISTS bee_matrix_messages")
    op.execute("DROP TABLE IF EXISTS bee_matrix_rooms")
    op.execute("DROP TABLE IF EXISTS bee_matrix_accounts")
    # The bridge's tokens mean nothing without its tables.
    op.execute("DELETE FROM settings WHERE key = 'matrix_bees'")
