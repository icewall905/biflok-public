"""Add pet profiles and their self revisions for W2-51.

``pet_profiles`` keeps one pet's species, owner, kick-off ``seed`` and evolving ``self``
personality (with cadence, quiet hours and frozen flag); ``pet_self_revisions`` records
every change to ``self`` with its author and change list. Downgrade drops the revisions
table before the profiles table.
"""

from alembic import op

revision = "0058_pets"
down_revision = "0057_teams"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE pet_profiles (
            bee_id text PRIMARY KEY REFERENCES bees(id) ON DELETE CASCADE,
            species text NOT NULL CHECK (species IN ('bumblebee','honeybee','carpenter_bee','mason_bee','queen')),
            owner_person text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            seed jsonb NOT NULL,
            self jsonb NOT NULL,
            self_rev integer NOT NULL DEFAULT 1,
            frozen boolean NOT NULL DEFAULT false,
            cadence jsonb NOT NULL DEFAULT '{"per": "day", "turns": 1}',
            quiet_hours jsonb,
            turns_today integer NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE pet_self_revisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            bee_id text NOT NULL REFERENCES bees(id) ON DELETE CASCADE,
            rev integer NOT NULL,
            self jsonb NOT NULL,
            changes jsonb NOT NULL,
            author text NOT NULL CHECK (author IN ('seed','pet','owner','reset')),
            run_id bigint REFERENCES automation_runs(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (bee_id, rev)
        )
    """)
    op.execute(
        "CREATE INDEX pet_self_revisions_bee_idx ON pet_self_revisions (bee_id, rev DESC)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS pet_self_revisions_bee_idx")
    op.execute("DROP TABLE pet_self_revisions")
    op.execute("DROP TABLE pet_profiles")
