"""Keep a person's connected accounts and their encrypted secret.

An account is one service a person connected (mail, calendar, Matrix and so on): the
kind of service, a label of their own, the settings that are safe to show back, and one
secret that the application encrypts before it is stored. A schedule also gains the
external UID of the event it mirrors, so a CalDAV event can be found again.
"""

from alembic import op

revision = "0019_person_accounts"
down_revision = "0018_watches"
KINDS = "'imap','caldav','carddav','matrix','nextcloud','plex','custom'"


def upgrade():
    op.execute(f"""
        CREATE TABLE person_accounts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ({KINDS})),
            label text NOT NULL,
            config jsonb NOT NULL DEFAULT '{{}}',
            secret text,
            enabled boolean NOT NULL DEFAULT true,
            verified_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (person_key, kind, label)
        )
    """)
    op.execute("CREATE INDEX person_accounts_person_kind_idx ON person_accounts (person_key, kind)")
    op.execute("ALTER TABLE schedules ADD COLUMN external_uid text")


def downgrade():
    op.execute("ALTER TABLE schedules DROP COLUMN external_uid")
    op.execute("DROP TABLE person_accounts")
