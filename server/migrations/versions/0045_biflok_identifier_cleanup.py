"""Normalize legacy default assistant identifiers without losing records.

Historical identifiers written before the cutover remain valid durable data. This migration
normalizes only the exact old default-assistant alias and its animal-sound override slug onto
canonical Biflok values. Every rewritten row is recorded in a provenance table so a later
rollback can reverse only the rows this migration changed and never remaps new-origin rows.

If distinct old and new records would collide on a key that cannot hold both (assistant_modes
primary key or animal_sound_overrides slug), the migration refuses atomically before changing
any row. Diagnostics name only tables and conflict kinds; no user data or secrets are printed.
"""

from alembic import op

revision = "0045_biflok_identifier_cleanup"
down_revision = "0044_biflok_defaults"
branch_labels = None
depends_on = None

OLD = "retinue"
NEW = "biflok"
PROVENANCE = "biflok_migration_0045_provenance"

# Tables whose identifiers are rewritten. No other table has a unique key involving a rewritten
# column; each row is preserved under the same primary key.
LOCK_TABLES = (
    "assistant_modes", "animal_sound_overrides", "memories", "conversation_turns", "episodes",
    "open_loops", "assistant_self", "assistant_self_events", "colony_missions",
    "person_preferences", "settings",
)


def _lock() -> None:
    op.execute("LOCK TABLE " + ", ".join(LOCK_TABLES) + " IN SHARE ROW EXCLUSIVE MODE")


