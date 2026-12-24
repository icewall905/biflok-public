"""Persist assignment ceilings and attempt budget holds."""

from alembic import op

revision = "0041_colony_attempt_budget"
down_revision = "0040_colony_missions"
branch_labels = None
depends_on = None

DIMENSIONS = ("model_calls", "tool_calls", "output_tokens")


def upgrade() -> None:
    op.execute("""
        ALTER TABLE colony_missions ADD COLUMN origin_session_ref bytea
            CHECK (octet_length(origin_session_ref) = 32)
    """)
    for dimension in DIMENSIONS:
        op.execute(f"""
            ALTER TABLE colony_assignments ADD COLUMN max_{dimension}
                bigint NOT NULL DEFAULT 0 CHECK (max_{dimension} >= 0)
        """)
        for prefix in ("reserved", "charged"):
            field = f"{prefix}_{dimension}"
            op.execute(f"""
                ALTER TABLE colony_attempts ADD COLUMN {field}
                    bigint NOT NULL DEFAULT 0 CHECK ({field} >= 0)
            """)
    op.execute("""
        ALTER TABLE colony_attempts ADD COLUMN work_started_at timestamptz,
            ADD CONSTRAINT colony_attempts_work_started_check
                CHECK (work_started_at >= started_at)
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE colony_missions DROP COLUMN origin_session_ref")
    op.execute("ALTER TABLE colony_attempts DROP COLUMN work_started_at")
    for dimension in reversed(DIMENSIONS):
        op.execute(f"""
            ALTER TABLE colony_attempts DROP COLUMN charged_{dimension}, DROP COLUMN reserved_{dimension}
        """)
        op.execute(f"ALTER TABLE colony_assignments DROP COLUMN max_{dimension}")
