"""Let an assistant's character be traits it can rewrite instead of one fixed prompt.

The three tables are one story: `assistant_modes` says which assistants evolve, `assistant_self` holds the
traits they read and change, and `assistant_self_events` remembers every change so one can be undone. The mode
lives on its own because the built-in assistants have no `assistant_profiles` row to hang it on.
"""

from alembic import op

revision = "0033_assistant_self"
down_revision = "0032_rule_expiry"


def upgrade():
    op.execute("""
        CREATE TABLE assistant_modes (
            assistant_id text PRIMARY KEY,
            mode text NOT NULL DEFAULT 'static' CHECK (mode IN ('static', 'evolving')),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE assistant_self (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            assistant_id text NOT NULL,
            section text NOT NULL CHECK (section IN ('identity', 'voice', 'quirk', 'like', 'dislike',
                'opinion', 'habit', 'backstory', 'relationship', 'mood')),
            text text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 300),
            about_person text REFERENCES people(key) ON DELETE CASCADE,
            weight double precision NOT NULL DEFAULT 0.5 CHECK (weight BETWEEN 0 AND 1),
            source text NOT NULL CHECK (source IN ('seed', 'self', 'told', 'reflection', 'admin')),
            source_turn_id bigint REFERENCES turns(id) ON DELETE SET NULL,
            valid_until timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            retired_at timestamptz,
            CHECK ((section = 'relationship') = (about_person IS NOT NULL))
        )
    """)
    # Only the rows still in the self are read every turn, so the index leaves the retired ones out.
    op.execute("CREATE INDEX assistant_self_active_idx ON assistant_self (assistant_id, section) "
               "WHERE retired_at IS NULL")
    op.execute("""
        CREATE TABLE assistant_self_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            assistant_id text NOT NULL,
            trait_id bigint REFERENCES assistant_self(id) ON DELETE SET NULL,
            action text NOT NULL CHECK (action IN ('add', 'edit', 'retire', 'rewrite', 'revert')),
            before jsonb,
            after jsonb,
            actor text NOT NULL,
            reason text,
            turn_id bigint REFERENCES turns(id) ON DELETE SET NULL,
            at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX assistant_self_events_idx ON assistant_self_events (assistant_id, at DESC)")


def downgrade():
    # Reverse order, so every table goes before the one it points at. The indexes go with their tables.
    op.execute("DROP TABLE assistant_self_events")
    op.execute("DROP TABLE assistant_self")
    op.execute("DROP TABLE assistant_modes")
