"""Keep a person's own instructions and let them change what Biflok remembers.

A rule is one line the person said about themselves or about how they want to be
answered, held apart from free-form memories so the console and the prompt can read
it as a list. A rule belongs to exactly one person and a store bound to a person
never reads or writes another person's rows.
"""

from __future__ import annotations

from collections.abc import Sequence
import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

RuleKind = Literal["style", "like", "dislike", "do", "dont", "fact_about_me"]
RuleSource = Literal["explicit", "learned"]
RuleStatus = Literal["active", "pending", "rejected"]
KINDS: tuple[RuleKind, ...] = ("style", "like", "dislike", "do", "dont", "fact_about_me")
STATUSES: tuple[RuleStatus, ...] = ("active", "pending", "rejected")
# Anything a person says about themselves is a sentence or two, never an essay.
MAXIMUM_TEXT = 500
FIELDS = (
    "id, person_key, kind, text, source, confidence, status, source_turn_id, valid_until, "
    "created_at, updated_at"
)
RuleText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAXIMUM_TEXT)
]
Confidence = Annotated[float, Field(ge=0, le=1)]


class PersonRule(BaseModel):
    """One stored instruction, as the console and the prompt read it."""

    model_config = ConfigDict(extra="forbid")

    id: int
    person_key: str
    kind: RuleKind
    text: str
    source: RuleSource
    confidence: float
    status: RuleStatus
    source_turn_id: int | None = None
    valid_until: datetime | None = None
    created_at: datetime
    updated_at: datetime


# "Hugo likes pizza", "I really love pizza", "she doesn't like olives": the subject and the
# verb are already said by the kind, so only what is liked is kept.
SUBJECT = r"(?:i|he|she|they|we|[A-Z\u00c6\u00d8\u00c5][\w'-]*)\s+(?:really\s+|also\s+)?"
LEADS = {
    "like": re.compile(rf"^{SUBJECT}(?:likes?|loves?|enjoys?|adores?)\s+(?:to\s+)?", re.IGNORECASE),
    "dislike": re.compile(rf"^{SUBJECT}(?:dislikes?|hates?|(?:do|does)(?:n't|\s+not)\s+(?:like|enjoy))\s+",
                          re.IGNORECASE),
}
BARE_LEADS = {
    "like": re.compile(r"^(?:likes?|loves?|enjoys?)\s+", re.IGNORECASE),
    "dislike": re.compile(r"^(?:dislikes?|hates?|(?:doesn't|does not|don't|do not)\s+like)\s+", re.IGNORECASE),
}


def plain(kind: str, value: str) -> str:
    """A like or dislike as the thing itself: "Hugo likes pizza." becomes "pizza"."""
    cleaned = " ".join(value.split()).rstrip(" .!")
    if kind in LEADS:
        for pattern in (LEADS[kind], BARE_LEADS[kind]):
            stripped = pattern.sub("", cleaned, count=1)
            if stripped and stripped != cleaned:
                cleaned = stripped
                break
    return cleaned or value.strip()


class NewRule(BaseModel):
    """What it takes to add a rule; the owner is always named by the caller."""

    model_config = ConfigDict(extra="forbid")

    person_key: str
    kind: RuleKind
    text: RuleText
    source: RuleSource = "explicit"
    confidence: Confidence = 1.0
    status: RuleStatus = "active"
    source_turn_id: int | None = None
    # The first moment the rule stops holding; None holds for good.
    valid_until: datetime | None = None

    @model_validator(mode="after")
    def said_once(self):
        self.text = plain(self.kind, self.text)
        return self


class RuleChange(BaseModel):
    """What a person may change about a rule; fields left unset keep their value."""

    model_config = ConfigDict(extra="forbid")

    text: RuleText | None = None
    kind: RuleKind | None = None
    status: RuleStatus | None = None
    confidence: Confidence | None = None
    valid_until: datetime | None = None


def bounded(data: NewRule, zone: str = "UTC") -> NewRule:
    """Give a rule the end its own words name, unless the caller already gave one."""
    if data.valid_until is not None:
        return data
    from .timeparse import derive_until

    until = derive_until(data.text, zone)
    return data.model_copy(update={"valid_until": until}) if until is not None else data


def rule_owner(person_key: str | None) -> str | None:
    """Say which person a request acts for; ``household`` is not a person."""
    return person_key if person_key and person_key != "household" else None


def confirmation(kind: RuleKind, text: str) -> str:
    """Confirm in one sentence that the rule is kept, in the speaker's own words."""
    text = plain(kind, text)
    match kind:
        case "like":
            return f"Okay, I'll remember that you like {text}."
        case "dislike":
            return f"Okay, I'll remember that you don't like {text}."
        case "do":
            return f"Okay, I'll remember to {text}."
        case "dont":
            return f"Okay, I'll remember not to {text}."
        case "fact_about_me":
            return f"Okay, I'll remember that about you: {text}."
        case _:
            return f"Okay, I'll remember that you want me to {text[0].lower() + text[1:]}."


