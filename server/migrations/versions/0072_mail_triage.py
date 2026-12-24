"""Mail triage: profiles, items, decision history and an event trail for the Postmaster bee.

A profile names one person's IMAP account and folder with the criteria the model judges mail
against. Each new message becomes one item, claimed before work starts and unique per
``(profile_id, uidvalidity, uid)`` so it is handled exactly once. Items keep the headers, a
clipped body excerpt, the decision and its reason, the model and endpoint used, the alert text
and the delivery result; passwords, tokens and full raw messages are never stored.
``mail_triage_decisions`` records every classification so a re-run can be compared and applied.
``mail_triage_events`` is the event trail and may name no item for profile-level events. The
same migration widens the ``jobs.kind`` CHECK so an alert can be queued as a ``mail_alert`` job.

Downgrade deletes ``mail_alert`` jobs, restores the old ``jobs.kind`` CHECK and drops the four
tables in reverse order.
"""

from alembic import op

revision = "0072_mail_triage"
down_revision = "0071_person_locations"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE mail_triage_profiles (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            account_id bigint REFERENCES person_accounts(id) ON DELETE SET NULL,
            name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 64),
            folder text NOT NULL DEFAULT 'INBOX',
            enabled boolean NOT NULL DEFAULT true,
            dry_run boolean NOT NULL DEFAULT true,
            poll_seconds integer NOT NULL DEFAULT 60 CHECK (poll_seconds BETWEEN 30 AND 3600),
            backfill_unread_days integer NOT NULL DEFAULT 0
                CHECK (backfill_unread_days BETWEEN 0 AND 14),
            trusted_senders text NOT NULL DEFAULT '',
            important_rules text NOT NULL DEFAULT 'Personal messages written by a real person to me, including casual ones with no deadline or action required — a personal message is important even if it could safely wait hours or days; legitimate one-time passwords and verification codes; account or security alerts; messages with a real deadline or expiring opportunity; appointments, cancellations, travel changes, order confirmations, or shipping notifications, delivery notifications which might require someone be home; urgent work or family matters.',
            not_important_rules text NOT NULL DEFAULT 'Newsletters and digests; marketing and promotions; product follow-ups, review requests, onboarding drip campaigns and feature announcements; social notifications; routine automated reports; ordinary receipts or confirmations requiring no action; cold outreach; spam, phishing and scams.',
            extra_instructions text NOT NULL DEFAULT '',
            offer_interests text NOT NULL DEFAULT '',
            rules jsonb NOT NULL DEFAULT '[]',
            uncertain_threshold real NOT NULL DEFAULT 0.8
                CHECK (uncertain_threshold BETWEEN 0.5 AND 0.95),
            mark_important_read boolean NOT NULL DEFAULT true,
            skip_if_read boolean NOT NULL DEFAULT true,
            fetch_images boolean NOT NULL DEFAULT false,
            trusted_always_important boolean NOT NULL DEFAULT false,
            max_attempts integer NOT NULL DEFAULT 12 CHECK (max_attempts BETWEEN 1 AND 50),
            retry_seconds integer NOT NULL DEFAULT 120 CHECK (retry_seconds BETWEEN 30 AND 3600),
            max_body_chars integer NOT NULL DEFAULT 30000
                CHECK (max_body_chars BETWEEN 2000 AND 60000),
            model_role text NOT NULL DEFAULT 'primary' CHECK (model_role IN ('primary', 'fallback')),
            channels text[] NOT NULL DEFAULT '{}',
            retention_days integer NOT NULL DEFAULT 365 CHECK (retention_days BETWEEN 7 AND 3650),
            excerpt_retention_days integer NOT NULL DEFAULT 30
                CHECK (excerpt_retention_days BETWEEN 0 AND 365),
            uidvalidity bigint,
            last_seen_uid bigint,
            last_poll_at timestamptz,
            next_poll_at timestamptz NOT NULL DEFAULT now(),
            last_error text,
            error_since timestamptz,
            outage_alerted boolean NOT NULL DEFAULT false,
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            created_by text,
            UNIQUE (person_key, name)
        )
    """)
    op.execute(
        "CREATE INDEX mail_triage_profiles_due_idx ON mail_triage_profiles (enabled, next_poll_at)"
    )
    op.execute(r"""
        CREATE TABLE mail_triage_items (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            profile_id bigint NOT NULL REFERENCES mail_triage_profiles(id) ON DELETE CASCADE,
            uidvalidity bigint NOT NULL,
            uid bigint NOT NULL,
            message_id text,
            from_addr text,
            from_name text,
            reply_to text,
            to_addr text,
            subject text CHECK (subject IS NULL OR char_length(subject) <= 998),
            sent_at timestamptz,
            has_attachments boolean NOT NULL DEFAULT false,
            body_source text CHECK (body_source IS NULL
                OR body_source IN ('text_plain', 'text_html', 'none')),
            body_excerpt text CHECK (body_excerpt IS NULL OR char_length(body_excerpt) <= 4000),
            link_hosts text[] NOT NULL DEFAULT '{}',
            images jsonb NOT NULL DEFAULT '{}',
            state text NOT NULL DEFAULT 'new' CHECK (state IN (
                'new', 'processing', 'retry_wait', 'classified', 'done', 'deferred', 'skipped')),
            skip_reason text CHECK (skip_reason IS NULL
                OR skip_reason IN ('message_gone', 'already_read', 'uidvalidity_changed')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            claimed_at timestamptz,
            retry_at timestamptz,
            retry_phase text CHECK (retry_phase IS NULL
                OR retry_phase IN ('classify', 'act', 'notify')),
            last_error text,
            model_important boolean,
            important boolean,
            confidence real,
            category text,
            reason text CHECK (reason IS NULL OR char_length(reason) <= 600),
            notification text CHECK (notification IS NULL OR char_length(notification) <= 1500),
            suspicious boolean NOT NULL DEFAULT false,
            upgraded boolean NOT NULL DEFAULT false,
            decided_by text,
            model_role text,
            model_name text,
            latency_ms integer,
            tokens_in integer,
            tokens_out integer,
            model_raw text CHECK (model_raw IS NULL OR char_length(model_raw) <= 4000),
            action text CHECK (action IS NULL OR action IN (
                'marked_read', 'notified', 'notified_failed', 'dry_run', 'none')),
            job_id bigint REFERENCES jobs(id) ON DELETE SET NULL,
            notify_detail jsonb NOT NULL DEFAULT '{}',
            user_verdict text CHECK (user_verdict IS NULL
                OR user_verdict IN ('important', 'not_important')),
            user_note text CHECK (user_note IS NULL OR char_length(user_note) <= 500),
            corrected_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz,
            finished_at timestamptz,
            UNIQUE (profile_id, uidvalidity, uid)
        )
    """)
    op.execute(
        "CREATE INDEX mail_triage_items_profile_idx "
        "ON mail_triage_items (profile_id, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX mail_triage_items_retry_idx ON mail_triage_items (state, retry_at)"
    )
    op.execute(
        "CREATE INDEX mail_triage_items_important_idx "
        "ON mail_triage_items (profile_id, important, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX mail_triage_items_corrected_idx ON mail_triage_items (profile_id) "
        "WHERE user_verdict IS NOT NULL"
    )
    op.execute(r"""
        CREATE TABLE mail_triage_decisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            item_id bigint NOT NULL REFERENCES mail_triage_items(id) ON DELETE CASCADE,
            at timestamptz NOT NULL DEFAULT now(),
            kind text CHECK (kind IS NULL OR kind IN ('initial', 'rerun')),
            applied boolean NOT NULL DEFAULT false,
            important boolean,
            confidence real,
            category text,
            reason text,
            notification text,
            suspicious boolean,
            upgraded boolean,
            decided_by text,
            model_name text
        )
    """)
    op.execute(
        "CREATE INDEX mail_triage_decisions_item_idx ON mail_triage_decisions (item_id, at DESC)"
    )
    op.execute(r"""
        CREATE TABLE mail_triage_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            item_id bigint REFERENCES mail_triage_items(id) ON DELETE CASCADE,
            profile_id bigint NOT NULL REFERENCES mail_triage_profiles(id) ON DELETE CASCADE,
            at timestamptz NOT NULL DEFAULT now(),
            kind text NOT NULL,
            detail jsonb NOT NULL DEFAULT '{}'
        )
    """)
    op.execute(
        "CREATE INDEX mail_triage_events_item_idx ON mail_triage_events (item_id, at)"
    )
    op.execute(
        "CREATE INDEX mail_triage_events_profile_idx ON mail_triage_events (profile_id, at DESC)"
    )
    op.execute("""
        DO $jobs$
        DECLARE
            kind_check text;
        BEGIN
            SELECT conname INTO kind_check FROM pg_constraint
            WHERE conrelid = 'jobs'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%intention%';
            IF kind_check IS NULL THEN
                SELECT conname INTO kind_check FROM pg_constraint
                WHERE conrelid = 'jobs'::regclass AND contype = 'c'
                  AND pg_get_constraintdef(oid) LIKE '%mail_alert%';
            END IF;
            IF kind_check IS NULL THEN
                RAISE EXCEPTION 'jobs.kind CHECK constraint not found';
            END IF;
            EXECUTE format('ALTER TABLE jobs DROP CONSTRAINT %I', kind_check);
            EXECUTE format(
                'ALTER TABLE jobs ADD CONSTRAINT %I '
                'CHECK (kind IN (%L, %L, %L, %L))',
                kind_check, 'timer', 'reminder', 'intention', 'mail_alert');
        END
        $jobs$
    """)


def downgrade() -> None:
    op.execute("DELETE FROM jobs WHERE kind = 'mail_alert'")
    op.execute("""
        DO $jobs$
        DECLARE
            kind_check text;
        BEGIN
            SELECT conname INTO kind_check FROM pg_constraint
            WHERE conrelid = 'jobs'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%mail_alert%';
            IF kind_check IS NULL THEN
                RETURN;
            END IF;
            EXECUTE format('ALTER TABLE jobs DROP CONSTRAINT %I', kind_check);
            EXECUTE format(
                'ALTER TABLE jobs ADD CONSTRAINT %I '
                'CHECK (kind IN (%L, %L, %L))',
                kind_check, 'timer', 'reminder', 'intention');
        END
        $jobs$
    """)
    op.execute("DROP TABLE mail_triage_events")
    op.execute("DROP TABLE mail_triage_decisions")
    op.execute("DROP TABLE mail_triage_items")
    op.execute("DROP TABLE mail_triage_profiles")
