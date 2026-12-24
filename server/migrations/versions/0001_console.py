"""Create assistant revisions, local accounts, and turn traces."""

from alembic import op

revision = "0001_console"
down_revision = None


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("""
        CREATE TABLE local_users (
            username text PRIMARY KEY,
            password_hash text NOT NULL,
            role text NOT NULL CHECK (role IN ('admin', 'viewer'))
        )
    """)
    op.execute("""
        CREATE TABLE admin_sessions (
            token_hash text PRIMARY KEY,
            username text NOT NULL REFERENCES local_users ON DELETE CASCADE,
            expires_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE config_revisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            author text NOT NULL,
            assistant_name text NOT NULL,
            system_prompt text NOT NULL
        )
    """)
    op.execute("""
        INSERT INTO config_revisions (author, assistant_name, system_prompt)
        VALUES ('system', 'Retinue',
            'You are Retinue, a household voice assistant. Answer clearly and briefly. Only describe actions you actually performed.')
    """)
    op.execute("""
        CREATE TABLE turns (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            turn_id uuid NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            source text NOT NULL,
            outcome text NOT NULL,
            duration_ms double precision NOT NULL,
            revision bigint NOT NULL REFERENCES config_revisions,
            spans jsonb NOT NULL
        )
    """)


def downgrade():
    for table in ("turns", "config_revisions", "admin_sessions", "local_users"):
        op.drop_table(table)
