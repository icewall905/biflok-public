"""Add the person registry and learning metadata."""

from alembic import op

revision = "0012_people"
down_revision = "0011_account_invites"


def execute_statements(sql: str) -> None:
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def upgrade():
    execute_statements("""
        CREATE TABLE people (
            key text PRIMARY KEY CHECK (key ~ '^[a-z0-9][a-z0-9_-]{0,63}$' AND key <> 'household'),
            display_name text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('adult', 'child', 'guest')),
            birthday date,
            language text,
            timezone text NOT NULL DEFAULT 'UTC',
            pronouns text,
            enabled boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE person_identities (
            person_key text NOT NULL REFERENCES people ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('ha_user','ha_person','speaker_id','device','matrix','console_user')),
            value text NOT NULL,
            trust text NOT NULL CHECK (trust IN ('verified','recognized','default')),
            PRIMARY KEY (kind, value)
        );
        CREATE INDEX person_identities_person_idx ON person_identities (person_key);
        CREATE TABLE person_channels (
            person_key text NOT NULL REFERENCES people ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('ha_notify','matrix','speaker_area')),
            target text NOT NULL,
            priority integer NOT NULL,
            quiet_hours jsonb,
            enabled boolean NOT NULL DEFAULT true,
            PRIMARY KEY (person_key, kind, target)
        );
        CREATE TABLE person_permissions (
            person_key text PRIMARY KEY REFERENCES people ON DELETE CASCADE,
            rules jsonb NOT NULL
        );
        CREATE TABLE person_preferences (
            person_key text NOT NULL REFERENCES people ON DELETE CASCADE,
            key text NOT NULL,
            value jsonb NOT NULL,
            source text NOT NULL CHECK (source IN ('explicit','learned')),
            confidence double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
            source_turn_id uuid,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (person_key, key)
        );
        ALTER TABLE memories
            ADD COLUMN scope text NOT NULL DEFAULT 'person' CHECK (scope IN ('person','household')),
            ADD COLUMN status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','pending','rejected','forgotten')),
            ADD COLUMN confidence double precision NOT NULL DEFAULT 1 CHECK (confidence BETWEEN 0 AND 1),
            ADD COLUMN source text NOT NULL DEFAULT 'explicit' CHECK (source IN ('explicit','learned','imported','curated')),
            ADD COLUMN source_turn_id uuid,
            ADD COLUMN sensitivity text NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal','private')),
            ADD COLUMN last_used_at timestamptz,
            ADD COLUMN use_count integer NOT NULL DEFAULT 0,
            ADD COLUMN expires_at timestamptz;
        UPDATE memories SET status = 'forgotten' WHERE deleted_at IS NOT NULL;
        UPDATE memories SET source_turn_id = source_turn WHERE source_turn IS NOT NULL;
        UPDATE memories SET source = 'imported' WHERE id IN (
            SELECT memory_id FROM memory_events WHERE detail->>'source' = 'mycroft'
        );
        CREATE INDEX memories_content_search_idx ON memories USING gin (to_tsvector('english', content))
            WHERE deleted_at IS NULL AND status = 'active';
        CREATE INDEX turns_turn_id_idx ON turns (turn_id);
        CREATE TABLE memory_learning_queue (
            turn_id uuid PRIMARY KEY,
            person_key text REFERENCES people ON DELETE CASCADE,
            trust text NOT NULL CHECK (trust IN ('verified','recognized','probable','household','unknown')),
            utterance text NOT NULL CHECK (length(utterance) BETWEEN 1 AND 8192),
            created_at timestamptz NOT NULL DEFAULT now(),
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            attempts integer NOT NULL DEFAULT 0
        );
        CREATE INDEX memory_learning_due_idx ON memory_learning_queue (next_attempt_at);
        ALTER TABLE jobs ADD COLUMN person_key text REFERENCES people ON DELETE SET NULL;
        CREATE INDEX jobs_person_idx ON jobs (person_key, due_at);
    """)


def downgrade():
    execute_statements("""
        DROP TABLE memory_learning_queue;
        DROP INDEX turns_turn_id_idx;
        DROP INDEX memories_content_search_idx;
        ALTER TABLE jobs DROP COLUMN person_key;
        ALTER TABLE memories DROP COLUMN scope, DROP COLUMN status, DROP COLUMN confidence,
            DROP COLUMN source, DROP COLUMN source_turn_id, DROP COLUMN sensitivity,
            DROP COLUMN last_used_at, DROP COLUMN use_count, DROP COLUMN expires_at;
        DROP TABLE person_preferences, person_permissions, person_channels, person_identities, people;
    """)
