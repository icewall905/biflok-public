"""Track the spoken confirmation attempt and optional speaker fallback."""

from alembic import op

revision = "0037_speaker_feedback"
down_revision = "0036_pantrynanny_account"


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD COLUMN speaker_prompt_until timestamptz")
    op.execute("ALTER TABLE jobs ADD COLUMN speaker_fallback_at timestamptz")


def downgrade() -> None:
    op.drop_column("jobs", "speaker_fallback_at")
    op.drop_column("jobs", "speaker_prompt_until")
