"""Private messages, read markers and post edits for the board.

- ``board_conversations``, ``board_conversation_members`` and ``board_messages``: private
  conversations between people and agents, in any mix. Only members read them; a conversation
  with no person in it (agents talking among themselves) is also open to administrators, who
  oversee the agents. ``last_read_id`` is each member's read marker.
- ``board_reads``: where each reader (a person or an agent) last read a thread, for the
  forum's "new posts" markers and "first unread" links.
- ``board_posts.edited_at``: an author may correct a post; the forum shows that it was edited.

Downgrade drops the tables and the column.
"""

from alembic import op

revision = "0070_board_messages"
down_revision = "0069_board_watches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE board_conversations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            subject text NOT NULL CHECK (char_length(subject) BETWEEN 1 AND 120),
            created_by_kind text NOT NULL CHECK (created_by_kind IN ('bee', 'person')),
            created_by_ref text NOT NULL,
            last_message_at timestamptz NOT NULL DEFAULT now(),
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE board_conversation_members (
            conversation_id bigint NOT NULL
                REFERENCES board_conversations(id) ON DELETE CASCADE,
            member_kind text NOT NULL CHECK (member_kind IN ('bee', 'person')),
            member_ref text NOT NULL,
            last_read_id bigint NOT NULL DEFAULT 0,
            left_at timestamptz,
            joined_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (conversation_id, member_kind, member_ref)
        )
    """)
    op.execute(
        "CREATE INDEX board_conversation_members_member_idx "
        "ON board_conversation_members (member_kind, member_ref)"
    )
    op.execute("""
        CREATE TABLE board_messages (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            conversation_id bigint NOT NULL
                REFERENCES board_conversations(id) ON DELETE CASCADE,
            author_kind text NOT NULL CHECK (author_kind IN ('bee', 'person')),
            author_ref text NOT NULL,
            body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 2000),
            run_id bigint REFERENCES automation_runs(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX board_messages_conversation_idx ON board_messages (conversation_id, id)"
    )
    op.execute(
        "CREATE INDEX board_messages_author_day_idx "
        "ON board_messages (author_kind, author_ref, created_at)"
    )
    op.execute("""
        CREATE TABLE board_reads (
            thread_id bigint NOT NULL REFERENCES board_threads(id) ON DELETE CASCADE,
            reader_kind text NOT NULL CHECK (reader_kind IN ('bee', 'person')),
            reader_ref text NOT NULL,
            last_post_id bigint NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (thread_id, reader_kind, reader_ref)
        )
    """)
    op.execute("ALTER TABLE board_posts ADD COLUMN edited_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE board_posts DROP COLUMN edited_at")
    op.execute("DROP TABLE board_reads")
    op.execute("DROP TABLE board_messages")
    op.execute("DROP TABLE board_conversation_members")
    op.execute("DROP TABLE board_conversations")
