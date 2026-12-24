"""Allow a person to connect their PantryNanny account."""

from alembic import op

revision = "0036_pantrynanny_account"
down_revision = "0035_matrix_research"

PREVIOUS_KINDS = ("'imap','caldav','carddav','matrix','nextcloud','plex','custom','ntfy','gotify',"
                  "'jellyfin','jellyseerr','syndex'")


def replace_check(kinds: str) -> None:
    op.drop_constraint("person_accounts_kind_check", "person_accounts", type_="check")
    op.create_check_constraint("person_accounts_kind_check", "person_accounts", f"kind IN ({kinds})")


def upgrade() -> None:
    replace_check(PREVIOUS_KINDS + ",'pantrynanny'")


def downgrade() -> None:
    # Preserve credentials as ordinary custom connections on older builds.
    op.execute("UPDATE person_accounts SET kind = 'custom' WHERE kind = 'pantrynanny'")
    replace_check(PREVIOUS_KINDS)
