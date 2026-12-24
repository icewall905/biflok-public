"""Keep a person's own instructions: style, likes, dislikes, dos and don'ts."""

from alembic import op

revision = "0017_person_rules"
down_revision = "0016_speaker_presence"


def upgrade():
    op.execute("""
        CREATE TABLE person_rules (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('style', 'like', 'dislike', 'do', 'dont', 'fact_about_me')),
            text text NOT NULL,
            source text NOT NULL CHECK (source IN ('explicit', 'learned')),
            confidence double precision NOT NULL DEFAULT 1 CHECK (confidence BETWEEN 0 AND 1),
            status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'pending', 'rejected')),
            source_turn_id bigint REFERENCES turns(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX person_rules_lookup_idx ON person_rules (person_key, kind, status)")


def downgrade():
    op.execute("DROP TABLE person_rules")
