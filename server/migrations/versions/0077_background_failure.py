"""Tell a background failure apart from a background answer.

A voice turn that could not finish in the background still tells the person so, on the
satellite and through their own channels. That apology is not something the assistant
said about the subject, so it must not come back as conversation history or as
something "you sent recently". ``jobs.outbound_kind`` lets the queued copy say what it is
when it is delivered, and ``conversation_turns.outbound_kind`` accepts
``background_failure`` for the transcript row it then becomes.
"""

from alembic import op

revision = "0077_background_failure"
down_revision = "0076_health_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE jobs ADD COLUMN IF NOT EXISTS outbound_kind text
            CHECK (outbound_kind IS NULL OR outbound_kind = 'background_failure')
    """)
    op.execute("ALTER TABLE conversation_turns DROP CONSTRAINT IF EXISTS conversation_turns_outbound_kind_check")
    op.execute("""
        ALTER TABLE conversation_turns ADD CONSTRAINT conversation_turns_outbound_kind_check
            CHECK (outbound_kind IN ('reminder', 'proactive', 'background', 'background_failure', 'notify'))
    """)


def downgrade() -> None:
    op.execute("UPDATE conversation_turns SET outbound_kind = 'background' WHERE outbound_kind = 'background_failure'")
    op.execute("ALTER TABLE conversation_turns DROP CONSTRAINT IF EXISTS conversation_turns_outbound_kind_check")
    op.execute("""
        ALTER TABLE conversation_turns ADD CONSTRAINT conversation_turns_outbound_kind_check
            CHECK (outbound_kind IN ('reminder', 'proactive', 'background', 'notify'))
    """)
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS outbound_kind")
