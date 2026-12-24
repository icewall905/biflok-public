"""House events: what Home Assistant reported, the rules it can start and the routines found in it.

``house_events`` is one accepted state change. ``session`` names one start of the integration, so
its sequence numbers may begin again after a Home Assistant restart. ``house_gaps`` says when the
integration had to drop events, so nothing is concluded from the silence, and
``house_batches`` the last batch stored from each bridge. ``house_state`` is the
latest state of each entity; ``known_state`` skips ``unavailable`` and ``unknown``.
``house_trigger_state`` holds what one automation's ``ha_state`` trigger is waiting for.
``live_trigger`` is the trigger an administrator switched on: once the automation's trigger differs
from it, the rule is back to only recording what it would have done. ``house_messages`` is every firing and what became of it, written in
the transaction that consumed the event, so a restart neither loses nor repeats one.
"""

from alembic import op

revision = "0082_house_events"
down_revision = "0081_bee_matrix"
branch_labels = None
depends_on = None

OLD_TRIGGERS = "'schedule', 'manual', 'chat', 'webhook', 'mention', 'team'"
NEW_TRIGGERS = OLD_TRIGGERS + ", 'ha_state'"


def trigger_check(kinds: str) -> None:
    op.execute("ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_trigger_kind_check")
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_trigger_kind_check
            CHECK (trigger_kind IN ({kinds}))
    """)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE house_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            bridge_id text NOT NULL,
            session text NOT NULL,
            seq bigint NOT NULL,
            idx smallint NOT NULL,
            entity_id text NOT NULL,
            old_state text NOT NULL,
            new_state text NOT NULL,
            at timestamptz NOT NULL,
            cause text NOT NULL CHECK (cause IN ('user', 'automation', 'device')),
            area_id text,
            handled boolean NOT NULL DEFAULT false,
            received_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (bridge_id, session, seq, idx)
        )
    """)
    op.execute("CREATE INDEX house_events_at_idx ON house_events (at DESC)")
    op.execute("CREATE INDEX house_events_entity_idx ON house_events (entity_id, at DESC)")
    op.execute("CREATE INDEX house_events_waiting_idx ON house_events (id) WHERE NOT handled")
    op.execute("""
        CREATE TABLE house_batches (
            bridge_id text PRIMARY KEY,
            session text NOT NULL,
            seq bigint NOT NULL,
            at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE house_gaps (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            bridge_id text NOT NULL,
            dropped integer NOT NULL CHECK (dropped > 0),
            at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE house_state (
            entity_id text PRIMARY KEY,
            state text NOT NULL,
            known_state text,
            since timestamptz NOT NULL,
            at timestamptz NOT NULL,
            area_id text
        )
    """)
    op.execute("""
        CREATE TABLE house_trigger_state (
            automation_id bigint PRIMARY KEY REFERENCES automations(id) ON DELETE CASCADE,
            live_trigger jsonb,
            armed_at timestamptz,
            due_at timestamptz,
            last_fired_at timestamptz,
            updated_by text,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE house_messages (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            automation_id bigint NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            entity_id text NOT NULL,
            state text NOT NULL,
            held_seconds integer NOT NULL DEFAULT 0,
            message text,
            outcome text NOT NULL DEFAULT 'pending'
                CHECK (outcome IN ('pending', 'shadow', 'sent', 'run', 'merged', 'limited')),
            helpful boolean,
            fired_at timestamptz NOT NULL,
            settled_at timestamptz
        )
    """)
    op.execute("CREATE INDEX house_messages_person_idx ON house_messages (person_key, fired_at DESC)")
    op.execute("CREATE INDEX house_messages_automation_idx ON house_messages (automation_id, id DESC)")
    op.execute("CREATE INDEX house_messages_pending_idx ON house_messages (id) WHERE outcome = 'pending'")
    op.execute("""
        CREATE TABLE house_patterns (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            signature text NOT NULL UNIQUE,
            kind text NOT NULL CHECK (kind IN ('time', 'sequence')),
            detail jsonb NOT NULL,
            sentence text NOT NULL,
            hits integer NOT NULL,
            chances integer NOT NULL,
            answer text CHECK (answer IN ('agree', 'not_now', 'never')),
            answered_by text,
            answered_at timestamptz,
            first_seen timestamptz NOT NULL DEFAULT now(),
            last_seen timestamptz NOT NULL DEFAULT now()
        )
    """)
    # The type was reserved before and could be saved with any fields; it never ran.
    op.execute("""
        UPDATE automations SET trigger = '{"type": "manual"}'::jsonb, status = 'paused'
        WHERE trigger->>'type' = 'ha_state'
    """)
    trigger_check(NEW_TRIGGERS)


def downgrade() -> None:
    op.execute("UPDATE automation_runs SET trigger_kind = 'manual' WHERE trigger_kind = 'ha_state'")
    trigger_check(OLD_TRIGGERS)
    # The older schema refuses to load this trigger's fields, so its automations go back to manual.
    op.execute("""
        UPDATE automations SET trigger = '{"type": "manual"}'::jsonb, status = 'paused'
        WHERE trigger->>'type' = 'ha_state'
    """)
    for table in ("house_patterns", "house_messages", "house_trigger_state", "house_state", "house_gaps",
                  "house_batches", "house_events"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DELETE FROM settings WHERE key = 'house'")
