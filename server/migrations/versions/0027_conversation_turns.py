"""Store the conversation transcript, one row per exchange or an outbound message.

The transcript outlives the trace it came from: traces are pruned after 30 days while
turns are kept, so turn_id carries no foreign key and no delete behaviour. A pruned
trace leaves the uuid behind. Referencing turns.turn_id is impossible in any case,
because it is only indexed, never unique.
"""

from alembic import op

revision = "0027_conversation_turns"
down_revision = "0026_api_tokens"


def execute_statements(sql: str) -> None:
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    execute_statements("""
        CREATE TABLE conversation_turns (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            turn_id uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            assistant_id text NOT NULL,
            person_key text,
            trust text NOT NULL CHECK (trust IN ('verified', 'recognized', 'probable', 'household', 'unknown')),
            sticky boolean NOT NULL DEFAULT false,
            thread_key text NOT NULL,
            channel text NOT NULL CHECK (channel IN ('matrix', 'console', 'voice', 'api', 'outbound')),
            source text NOT NULL,
            satellite_id text,
            device_id text,
            area_id text,
            room_id text,
            conversation_id text,
            user_text text,
            reply_text text,
            kind text NOT NULL DEFAULT 'exchange' CHECK (kind IN ('exchange', 'outbound')),
            outbound_kind text CHECK (outbound_kind IN ('reminder', 'proactive', 'background', 'notify')),
            recallable boolean NOT NULL DEFAULT true,
            episode_id bigint,
            embedding vector(384),
            tsv tsvector GENERATED ALWAYS AS (
                to_tsvector('simple', coalesce(user_text, '') || ' ' || coalesce(reply_text, ''))
            ) STORED
        );
        CREATE INDEX conversation_turns_turn_id_idx ON conversation_turns (turn_id);
        CREATE INDEX conversation_turns_thread_created_idx ON conversation_turns (thread_key, created_at DESC);
        CREATE INDEX conversation_turns_person_created_idx ON conversation_turns (person_key, created_at DESC);
        CREATE INDEX conversation_turns_satellite_created_idx
            ON conversation_turns (satellite_id, created_at DESC);
        CREATE INDEX conversation_turns_tsv_idx ON conversation_turns USING gin (tsv);
        CREATE INDEX conversation_turns_embedding_idx ON conversation_turns USING hnsw (embedding vector_cosine_ops)
            WHERE embedding IS NOT NULL;
        CREATE INDEX conversation_turns_unepisoded_idx ON conversation_turns (episode_id)
            WHERE episode_id IS NULL
    """)


def downgrade():
    execute_statements("""
        DROP INDEX conversation_turns_unepisoded_idx;
        DROP INDEX conversation_turns_embedding_idx;
        DROP INDEX conversation_turns_tsv_idx;
        DROP INDEX conversation_turns_satellite_created_idx;
        DROP INDEX conversation_turns_person_created_idx;
        DROP INDEX conversation_turns_thread_created_idx;
        DROP INDEX conversation_turns_turn_id_idx;
        DROP TABLE conversation_turns
    """)
