"""Append a renamed config revision when the active config is untouched stock."""

from alembic import op

revision = "0043_biflok_stock_copy"
down_revision = "0042_colony_capacity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The seed is the only revision on an installation with untouched config.
    op.execute("LOCK TABLE config_revisions IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        INSERT INTO config_revisions (author, assistant_name, system_prompt)
        SELECT 'system', 'Biflok',
            'You are Biflok, a household voice assistant. Answer clearly and briefly. Only describe actions you actually performed.'
        FROM config_revisions
        WHERE id = (SELECT max(id) FROM config_revisions HAVING count(*) = 1)
          AND author = 'system'
          AND assistant_name = 'Retinue'
          AND system_prompt = 'You are Retinue, a household voice assistant. Answer clearly and briefly. Only describe actions you actually performed.'
    """)


def downgrade() -> None:
    # Config revisions may be referenced by turns. Older code accepts the renamed
    # display copy, so preserve the append-only history across schema rollback.
    pass
