"""Add the core Hive definition tables: bees, definition_revisions and prompt_overrides.

This revision is strictly additive and seeds no rows: the brand bees arrive later in UP-31
through the idempotent ``seed_bees()``, and prompt overrides stay empty until a prompt key is
overridden. ``bees`` stores each agent's editable definition: a slug id, role, display
mascot and accent tokens, prompt capped at the same 12 000 characters as
``assistants.PROMPT_LENGTH``, model role, tool grants and budget. ``bees.owner_person`` is
nullable (NULL means a household bee) and becomes NULL when its owner is erased, so a
household bee is not deleted with a person.

``definition_revisions`` is the append-only history behind the Changes feed: every write to a
bee, automation or prompt records the full definition body with its revision number, author,
channel, optional turn and reason (required unless the author is a person). The revision
number is unique per ``(kind, ref)``. ``turn_id`` links to ``turns.id`` and clears if the
trace is pruned, matching ``watch_runs.trace_turn_id``.

``prompt_overrides`` holds an edited prompt body keyed by the code-registry key. Resetting an
override deletes its row and records a ``delete`` revision in ``definition_revisions``.

The downgrade drops the three tables; there are no rows from this revision to preserve.
"""

from alembic import op

revision = "0046_hive_core"
down_revision = "0045_biflok_identifier_cleanup"
branch_labels = None
depends_on = None

TABLES = ("bees", "definition_revisions", "prompt_overrides")

