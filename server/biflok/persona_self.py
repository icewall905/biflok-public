"""Store what an evolving assistant is made of, and every change to it.

An assistant in evolving mode is not one fixed prompt but a short list of traits: who it
is, how it speaks, what it likes and what it feels today. This module is the one place
that writes them, so an edit from the self tools, from the nightly reflection or from the
console all arrive at the same ceilings, the same guard against rewriting permissions and
the same record of what changed. Nothing else touches the tables, which is what keeps the
one rule of the plan: the self changes who the assistant is, never what it may do.

A refusal is always a ``SelfRefused`` carrying a sentence a caller can act on - which
ceiling was reached, or what to say instead - so a model can read it and try again.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import json
import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict
# One trait's words are called ``text`` throughout this module, so the SQL construct is
# brought in under a name of its own rather than shadowed by every argument.
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .persona_vocab import (
    DAY_EDITS,
    GUARD_REFUSAL,
    REFLECTION_EDITS,
    SECTION_LIMITS,
    SECTIONS,
    TURN_EDITS,
    guard_hit,
)

logger = logging.getLogger(__name__)

Mode = Literal["static", "evolving"]
MODES: tuple[Mode, ...] = ("static", "evolving")
SOURCES = ("seed", "self", "told", "reflection", "admin")

# The attributes every reader of a trait shares: the renderer writes the prompt from them,
# the console draws them and the admin routes hand them out. They are listed once so a row
# and the model below can never drift apart.
SHARED = ("id", "assistant_id", "section", "text", "about_person", "weight", "source", "valid_until")
FIELDS = ", ".join(SHARED)
# A change is recorded with the whole row, not only the shared part, so undoing a retire
# can put the row back exactly as it was.
KEPT = SHARED + ("source_turn_id", "created_at", "updated_at", "retired_at")
ROW_FIELDS = ", ".join(KEPT)
EVENT_FIELDS = "id, assistant_id, trait_id, action, before, after, actor, reason, turn_id, at"


class SelfRefused(Exception):
    """A change the store will not make, with the sentence the caller should hear."""


class Trait(BaseModel):
    """One line of what an assistant is, as the prompt and the console read it."""

    model_config = ConfigDict(extra="forbid")

    id: int
    assistant_id: str
    section: str
    text: str
    about_person: str | None = None
    weight: float
    source: str
    valid_until: datetime | None = None


class SelfEvent(BaseModel):
    """One remembered change, so a person can see what happened and take it back."""

    model_config = ConfigDict(extra="forbid")

    id: int
    assistant_id: str
    trait_id: int | None = None
    action: str
    # An edit keeps the row on both sides; a rewrite keeps the section's rows on both
    # sides; an add has nothing before and a retire nothing after.
    before: dict | None = None
    after: dict | None = None
    actor: str
    reason: str | None = None
    turn_id: int | None = None
    at: datetime


def checked_section(section: str) -> str:
    """The section a trait belongs to, or a refusal naming the ones there are."""
    if section not in SECTIONS:
        raise SelfRefused(f"I have no part of me called {section}. It is one of: {', '.join(SECTIONS)}.")
    return section


def checked_text(text: str) -> str:
    """One trait's words, cleaned, short enough and about character rather than rules.

    Every piece of text written into the self comes through here, which is why the guard
    lives in this function: there is no second door for a trait to slip in by.
    """
    cleaned = " ".join(text.split())
    if not cleaned:
        raise SelfRefused("A trait needs a few words to say.")
    if len(cleaned) > SECTION_LIMITS.per_text:
        raise SelfRefused(f"A trait is at most {SECTION_LIMITS.per_text} characters; say it shorter.")
    if guard_hit(cleaned):
        raise SelfRefused(GUARD_REFUSAL)
    return cleaned


def checked_weight(weight: float) -> float:
    """How much a trait matters, between nothing and everything."""
    try:
        value = float(weight)
    except (TypeError, ValueError):
        raise SelfRefused("A trait weighs between 0 and 1.") from None
    if not 0 <= value <= 1:
        raise SelfRefused("A trait weighs between 0 and 1.")
    return value


def checked_about(section: str, about_person: str | None) -> str | None:
    """Only a relationship is about somebody, and a relationship has to say who."""
    if section == "relationship":
        if not about_person:
            raise SelfRefused("A relationship trait has to say who it is about.")
        return about_person
    if about_person is not None:
        raise SelfRefused("Only a relationship trait is about a person.")
    return None


def checked_source(source: str) -> str:
    """Where a trait came from; the caller knows and the column only takes these."""
    if source not in SOURCES:
        raise ValueError(f"A trait comes from one of {', '.join(SOURCES)}, not {source}")
    return source


def snapshot(row) -> dict:
    """A row as JSON for the event log, its moments written so they can be read back."""
    return {
        field: row[field].isoformat() if isinstance(row[field], datetime) else row[field]
        for field in KEPT
    }


def trait(row) -> Trait:
    """A stored row as the shared trait, so no reader depends on the rest of the columns."""
    return Trait.model_validate({field: row[field] for field in SHARED})


class SelfStore:
    """Read and write one assistant's self, and the record of what changed it.

    A store bound to an assistant never reads or writes another assistant's rows, and
    every write it makes leaves one events row in the same transaction, so the timeline
    and the self can never disagree.
    """

    def __init__(self, engine: AsyncEngine, assistant_id: str) -> None:
        self.engine = engine
        self.assistant_id = assistant_id

    async def mode(self) -> Mode:
        """Whether this assistant's character is fixed or grows; static until said otherwise."""
        async with self.engine.connect() as connection:
            stored = await connection.scalar(
                sql_text("SELECT mode FROM assistant_modes WHERE assistant_id = :assistant_id"),
                {"assistant_id": self.assistant_id},
            )
        return "evolving" if stored == "evolving" else "static"

    async def set_mode(self, mode: Mode, actor: str) -> Mode:
        """Switch this assistant between its fixed prompt and a self it can rewrite.

        The switch is not a trait, so it has no place in the event log - the log's actions
        are all changes to a row - and it is logged instead. The caller that turns evolving
        on is the one that seeds an empty self afterwards.
        """
        if mode not in MODES:
            raise ValueError(f"A mode is one of {', '.join(MODES)}, not {mode}")
        async with self.engine.begin() as connection:
            await self._lock(connection)
            stored = await connection.scalar(sql_text("""
                INSERT INTO assistant_modes (assistant_id, mode, updated_at)
                VALUES (:assistant_id, :mode, now())
                ON CONFLICT (assistant_id) DO UPDATE SET mode = EXCLUDED.mode, updated_at = now()
                RETURNING mode
            """), {"assistant_id": self.assistant_id, "mode": mode})
        logger.info("persona mode for %s is %s, set by %s", self.assistant_id, stored, actor)
        return stored

    async def list(self, active: bool = True, speaker: str | None = None) -> list[Trait]:
        """The traits in the order the prompt reads them: by section, then what matters most.

        ``active`` leaves out what has been retired and what has run out - a passing mood
        stops being part of the self when its time comes - while the console asks for all
        of them. Naming a ``speaker`` leaves out the relationships with other people, which
        are never shown to the person in the room.
        """
        async with self.engine.connect() as connection:
            rows = await connection.execute(sql_text(f"""
                SELECT {FIELDS} FROM assistant_self
                WHERE assistant_id = :assistant_id
                    AND (NOT :active OR (retired_at IS NULL
                        AND (valid_until IS NULL OR valid_until > now())))
                    AND (CAST(:speaker AS text) IS NULL OR section <> 'relationship'
                        OR about_person = :speaker)
                ORDER BY array_position(CAST(:sections AS text[]), section), weight DESC, id
            """), {
                "assistant_id": self.assistant_id,
                "active": active,
                "speaker": speaker,
                "sections": list(SECTIONS),
            })
            return [trait(row) for row in rows.mappings()]

    async def add(
        self, section: str, text: str, *, actor: str, source: str, about_person: str | None = None,
        weight: float = 0.5, turn_id: int | None = None, reason: str | None = None,
        valid_until: datetime | None = None, turn_edits: int = 0,
    ) -> Trait:
        """Add one trait; a mood carries the moment it stops being true.

        ``turn_edits`` is how many changes the caller has already made on this turn, kept on
        the turn itself because the store has no conversation to count against.
        """
        section = checked_section(section)
        kept = checked_text(text)
        weighted = checked_weight(weight)
        about = checked_about(section, about_person)
        checked_source(source)
        async with self.engine.begin() as connection:
            await self._lock(connection)
            await self._ration(connection, actor, turn_edits)
            await self._room(connection, section)
            row = (await connection.execute(sql_text(f"""
                INSERT INTO assistant_self
                    (assistant_id, section, text, about_person, weight, source, source_turn_id, valid_until)
                VALUES (:assistant_id, :section, :text, :about_person, :weight, :source, :turn_id,
                        :valid_until)
                RETURNING {ROW_FIELDS}
            """), {
                "assistant_id": self.assistant_id, "section": section, "text": kept,
                "about_person": about, "weight": weighted, "source": source,
                "turn_id": turn_id, "valid_until": valid_until,
            })).mappings().one()
            await self._record(connection, action="add", trait_id=row["id"], before=None,
                               after=snapshot(row), actor=actor, reason=reason, turn_id=turn_id)
        return trait(row)

    async def change(
        self, trait_id: int, *, actor: str, text: str | None = None, weight: float | None = None,
        reason: str | None = None, turn_edits: int = 0,
    ) -> Trait:
        """Reword or reweight one trait; a change that says nothing changes nothing."""
        kept = checked_text(text) if text is not None else None
        weighted = checked_weight(weight) if weight is not None else None
        async with self.engine.begin() as connection:
            await self._lock(connection)
            row = await self._kept(connection, trait_id)
            if kept is None and weighted is None:
                return trait(row)
            await self._ration(connection, actor, turn_edits)
            changed = (await connection.execute(sql_text(f"""
                UPDATE assistant_self
                SET text = COALESCE(CAST(:text AS text), text),
                    weight = COALESCE(CAST(:weight AS double precision), weight),
                    updated_at = now()
                WHERE id = :id RETURNING {ROW_FIELDS}
            """), {"id": row["id"], "text": kept, "weight": weighted})).mappings().one()
            await self._record(connection, action="edit", trait_id=row["id"], before=snapshot(row),
                               after=snapshot(changed), actor=actor, reason=reason)
        return trait(changed)

    async def retire(
        self, trait_id: int, *, actor: str, reason: str, turn_edits: int = 0,
    ) -> Trait:
        """Take one trait out of the self, keeping the row so it can be put back."""
        async with self.engine.begin() as connection:
            await self._lock(connection)
            row = await self._kept(connection, trait_id)
            await self._ration(connection, actor, turn_edits)
            retired = (await connection.execute(sql_text(f"""
                UPDATE assistant_self SET retired_at = now(), updated_at = now()
                WHERE id = :id RETURNING {ROW_FIELDS}
            """), {"id": row["id"]})).mappings().one()
            await self._record(connection, action="retire", trait_id=row["id"], before=snapshot(row),
                               after=None, actor=actor, reason=reason)
        return trait(retired)

    async def rewrite_section(
        self, section: str, texts: Sequence[str], *, actor: str, source: str, reason: str,
        turn_edits: int = 0,
    ) -> list[Trait]:
        """Replace a whole section in one transaction: "talk like a pirate from now on".

        Everything the section said is retired before the new lines are added, so a rewrite
        can never overflow it and never grows the whole self. A relationship is left out,
        because each of its rows has to name the person it is about.
        """
        section = checked_section(section)
        if section == "relationship":
            raise SelfRefused("A relationship names one person, so it is written one trait at a time.")
        kept = [checked_text(text) for text in texts]
        if not kept:
            raise SelfRefused(f"A rewrite of {section} needs at least one line.")
        if len(kept) > SECTION_LIMITS.per_section:
            raise SelfRefused(f"A section holds at most {SECTION_LIMITS.per_section} traits; say it shorter.")
        checked_source(source)
        async with self.engine.begin() as connection:
            await self._lock(connection)
            await self._ration(connection, actor, turn_edits)
            before = [snapshot(row) for row in await self._active(connection, section)]
            await connection.execute(sql_text("""
                UPDATE assistant_self SET retired_at = now(), updated_at = now()
                WHERE assistant_id = :assistant_id AND section = :section AND retired_at IS NULL
            """), {"assistant_id": self.assistant_id, "section": section})
            added = (await connection.execute(sql_text(f"""
                INSERT INTO assistant_self (assistant_id, section, text, weight, source)
                SELECT :assistant_id, :section, unnest(CAST(:texts AS text[])), 0.5, :source
                RETURNING {ROW_FIELDS}
            """), {"assistant_id": self.assistant_id, "section": section, "texts": kept,
                   "source": source})).mappings().all()
            await self._record(connection, action="rewrite", trait_id=None,
                               before={"section": section, "traits": before},
                               after={"section": section, "traits": [snapshot(row) for row in added]},
                               actor=actor, reason=reason)
        return [trait(row) for row in added]

    async def events(self, limit: int = 50) -> list[SelfEvent]:
        """What has been done to this self, newest first."""
        async with self.engine.connect() as connection:
            rows = await connection.execute(sql_text(f"""
                SELECT {EVENT_FIELDS} FROM assistant_self_events
                WHERE assistant_id = :assistant_id
                ORDER BY at DESC, id DESC LIMIT :limit
            """), {"assistant_id": self.assistant_id, "limit": limit})
            return [SelfEvent.model_validate(row) for row in rows.mappings()]

    async def revert(self, event_id: int, *, actor: str) -> SelfEvent:
        """Take one change back, leaving an event of its own so the undo can be undone.

        An add is undone by retiring the trait it made, a retire by putting the trait back
        and an edit by restoring the words and the weight it had. A rewrite is undone whole:
        the lines it added leave and the lines it replaced come back.
        """
        async with self.engine.begin() as connection:
            await self._lock(connection)
            event = (await connection.execute(sql_text("""
                SELECT id, action, trait_id, before, after FROM assistant_self_events
                WHERE id = :id AND assistant_id = :assistant_id
            """), {"id": event_id, "assistant_id": self.assistant_id})).mappings().first()
            if event is None:
                raise SelfRefused("There is no change with that id to take back.")
            # A rewrite records a section rather than a row, and the two are undone in
            # different ways; the shape of what the change kept says which one it is.
            if isinstance(event["before"], dict) and "traits" in event["before"]:
                return await self._undo_section(connection, event, actor)
            return await self._undo_row(connection, event, actor)

    async def _undo_row(self, connection: AsyncConnection, event, actor: str) -> SelfEvent:
        if event["trait_id"] is None:
            raise SelfRefused("That change is about a trait that is gone, so there is nothing to put back.")
        row = (await connection.execute(sql_text(f"""
            SELECT {ROW_FIELDS} FROM assistant_self
            WHERE id = :id AND assistant_id = :assistant_id FOR UPDATE
        """), {"id": event["trait_id"], "assistant_id": self.assistant_id})).mappings().first()
        if row is None:
            raise SelfRefused("That trait is gone, so there is nothing to put back.")
        was, kept = snapshot(row), event["before"]
        if kept is None:
            # The change added this trait, so taking it back removes it from the self.
            restored = (await connection.execute(sql_text(f"""
                UPDATE assistant_self SET retired_at = now(), updated_at = now()
                WHERE id = :id RETURNING {ROW_FIELDS}
            """), {"id": row["id"]})).mappings().one()
        else:
            if row["retired_at"] is not None and kept["retired_at"] is None:
                await self._room(connection, row["section"])
            restored = (await connection.execute(sql_text(f"""
                UPDATE assistant_self
                SET text = :text, weight = :weight,
                    valid_until = CAST(:valid_until AS timestamptz),
                    retired_at = CAST(:retired_at AS timestamptz),
                    updated_at = now()
                WHERE id = :id RETURNING {ROW_FIELDS}
            """), {
                "id": row["id"], "text": kept["text"], "weight": kept["weight"],
                "valid_until": kept["valid_until"], "retired_at": kept["retired_at"],
            })).mappings().one()
        return await self._record(connection, action="revert", trait_id=row["id"], before=was,
                                  after=snapshot(restored), actor=actor,
                                  reason=f"undo of event {event['id']}")

    async def _undo_section(self, connection: AsyncConnection, event, actor: str) -> SelfEvent:
        kept = event["before"]
        section = kept.get("section") or (event["after"] or {}).get("section")
        if section is None:
            raise SelfRefused("That rewrite kept no section to put back.")
        was = [snapshot(row) for row in await self._active(connection, section)]
        await connection.execute(sql_text("""
            UPDATE assistant_self SET retired_at = now(), updated_at = now()
            WHERE assistant_id = :assistant_id AND section = :section AND retired_at IS NULL
        """), {"assistant_id": self.assistant_id, "section": section})
        restored = []
        for old in kept.get("traits") or ():
            row = await self._restore(connection, old)
            if row is not None:
                restored.append(snapshot(row))
        return await self._record(connection, action="revert", trait_id=None,
                                  before={"section": section, "traits": was},
                                  after={"section": section, "traits": restored},
                                  actor=actor, reason=f"undo of event {event['id']}")

    async def _restore(self, connection: AsyncConnection, kept: dict):
        """Put one row of an undone rewrite back the way it was, if it still exists."""
        values = {
            "id": kept.get("id"), "assistant_id": self.assistant_id,
            "text": kept["text"], "weight": kept["weight"], "valid_until": kept["valid_until"],
            "retired_at": kept["retired_at"],
        }
        return (await connection.execute(sql_text(f"""
            UPDATE assistant_self
            SET text = :text, weight = :weight,
                valid_until = CAST(:valid_until AS timestamptz),
                retired_at = CAST(:retired_at AS timestamptz),
                updated_at = now()
            WHERE id = :id AND assistant_id = :assistant_id
            RETURNING {ROW_FIELDS}
        """), values)).mappings().first()

    async def _lock(self, connection: AsyncConnection) -> None:
        """Hold one lock per assistant, so two edits at once cannot both pass a ceiling."""
        await connection.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:self))"),
                                 {"self": f"self:{self.assistant_id}"})

    async def _ration(self, connection: AsyncConnection, actor: str, turn_edits: int) -> None:
        """Refuse a change past the turn's, the day's or the night's allowance.

        The day measures what people and the reflection changed, which is why the count
        leaves out an administrator's repairs and the taking back of a change: an afternoon
        in the console must not use up the household's evening. The day is the database's
        day - the store keeps no timezone of its own, and one clock makes the ceiling the
        same for every caller.
        """
        # An administrator repairs a self from the console, outside any conversation, so
        # neither the turn's allowance nor the day's is theirs to spend.
        if actor.startswith("admin:"):
            return
        if turn_edits >= TURN_EDITS:
            raise SelfRefused("That is enough of a change for one turn; I will keep the rest for another time.")
        today = await connection.scalar(sql_text("""
            SELECT count(*) FROM assistant_self_events
            WHERE assistant_id = :assistant_id AND at >= date_trunc('day', now())
                AND action <> 'revert' AND actor NOT LIKE 'admin:%'
        """), {"assistant_id": self.assistant_id})
        if today >= DAY_EDITS:
            raise SelfRefused("That is enough of a change to myself for one day.")
        # There is one reflection a night, so the run's allowance is the night's.
        if actor == "reflection":
            tonight = await connection.scalar(sql_text("""
                SELECT count(*) FROM assistant_self_events
                WHERE assistant_id = :assistant_id AND actor = 'reflection'
                    AND at >= date_trunc('day', now())
            """), {"assistant_id": self.assistant_id})
            if tonight >= REFLECTION_EDITS:
                raise SelfRefused("That is enough reflection for one night; the rest can wait.")

    async def _room(self, connection: AsyncConnection, section: str) -> None:
        """Refuse a new trait that would overfill its section or the whole self."""
        counts = (await connection.execute(sql_text("""
            SELECT count(*) AS total, count(*) FILTER (WHERE section = :section) AS here
            FROM assistant_self
            WHERE assistant_id = :assistant_id AND retired_at IS NULL
                AND (valid_until IS NULL OR valid_until > now())
        """), {"assistant_id": self.assistant_id, "section": section})).mappings().one()
        if counts["here"] >= SECTION_LIMITS.per_section:
            raise SelfRefused(
                f"I already keep {SECTION_LIMITS.per_section} {section} traits; one of them has to go first.")
        if counts["total"] >= SECTION_LIMITS.per_assistant:
            raise SelfRefused(
                f"I already keep {SECTION_LIMITS.per_assistant} traits in all; one of them has to go first.")

    async def _kept(self, connection: AsyncConnection, trait_id: int):
        """One trait of this assistant that is still part of it, locked for the change."""
        row = (await connection.execute(sql_text(f"""
            SELECT {ROW_FIELDS} FROM assistant_self
            WHERE id = :id AND assistant_id = :assistant_id FOR UPDATE
        """), {"id": trait_id, "assistant_id": self.assistant_id})).mappings().first()
        if row is None:
            raise SelfRefused("I do not keep a trait with that id.")
        if row["retired_at"] is not None:
            raise SelfRefused("That trait is no longer part of me.")
        return row

    async def _active(self, connection: AsyncConnection, section: str):
        """The rows of one section that are still part of the self, oldest first."""
        rows = await connection.execute(sql_text(f"""
            SELECT {ROW_FIELDS} FROM assistant_self
            WHERE assistant_id = :assistant_id AND section = :section AND retired_at IS NULL
            ORDER BY id
        """), {"assistant_id": self.assistant_id, "section": section})
        return rows.mappings().all()

    async def _record(
        self, connection: AsyncConnection, *, action: str, actor: str, before: dict | None,
        after: dict | None, trait_id: int | None = None, reason: str | None = None,
        turn_id: int | None = None,
    ) -> SelfEvent:
        """Write the event of a change in the change's own transaction, never after it."""
        row = (await connection.execute(sql_text(f"""
            INSERT INTO assistant_self_events
                (assistant_id, trait_id, action, before, after, actor, reason, turn_id)
            VALUES (:assistant_id, :trait_id, :action, CAST(:before AS jsonb), CAST(:after AS jsonb),
                    :actor, :reason, :turn_id)
            RETURNING {EVENT_FIELDS}
        """), {
            "assistant_id": self.assistant_id, "trait_id": trait_id, "action": action,
            "before": json.dumps(before) if before is not None else None,
            "after": json.dumps(after) if after is not None else None,
            "actor": actor, "reason": reason, "turn_id": turn_id,
        })).mappings().one()
        return SelfEvent.model_validate(row)
