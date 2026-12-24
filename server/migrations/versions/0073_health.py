"""Health bee (Hale): profiles, routines and their runs, principles, facts, goals and documents.

A health profile names one person's HealthHub connection and coaching preferences; the health
data itself (food log, weight, workouts, chat turns) stays in HealthHub. Routines are the
per-person schedules the worker runs, and each attempt is one routine run row, unique per
``(routine_id, slot)`` so a slot runs at most once. The principles library holds built-in and
custom coaching packs and ``health_person_principles`` is a person's ordered active set; facts,
goals and documents are what the person tells Hale, and knowledge chunks hold the embedded
document text search ranks. The same migration widens the ``person_accounts.kind`` CHECK with
``healthhub`` and ``lifehub_mcp`` and the ``jobs.kind`` CHECK with ``health_message`` so routine
output can be queued as a job.

Downgrade drops the nine tables in reverse order, deletes ``health_message`` jobs, restores the
old ``jobs.kind`` CHECK, and converts ``healthhub``/``lifehub_mcp`` accounts to ``custom``
before restoring the old account kind CHECK.
"""

from alembic import op

revision = "0073_health"
down_revision = "0072_mail_triage"
branch_labels = None
depends_on = None

PREVIOUS_ACCOUNT_KINDS = ("'imap','caldav','carddav','matrix','nextcloud','plex','custom','ntfy',"
                          "'gotify','jellyfin','jellyseerr','syndex','pantrynanny'")
HEALTH_ACCOUNT_KINDS = PREVIOUS_ACCOUNT_KINDS + ",'healthhub','lifehub_mcp'"


def replace_account_kind_check(kinds: str) -> None:
    op.drop_constraint("person_accounts_kind_check", "person_accounts", type_="check")
    op.create_check_constraint("person_accounts_kind_check", "person_accounts", f"kind IN ({kinds})")


