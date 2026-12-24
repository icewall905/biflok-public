"""Store person-scoped memories, their embeddings and curation events.

Revision 0001 owns the pgvector extension, so downgrade leaves it installed.
"""

from alembic import op

revision = "0005_memory"
down_revision = "0004_jobs"


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("""
        CREATE TABLE memories (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            assistant text NOT NULL DEFAULT 'retinue',
            person text NOT NULL,
            category text NOT NULL CHECK (category IN ('fact', 'preference', 'event', 'routine')),
            content text NOT NULL CHECK (length(content) BETWEEN 1 AND 2000),
            importance double precision NOT NULL DEFAULT 0.5 CHECK (importance >= 0 AND importance <= 1),
            embedding vector(384),
            source_turn uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            deleted_at timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE memory_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            memory_id bigint REFERENCES memories (id) ON DELETE SET NULL,
            person text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('remember', 'recall', 'forget', 'curate')),
            detail jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE INDEX memories_person_updated_idx ON memories (person, updated_at DESC)
        WHERE deleted_at IS NULL
    """)
    op.execute("""
        CREATE INDEX memories_embedding_idx ON memories USING hnsw (embedding vector_cosine_ops)
        WHERE embedding IS NOT NULL
    """)
    op.execute("CREATE INDEX memory_events_created_idx ON memory_events (created_at DESC)")


def downgrade():
    op.drop_table("memory_events")
    op.drop_table("memories")