class RuleStore:
    """Read and write one person's rules, or everybody's when no owner is named."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def list(
        self, person_key: str, *, kinds: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None, limit: int = 200, current: bool = False,
    ) -> list[PersonRule]:
        """Newest first, filtered by kind and status when the caller asks.

        ``current`` leaves out a rule whose time has passed, as the prompt must.
        """
        async with self.engine.connect() as connection:
            rows = await connection.execute(text(f"""
                SELECT {FIELDS} FROM person_rules
                WHERE person_key = :person_key
                    AND (CAST(:kinds AS text[]) IS NULL OR kind = ANY(CAST(:kinds AS text[])))
                    AND (CAST(:statuses AS text[]) IS NULL OR status = ANY(CAST(:statuses AS text[])))
                    AND (NOT :current OR valid_until IS NULL OR valid_until > now())
                ORDER BY id DESC LIMIT :limit
            """), {
                "person_key": person_key,
                "kinds": list(kinds) if kinds is not None else None,
                "statuses": list(statuses) if statuses is not None else None,
                "limit": limit,
                "current": current,
            })
            return [PersonRule.model_validate(row) for row in rows.mappings()]

    async def get(self, rule_id: int, *, person_key: str | None = None) -> PersonRule | None:
        async with self.engine.connect() as connection:
            return await self._read(connection, rule_id, person_key)

    async def create(self, data: NewRule) -> PersonRule:
        """Add one rule for one person; the caller names the owner, never the model."""
        if rule_owner(data.person_key) is None:
            raise ValueError("A rule belongs to a person")
        async with self.engine.begin() as connection:
            row = (await connection.execute(text(f"""
                INSERT INTO person_rules
                    (person_key, kind, text, source, confidence, status, source_turn_id, valid_until)
                VALUES (:person_key, :kind, :text, :source, :confidence, :status, :source_turn_id,
                        :valid_until)
                RETURNING {FIELDS}
            """), data.model_dump())).mappings().one()
            return PersonRule.model_validate(row)

    async def add_new(
        self, data: NewRule, *, connection: AsyncConnection | None = None,
    ) -> tuple[PersonRule, bool]:
        """Add a rule unless this person already has it; says whether it was added.

        A repeat of the same kind and text in another casing keeps the row already
        stored, so saying the same thing twice never grows the list.
        """
        if rule_owner(data.person_key) is None:
            raise ValueError("A rule belongs to a person")
        if connection is None:
            async with self.engine.begin() as transaction:
                return await self.add_new(data, connection=transaction)
        # One lock per person: two satellites hearing the same sentence at once
        # still keep a single rule.
        await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:person))"),
                                 {"person": data.person_key})
        row = (await connection.execute(text(f"""
            INSERT INTO person_rules
                (person_key, kind, text, source, confidence, status, source_turn_id, valid_until)
            SELECT :person_key, :kind, :text, :source, :confidence, :status, :source_turn_id, :valid_until
            WHERE NOT EXISTS (SELECT 1 FROM person_rules
                WHERE person_key = :person_key AND kind = :kind AND lower(text) = lower(:text))
            RETURNING {FIELDS}
        """), data.model_dump())).mappings().first()
        if row is not None:
            return PersonRule.model_validate(row), True
        existing = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM person_rules
            WHERE person_key = :person_key AND kind = :kind AND lower(text) = lower(:text)
            ORDER BY id LIMIT 1
        """), {"person_key": data.person_key, "kind": data.kind,
               "text": data.text})).mappings().one()
        return PersonRule.model_validate(existing), False

    async def update(
        self, rule_id: int, change: RuleChange, *, person_key: str | None = None,
    ) -> PersonRule | None:
        values = change.model_dump(exclude_unset=True, exclude_none=True)
        # A valid_until sent as null clears the end: the rule holds for good again.
        if "valid_until" in change.model_fields_set and change.valid_until is None:
            values["valid_until"] = None
        if not values:
            return await self.get(rule_id, person_key=person_key)
        async with self.engine.begin() as connection:
            return await self._write(connection, rule_id, values, person_key)

    async def delete(self, rule_id: int, *, person_key: str | None = None) -> bool:
        async with self.engine.begin() as connection:
            deleted = await connection.scalar(text("""
                DELETE FROM person_rules WHERE id = :id
                    AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
                RETURNING id
            """), {"id": rule_id, "person_key": person_key})
            return deleted is not None

    async def approve(self, rule_id: int, *, person_key: str | None = None) -> PersonRule | None:
        """Accept a pending rule: pending and rejected become active."""
        return await self.update(rule_id, RuleChange(status="active"), person_key=person_key)

    async def reject(self, rule_id: int, *, person_key: str | None = None) -> PersonRule | None:
        """Turn a rule off without forgetting that it was said."""
        return await self.update(rule_id, RuleChange(status="rejected"), person_key=person_key)

    async def retire_expired(self) -> int:
        """Turn off every active rule whose time has passed; says how many.

        The prompt already skips them, so this only keeps the console's list honest.
        The row stays, rejected, so the person can see what was said and when it ended.
        """
        async with self.engine.begin() as connection:
            rows = await connection.execute(text("""
                UPDATE person_rules SET status = 'rejected', updated_at = now()
                WHERE status = 'active' AND valid_until IS NOT NULL AND valid_until <= now()
                RETURNING id
            """))
            return len(rows.all())

    async def _read(
        self, connection: AsyncConnection, rule_id: int, person_key: str | None,
    ) -> PersonRule | None:
        row = (await connection.execute(text(f"""
            SELECT {FIELDS} FROM person_rules
            WHERE id = :id AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
        """), {"id": rule_id, "person_key": person_key})).mappings().first()
        return PersonRule.model_validate(row) if row is not None else None

    async def _write(
        self, connection: AsyncConnection, rule_id: int, values: dict, person_key: str | None,
    ) -> PersonRule | None:
        assignments = ", ".join(f"{field} = :{field}" for field in values)
        row = (await connection.execute(text(f"""
            UPDATE person_rules SET {assignments}, updated_at = now()
            WHERE id = :id AND (CAST(:person_key AS text) IS NULL OR person_key = :person_key)
            RETURNING {FIELDS}
        """), {**values, "id": rule_id, "person_key": person_key})).mappings().first()
        return PersonRule.model_validate(row) if row is not None else None
