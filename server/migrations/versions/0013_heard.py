"""Record who Retinue has heard, replace pronouns with gender, and fix imported memory owners."""

from alembic import op

revision = "0013_heard"
down_revision = "0012_people"


def execute_statements(sql: str) -> None:
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def upgrade():
    execute_statements("""
        ALTER TABLE people DROP COLUMN pronouns;
        ALTER TABLE people ADD COLUMN gender text CHECK (gender IN ('female', 'male', 'nonbinary'));
        CREATE TABLE heard_identities (
            kind text NOT NULL CHECK (kind IN ('ha_user', 'speaker_id', 'device')),
            value text NOT NULL,
            label text,
            ha_person text,
            first_seen_at timestamptz NOT NULL DEFAULT now(),
            last_seen_at timestamptz NOT NULL DEFAULT now(),
            turn_count integer NOT NULL DEFAULT 1,
            last_status text,
            last_satellite_id text,
            last_area_id text,
            dismissed boolean NOT NULL DEFAULT false,
            PRIMARY KEY (kind, value)
        );
        INSERT INTO heard_identities (kind, value, label, ha_person, first_seen_at, last_seen_at,
                                      turn_count, last_status, last_satellite_id, last_area_id)
        SELECT DISTINCT ON (kind, value) kind, value, label, ha_person,
            min(created_at) OVER w, max(created_at) OVER w, count(*) OVER w, status, satellite, area
        FROM (
            SELECT t.created_at, c.kind, c.value, c.label, c.ha_person, c.status,
                t.messages::jsonb #>> '{context,satellite_id}' AS satellite,
                t.messages::jsonb #>> '{context,area_id}' AS area
            FROM turns t
            CROSS JOIN LATERAL (VALUES
                ('speaker_id', t.messages::jsonb #>> '{context,speaker,id}',
                    t.messages::jsonb #>> '{context,speaker,name}',
                    t.messages::jsonb #>> '{context,speaker,person}',
                    t.messages::jsonb #>> '{context,speaker,status}'),
                ('ha_user', t.messages::jsonb #>> '{context,user_id}', NULL, NULL, NULL),
                ('device', CASE WHEN t.messages::jsonb #>> '{context,satellite_id}' IS NULL
                    THEN t.messages::jsonb #>> '{context,device_id}' END, NULL, NULL, NULL)
            ) AS c(kind, value, label, ha_person, status)
            WHERE t.messages IS NOT NULL AND t.source IN ('api', 'stream') AND c.value IS NOT NULL
        ) seen
        WINDOW w AS (PARTITION BY kind, value)
        ORDER BY kind, value, created_at DESC;
        UPDATE memories SET scope = 'household' WHERE person = 'ha_instance_global';
        UPDATE memories SET person = substr(person, 8)
            WHERE person ~ '^person:[a-z0-9][a-z0-9_-]{0,63}$';
        UPDATE memory_events SET person = substr(person, 8)
            WHERE person ~ '^person:[a-z0-9][a-z0-9_-]{0,63}$';
        DELETE FROM people p WHERE p.key = 'ha_instance_global'
            AND NOT EXISTS (SELECT 1 FROM person_identities i WHERE i.person_key = p.key)
    """)


def downgrade():
    execute_statements("""
        DROP TABLE heard_identities;
        ALTER TABLE people DROP COLUMN gender;
        ALTER TABLE people ADD COLUMN pronouns text
    """)
