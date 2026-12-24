"""Desktop Bee: the desktop flag on a token and the desktop session rows.

``api_tokens.can_desktop`` marks the token a desktop client may connect with. It is
independent of scope: a ``limited`` token is bound to the person the bee acts as, which is
what the desktop needs, so the flag is not restricted the way ``can_write`` is.

``desktop_sessions`` keeps one row per WebSocket session: when it opened and closed, the
client's version and platform, its counters and the reason it ended. It is metadata only —
no frame, no note text and no chat text ever reaches this table.

Downgrade drops the session table and the column.
"""

from alembic import op

revision = "0062_desktop_bee"
down_revision = "0061_usage_stats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE api_tokens
            ADD COLUMN can_desktop boolean NOT NULL DEFAULT false
    """)
    # ``token_id`` keeps the session history when a token is revoked and removed, the same
    # choice ``api_token_audit`` makes. ``person_key`` is a plain column: the metadata
    # outlives the person row rather than following it.
    op.execute("""
        CREATE TABLE desktop_sessions (
            id uuid NOT NULL,
            token_id bigint,
            person_key text,
            started_at timestamptz NOT NULL DEFAULT now(),
            ended_at timestamptz,
            client_version text NOT NULL DEFAULT '',
            platform text NOT NULL DEFAULT '',
            turns integer NOT NULL DEFAULT 0,
            actions integer NOT NULL DEFAULT 0,
            observations integer NOT NULL DEFAULT 0,
            declined integer NOT NULL DEFAULT 0,
            end_reason text,
            CONSTRAINT desktop_sessions_pkey PRIMARY KEY (id),
            CONSTRAINT desktop_sessions_token_fkey FOREIGN KEY (token_id)
                REFERENCES api_tokens(id) ON DELETE SET NULL,
            CONSTRAINT desktop_sessions_counters_check CHECK (
                turns >= 0 AND actions >= 0 AND observations >= 0 AND declined >= 0
            )
        )
    """)
    op.execute("CREATE INDEX desktop_sessions_started_idx ON desktop_sessions (started_at DESC)")
    op.execute("""
        CREATE INDEX desktop_sessions_token_idx ON desktop_sessions (token_id, started_at DESC)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS desktop_sessions_token_idx")
    op.execute("DROP INDEX IF EXISTS desktop_sessions_started_idx")
    op.execute("DROP TABLE IF EXISTS desktop_sessions")
    op.execute("ALTER TABLE api_tokens DROP COLUMN IF EXISTS can_desktop")
