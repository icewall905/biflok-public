"""Add teams as data, team runs, and the ``team`` trigger and revision kinds.

Creates ``teams`` (named advisory teams with a protocol, 2-5 member bees each with a
stance and a protocol role, a round limit and a per-team budget) and ``team_runs`` (one
parent run per question asked of a team, optionally linked to a board thread). Adds
``automation_runs.team_run_id`` to link a team's parent run to its ``team_runs`` row and
widens ``automation_runs_trigger_kind_check`` and ``definition_revisions_kind_check`` with
``team`` so team runs and team revision history use the normal Hive machinery.

Downgrade converts ``automation_runs`` rows whose trigger is ``team`` to ``manual`` and
deletes ``definition_revisions`` rows of kind ``team`` (they have no kind in the old
constraint and are dropped deliberately), restores both old constraint value lists, then
drops the ``team_run_id`` column and the ``team_runs`` and ``teams`` tables. Team runs
already referenced by automation runs keep their run rows with the trigger converted.
"""

from alembic import op

revision = "0057_teams"
down_revision = "0056_research"
branch_labels = None
depends_on = None

OLD_TRIGGERS = "'schedule', 'manual', 'chat', 'webhook', 'mention'"
NEW_TRIGGERS = "'schedule', 'manual', 'chat', 'webhook', 'mention', 'team'"
OLD_REVISION_KINDS = "'bee', 'automation', 'prompt', 'pack'"
NEW_REVISION_KINDS = "'bee', 'automation', 'prompt', 'pack', 'team'"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE teams (
            id text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9-]{1,40}$'),
            name text NOT NULL,
            description text NOT NULL DEFAULT '',
            protocol text NOT NULL CHECK (protocol IN (
                'debate', 'red_team', 'parallel_reconcile', 'review_board'
            )),
            members jsonb NOT NULL,
            rounds integer NOT NULL DEFAULT 2 CHECK (rounds BETWEEN 1 AND 4),
            budget jsonb NOT NULL DEFAULT '{"model_calls": 16, "seconds": 600}'::jsonb,
            owner_person text REFERENCES people(key) ON DELETE CASCADE,
            seeded_from text,
            rev integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE team_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            team_id text NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
            team_rev integer NOT NULL,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            question text NOT NULL CHECK (char_length(question) <= 2000),
            status text NOT NULL CHECK (status IN (
                'queued', 'running', 'done', 'partial', 'failed', 'cancelled'
            )),
            round integer NOT NULL DEFAULT 0,
            thread_id bigint REFERENCES board_threads(id) ON DELETE SET NULL,
            answer text,
            dissent text,
            stats jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz
        )
    """)
    op.execute("""
        ALTER TABLE automation_runs ADD COLUMN team_run_id bigint
            REFERENCES team_runs(id) ON DELETE SET NULL
    """)
    op.execute(
        "ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_trigger_kind_check"
    )
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_trigger_kind_check
            CHECK (trigger_kind IN ({NEW_TRIGGERS}))
    """)
    op.execute("""
        ALTER TABLE definition_revisions
            DROP CONSTRAINT IF EXISTS definition_revisions_kind_check
    """)
    op.execute(f"""
        ALTER TABLE definition_revisions ADD CONSTRAINT definition_revisions_kind_check
            CHECK (kind IN ({NEW_REVISION_KINDS}))
    """)


def downgrade() -> None:
    op.execute("UPDATE automation_runs SET trigger_kind = 'manual' WHERE trigger_kind = 'team'")
    op.execute("DELETE FROM definition_revisions WHERE kind = 'team'")
    op.execute(
        "ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_trigger_kind_check"
    )
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_trigger_kind_check
            CHECK (trigger_kind IN ({OLD_TRIGGERS}))
    """)
    op.execute("""
        ALTER TABLE definition_revisions
            DROP CONSTRAINT IF EXISTS definition_revisions_kind_check
    """)
    op.execute(f"""
        ALTER TABLE definition_revisions ADD CONSTRAINT definition_revisions_kind_check
            CHECK (kind IN ({OLD_REVISION_KINDS}))
    """)
    op.execute("ALTER TABLE automation_runs DROP COLUMN IF EXISTS team_run_id")
    op.execute("DROP TABLE team_runs")
    op.execute("DROP TABLE teams")
