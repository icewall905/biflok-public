"""Health journal: journal entries, accomplishments and Hale's understanding of the person.

``health_journal`` holds one dated wellbeing entry per row: the entry text (up to 4000
characters), the positives, negatives and symptoms lists (text arrays default to empty),
optional mood and energy ratings (1-5), and private/partner visibility defaulting to private.
``health_accomplishments`` records the wins worth remembering (text up to 300 characters on
the day they happened). ``health_about`` is Hale's private understanding of one person, one
row per person: text up to 3000 characters, a revision number starting at 1, who last wrote
it (Hale through the monthly reflection or the person), and when. Every row belongs to a
person and cascades away with them.

The tables are created with ``IF NOT EXISTS`` and indexes likewise so applying the step twice
is harmless; downgrade drops the indexes and then the tables in reverse order with
``IF EXISTS``.
"""

from alembic import op

revision = "0076_health_journal"
down_revision = "0075_mail_cache"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS health_journal (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            entry_on date NOT NULL,
            entry text NOT NULL CHECK (char_length(entry) BETWEEN 1 AND 4000),
            positives text[] NOT NULL DEFAULT '{}',
            negatives text[] NOT NULL DEFAULT '{}',
            symptoms text[] NOT NULL DEFAULT '{}',
            mood smallint CHECK (mood IS NULL OR mood BETWEEN 1 AND 5),
            energy smallint CHECK (energy IS NULL OR energy BETWEEN 1 AND 5),
            visibility text NOT NULL DEFAULT 'private'
                CHECK (visibility IN ('private', 'partner')),
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS health_journal_person_idx "
        "ON health_journal (person_key, entry_on DESC, id DESC)"
    )
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS health_accomplishments (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            text text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 300),
            achieved_on date NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS health_accomplishments_person_idx "
        "ON health_accomplishments (person_key, achieved_on DESC, id DESC)"
    )
    op.execute(r"""
        CREATE TABLE IF NOT EXISTS health_about (
            person_key text PRIMARY KEY REFERENCES people(key) ON DELETE CASCADE,
            text text NOT NULL DEFAULT '' CHECK (char_length(text) <= 3000),
            rev integer NOT NULL DEFAULT 1 CHECK (rev >= 1),
            updated_by text NOT NULL CHECK (updated_by IN ('hale', 'user')),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS health_about")
    op.execute("DROP INDEX IF EXISTS health_accomplishments_person_idx")
    op.execute("DROP TABLE IF EXISTS health_accomplishments")
    op.execute("DROP INDEX IF EXISTS health_journal_person_idx")
    op.execute("DROP TABLE IF EXISTS health_journal")
