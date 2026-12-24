"""Set the default assistant id for newly recorded memories to Biflok."""

from alembic import op

revision = "0044_biflok_defaults"
down_revision = "0043_biflok_stock_copy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE memories ALTER COLUMN assistant SET DEFAULT 'biflok'")


def downgrade() -> None:
    op.execute("ALTER TABLE memories ALTER COLUMN assistant SET DEFAULT 'retinue'")
