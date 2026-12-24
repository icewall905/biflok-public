"""Let a person share where their phone is, with switches for who may see it.

``person_location_settings`` holds one row per person who has opened the location page:
``sharing`` lets the phone report at all, ``share_assistant`` and ``share_ha`` each open one
use of the point. ``person_location_shares`` names the household people who may see a
person on the Find my page. ``person_locations`` keeps only the newest point per person,
never a history; turning sharing off deletes it.

Downgrade drops the three tables.
"""

from alembic import op

revision = "0071_person_locations"
down_revision = "0070_board_messages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE person_location_settings (
            person_key text PRIMARY KEY REFERENCES people(key) ON DELETE CASCADE,
            sharing boolean NOT NULL DEFAULT false,
            share_assistant boolean NOT NULL DEFAULT false,
            share_ha boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE person_location_shares (
            owner_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            viewer_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (owner_key, viewer_key),
            CHECK (owner_key <> viewer_key)
        )
    """)
    op.execute(
        "CREATE INDEX person_location_shares_viewer_idx ON person_location_shares (viewer_key)"
    )
    op.execute("""
        CREATE TABLE person_locations (
            person_key text PRIMARY KEY REFERENCES people(key) ON DELETE CASCADE,
            lat double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
            lon double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
            accuracy_m real CHECK (accuracy_m BETWEEN 0 AND 100000),
            altitude_m real,
            speed_mps real CHECK (speed_mps >= 0),
            battery_pct smallint CHECK (battery_pct BETWEEN 0 AND 100),
            recorded_at timestamptz NOT NULL,
            received_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE person_locations")
    op.execute("DROP TABLE person_location_shares")
    op.execute("DROP TABLE person_location_settings")
