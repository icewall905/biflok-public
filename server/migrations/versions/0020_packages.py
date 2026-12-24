"""Keep the parcels a person is waiting for.

A package is one parcel: the carrier that has it, the tracking number, the label the person
gave it ("the running shoes"), the last status the carrier page showed, what that event said,
when it is expected and when it was delivered, and where the row came from — a spoken
request, an email, the console or a watch. A person can only track the same parcel once, so
carrier and number are unique per person, and a parcel belongs to one person: removing the
person takes their parcels with them.
"""

from alembic import op

revision = "0020_packages"
down_revision = "0019_person_accounts"
SOURCES = "'voice','mail','console','watch'"


def upgrade():
    op.execute(f"""
        CREATE TABLE packages (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_key text NOT NULL REFERENCES people(key) ON DELETE CASCADE,
            carrier text NOT NULL,
            number text NOT NULL,
            label text,
            status text NOT NULL DEFAULT 'unknown',
            last_event text,
            eta timestamptz,
            delivered_at timestamptz,
            source text NOT NULL CHECK (source IN ({SOURCES})),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (person_key, carrier, number)
        )
    """)
    op.execute("CREATE INDEX packages_person_idx ON packages (person_key, id DESC)")


def downgrade():
    op.execute("DROP TABLE packages")
