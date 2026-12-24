"""Keep the parcels a person is waiting for, and the last thing each one said.

A package is one parcel: the carrier, the tracking number, the label the person gave it, the
status and event the carrier last showed, when it is expected and when it was delivered, and
where the row came from. A store given a person only ever sees that person's parcels, and a
person can only track one parcel once: carrier and number are unique per person, so a second
attempt to add the same parcel raises :class:`PackageConflict` and the caller returns the row
that is already there.

:meth:`PackageStore.mark_event` is what a watch writes when it reads a carrier page: the new
status and whatever the page said, with the expected and delivered times kept when the page
does not mention them and replaced when it does.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

PackageSource = Literal["voice", "mail", "console", "watch"]
SOURCES: tuple[PackageSource, ...] = ("voice", "mail", "console", "watch")
DEFAULT_STATUS = "unknown"
LIST_LIMIT = 50
MAX_CARRIER = 40
MAX_NUMBER = 64
MAX_LABEL = 120
MAX_STATUS = 40
MAX_EVENT = 1000
FIELDS = (
    "id, person_key, carrier, number, label, status, last_event, eta, delivered_at, source, "
    "created_at, updated_at"
)
OWNER = "(CAST(:person_key AS text) IS NULL OR person_key = :person_key)"
Carrier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CARRIER)]
Number = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NUMBER)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LABEL)]
Status = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_STATUS)]
Event = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_EVENT)]


class PackageConflict(Exception):
    """This person is already waiting for this parcel."""


class Package(BaseModel):
    """One parcel, as the tools and the console read it."""

    model_config = ConfigDict(extra="forbid")

    id: int
    person_key: str
    carrier: str
    number: str
    label: str | None = None
    status: str = DEFAULT_STATUS
    last_event: str | None = None
    eta: datetime | None = None
    delivered_at: datetime | None = None
    source: PackageSource
    created_at: datetime
    updated_at: datetime


class PackageEvent(BaseModel):
    id: int
    observed_at: datetime
    status: str
    last_event: str | None
    eta: datetime | None
    delivered_at: datetime | None


class NewPackage(BaseModel):
    """What it takes to start tracking one parcel; the owner is always named by the caller."""

    model_config = ConfigDict(extra="forbid")

    person_key: str
    carrier: Carrier
    number: Number
    label: Label | None = None
    status: Status = DEFAULT_STATUS
    last_event: Event | None = None
    eta: AwareDatetime | None = None
    delivered_at: AwareDatetime | None = None
    source: PackageSource


class PackageChange(BaseModel):
    """What a person may change about a parcel; fields left unset keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    label: Label | None = None
    status: Status | None = None
    last_event: Event | None = None
    eta: AwareDatetime | None = None
    delivered_at: AwareDatetime | None = None


def package_owner(person_key: str | None) -> str | None:
    """Say which person a request acts for; ``household`` is not a person."""
    return person_key if person_key and person_key != "household" else None


def moment(value: datetime | str | None) -> datetime | None:
    """An instant as a datetime, whether a caller gave one or an ISO string it read back."""
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f"{value!r} is not a moment") from None


