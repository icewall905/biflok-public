"""Add Hive automations, runs, step traces and backfill legacy watches.

The legacy ``watches`` and ``watch_runs`` tables stay in place (frozen read-only once the
surfaces are rewired). Every watch is copied into an automation with ``legacy_watch_id``
set, its linked schedule becomes an ``automation`` schedule, its runs become
``automation_runs`` and one seed revision is recorded. The downgrade removes only the
rows and tables this migration created and restores the schedule kinds.
"""

from alembic import op

revision = "0047_hive_automations"
down_revision = "0046_hive_core"
branch_labels = None
depends_on = None

MINIMAL_BEES = """
    INSERT INTO bees (id, name, role, mascot, accent, description, skills, prompt,
                      model_role, tool_grants, budget, enabled, seeded_from, rev)
    VALUES
        ('worker', 'Worker', 'worker', 'worker', 'honey',
         'General household helper.', ARRAY['General', 'Drafting', 'Summary']::text[],
         '', 'primary', ARRAY[]::text[], '{}'::jsonb, true, NULL, 1),
        ('scout', 'Scout', 'scout', 'scout', 'teal',
         'Researches the web for new things.', ARRAY['Research', 'Search', 'Sources']::text[],
         '', 'primary', ARRAY['web_search', 'web.fetch']::text[], '{}'::jsonb, true, NULL, 1),
        ('sentinel', 'Sentinel', 'sentinel', 'sentinel', 'bronze',
         'Watches mail, parcels and the house.', ARRAY['Watch', 'Mail', 'Parcels']::text[],
         '', 'primary', ARRAY['mail.search', 'mail.read']::text[], '{}'::jsonb, true, NULL, 1)
    ON CONFLICT (id) DO NOTHING
"""


