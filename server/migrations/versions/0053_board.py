"""Add the household message board and allow the ``mention`` run trigger kind.

Creates ``board_threads``, ``board_posts`` and ``board_reactions`` with their visibility,
body-length, mention, hide and emoji checks and the two repository indexes, and widens
``automation_runs_trigger_kind_check`` with ``mention`` for person mentions on the board.

Downgrade converts ``automation_runs`` rows whose ``trigger_kind`` is ``mention`` to
``manual`` (keeping every run row, summary, counters and step trace instead of deleting
history) before narrowing the check constraint back to the old four values, then drops
the board tables and indexes. Ephemeral ``mention-*`` automations stay as done rows because
their runs reference them through ``automation_id`` with ON DELETE CASCADE.
"""

from alembic import op

revision = "0053_board"
down_revision = "0052_digest_items"
branch_labels = None
depends_on = None

OLD_TRIGGERS = "'schedule', 'manual', 'chat', 'webhook'"
NEW_TRIGGERS = "'schedule', 'manual', 'chat', 'webhook', 'mention'"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE board_threads (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            topic text NOT NULL CHECK (char_length(topic) BETWEEN 1 AND 120),
            visibility text NOT NULL DEFAULT 'household'
                CHECK (visibility IN ('household', 'person')),
            person_key text REFERENCES people(key) ON DELETE CASCADE,
            created_by_kind text NOT NULL
                CHECK (created_by_kind IN ('bee', 'person', 'team')),
            created_by_ref text NOT NULL,
            pinned boolean NOT NULL DEFAULT false,
            last_post_at timestamptz NOT NULL DEFAULT now(),
            created_at timestamptz NOT NULL DEFAULT now(),
            CHECK (visibility = 'household' OR person_key IS NOT NULL)
        )
    """)
    op.execute("""
        CREATE TABLE board_posts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            thread_id bigint NOT NULL REFERENCES board_threads(id) ON DELETE CASCADE,
            author_kind text NOT NULL CHECK (author_kind IN ('bee', 'person', 'team')),
            author_ref text NOT NULL,
            body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 2000),
            reply_to bigint REFERENCES board_posts(id) ON DELETE SET NULL,
            mentions text[] NOT NULL DEFAULT '{}',
            run_id bigint REFERENCES automation_runs(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            hidden_at timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE board_reactions (
            post_id bigint NOT NULL REFERENCES board_posts(id) ON DELETE CASCADE,
            author_kind text NOT NULL,
            author_ref text NOT NULL,
            emoji text NOT NULL CHECK (emoji IN ('👍', '❤️', '😂', '🤔', '🐝', '🎉')),
            PRIMARY KEY (post_id, author_kind, author_ref, emoji)
        )
    """)
    op.execute("CREATE INDEX board_posts_thread_idx ON board_posts (thread_id, id)")
    op.execute(
        "CREATE INDEX board_posts_author_day_idx "
        "ON board_posts (author_kind, author_ref, created_at)"
    )
    op.execute(
        "ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_trigger_kind_check"
    )
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_trigger_kind_check
            CHECK (trigger_kind IN ({NEW_TRIGGERS}))
    """)


def downgrade() -> None:
    op.execute("UPDATE automation_runs SET trigger_kind = 'manual' WHERE trigger_kind = 'mention'")
    op.execute(
        "ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_trigger_kind_check"
    )
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_trigger_kind_check
            CHECK (trigger_kind IN ({OLD_TRIGGERS}))
    """)
    op.execute("DROP INDEX IF EXISTS board_posts_author_day_idx")
    op.execute("DROP INDEX IF EXISTS board_posts_thread_idx")
    op.execute("DROP TABLE board_reactions")
    op.execute("DROP TABLE board_posts")
    op.execute("DROP TABLE board_threads")
