"""Store replacement animal sound recordings separately from bundled clips."""

from alembic import op

revision = "0038_animal_sound_overrides"
down_revision = "0037_speaker_feedback"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE animal_sound_overrides (
            slug text PRIMARY KEY,
            audio bytea NOT NULL CHECK (octet_length(audio) BETWEEN 1 AND 5242880),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.drop_table("animal_sound_overrides")