def _provenance_table() -> None:
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS {PROVENANCE} (
            table_name text NOT NULL,
            row_key text NOT NULL,
            column_name text NOT NULL,
            original_value text NOT NULL,
            normalized_value text NOT NULL,
            row_guard text NOT NULL,
            PRIMARY KEY (table_name, row_key, column_name)
        )
    """)


def _upgrade_preflight() -> None:
    op.execute(f"""
        DO $migration$
        DECLARE
            conflicts text[] := ARRAY[]::text[];
        BEGIN
            IF EXISTS (SELECT 1 FROM assistant_modes WHERE assistant_id = '{OLD}')
               AND EXISTS (SELECT 1 FROM assistant_modes WHERE assistant_id = '{NEW}') THEN
                conflicts := array_append(conflicts, 'assistant_modes primary-key collision');
            END IF;
            IF EXISTS (SELECT 1 FROM animal_sound_overrides WHERE slug = '{OLD}')
               AND EXISTS (SELECT 1 FROM animal_sound_overrides WHERE slug = '{NEW}') THEN
                conflicts := array_append(conflicts, 'animal_sound_overrides slug collision');
            END IF;
            IF array_length(conflicts, 1) IS NOT NULL THEN
                RAISE EXCEPTION 'Migration 0045 conflict: %', array_to_string(conflicts, '; ');
            END IF;
        END
        $migration$
    """)


def _simple_columns() -> tuple[tuple[str, str], ...]:
    return (
        ("memories", "assistant"),
        ("open_loops", "assistant_id"),
        ("assistant_self", "assistant_id"),
        ("assistant_self_events", "assistant_id"),
        ("colony_missions", "persona_id"),
    )


def _record_simple() -> None:
    for table, column in _simple_columns():
        op.execute(f"""
            INSERT INTO {PROVENANCE}
                (table_name, row_key, column_name, original_value, normalized_value, row_guard)
            SELECT '{table}', id::text, '{column}', {column}, '{NEW}',
                md5((to_jsonb(t) - '{column}')::text)
            FROM {table} t WHERE {column} = '{OLD}'
        """)


def _record_thread_tables() -> None:
    for table in ("conversation_turns", "episodes"):
        op.execute(f"""
            INSERT INTO {PROVENANCE}
                (table_name, row_key, column_name, original_value, normalized_value, row_guard)
            SELECT '{table}', id::text, 'assistant_id', assistant_id, '{NEW}',
                md5((to_jsonb(t) - 'assistant_id' - 'thread_key')::text)
            FROM {table} t WHERE assistant_id = '{OLD}'
        """)
        op.execute(f"""
            INSERT INTO {PROVENANCE}
                (table_name, row_key, column_name, original_value, normalized_value, row_guard)
            SELECT '{table}', id::text, 'thread_key', thread_key,
                left(thread_key, length(thread_key) - {len(OLD)}) || '{NEW}',
                md5((to_jsonb(t) - 'assistant_id' - 'thread_key')::text)
            FROM {table} t WHERE right(thread_key, {len(OLD) + 1}) = ':' || '{OLD}'
        """)


def _record_all() -> None:
    _record_simple()
    _record_thread_tables()
    op.execute(f"""
        INSERT INTO {PROVENANCE}
            (table_name, row_key, column_name, original_value, normalized_value, row_guard)
        SELECT 'assistant_modes', to_jsonb('{NEW}'::text)::text, 'assistant_id', assistant_id,
            '{NEW}', md5((to_jsonb(t) - 'assistant_id')::text)
        FROM assistant_modes t WHERE assistant_id = '{OLD}'
    """)
    op.execute(f"""
        INSERT INTO {PROVENANCE}
            (table_name, row_key, column_name, original_value, normalized_value, row_guard)
        SELECT 'animal_sound_overrides', to_jsonb('{NEW}'::text)::text, 'slug', slug,
            '{NEW}', md5((to_jsonb(t) - 'slug')::text)
        FROM animal_sound_overrides t WHERE slug = '{OLD}'
    """)
    op.execute(f"""
        INSERT INTO {PROVENANCE}
            (table_name, row_key, column_name, original_value, normalized_value, row_guard)
        SELECT 'person_preferences', to_jsonb(ARRAY[t.person_key, t.key])::text, 'value',
            t.value #>> '{{}}', '{NEW}', md5((to_jsonb(t) - 'value')::text)
        FROM person_preferences t
        WHERE t.key = 'assistant' AND t.value = to_jsonb('{OLD}'::text)
    """)
    op.execute(f"""
        INSERT INTO {PROVENANCE}
            (table_name, row_key, column_name, original_value, normalized_value, row_guard)
        SELECT 'settings', t.key, 'value', t.value->>'lab_assistant', '{NEW}',
            md5((to_jsonb(t) - 'value')::text)
        FROM settings t
        WHERE t.key = 'conversation' AND t.value->>'lab_assistant' = '{OLD}'
    """)


def _rewrite_forward() -> None:
    op.execute(f"UPDATE assistant_modes SET assistant_id = '{NEW}' WHERE assistant_id = '{OLD}'")
    op.execute(f"UPDATE animal_sound_overrides SET slug = '{NEW}' WHERE slug = '{OLD}'")
    for table, column in _simple_columns():
        op.execute(f"UPDATE {table} SET {column} = '{NEW}' WHERE {column} = '{OLD}'")
    op.execute(f"UPDATE memories SET assistant = '{NEW}' WHERE assistant = '{OLD}'")
    for table in ("conversation_turns", "episodes"):
        op.execute(f"UPDATE {table} SET assistant_id = '{NEW}' WHERE assistant_id = '{OLD}'")
        op.execute(
            f"UPDATE {table} SET thread_key = left(thread_key, length(thread_key) - {len(OLD)}) || '{NEW}' "
            f"WHERE right(thread_key, {len(OLD) + 1}) = ':' || '{OLD}'"
        )
    op.execute(f"UPDATE person_preferences SET value = to_jsonb('{NEW}'::text) "
               f"WHERE key = 'assistant' AND value = to_jsonb('{OLD}'::text)")
    op.execute(f"UPDATE settings SET value = jsonb_set(value, '{{lab_assistant}}', '\"{NEW}\"'::jsonb) "
               f"WHERE key = 'conversation' AND value->>'lab_assistant' = '{OLD}'")


def _downgrade_preflight() -> None:
    # First verify every recorded rewrite still points at the exact normalized row it changed.
    checks = (
        ("memories", "id::text = p.row_key AND t.assistant = p.normalized_value "
                     "AND md5((to_jsonb(t) - 'assistant')::text) = p.row_guard"),
        ("open_loops", "id::text = p.row_key AND t.assistant_id = p.normalized_value "
                       "AND md5((to_jsonb(t) - 'assistant_id')::text) = p.row_guard"),
        ("assistant_self", "id::text = p.row_key AND t.assistant_id = p.normalized_value "
                           "AND md5((to_jsonb(t) - 'assistant_id')::text) = p.row_guard"),
        ("assistant_self_events", "id::text = p.row_key AND t.assistant_id = p.normalized_value "
                                  "AND md5((to_jsonb(t) - 'assistant_id')::text) = p.row_guard"),
        ("colony_missions", "id::text = p.row_key AND t.persona_id = p.normalized_value "
                            "AND md5((to_jsonb(t) - 'persona_id')::text) = p.row_guard"),
        ("assistant_modes", "to_jsonb(t.assistant_id)::text = p.row_key "
                            "AND t.assistant_id = p.normalized_value "
                            "AND md5((to_jsonb(t) - 'assistant_id')::text) = p.row_guard"),
        ("animal_sound_overrides", "to_jsonb(t.slug)::text = p.row_key "
                                   "AND t.slug = p.normalized_value "
                                   "AND md5((to_jsonb(t) - 'slug')::text) = p.row_guard"),
    )
    clauses = []
    for table, condition in checks:
        clauses.append(f"""
            IF EXISTS (
                SELECT 1 FROM {PROVENANCE} p
                WHERE p.table_name = '{table}'
                  AND NOT EXISTS (SELECT 1 FROM {table} t WHERE {condition})
            ) THEN
                conflicts := array_append(conflicts, '{table} provenance mismatch');
            END IF;
        """)
    for table in ("conversation_turns", "episodes"):
        clauses.append(f"""
            IF EXISTS (
                SELECT 1 FROM {PROVENANCE} p
                WHERE p.table_name = '{table}'
                  AND NOT EXISTS (
                      SELECT 1 FROM {table} t
                      WHERE t.id::text = p.row_key
                        AND ((p.column_name = 'assistant_id' AND t.assistant_id = p.normalized_value)
                             OR (p.column_name = 'thread_key' AND t.thread_key = p.normalized_value))
                        AND md5((to_jsonb(t) - 'assistant_id' - 'thread_key')::text) = p.row_guard
                  )
            ) THEN
                conflicts := array_append(conflicts, '{table} provenance mismatch');
            END IF;
        """)
    clauses.append(f"""
        IF EXISTS (
            SELECT 1 FROM {PROVENANCE} p
            WHERE p.table_name = 'person_preferences'
              AND NOT EXISTS (
                  SELECT 1 FROM person_preferences t
                  WHERE to_jsonb(ARRAY[t.person_key, t.key])::text = p.row_key
                    AND t.value = to_jsonb(p.normalized_value::text)
                    AND md5((to_jsonb(t) - 'value')::text) = p.row_guard
              )
        ) THEN
            conflicts := array_append(conflicts, 'person_preferences provenance mismatch');
        END IF;
        IF EXISTS (
            SELECT 1 FROM {PROVENANCE} p
            WHERE p.table_name = 'settings'
              AND NOT EXISTS (
                  SELECT 1 FROM settings t
                  WHERE t.key = p.row_key
                    AND t.value->>'lab_assistant' = p.normalized_value
                    AND md5((to_jsonb(t) - 'value')::text) = p.row_guard
              )
        ) THEN
            conflicts := array_append(conflicts, 'settings provenance mismatch');
        END IF;
        IF EXISTS (
            SELECT 1 FROM {PROVENANCE} p
            WHERE p.table_name = 'assistant_modes'
              AND EXISTS (SELECT 1 FROM assistant_modes old WHERE old.assistant_id = p.original_value)
        ) THEN
            conflicts := array_append(conflicts, 'assistant_modes rollback primary-key collision');
        END IF;
        IF EXISTS (
            SELECT 1 FROM {PROVENANCE} p
            WHERE p.table_name = 'animal_sound_overrides'
              AND EXISTS (SELECT 1 FROM animal_sound_overrides old WHERE old.slug = p.original_value)
        ) THEN
            conflicts := array_append(conflicts, 'animal_sound_overrides rollback slug collision');
        END IF;
    """)
    op.execute(f"""
        DO $migration$
        DECLARE
            conflicts text[] := ARRAY[]::text[];
        BEGIN
            {''.join(clauses)}
            IF array_length(conflicts, 1) IS NOT NULL THEN
                RAISE EXCEPTION 'Migration 0045 rollback conflict: %', array_to_string(conflicts, '; ');
            END IF;
        END
        $migration$
    """)


def _rewrite_back() -> None:
    for table, column in _simple_columns():
        op.execute(f"""
            UPDATE {table} t SET {column} = p.original_value
            FROM {PROVENANCE} p
            WHERE p.table_name = '{table}' AND p.column_name = '{column}'
              AND t.id::text = p.row_key AND t.{column} = p.normalized_value
        """ if column != "assistant" else f"""
            UPDATE memories t SET assistant = p.original_value
            FROM {PROVENANCE} p
            WHERE p.table_name = 'memories' AND p.column_name = 'assistant'
              AND t.id::text = p.row_key AND t.assistant = p.normalized_value
        """)
    for table in ("conversation_turns", "episodes"):
        for column in ("assistant_id", "thread_key"):
            op.execute(f"""
                UPDATE {table} t SET {column} = p.original_value
                FROM {PROVENANCE} p
                WHERE p.table_name = '{table}' AND p.column_name = '{column}'
                  AND t.id::text = p.row_key AND t.{column} = p.normalized_value
            """)
    op.execute(f"""
        UPDATE assistant_modes t SET assistant_id = p.original_value
        FROM {PROVENANCE} p
        WHERE p.table_name = 'assistant_modes' AND p.column_name = 'assistant_id'
          AND to_jsonb(t.assistant_id)::text = p.row_key AND t.assistant_id = p.normalized_value
    """)
    op.execute(f"""
        UPDATE animal_sound_overrides t SET slug = p.original_value
        FROM {PROVENANCE} p
        WHERE p.table_name = 'animal_sound_overrides' AND p.column_name = 'slug'
          AND to_jsonb(t.slug)::text = p.row_key AND t.slug = p.normalized_value
    """)
    op.execute(f"""
        UPDATE person_preferences t SET value = to_jsonb(p.original_value::text)
        FROM {PROVENANCE} p
        WHERE p.table_name = 'person_preferences' AND p.column_name = 'value'
          AND to_jsonb(ARRAY[t.person_key, t.key])::text = p.row_key
          AND t.value = to_jsonb(p.normalized_value::text)
    """)
    op.execute(f"""
        UPDATE settings t SET value = jsonb_set(t.value, '{{lab_assistant}}',
            to_jsonb(p.original_value::text))
        FROM {PROVENANCE} p
        WHERE p.table_name = 'settings' AND p.column_name = 'value'
          AND t.key = p.row_key AND t.value->>'lab_assistant' = p.normalized_value
    """)


def upgrade() -> None:
    _lock()
    _upgrade_preflight()
    _provenance_table()
    _record_all()
    _rewrite_forward()


def downgrade() -> None:
    _lock()
    op.execute(f"LOCK TABLE {PROVENANCE} IN SHARE ROW EXCLUSIVE MODE")
    _downgrade_preflight()
    _rewrite_back()
    op.execute(f"DROP TABLE {PROVENANCE}")
