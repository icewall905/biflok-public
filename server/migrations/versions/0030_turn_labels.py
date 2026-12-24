"""Record what the household said a turn was: addressed to the assistant, or overheard."""

from alembic import op

revision = "0030_turn_labels"
down_revision = "0029_turn_recalled"


def upgrade():
    op.execute("""
        CREATE TABLE turn_labels (
            turn_id bigint PRIMARY KEY REFERENCES turns ON DELETE CASCADE,
            label text NOT NULL CHECK (label IN ('addressed', 'overheard')),
            labelled_by text NOT NULL,
            labelled_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade():
    op.execute("DROP TABLE turn_labels")