def upgrade() -> None:
    replace_account_kind_check(HEALTH_ACCOUNT_KINDS)
    op.execute("""
        DO $jobs$
        DECLARE
            kind_check text;
        BEGIN
            SELECT conname INTO kind_check FROM pg_constraint
            WHERE conrelid = 'jobs'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%mail_alert%';
            IF kind_check IS NULL THEN
                SELECT conname INTO kind_check FROM pg_constraint
                WHERE conrelid = 'jobs'::regclass AND contype = 'c'
                  AND pg_get_constraintdef(oid) LIKE '%intention%';
            END IF;
            IF kind_check IS NULL THEN
                RAISE EXCEPTION 'jobs.kind CHECK constraint not found';
            END IF;
            EXECUTE format('ALTER TABLE jobs DROP CONSTRAINT %I', kind_check);
            EXECUTE format(
                'ALTER TABLE jobs ADD CONSTRAINT %I '
                'CHECK (kind IN (%L, %L, %L, %L, %L))',
                kind_check, 'timer', 'reminder', 'intention', 'mail_alert', 'health_message');
        END
        $jobs$
    """)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(r"""
        CREATE TABLE health_profiles (
            person_key text PRIMARY KEY REFERENCES people(key) ON DELETE CASCADE,
            enabled boolean NOT NULL DEFAULT true,
            healthhub_account_id bigint REFERENCES person_accounts(id) ON DELETE SET NULL,
            lifehub_account_id bigint REFERENCES person_accounts(id) ON DELETE SET NULL,
            healthhub_subject text,
            partner_person_key text REFERENCES people(key) ON DELETE SET NULL,
            matrix_room text CHECK (matrix_room IS NULL OR char_length(matrix_room) <= 255),
            coach_tone text NOT NULL DEFAULT 'balanced'
                CHECK (coach_tone IN ('gentle', 'balanced', 'direct')),
            reply_length text NOT NULL DEFAULT 'normal'
                CHECK (reply_length IN ('short', 'normal', 'detailed')),
            share_with_partner boolean NOT NULL DEFAULT false,
            quiet_start time,
            quiet_end time,
            notes text NOT NULL DEFAULT '' CHECK (char_length(notes) <= 2000),
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE UNIQUE INDEX health_profiles_subject_idx ON health_profiles (healthhub_subject) "
        "WHERE healthhub_subject IS NOT NULL"
    )
    op.execute(r"""
        CREATE TABLE health_routines (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            routine text NOT NULL CHECK (routine IN ('morning', 'evening', 'dinner', 'insights',
                'reminders', 'cycle', 'track_guard', 'weekly', 'sync_garmin', 'sync_pebble',
                'finalise', 'lifehub_insights', 'journal_summary', 'about_reflection',
                'meal_week')),
            enabled boolean NOT NULL DEFAULT true,
            at_time time,
            weekday smallint CHECK (weekday IS NULL OR weekday BETWEEN 0 AND 6),
            config jsonb NOT NULL DEFAULT '{}',
            delivery text NOT NULL DEFAULT 'notify'
                CHECK (delivery IN ('notify', 'inbox', 'silent')),
            last_run_at timestamptz,
            last_ok_at timestamptz,
            last_status text CHECK (last_status IS NULL
                OR last_status IN ('ok', 'skipped', 'failed')),
            last_error text CHECK (last_error IS NULL OR char_length(last_error) <= 500),
            failures integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
            version integer NOT NULL DEFAULT 1,
            UNIQUE (person_key, routine)
        )
    """)
    op.execute(r"""
        CREATE TABLE health_routine_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            routine_id bigint NOT NULL REFERENCES health_routines(id) ON DELETE CASCADE,
            slot text NOT NULL,
            status text NOT NULL CHECK (status IN ('running', 'ok', 'skipped', 'failed')),
            reason text CHECK (reason IS NULL OR char_length(reason) <= 500),
            trace_id bigint,
            message_md text,
            job_id bigint REFERENCES jobs(id) ON DELETE SET NULL,
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            UNIQUE (routine_id, slot)
        )
    """)
    op.execute(
        "CREATE INDEX health_routine_runs_routine_idx "
        "ON health_routine_runs (routine_id, id DESC)"
    )
    op.execute(r"""
        CREATE TABLE health_documents (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text REFERENCES people(key) ON DELETE CASCADE,
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
            mime text NOT NULL CHECK (mime IN ('text/plain', 'text/markdown', 'application/pdf')),
            bytes integer NOT NULL DEFAULT 0 CHECK (bytes >= 0),
            text text NOT NULL DEFAULT '' CHECK (char_length(text) <= 400000),
            visibility text NOT NULL DEFAULT 'private'
                CHECK (visibility IN ('private', 'partner', 'household')),
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'indexed', 'failed')),
            error text,
            chunk_count integer NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
            source text NOT NULL DEFAULT 'upload'
                CHECK (source IN ('upload', 'qdrant_import', 'principle')),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            deleted_at timestamptz
        )
    """)
    op.execute(
        "CREATE INDEX health_documents_person_idx "
        "ON health_documents (person_key, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX health_documents_pending_idx ON health_documents (created_at) "
        "WHERE status = 'pending' AND deleted_at IS NULL"
    )
    op.execute(r"""
        CREATE TABLE health_principles (
            id text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9-]{1,47}$'),
            kind text NOT NULL CHECK (kind IN ('builtin', 'custom')),
            owner_person text REFERENCES people(key) ON DELETE CASCADE,
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 80),
            summary text NOT NULL DEFAULT '' CHECK (char_length(summary) <= 400),
            category text NOT NULL CHECK (category IN ('diet', 'training', 'sleep', 'heart',
                'gut', 'metabolic', 'mindset', 'other')),
            rules jsonb NOT NULL DEFAULT '[]',
            targets jsonb NOT NULL DEFAULT '{}',
            scoring jsonb,
            sources jsonb NOT NULL DEFAULT '[]',
            source_document_id bigint REFERENCES health_documents(id) ON DELETE SET NULL,
            seeded_rev integer,
            rev integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            deleted_at timestamptz
        )
    """)
    op.execute(
        "CREATE INDEX health_principles_owner_idx ON health_principles (owner_person) "
        "WHERE owner_person IS NOT NULL"
    )
    op.execute(r"""
        CREATE TABLE health_person_principles (
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            principle_id text NOT NULL REFERENCES health_principles(id) ON DELETE CASCADE,
            position smallint NOT NULL DEFAULT 0 CHECK (position >= 0),
            strictness text NOT NULL DEFAULT 'firm' CHECK (strictness IN ('guide', 'firm')),
            note text NOT NULL DEFAULT '' CHECK (char_length(note) <= 300),
            PRIMARY KEY (person_key, principle_id)
        )
    """)
    op.execute(r"""
        CREATE TABLE health_facts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('goal', 'condition', 'allergy', 'intolerance',
                'medication', 'supplement', 'injury', 'lab_result', 'clinician_advice',
                'preference', 'note')),
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
            detail text NOT NULL DEFAULT '' CHECK (char_length(detail) <= 2000),
            value_num numeric,
            unit text CHECK (unit IS NULL OR char_length(unit) <= 20),
            observed_on date,
            valid_until date,
            severity text CHECK (severity IS NULL OR severity IN ('low', 'medium', 'high')),
            visibility text NOT NULL DEFAULT 'private'
                CHECK (visibility IN ('private', 'partner')),
            source text NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'hale')),
            confirmed_at timestamptz,
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            deleted_at timestamptz
        )
    """)
    op.execute(
        "CREATE INDEX health_facts_person_idx ON health_facts (person_key, created_at DESC)"
    )
    op.execute(r"""
        CREATE TABLE health_goals (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            metric text NOT NULL CHECK (metric IN ('weight_kg', 'protein_g_avg', 'fiber_g_avg',
                'steps_avg', 'sessions_per_week', 'sleep_score_avg', 'bp_systolic_avg', 'custom')),
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
            start_value numeric,
            target_value numeric,
            start_on date NOT NULL,
            target_on date NOT NULL,
            status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'met', 'dropped')),
            version integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX health_goals_person_idx ON health_goals (person_key)"
    )
    op.execute(r"""
        CREATE TABLE health_knowledge_chunks (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            document_id bigint NOT NULL REFERENCES health_documents(id) ON DELETE CASCADE,
            ord integer NOT NULL CHECK (ord >= 0),
            text text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 2000),
            embedding vector(384),
            tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED
        )
    """)
    op.execute(
        "CREATE INDEX health_knowledge_chunks_document_idx "
        "ON health_knowledge_chunks (document_id, ord)"
    )
    op.execute(
        "CREATE INDEX health_knowledge_chunks_tsv_idx "
        "ON health_knowledge_chunks USING gin (tsv)"
    )
    op.execute(
        "CREATE INDEX health_knowledge_chunks_embedding_idx "
        "ON health_knowledge_chunks USING hnsw (embedding vector_cosine_ops) "
        "WHERE embedding IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE health_knowledge_chunks")
    op.execute("DROP TABLE health_goals")
    op.execute("DROP TABLE health_facts")
    op.execute("DROP TABLE health_person_principles")
    op.execute("DROP TABLE health_principles")
    op.execute("DROP TABLE health_documents")
    op.execute("DROP TABLE health_routine_runs")
    op.execute("DROP TABLE health_routines")
    op.execute("DROP TABLE health_profiles")
    op.execute("DELETE FROM jobs WHERE kind = 'health_message'")
    op.execute("""
        DO $jobs$
        DECLARE
            kind_check text;
        BEGIN
            SELECT conname INTO kind_check FROM pg_constraint
            WHERE conrelid = 'jobs'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%health_message%';
            IF kind_check IS NULL THEN
                RETURN;
            END IF;
            EXECUTE format('ALTER TABLE jobs DROP CONSTRAINT %I', kind_check);
            EXECUTE format(
                'ALTER TABLE jobs ADD CONSTRAINT %I '
                'CHECK (kind IN (%L, %L, %L, %L))',
                kind_check, 'timer', 'reminder', 'intention', 'mail_alert');
        END
        $jobs$
    """)
    # Preserve the connections as ordinary custom accounts on older builds.
    op.execute(
        "UPDATE person_accounts SET kind = 'custom' "
        "WHERE kind IN ('healthhub', 'lifehub_mcp')"
    )
    replace_account_kind_check(PREVIOUS_ACCOUNT_KINDS)
