"""Persist due watch occurrences before advancing their schedules."""

from alembic import op

revision = "0022_watch_queue"
down_revision = "0021_reminder_ack"


def upgrade():
    op.execute("""
        CREATE TABLE watch_queue (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            watch_id bigint NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
            occurrence timestamptz NOT NULL,
            UNIQUE(watch_id, occurrence)
        )
    """)
    op.execute("ALTER TABLE watch_runs ADD COLUMN occurrence timestamptz")
    op.execute("CREATE UNIQUE INDEX watch_run_occurrence_idx ON watch_runs(watch_id, occurrence)")
    op.execute("""
        UPDATE watches w SET state = jsonb_set(w.state, '{package_id}', to_jsonb(p.id))
        FROM packages p
        WHERE p.person_key = w.person_key AND NOT (w.state ? 'package_id')
            AND starts_with(w.instruction, 'Track ' || p.carrier || ' ' || p.number || ' at ')
            AND w.instruction LIKE '% and tell me when its status changes'
    """)


def downgrade():
    op.execute("ALTER TABLE watch_runs DROP COLUMN occurrence")
    op.execute("DROP TABLE watch_queue")
