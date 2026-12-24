"""Mail cache: a local copy of recent mail headers and message words for instant search.

The cache holds what a person's IMAP folders returned for the configured retention window
(default twelve months, choices 3, 6, 12 or 24 months set per person under
``person_preferences.mail_cache_months``). ``mail_cache_messages`` stores only the message's
headers and the cleaned words of its text part; attachments are never stored (their content
and names are left on the server), and the raw message is never kept. ``mail_cache_state``
records the folder's last synced UIDVALIDITY and time and how many rows the cache holds for
it. The rows belong to the account and cascade away with it; the retention pass deletes rows
older than the person's chosen window.

Downgrade drops the two indexes and then the two tables in reverse order.
"""

from alembic import op

revision = "0075_mail_cache"
down_revision = "0074_mail_send"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE mail_cache_state (
            account_id bigint NOT NULL REFERENCES person_accounts(id) ON DELETE CASCADE,
            folder text NOT NULL,
            uidvalidity bigint NOT NULL,
            synced_at timestamptz NOT NULL DEFAULT now(),
            cached_count integer NOT NULL DEFAULT 0,
            PRIMARY KEY (account_id, folder)
        )
    """)
    op.execute(r"""
        CREATE TABLE mail_cache_messages (
            account_id bigint NOT NULL REFERENCES person_accounts(id) ON DELETE CASCADE,
            folder text NOT NULL,
            uidvalidity bigint NOT NULL,
            uid bigint NOT NULL,
            message_id text,
            date_text text,
            sent_at timestamptz,
            from_name text NOT NULL DEFAULT '',
            from_addr text,
            to_text text NOT NULL DEFAULT '',
            subject text NOT NULL DEFAULT '',
            body_text text NOT NULL DEFAULT '',
            has_attachments boolean NOT NULL DEFAULT false,
            unread boolean NOT NULL DEFAULT false,
            cached_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_id, folder, uidvalidity, uid)
        )
    """)
    op.execute(
        "CREATE INDEX mail_cache_messages_folder_idx "
        "ON mail_cache_messages (account_id, folder, uid DESC)"
    )
    op.execute(
        "CREATE INDEX mail_cache_messages_sent_idx "
        "ON mail_cache_messages (account_id, folder, sent_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX mail_cache_messages_sent_idx")
    op.execute("DROP INDEX mail_cache_messages_folder_idx")
    op.execute("DROP TABLE mail_cache_messages")
    op.execute("DROP TABLE mail_cache_state")
