"""Allow local accounts to activate through a single-use invitation."""

from alembic import op

revision = "0011_account_invites"
down_revision = "0010_turn_messages"


def upgrade():
    op.execute("""
        ALTER TABLE local_users
            ALTER COLUMN password_hash DROP NOT NULL,
            ADD COLUMN invite_hash text UNIQUE,
            ADD COLUMN invite_expires_at timestamptz,
            ADD CONSTRAINT local_users_activation CHECK (
                (password_hash IS NOT NULL AND invite_hash IS NULL AND invite_expires_at IS NULL)
                OR
                (password_hash IS NULL AND invite_hash IS NOT NULL AND invite_expires_at IS NOT NULL)
            )
    """)


def downgrade():
    op.execute("DELETE FROM local_users WHERE password_hash IS NULL")
    op.execute("""
        ALTER TABLE local_users
            DROP CONSTRAINT local_users_activation,
            DROP COLUMN invite_expires_at,
            DROP COLUMN invite_hash,
            ALTER COLUMN password_hash SET NOT NULL
    """)