ROLE_VALUES = (
    "'coordinator', 'worker', 'scout', 'archivist', 'sentinel', 'planner', 'verifier', "
    "'speaker', 'custom'"
)
MASCOT_VALUES = (
    "'coordinator', 'worker', 'scout', 'archivist', 'sentinel', 'planner', 'verifier', "
    "'speaker', 'bee'"
)
ACCENT_VALUES = "'honey', 'bronze', 'teal', 'hive', 'cream'"
COLONY_ROLE_VALUES = "'scout', 'worker', 'archivist', 'sentinel', 'verifier'"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE bees (
            id text NOT NULL,
            name text NOT NULL,
            role text NOT NULL,
            mascot text NOT NULL DEFAULT 'bee',
            accent text NOT NULL DEFAULT 'honey',
            description text NOT NULL,
            skills text[] NOT NULL DEFAULT '{{}}',
            prompt text NOT NULL DEFAULT '',
            model_role text NOT NULL DEFAULT 'primary',
            tool_grants text[] NOT NULL DEFAULT '{{}}',
            budget jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            colony_role text,
            owner_person text,
            enabled boolean NOT NULL DEFAULT true,
            seeded_from text,
            rev integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT bees_pkey PRIMARY KEY (id),
            CONSTRAINT bees_id_check CHECK (id ~ '^[a-z][a-z0-9-]{{1,39}}$'),
            CONSTRAINT bees_name_check CHECK (char_length(name) BETWEEN 1 AND 120),
            CONSTRAINT bees_role_check CHECK (role IN ({ROLE_VALUES})),
            CONSTRAINT bees_mascot_check CHECK (mascot IN ({MASCOT_VALUES})),
            CONSTRAINT bees_accent_check CHECK (accent IN ({ACCENT_VALUES})),
            CONSTRAINT bees_description_check
                CHECK (char_length(description) BETWEEN 1 AND 500),
            CONSTRAINT bees_skills_check CHECK (cardinality(skills) <= 3),
            CONSTRAINT bees_prompt_check CHECK (char_length(prompt) <= 12000),
            CONSTRAINT bees_model_role_check CHECK (char_length(model_role) BETWEEN 1 AND 64),
            CONSTRAINT bees_budget_check CHECK (
                jsonb_typeof(budget) = 'object'
                AND CASE WHEN NOT (budget ? 'max_seconds') THEN true
                    WHEN jsonb_typeof(budget -> 'max_seconds') <> 'number' THEN false
                    ELSE (budget ->> 'max_seconds')::numeric BETWEEN 5 AND 300
                        AND (budget ->> 'max_seconds')::numeric
                            = trunc((budget ->> 'max_seconds')::numeric)
                    END
                AND CASE WHEN NOT (budget ? 'max_output_tokens') THEN true
                    WHEN jsonb_typeof(budget -> 'max_output_tokens') <> 'number' THEN false
                    ELSE (budget ->> 'max_output_tokens')::numeric BETWEEN 128 AND 32768
                        AND (budget ->> 'max_output_tokens')::numeric
                            = trunc((budget ->> 'max_output_tokens')::numeric)
                    END
                AND CASE WHEN NOT (budget ? 'max_tool_calls') THEN true
                    WHEN jsonb_typeof(budget -> 'max_tool_calls') <> 'number' THEN false
                    ELSE (budget ->> 'max_tool_calls')::numeric BETWEEN 0 AND 32
                        AND (budget ->> 'max_tool_calls')::numeric
                            = trunc((budget ->> 'max_tool_calls')::numeric)
                    END
            ),
            CONSTRAINT bees_colony_role_check
                CHECK (colony_role IS NULL OR colony_role IN ({COLONY_ROLE_VALUES})),
            CONSTRAINT bees_owner_person_fkey FOREIGN KEY (owner_person)
                REFERENCES people(key) ON DELETE SET NULL,
            CONSTRAINT bees_seeded_from_check
                CHECK (seeded_from IS NULL OR char_length(seeded_from) BETWEEN 1 AND 64),
            CONSTRAINT bees_rev_check CHECK (rev > 0)
        )
    """)
    op.execute("CREATE INDEX bees_owner_idx ON bees (owner_person) WHERE owner_person IS NOT NULL")

    op.execute("""
        CREATE TABLE definition_revisions (
            id bigint GENERATED ALWAYS AS IDENTITY,
            kind text NOT NULL,
            ref text NOT NULL,
            rev integer NOT NULL,
            body jsonb NOT NULL,
            op text NOT NULL,
            author_kind text NOT NULL,
            author_ref text NOT NULL,
            via text NOT NULL,
            reason text,
            turn_id bigint,
            reverted_from integer,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT definition_revisions_pkey PRIMARY KEY (id),
            CONSTRAINT definition_revisions_kind_ref_rev_key UNIQUE (kind, ref, rev),
            CONSTRAINT definition_revisions_kind_check
                CHECK (kind IN ('bee', 'automation', 'prompt')),
            CONSTRAINT definition_revisions_ref_check
                CHECK (char_length(ref) BETWEEN 1 AND 128),
            CONSTRAINT definition_revisions_rev_check CHECK (rev > 0),
            CONSTRAINT definition_revisions_body_check
                CHECK (jsonb_typeof(body) = 'object'),
            CONSTRAINT definition_revisions_op_check
                CHECK (op IN ('create', 'update', 'pause', 'resume', 'delete', 'revert', 'seed')),
            CONSTRAINT definition_revisions_author_kind_check
                CHECK (author_kind IN ('person', 'bee', 'run', 'token', 'system')),
            CONSTRAINT definition_revisions_author_ref_check
                CHECK (char_length(author_ref) BETWEEN 1 AND 128),
            CONSTRAINT definition_revisions_via_check
                CHECK (via IN ('console', 'chat', 'voice', 'mcp', 'migration')),
            CONSTRAINT definition_revisions_reason_check CHECK (
                (reason IS NULL OR char_length(btrim(reason)) BETWEEN 1 AND 1000)
                AND (author_kind = 'person'
                    OR (reason IS NOT NULL AND char_length(btrim(reason)) >= 1))
            ),
            CONSTRAINT definition_revisions_turn_fkey FOREIGN KEY (turn_id)
                REFERENCES turns(id) ON DELETE SET NULL,
            CONSTRAINT definition_revisions_reverted_from_check
                CHECK (reverted_from IS NULL OR reverted_from > 0)
        )
    """)
    op.execute("CREATE INDEX definition_revisions_ref_idx "
               "ON definition_revisions (kind, ref, rev DESC)")
    op.execute("CREATE INDEX definition_revisions_created_idx "
               "ON definition_revisions (created_at DESC, id DESC)")
    op.execute("CREATE INDEX definition_revisions_turn_idx "
               "ON definition_revisions (turn_id) WHERE turn_id IS NOT NULL")

    op.execute("""
        CREATE TABLE prompt_overrides (
            key text NOT NULL,
            body text NOT NULL,
            rev integer NOT NULL DEFAULT 1,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT prompt_overrides_pkey PRIMARY KEY (key),
            CONSTRAINT prompt_overrides_key_check CHECK (char_length(key) BETWEEN 1 AND 128),
            CONSTRAINT prompt_overrides_rev_check CHECK (rev > 0)
        )
    """)


def downgrade() -> None:
    # No table in this revision references another, and the downgrade only removes them.
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
