"""Keep a timeline of distinct parcel status observations."""

from alembic import op

revision = "0039_package_history"
down_revision = "0038_animal_sound_overrides"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE package_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            package_id bigint NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
            observed_at timestamptz NOT NULL,
            status text NOT NULL,
            last_event text,
            eta timestamptz,
            delivered_at timestamptz
        )
    """)
    op.execute("CREATE INDEX package_events_timeline ON package_events (package_id, id DESC)")
    op.execute("""
        CREATE FUNCTION record_package_event() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF (NEW.status, NEW.last_event, NEW.eta, NEW.delivered_at)
                    IS NOT DISTINCT FROM (OLD.status, OLD.last_event, OLD.eta, OLD.delivered_at) THEN
                    RETURN NEW;
                END IF;
            ELSIF NEW.status = 'unknown' AND NEW.last_event IS NULL
                AND NEW.eta IS NULL AND NEW.delivered_at IS NULL THEN
                RETURN NEW;
            END IF;
            INSERT INTO package_events (package_id, observed_at, status, last_event, eta, delivered_at)
            VALUES (NEW.id, clock_timestamp(), NEW.status, NEW.last_event, NEW.eta, NEW.delivered_at);
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER keep_package_history AFTER INSERT OR UPDATE OF status, last_event, eta, delivered_at
            ON packages FOR EACH ROW EXECUTE FUNCTION record_package_event()
    """)
    op.execute("""
        INSERT INTO package_events (package_id, observed_at, status, last_event, eta, delivered_at)
        SELECT id, updated_at, status, last_event, eta, delivered_at FROM packages
        WHERE status <> 'unknown' OR last_event IS NOT NULL OR eta IS NOT NULL OR delivered_at IS NOT NULL
    """)



def downgrade() -> None:
    op.execute("DROP TRIGGER keep_package_history ON packages")
    op.execute("DROP FUNCTION record_package_event()")
    op.drop_table("package_events")
