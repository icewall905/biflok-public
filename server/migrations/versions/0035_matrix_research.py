"""Keep explicit Matrix research requests and their delivery state across restarts."""

from alembic import op

revision = "0035_matrix_research"
down_revision = "0034_speech_calls"


def upgrade():
    op.execute("""
        CREATE TABLE matrix_research (
            event_id text PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            homeserver text NOT NULL,
            bot_user text NOT NULL,
            room_id text NOT NULL,
            sender text NOT NULL,
            instruction text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            next_attempt timestamptz NOT NULL DEFAULT now(),
            lease_token uuid,
            attempts integer NOT NULL DEFAULT 0,
            reply text,
            evidence jsonb,
            outcome text,
            delivery text CHECK (delivery IN ('matrix', 'inbox', 'cancelled')),
            finished_at timestamptz
        )
    """)
    op.execute("CREATE INDEX matrix_research_pending ON matrix_research (next_attempt) WHERE finished_at IS NULL")


def downgrade():
    op.drop_table("matrix_research")
