"""Summarize closed sessions into episodes and keep the loops they leave open.

Episodes carry their own search text. Postgres refuses array_to_string in a generated
column (it is stable, not immutable), so tsv is built from the title and the summary;
keywords are matched by the search query itself.
"""

from alembic import op

revision = "0028_episodes"
down_revision = "0027_conversation_turns"


def execute_statements(sql: str) -> None:
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    execute_statements("""
        CREATE TABLE episodes (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            assistant_id text,
            person_key text,
            thread_key text NOT NULL,
            started_at timestamptz,
            ended_at timestamptz,
            turn_count integer,
            channels text[],
            title text,
            summary text,
            keywords text[],
            open_loops jsonb DEFAULT '[]'::jsonb,
            importance real DEFAULT 0.5,
            recallable boolean DEFAULT true,
            embedding vector(384),
            tsv tsvector GENERATED ALWAYS AS (
                to_tsvector('simple', coalesce(title, '') || ' ' || coalesce(summary, ''))
            ) STORED,
            status text DEFAULT 'ready' CHECK (status IN ('ready', 'failed', 'pending')),
            attempts integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX episodes_person_ended_idx ON episodes (person_key, ended_at DESC);
        CREATE INDEX episodes_tsv_idx ON episodes USING gin (tsv);
        CREATE INDEX episodes_embedding_idx ON episodes USING hnsw (embedding vector_cosine_ops)
            WHERE embedding IS NOT NULL;
        CREATE INDEX episodes_pending_idx ON episodes (status) WHERE status = 'pending';
        CREATE TABLE open_loops (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL,
            assistant_id text,
            episode_id bigint REFERENCES episodes (id) ON DELETE CASCADE,
            text text NOT NULL,
            due_after timestamptz NOT NULL,
            expires_at timestamptz,
            status text DEFAULT 'open' CHECK (status IN ('open', 'surfaced', 'done', 'dismissed')),
            surfaced_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX open_loops_person_status_due_idx ON open_loops (person_key, status, due_after);
        ALTER TABLE conversation_turns
            ADD CONSTRAINT conversation_turns_episode_id_fkey
            FOREIGN KEY (episode_id) REFERENCES episodes (id) ON DELETE SET NULL
    """)


def downgrade():
    execute_statements("""
        ALTER TABLE conversation_turns DROP CONSTRAINT conversation_turns_episode_id_fkey;
        DROP INDEX open_loops_person_status_due_idx;
        DROP TABLE open_loops;
        DROP INDEX episodes_pending_idx;
        DROP INDEX episodes_embedding_idx;
        DROP INDEX episodes_tsv_idx;
        DROP INDEX episodes_person_ended_idx;
        DROP TABLE episodes
    """)
