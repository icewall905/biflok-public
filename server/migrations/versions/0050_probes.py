"""Add probe definitions, stored probe observations and the unchanged run outcome.

Adds ``automations.probe`` (null means no probe, keeping the existing behaviour), creates
``probe_state`` (one observation per automation with its hash, bounded value and failure
count) and re-adds ``automation_runs``'s named outcome check with ``unchanged`` included.

Downgrade converts ``automation_runs`` rows with outcome ``unchanged`` to ``success``
(keeping their summary, counters and any other columns) before narrowing the check
constraint back to the old value set, then drops ``probe_state`` (and its stored
observations) and the ``automations.probe`` column.
"""

from alembic import op

revision = "0050_probes"
down_revision = "0049_agent_catalog"
branch_labels = None
depends_on = None

OLD_OUTCOMES = "'success', 'failed', 'budget_exceeded', 'skipped', 'cancelled'"
NEW_OUTCOMES = "'success', 'failed', 'budget_exceeded', 'skipped', 'cancelled', 'unchanged'"


def upgrade() -> None:
    op.execute("ALTER TABLE automations ADD COLUMN probe jsonb")
    op.execute("""
        CREATE TABLE probe_state (
            automation_id bigint PRIMARY KEY REFERENCES automations(id) ON DELETE CASCADE,
            observed_at timestamptz NOT NULL,
            value_hash text NOT NULL,
            value jsonb NOT NULL,
            failures integer NOT NULL DEFAULT 0
        )
    """)
    op.execute(
        "ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_outcome_check"
    )
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_outcome_check
            CHECK (outcome IN ({NEW_OUTCOMES}))
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE automation_runs SET outcome = 'success' WHERE outcome = 'unchanged'
    """)
    op.execute(
        "ALTER TABLE automation_runs DROP CONSTRAINT IF EXISTS automation_runs_outcome_check"
    )
    op.execute(f"""
        ALTER TABLE automation_runs ADD CONSTRAINT automation_runs_outcome_check
            CHECK (outcome IN ({OLD_OUTCOMES}))
    """)
    op.execute("DROP TABLE probe_state")
    op.execute("ALTER TABLE automations DROP COLUMN IF EXISTS probe")