def upgrade() -> None:
    op.execute(MINIMAL_BEES)
    op.execute("""
        CREATE TABLE automations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            slug text NOT NULL CHECK (char_length(slug) BETWEEN 1 AND 64),
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
            kind text NOT NULL DEFAULT 'custom'
                CHECK (kind IN ('watch', 'digest', 'routine', 'research', 'custom')),
            bee_id text NOT NULL DEFAULT 'worker' REFERENCES bees(id),
            instruction text NOT NULL CHECK (char_length(instruction) BETWEEN 1 AND 8000),
            tools text[] NOT NULL DEFAULT '{}',
            trigger jsonb NOT NULL,
            schedule_id bigint REFERENCES schedules(id) ON DELETE SET NULL,
            condition text NOT NULL DEFAULT 'change'
                CHECK (condition IN ('change', 'match', 'always')),
            match_hint text,
            delivery jsonb NOT NULL DEFAULT
                '{"mode": "notify", "channels": null, "quiet_hours": true}'::jsonb,
            budget jsonb,
            state jsonb NOT NULL DEFAULT '{}'::jsonb,
            status text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'done', 'failed', 'needs_you')),
            expires_at timestamptz,
            max_runs integer CHECK (max_runs IS NULL OR max_runs > 0),
            runs integer NOT NULL DEFAULT 0 CHECK (runs >= 0),
            last_run_at timestamptz,
            last_result text,
            legacy_watch_id bigint UNIQUE REFERENCES watches(id) ON DELETE SET NULL,
            created_by_run bigint,
            consecutive_failures integer NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
            rev integer NOT NULL DEFAULT 1 CHECK (rev > 0),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (person_key, slug)
        )
    """)
    op.execute("CREATE INDEX automations_person_idx ON automations (person_key, status)")
    op.execute("CREATE INDEX automations_schedule_idx ON automations (schedule_id)")
    op.execute("CREATE INDEX automations_bee_idx ON automations (bee_id)")

    op.execute("""
        CREATE TABLE automation_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            automation_id bigint NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
            automation_rev integer NOT NULL CHECK (automation_rev > 0),
            bee_id text NOT NULL,
            bee_rev integer NOT NULL CHECK (bee_rev > 0),
            trigger_kind text NOT NULL
                CHECK (trigger_kind IN ('schedule', 'manual', 'chat', 'webhook')),
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            duration_ms double precision,
            outcome text NOT NULL
                CHECK (outcome IN ('success', 'failed', 'budget_exceeded', 'skipped', 'cancelled')),
            changed boolean NOT NULL DEFAULT false,
            summary text,
            delivered boolean NOT NULL DEFAULT false,
            tokens_in integer NOT NULL DEFAULT 0,
            tokens_out integer NOT NULL DEFAULT 0,
            tool_calls integer NOT NULL DEFAULT 0,
            error text,
            trace_turn_id bigint REFERENCES turns(id) ON DELETE SET NULL
        )
    """)
    op.execute("CREATE INDEX automation_runs_automation_idx ON automation_runs (automation_id, id DESC)")
    op.execute("CREATE INDEX automation_runs_started_idx ON automation_runs (started_at DESC)")

    op.execute("""
        CREATE TABLE run_steps (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id bigint NOT NULL REFERENCES automation_runs(id) ON DELETE CASCADE,
            seq integer NOT NULL CHECK (seq >= 0),
            kind text NOT NULL CHECK (kind IN ('model', 'tool', 'condition', 'delivery', 'note')),
            name text NOT NULL,
            started_at timestamptz NOT NULL DEFAULT now(),
            ms double precision,
            ok boolean NOT NULL DEFAULT true,
            detail jsonb NOT NULL DEFAULT '{}'::jsonb,
            UNIQUE (run_id, seq)
        )
    """)
    op.execute("CREATE INDEX run_steps_run_idx ON run_steps (run_id, seq)")
    op.execute("""
        ALTER TABLE automations ADD CONSTRAINT automations_created_by_run_fkey
            FOREIGN KEY (created_by_run) REFERENCES automation_runs(id) ON DELETE SET NULL
    """)

    op.execute("""
        ALTER TABLE schedules DROP CONSTRAINT IF EXISTS schedules_kind_check
    """)
    op.execute("""
        ALTER TABLE schedules ADD CONSTRAINT schedules_kind_check
            CHECK (kind IN ('reminder', 'calendar_alarm', 'watch', 'digest', 'routine', 'automation'))
    """)

    # Watch template families follow watch_templates.pick's whole-word rules in the same order.
    op.execute("""
        INSERT INTO automations (
            slug, person_key, title, kind, bee_id, instruction, tools, trigger, schedule_id,
            condition, match_hint, delivery, budget, state, status, expires_at, max_runs, runs,
            last_run_at, last_result, legacy_watch_id, consecutive_failures, rev,
            created_at, updated_at
        )
        WITH picked AS (
            SELECT w.*,
                CASE
                    WHEN lower(coalesce(w.instruction, '')) ~
                        '\\m(page|pages|webpage|webpages|site|sites|url|urls|link|links|article|articles|change|changes|changed|fetch)\\M'
                        THEN 'web_page_change'
                    WHEN lower(coalesce(w.instruction, '')) ~
                        '\\m(price|prices|pricing|cost|costs|cheaper|discount|discounts|sale)\\M'
                        THEN 'price_drop'
                    WHEN lower(coalesce(w.instruction, '')) ~
                        '\\m(package|packages|parcel|parcels|tracking|track|shipment|shipments|delivery|deliveries|shipping)\\M'
                        THEN 'package_tracking'
                    WHEN lower(coalesce(w.instruction, '')) ~
                        '\\m(mail|mails|email|emails|inbox|newsletter|newsletters|letter|letters)\\M'
                        THEN 'new_mail'
                    WHEN lower(coalesce(w.instruction, '')) ~ '[a-z0-9]' THEN 'search_for_new'
                    ELSE NULL
                END AS template_key
            FROM watches w
        )
        SELECT
            'watch-' || p.id || '-' || left(
                coalesce(nullif(trim(both '-' from regexp_replace(lower(p.title), '[^a-z0-9]+', '-', 'g')), ''),
                         'task'),
                48) AS slug,
            p.person_key,
            p.title,
            'watch',
            CASE
                WHEN p.template_key IN ('web_page_change', 'price_drop') THEN 'scout'
                WHEN p.template_key = 'search_for_new'
                    AND p.tools && ARRAY['web_search', 'web.fetch']::text[] THEN 'scout'
                WHEN p.template_key IN ('package_tracking', 'new_mail') THEN 'sentinel'
                ELSE 'worker'
            END AS bee_id,
            p.instruction,
            p.tools,
            CASE
                WHEN s.id IS NULL THEN '{"type": "manual"}'::jsonb
                ELSE jsonb_build_object(
                    'type', 'schedule',
                    'rrule', coalesce(s.rrule, 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0'),
                    'timezone', coalesce(s.timezone, 'UTC'),
                    'until', s.until
                )
            END AS trigger,
            p.schedule_id,
            p.condition,
            p.match_hint,
            '{"mode": "notify", "channels": null, "quiet_hours": true}'::jsonb,
            NULL::jsonb,
            p.state,
            p.status,
            p.expires_at,
            p.max_runs,
            p.runs,
            p.last_run_at,
            p.last_result,
            p.id,
            0,
            1,
            p.created_at,
            p.updated_at
        FROM picked p
        LEFT JOIN schedules s ON s.id = p.schedule_id
        ORDER BY p.id
    """)

    op.execute("""
        UPDATE schedules s
        SET kind = 'automation'
        WHERE s.id IN (
            SELECT a.schedule_id FROM automations a
            WHERE a.legacy_watch_id IS NOT NULL AND a.schedule_id IS NOT NULL
        )
    """)

    op.execute("""
        INSERT INTO definition_revisions
            (kind, ref, rev, body, op, author_kind, author_ref, via, reason)
        SELECT
            'automation', a.id::text, 1,
            jsonb_build_object(
                'slug', a.slug, 'person_key', a.person_key, 'title', a.title,
                'kind', a.kind, 'bee_id', a.bee_id, 'instruction', a.instruction,
                'tools', to_jsonb(a.tools), 'trigger', a.trigger,
                'condition', a.condition, 'match_hint', a.match_hint,
                'delivery', a.delivery, 'budget', a.budget, 'status', a.status,
                'expires_at', a.expires_at, 'max_runs', a.max_runs,
                'legacy_watch_id', a.legacy_watch_id, 'rev', 1
            ),
            'seed', 'system', 'migration', 'migration', 'Backfill legacy watch into automation'
        FROM automations a
        WHERE a.legacy_watch_id IS NOT NULL
        ON CONFLICT (kind, ref, rev) DO NOTHING
    """)

    op.execute("""
        INSERT INTO automation_runs (
            automation_id, automation_rev, bee_id, bee_rev, trigger_kind, started_at,
            finished_at, duration_ms, outcome, changed, summary, delivered, tokens_in,
            tokens_out, tool_calls, error, trace_turn_id
        )
        SELECT
            a.id, 1, a.bee_id, 1, 'schedule', wr.started_at,
            CASE WHEN wr.duration_ms IS NULL THEN NULL
                 ELSE wr.started_at + (wr.duration_ms * interval '1 millisecond') END,
            wr.duration_ms, wr.outcome, wr.changed, wr.summary, false, 0, 0, 0, NULL,
            wr.trace_turn_id
        FROM watch_runs wr
        JOIN automations a ON a.legacy_watch_id = wr.watch_id
        ORDER BY wr.id
    """)


