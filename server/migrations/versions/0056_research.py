"""Add durable deep-research reports and their cited source notes for W2-31.

``research_reports`` holds one durable report job per question and person, with its
state-machine status, persisted plan, final body and stats. ``research_sources`` keeps
each cited source's verbatim notes keyed by citation number and URL. Downgrade drops
the source rows first and then the reports.
"""

from alembic import op

revision = "0056_research"
down_revision = "0055_bee_life"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE research_reports (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            question text NOT NULL CHECK (char_length(question) <= 1000),
            depth text NOT NULL CHECK (depth IN ('quick','normal','deep')),
            status text NOT NULL CHECK (status IN ('queued','planning','gathering',
                'writing','verifying','done','partial','failed','cancelled')),
            plan jsonb,
            body text,
            summary text,
            stats jsonb NOT NULL DEFAULT '{}',
            error text,
            bee_id text REFERENCES bees(id),
            run_id bigint REFERENCES automation_runs(id) ON DELETE SET NULL,
            team_run_id bigint,
            lease_until timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE research_sources (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            report_id bigint NOT NULL REFERENCES research_reports(id) ON DELETE CASCADE,
            n integer NOT NULL,
            url text NOT NULL,
            title text,
            fetched_at timestamptz NOT NULL,
            notes jsonb NOT NULL,
            UNIQUE (report_id, n),
            UNIQUE (report_id, url)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE research_sources")
    op.execute("DROP TABLE research_reports")
