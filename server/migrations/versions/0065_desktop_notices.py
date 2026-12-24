"""Let reminders and other notifications reach Desktop Bee.

A person's channel of kind ``desktop`` routes a notification to the Desktop Bee app on their
computer. The worker queues it in ``desktop_notices`` only while one of their Desktop Bee
sessions was seen in the last minute or so (``desktop_sessions.seen_at``, which the API
refreshes for every open socket), so a computer that is off falls through to the next channel.
The API process pushes queued notices over the open socket and marks them delivered.

Downgrade drops the table and the column and puts the channel kinds back; a ``desktop``
channel row would block that, so remove those first.
"""

from alembic import op

revision = "0065_desktop_notices"
down_revision = "0064_bee_journal_person"
branch_labels = None
depends_on = None

CHANNEL_KINDS = "'ha_notify','matrix','speaker_area','ntfy','gotify','desktop'"
OLD_CHANNEL_KINDS = "'ha_notify','matrix','speaker_area','ntfy','gotify'"


def upgrade() -> None:
    op.execute("ALTER TABLE person_channels DROP CONSTRAINT person_channels_kind_check")
    op.execute(f"""
        ALTER TABLE person_channels ADD CONSTRAINT person_channels_kind_check
            CHECK (kind IN ({CHANNEL_KINDS}))
    """)
    op.execute("ALTER TABLE desktop_sessions ADD COLUMN seen_at timestamptz")
    op.execute("""
        CREATE TABLE desktop_notices (
            id bigserial PRIMARY KEY,
            person_key text NOT NULL,
            job_id bigint,
            title text NOT NULL DEFAULT '',
            body text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            delivered_at timestamptz
        )
    """)
    op.execute("""
        CREATE INDEX desktop_notices_pending_idx ON desktop_notices (person_key, id)
            WHERE delivered_at IS NULL
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS desktop_notices")
    op.execute("ALTER TABLE desktop_sessions DROP COLUMN IF EXISTS seen_at")
    op.execute("ALTER TABLE person_channels DROP CONSTRAINT person_channels_kind_check")
    op.execute(f"""
        ALTER TABLE person_channels ADD CONSTRAINT person_channels_kind_check
            CHECK (kind IN ({OLD_CHANNEL_KINDS}))
    """)
