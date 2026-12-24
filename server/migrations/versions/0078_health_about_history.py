"""Health about history: every revision of Hale's understanding of a person (HG-04).

``health_about`` keeps one current row per person with a ``rev`` counter;
``health_about_revisions`` appends one row per write (Hale's monthly reflection, the
person's own edit or a Lifebot import) so Activity can show a diff and the person can
revert. A revert appends a new revision that copies an old one and names it in
``reverted_from``. Upgrade backfills one revision per existing ``health_about`` row with
its current text and rev. ``IF NOT EXISTS`` and ``ON CONFLICT DO NOTHING`` keep a second run
harmless; downgrade drops the table.
"""

from alembic import op

revision = "0078_health_about_history"
down_revision = "0077_background_failure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS health_about_revisions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            rev integer NOT NULL CHECK (rev >= 1),
            text text NOT NULL CHECK (char_length(text) <= 3000),
            updated_by text NOT NULL CHECK (updated_by IN ('hale', 'user')),
            reason text CHECK (reason IS NULL OR char_length(reason) <= 500),
            reverted_from integer,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (person_key, rev)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS health_about_revisions_activity_idx "
        "ON health_about_revisions (person_key, created_at DESC, id DESC)"
    )
    op.execute("""
        INSERT INTO health_about_revisions (person_key, rev, text, updated_by, created_at)
        SELECT person_key, rev, text, updated_by, updated_at FROM health_about
        ON CONFLICT (person_key, rev) DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS health_about_revisions_activity_idx")
    op.execute("DROP TABLE IF EXISTS health_about_revisions")
