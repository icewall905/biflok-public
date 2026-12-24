"""Mail send: the mail_sent table recording every message Biflok sends.

Sending is SMTP on the existing ``imap`` account kind, and the client reads live from IMAP, so
the only mail this schema keeps is what Biflok itself sent. Each ``mail_sent`` row records one
send attempt: the person and account it went out from, the triage item it answers when it is a
reply, the kind (reply, reply_all, forward, new), the origin (console, android, matrix, chat,
voice) and who composed it (the person or the Postmaster composer). It keeps the recipients the
code chose — never addresses taken from mail content or model output — the subject, a clipped
body excerpt, the generated Message-ID, the threading headers of the original, the outcome
(sent, failed, refused) with a fixed error code rather than upstream text, whether the APPEND
to the Sent folder succeeded, and the composer's model and latency. Passwords, secrets and full
raw messages are never stored.

``mail_triage_events.kind`` gains no value here: 0072 declares it ``text NOT NULL`` with no
CHECK, so there is nothing to widen and no CHECK for the downgrade to restore.

Downgrade drops the two indexes and the table in reverse order.
"""

from alembic import op

revision = "0074_mail_send"
down_revision = "0073_health"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE mail_sent (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            account_id bigint REFERENCES person_accounts(id) ON DELETE SET NULL,
            item_id bigint REFERENCES mail_triage_items(id) ON DELETE SET NULL,
            kind text NOT NULL CHECK (kind IN ('reply', 'reply_all', 'forward', 'new')),
            origin text NOT NULL CHECK (origin IN (
                'console', 'android', 'matrix', 'chat', 'voice')),
            composed_by text NOT NULL CHECK (composed_by IN ('person', 'postmaster')),
            instruction text,
            in_reply_to text,
            original_uid bigint,
            original_folder text,
            original_uidvalidity bigint,
            to_addrs text[] NOT NULL DEFAULT '{}',
            cc_addrs text[] NOT NULL DEFAULT '{}',
            bcc_addrs text[] NOT NULL DEFAULT '{}',
            subject text NOT NULL,
            body_excerpt text,
            body_chars integer NOT NULL,
            message_id text NOT NULL,
            status text NOT NULL CHECK (status IN ('sent', 'failed', 'refused')),
            error text,
            saved_to_sent boolean NOT NULL DEFAULT false,
            model_name text,
            latency_ms integer,
            created_by text,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX mail_sent_person_idx ON mail_sent (person_key, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX mail_sent_item_idx ON mail_sent (item_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX mail_sent_item_idx")
    op.execute("DROP INDEX mail_sent_person_idx")
    op.execute("DROP TABLE mail_sent")
