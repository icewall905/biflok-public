"""Named API tokens for the agent log API, scoped to full access or one person.

A full token carries no person and reads every person's logs. A limited token is
bound to the person its console account is linked to and reads only that person.
Only the SHA-256 digest of a secret is stored.
"""

from alembic import op

revision = "0026_api_tokens"
down_revision = "0025_job_origin"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE api_tokens (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
            token_hash text NOT NULL UNIQUE,
            scope text NOT NULL CHECK (scope IN ('full', 'limited')),
            person_key text REFERENCES people(key) ON DELETE CASCADE,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            last_used_at timestamptz,
            revoked_at timestamptz,
            CHECK ((scope = 'full') = (person_key IS NULL))
        )
    """)
    op.execute("CREATE INDEX api_tokens_creator_idx ON api_tokens (created_by, id DESC)")


def downgrade() -> None:
    op.execute("DROP TABLE api_tokens")
