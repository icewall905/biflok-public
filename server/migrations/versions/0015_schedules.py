"""Store a person's recurring reminders and standing schedules."""

from alembic import op

revision = "0015_schedules"
down_revision = "0014_turn_followups"


def upgrade():
    op.execute("""
        CREATE TABLE schedules (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('reminder','calendar_alarm','watch','digest','routine')),
            title text NOT NULL,
            message text NOT NULL,
            rrule text,
            dtstart timestamptz NOT NULL,
            timezone text NOT NULL,
            next_run_at timestamptz NOT NULL,
            until timestamptz,
            channel text,
            area_id text,
            enabled boolean NOT NULL DEFAULT true,
            paused_until timestamptz,
            created_by text NOT NULL CHECK (created_by IN ('voice','console','agent')),
            source_turn_id bigint REFERENCES turns(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX schedules_due_idx ON schedules (next_run_at) WHERE enabled")
    op.execute("CREATE INDEX schedules_person_idx ON schedules (person_key, id DESC)")
    op.execute("ALTER TABLE jobs ADD COLUMN schedule_id bigint REFERENCES schedules(id) ON DELETE SET NULL")
    op.execute("ALTER TABLE jobs ADD COLUMN notify_channel text")


def downgrade():
    op.execute("ALTER TABLE jobs DROP COLUMN notify_channel, DROP COLUMN schedule_id")
    op.execute("DROP TABLE schedules")
