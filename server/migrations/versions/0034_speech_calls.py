"""Record every speech call the console makes, so Monitoring and Home can count them.

One row per transcription or synthesis, successful or not: the console shows how many calls
each backend served, how many failed and how slow the slow ones were. A speech call is
telemetry, not a record of what was said, so the same job that prunes old traces prunes it:
the table keeps no transcript and no audio, only the timing and the size of the request.
"""

from alembic import op

revision = "0034_speech_calls"
down_revision = "0033_assistant_self"


def upgrade():
    op.execute("""
        CREATE TABLE speech_calls (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            username text,
            kind text NOT NULL CHECK (kind IN ('stt', 'tts')),
            ms float8,
            ok boolean NOT NULL DEFAULT true,
            error text,
            audio_ms float8,
            chars int,
            source text NOT NULL DEFAULT 'chat'
        )
    """)
    # Every read of the table is a window of the recent past, so the index is on the time.
    op.execute("CREATE INDEX speech_calls_created_idx ON speech_calls (created_at)")


def downgrade():
    op.execute("DROP INDEX speech_calls_created_idx")
    op.execute("DROP TABLE speech_calls")
