"""Let reminders reach an Ntfy topic or a Gotify app, beside the channels already used.

A person's channels and their encrypted accounts each name a service kind. Ntfy and Gotify
are new kinds on both sides: the account keeps the server URL and its sealed token, and a
channel names the topic (Ntfy) or the destination label (Gotify) that delivery uses.
"""

from alembic import op

revision = "0023_notify_transports"
down_revision = "0022_watch_queue"
CHANNEL_KINDS = "'ha_notify','matrix','speaker_area','ntfy','gotify'"
OLD_CHANNEL_KINDS = "'ha_notify','matrix','speaker_area'"
ACCOUNT_KINDS = "'imap','caldav','carddav','matrix','nextcloud','plex','custom','ntfy','gotify'"
OLD_ACCOUNT_KINDS = "'imap','caldav','carddav','matrix','nextcloud','plex','custom'"


def execute_statements(sql: str) -> None:
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def upgrade():
    execute_statements(f"""
        ALTER TABLE person_channels DROP CONSTRAINT person_channels_kind_check;
        ALTER TABLE person_channels ADD CONSTRAINT person_channels_kind_check
            CHECK (kind IN ({CHANNEL_KINDS}));
        ALTER TABLE person_accounts DROP CONSTRAINT person_accounts_kind_check;
        ALTER TABLE person_accounts ADD CONSTRAINT person_accounts_kind_check
            CHECK (kind IN ({ACCOUNT_KINDS}));
    """)


def downgrade():
    execute_statements(f"""
        ALTER TABLE person_channels DROP CONSTRAINT person_channels_kind_check;
        ALTER TABLE person_channels ADD CONSTRAINT person_channels_kind_check
            CHECK (kind IN ({OLD_CHANNEL_KINDS}));
        ALTER TABLE person_accounts DROP CONSTRAINT person_accounts_kind_check;
        ALTER TABLE person_accounts ADD CONSTRAINT person_accounts_kind_check
            CHECK (kind IN ({OLD_ACCOUNT_KINDS}));
    """)
