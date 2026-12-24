"""Keep a person's standing tasks and the record of each run of one."""

from alembic import op

revision = "0018_watches"
down_revision = "0017_person_rules"


def upgrade():
    op.execute("""
        CREATE TABLE watches (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            title text NOT NULL,
            instruction text NOT NULL,
            schedule_id bigint REFERENCES schedules(id) ON DELETE SET NULL,
            tools text[] NOT NULL DEFAULT '{}',
            condition text NOT NULL DEFAULT 'change' CHECK (condition IN ('change','match','always')),
            match_hint text,
            state jsonb NOT NULL DEFAULT '{}',
            last_run_at timestamptz,
            last_result text,
            status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','done','failed')),
            expires_at timestamptz,
            max_runs integer,
            runs integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE watch_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            watch_id bigint NOT NULL REFERENCES watches ON DELETE CASCADE,
            started_at timestamptz NOT NULL DEFAULT now(),
            duration_ms double precision,
            outcome text NOT NULL CHECK (outcome IN ('success','failed','budget_exceeded','skipped')),
            summary text,
            changed boolean NOT NULL DEFAULT false,
            trace_turn_id bigint REFERENCES turns(id) ON DELETE SET NULL
        )
    """)
    op.execute("CREATE INDEX watches_person_idx ON watches (person_key, status)")
    op.execute("CREATE INDEX watches_schedule_idx ON watches (schedule_id)")
    op.execute("CREATE INDEX watch_runs_watch_idx ON watch_runs (watch_id, id DESC)")


def downgrade():
    op.execute("DROP TABLE watch_runs")
    op.execute("DROP TABLE watches")