def downgrade() -> None:
    # Restore schedule kinds for the migrated automations before dropping their table.
    op.execute("""
        UPDATE schedules s
        SET kind = 'watch'
        WHERE s.kind = 'automation'
          AND s.id IN (
              SELECT a.schedule_id FROM automations a
              WHERE a.legacy_watch_id IS NOT NULL AND a.schedule_id IS NOT NULL
          )
    """)
    op.execute("""
        DELETE FROM definition_revisions
        WHERE kind = 'automation' AND via = 'migration'
          AND ref IN (SELECT a.id::text FROM automations a WHERE a.legacy_watch_id IS NOT NULL)
    """)
    op.execute("""
        ALTER TABLE automations DROP CONSTRAINT IF EXISTS automations_created_by_run_fkey
    """)
    op.execute("DROP TABLE run_steps")
    op.execute("DROP TABLE automation_runs")
    op.execute("DROP TABLE automations")
    op.execute("""
        ALTER TABLE schedules DROP CONSTRAINT IF EXISTS schedules_kind_check
    """)
    op.execute("""
        ALTER TABLE schedules ADD CONSTRAINT schedules_kind_check
            CHECK (kind IN ('reminder', 'calendar_alarm', 'watch', 'digest', 'routine'))
    """)
    # Remove only the untouched minimal bee rows this migration inserted.
    op.execute("""
        DELETE FROM bees
        WHERE id IN ('worker', 'scout', 'sentinel')
          AND seeded_from IS NULL AND rev = 1
          AND (
              (id = 'worker' AND name = 'Worker' AND role = 'worker'
                  AND description = 'General household helper.'
                  AND tool_grants = ARRAY[]::text[])
              OR (id = 'scout' AND name = 'Scout' AND role = 'scout'
                  AND description = 'Researches the web for new things.'
                  AND tool_grants = ARRAY['web_search', 'web.fetch']::text[])
              OR (id = 'sentinel' AND name = 'Sentinel' AND role = 'sentinel'
                  AND description = 'Watches mail, parcels and the house.'
                  AND tool_grants = ARRAY['mail.search', 'mail.read']::text[])
          )
    """)
