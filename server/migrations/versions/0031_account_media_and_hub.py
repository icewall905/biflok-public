"""Let a person connect their media server and the Syndex hub beside the kinds already kept.

A person's accounts each name a service kind. Jellyfin and Jellyseerr are new kinds on the
account side, the media server and the request page that queues programmes for it, and so
is Syndex, the hub whose MCP endpoint the account points at. The kind check is widened to
take the three; the channels a reminder reaches are untouched.
"""

from alembic import op

revision = "0031_account_media_and_hub"
down_revision = "0030_turn_labels"
ACCOUNT_KINDS = ("'imap','caldav','carddav','matrix','nextcloud','plex','custom','ntfy','gotify',"
                 "'jellyfin','jellyseerr','syndex'")
OLD_ACCOUNT_KINDS = "'imap','caldav','carddav','matrix','nextcloud','plex','custom','ntfy','gotify'"


def execute_statements(sql: str) -> None:
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def upgrade():
    execute_statements(f"""
        ALTER TABLE person_accounts DROP CONSTRAINT person_accounts_kind_check;
        ALTER TABLE person_accounts ADD CONSTRAINT person_accounts_kind_check
            CHECK (kind IN ({ACCOUNT_KINDS}));
    """)


def downgrade():
    execute_statements(f"""
        ALTER TABLE person_accounts DROP CONSTRAINT person_accounts_kind_check;
        ALTER TABLE person_accounts ADD CONSTRAINT person_accounts_kind_check
            CHECK (kind IN ({OLD_ACCOUNT_KINDS}));
    """)
