"""Week Desk: the household's duties, who does them, open questions and what was written.

Calendars, dinners and parcels stay where they are; nothing here copies an event's title.
``week_assignments`` has a row only where a person decided something about one day of a duty.
``despite`` says they took it knowing their calendar was busy. ``week_questions.key`` names the
exact situation that was asked about, so the same one is never asked twice. ``week_actions`` is
one write a person approved. ``week_snapshots`` is what the last look found, to see what changed.
"""

from alembic import op

revision = "0084_week_desk"
down_revision = "0083_house_armed_trigger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE week_duties (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            title text NOT NULL,
            rrule text NOT NULL,
            starts_on date NOT NULL,
            start_time time NOT NULL,
            minutes integer NOT NULL CHECK (minutes BETWEEN 5 AND 720),
            eligible text[] NOT NULL CHECK (cardinality(eligible) > 0),
            usual text REFERENCES people(key) ON DELETE SET NULL,
            enabled boolean NOT NULL DEFAULT true,
            revision integer NOT NULL DEFAULT 1,
            updated_by text NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE week_assignments (
            duty_id bigint NOT NULL REFERENCES week_duties(id) ON DELETE CASCADE,
            day date NOT NULL,
            person_key text REFERENCES people(key) ON DELETE CASCADE,
            skipped boolean NOT NULL DEFAULT false,
            despite boolean NOT NULL DEFAULT false,
            decided_by text NOT NULL,
            decided_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (duty_id, day),
            CHECK (skipped = (person_key IS NULL))
        )
    """)
    op.execute("""
        CREATE TABLE week_questions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            key text NOT NULL UNIQUE,
            kind text NOT NULL CHECK (kind IN ('take', 'cover', 'write')),
            duty_id bigint NOT NULL REFERENCES week_duties(id) ON DELETE CASCADE,
            day date NOT NULL,
            approvers text[] NOT NULL CHECK (cardinality(approvers) > 0),
            fingerprint text NOT NULL,
            unknown text[] NOT NULL DEFAULT '{}',
            answers jsonb NOT NULL DEFAULT '{}',
            status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'void', 'expired')),
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            reminded_at timestamptz,
            closed_at timestamptz
        )
    """)
    op.execute("CREATE INDEX week_questions_open_idx ON week_questions (duty_id, day) WHERE status = 'open'")
    op.execute("""
        CREATE TABLE week_actions (
            id uuid PRIMARY KEY,
            question_id bigint REFERENCES week_questions(id) ON DELETE SET NULL,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('calendar', 'reminder')),
            title text NOT NULL,
            starts_at timestamptz NOT NULL,
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'failed', 'unknown', 'undone')),
            ref jsonb NOT NULL DEFAULT '{}',
            error text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (question_id, kind)
        )
    """)
    op.execute("CREATE INDEX week_actions_person_idx ON week_actions (person_key, created_at DESC)")
    op.execute("""
        CREATE TABLE week_snapshots (
            key text PRIMARY KEY,
            state text NOT NULL,
            at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    for table in ("week_snapshots", "week_actions", "week_questions", "week_assignments", "week_duties"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DELETE FROM settings WHERE key = 'week'")
    op.execute("DELETE FROM person_preferences WHERE key = 'week_desk'")
