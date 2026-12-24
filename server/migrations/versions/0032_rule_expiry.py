"""Let a person's rule hold for a while: "no shifts until January" ends in January."""

from alembic import op

revision = "0032_rule_expiry"
down_revision = "0031_account_media_and_hub"


def upgrade():
    op.execute("ALTER TABLE person_rules ADD COLUMN valid_until timestamptz")
    op.execute("CREATE INDEX person_rules_expiry_idx ON person_rules (status, valid_until) "
               "WHERE valid_until IS NOT NULL")


def downgrade():
    op.execute("DROP INDEX IF EXISTS person_rules_expiry_idx")
    op.execute("ALTER TABLE person_rules DROP COLUMN valid_until")