class PackageStore:
    """Read and write parcels; a store given a person only ever sees that person's."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def create(self, data: NewPackage) -> Package:
        """Start tracking one parcel, or say that this person already tracks it."""
        if package_owner(data.person_key) is None:
            raise ValueError("A package belongs to a person")
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                INSERT INTO packages (person_key, carrier, number, label, status, last_event, eta,
                    delivered_at, source)
                VALUES (:person_key, :carrier, :number, :label, :status, :last_event, :eta,
                    :delivered_at, :source)
                ON CONFLICT (person_key, carrier, number) DO NOTHING
                RETURNING {FIELDS}
            """), data.model_dump())).mappings().first()
            if row is None:
                raise PackageConflict(f"{data.carrier} {data.number} is already being tracked")
            return Package.model_validate(row)

    async def get(self, package_id: int, *, person_key: str | None = None) -> Package | None:
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(f"""
                SELECT {FIELDS} FROM packages WHERE id = :id AND {OWNER}
            """), {"id": package_id, "person_key": person_key})).mappings().first()
            return Package.model_validate(row) if row is not None else None

    async def find(self, person_key: str, carrier: str, number: str) -> Package | None:
        """The row for one parcel of one person's, whatever its label or status."""
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(f"""
                SELECT {FIELDS} FROM packages
                WHERE person_key = :person_key AND carrier = :carrier AND number = :number
            """), {"person_key": person_key, "carrier": carrier, "number": number})).mappings().first()
            return Package.model_validate(row) if row is not None else None

    async def by_number(self, number: str, *, person_key: str | None = None) -> Package | None:
        """The newest row that carries a number, for a person naming one to remove it."""
        async with self.engine.connect() as connection:
            row = (await connection.execute(text(f"""
                SELECT {FIELDS} FROM packages WHERE number = :number AND {OWNER}
                ORDER BY id DESC LIMIT 1
            """), {"number": number, "person_key": person_key})).mappings().first()
            return Package.model_validate(row) if row is not None else None

    async def list(
        self, person_key: str, *, statuses: Sequence[str] | None = None, limit: int = LIST_LIMIT,
    ) -> list[Package]:
        """A person's parcels, newest first, narrowed to some statuses when asked."""
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {FIELDS} FROM packages
                WHERE person_key = :person_key
                    AND (CAST(:statuses AS text[]) IS NULL
                         OR status = ANY(CAST(:statuses AS text[])))
                ORDER BY id DESC LIMIT :limit
            """), {"person_key": person_key,
                   "statuses": list(statuses) if statuses is not None else None,
                   "limit": limit})
            return [Package.model_validate(row) for row in rows.mappings()]

    async def history(
        self, package_id: int, *, person_key: str, before: int | None = None, limit: int = LIST_LIMIT,
    ) -> list[PackageEvent] | None:
        """Read a page of observations, or None when this person does not own the parcel."""
        async with self.engine.connect() as connection:
            rows = (await connection.execute(text("""
                SELECT event.* FROM packages p LEFT JOIN LATERAL (
                    SELECT id, observed_at, status, last_event, eta, delivered_at
                    FROM package_events
                    WHERE package_id = p.id AND (CAST(:before AS bigint) IS NULL OR id < :before)
                    ORDER BY id DESC LIMIT :limit
                ) event ON true
                WHERE p.id = :id AND p.person_key = :person_key
                ORDER BY event.id DESC
            """), {"id": package_id, "person_key": person_key, "before": before, "limit": limit})).mappings().all()
        if not rows:
            return None
        return [PackageEvent.model_validate(row) for row in rows if row["id"] is not None]

    async def update(
        self, package_id: int, change: PackageChange, *, person_key: str | None = None,
    ) -> Package | None:
        values = change.model_dump(exclude_unset=True)
        if not values:
            return await self.get(package_id, person_key=person_key)
        async with self.engine.begin() as connection:
            return await self._write(connection, package_id, values, person_key)

    async def mark_event(
        self, package_id: int, *, status: str, last_event: str | None = None,
        eta: datetime | str | None = None, delivered_at: datetime | str | None = None,
        person_key: str | None = None,
    ) -> Package | None:
        """Keep the latest carrier update and the time delivery was first observed."""
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                UPDATE packages SET status = :status,
                    last_event = COALESCE(CAST(:last_event AS text), last_event),
                    eta = COALESCE(CAST(:eta AS timestamptz), eta),
                    delivered_at = COALESCE(delivered_at, CAST(:delivered_at AS timestamptz)),
                    updated_at = now()
                WHERE id = :id AND {OWNER}
                    AND status <> 'archived'
                RETURNING {FIELDS}
            """), {"id": package_id, "person_key": person_key, "status": status,
                   "last_event": last_event, "eta": moment(eta),
                   "delivered_at": moment(delivered_at)}
            )).mappings().first()
            return Package.model_validate(row) if row is not None else None

    async def delete(self, package_id: int, *, person_key: str | None = None) -> bool:
        async with self.engine.begin() as connection:
            deleted = await connection.scalar(text(f"""
                DELETE FROM packages WHERE id = :id AND {OWNER} RETURNING id
            """), {"id": package_id, "person_key": person_key})
            return deleted is not None

    async def _write(
        self, connection: AsyncConnection, package_id: int, values: dict,
        person_key: str | None = None,
    ) -> Package | None:
        assignments = ", ".join(f"{field} = :{field}" for field in values)
        row = (await connection.execute(text(f"""
            UPDATE packages SET {assignments}, updated_at = now()
            WHERE id = :id AND {OWNER}
            RETURNING {FIELDS}
        """), {**values, "id": package_id, "person_key": person_key})).mappings().first()
        return Package.model_validate(row) if row is not None else None
