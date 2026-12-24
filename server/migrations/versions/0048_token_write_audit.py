"""Add the token write flag and the token audit log.

Only a ``full`` scope token may be marked ``can_write``; a limited token stays read-only.
``api_token_audit`` records one redacted row per agent/MCP token call. The token foreign key
clears on delete so the audit history outlives a removed token row.
"""

from alembic import op

revision = "0048_token_write_audit"
down_revision = "0047_hive_automations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE api_tokens
            ADD COLUMN can_write boolean NOT NULL DEFAULT false
    """)
    op.execute("""
        ALTER TABLE api_tokens ADD CONSTRAINT api_tokens_can_write_check
            CHECK (scope = 'full' OR can_write = false)
    """)
    op.execute("""
        CREATE TABLE api_token_audit (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            token_id bigint REFERENCES api_tokens(id) ON DELETE SET NULL,
            at timestamptz NOT NULL DEFAULT now(),
            action text NOT NULL CHECK (char_length(action) BETWEEN 1 AND 128),
            args jsonb NOT NULL DEFAULT '{}'::jsonb,
            ok boolean NOT NULL DEFAULT false,
            result_summary text
        )
    """)
    op.execute("""
        CREATE INDEX api_token_audit_token_idx ON api_token_audit (token_id, at DESC)
    """)
    op.execute("""
        CREATE INDEX api_token_audit_at_idx ON api_token_audit (at DESC)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE api_token_audit")
    op.execute("""
        ALTER TABLE api_tokens DROP CONSTRAINT IF EXISTS api_tokens_can_write_check
    """)
    op.execute("""
        ALTER TABLE api_tokens DROP COLUMN IF EXISTS can_write
    """)
