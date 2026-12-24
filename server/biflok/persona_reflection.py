"""Let an evolving assistant think about its day, and change itself a little.

A character that only ever changes when somebody tells it to is a list of instructions, not
a person. Once a day, after the hour the console sets, each evolving assistant reads its own
self, the day's conversations and the changes it has been making, and answers with a handful
of small things it has noticed about itself: a like it has picked up, an opinion that has
softened, a mood that will pass. The changes it proposes go through `SelfStore` like every
other change, so the actor is `reflection`, the guard against rewriting permissions holds
and every edit lands in the timeline where a person can see it and take it back.

The pass is rationed three times over: by the setting (off unless the console turns it on),
by the clock (one pass per assistant per day, stamped under `persona_reflection_state`) and
by `REFLECTION_EDITS` (five changes a night). A deployment that leaves it off costs nothing
at all, and a night that finds nothing to say changes nothing — which is the usual answer,
because a character that reinvents itself every night is not one anybody knows.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import re
from typing import Annotated, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from . import timeparse
from .config import Backend, Settings
# A run stamp is a run stamp: curation's reader already treats an unreadable one as never
# run, and there is no reason for a second way of reading the same string.
from .curation import parse_stamp
# A transcript and a day of conversation are read in the same zone, so they are read by the
# same helper rather than by a second copy of it.
from .episodes import zone_of
from .llm import ModelError, complete, unfenced
from .persona_render import render_self
from .persona_self import SelfEvent, SelfRefused, SelfStore, Trait
from .persona_vocab import REFLECTION_EDITS, SECTION_LIMITS, SECTIONS

logger = logging.getLogger(__name__)

KEY = "persona_reflection"
STATE_KEY = "persona_reflection_state"
WORKER = "worker"
ACTOR = "reflection"
SOURCE = "reflection"
DEFAULT_HOUR = 4
MAX_HOUR = 23
# A night reads yesterday and this morning, and no more of it than a person could hold in
# their head: forty exchanges and the last twenty things they did to themselves.
WINDOW_HOURS = 24
MAX_TURNS = 40
MAX_EVENTS = 20
# The day is written into the prompt as prose, so it is cut to what a model reads easily.
# The end of the day is kept, because that is what the day turned into.
DAY_LIMIT = 4000
OMITTED = "[earlier in the day left out]"
# An answer that proposes more than this is not a reflection; it is a model running away.
MAX_PROPOSED = 20
DEFAULT_WEIGHT = 0.5
REASON = "tonight's reflection"
TIMEOUT = 60.0
MAX_TOKENS = 700
# A day is the smallest unit anything here moves in, so a pass every few minutes is enough
# to catch the hour without asking the database more often than the schedule needs.
REFRESH_SECONDS = 300
UPSERT_SETTINGS = """
    INSERT INTO settings (key, value, updated_by)
    VALUES (:key, CAST(:value AS jsonb), :author)
    ON CONFLICT (key) DO UPDATE SET
        value = EXCLUDED.value,
        updated_at = now(),
        updated_by = EXCLUDED.updated_by
"""

Action = Literal["add", "change", "drop"]

# What the night is for, in the words the model reads first. The shape of the answer is
# spelled out beside it, because a reflection that answers in prose cannot be applied.
INSTRUCTION = (
    "Reflect like a person at the end of a day. Propose at most 5 small changes to your self "
    "that today's conversations earned: a new like, a softened opinion, a passing mood (with "
    "until), a relationship detail. Return none if nothing changed."
)
INSTRUCTIONS = (
    f"{INSTRUCTION}\n"
    "Return only JSON, with no text around it and no other keys:\n"
    "- edits: at most five changes. Each has action, which is add, change or drop.\n"
    "- An add has section and text: one line about yourself, at most "
    f"{SECTION_LIMITS.per_text} characters, such as \"I have started to like jazz\".\n"
    "- A change has id, which is the number beside a trait, and a new text or a new weight "
    "between 0 and 1, or both.\n"
    "- A drop has id and why the trait is no longer part of you.\n"
    "- Anything that passes also has until: a date such as 2026-06-02, or words such as "
    "Friday, tomorrow or next week, after which it is no longer true. Leave until out of "
    "anything that stays true.\n"
    "- Every edit has a short reason, in your own words.\n"
    f"The sections are: {', '.join(SECTIONS)}.\n"
    "Never propose anything about your permissions, your safety rules or your tools: those "
    "are not part of your character, and they cannot change."
)


class ReflectionSettings(BaseModel):
    """When a deployment reflects: at four in the morning, and not at all until asked."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    hour: int = Field(default=DEFAULT_HOUR, ge=0, le=MAX_HOUR)


class Edit(BaseModel):
    """One small change a night's reflection proposes to the self.

    The fields are optional because the three actions need different ones; which ones an
    action owes is checked when it is applied, so a night that proposes one malformed change
    still gets the rest of them made.
    """

    model_config = ConfigDict(extra="forbid")

    action: Action
    id: int | None = None
    section: str | None = None
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SECTION_LIMITS.per_text)
    ] | None = None
    weight: float | None = Field(default=None, ge=0, le=1)
    until: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None


class Reflection(BaseModel):
    """What one night answered: the changes it noticed, and nothing else."""

    model_config = ConfigDict(extra="forbid")

    edits: list[Edit] = Field(default_factory=list, max_length=MAX_PROPOSED)


class Model(Protocol):
    """Whatever answers a reflection: the deployment's primary backend, or a stub in a test."""

    async def complete(self, messages: list[dict[str, str]], *, max_tokens: int = MAX_TOKENS) -> str: ...


class PrimaryModel:
    """The configured primary backend, asked once a night for a little JSON.

    The reflection is the assistant talking to itself, with no turn and no person waiting on
    it, so it goes to the primary exactly as a turn's first attempt would and takes whatever
    the model answers.
    """

    def __init__(self, client: httpx.AsyncClient, backend: Backend) -> None:
        self.client = client
        self.backend = backend

    async def complete(self, messages: list[dict[str, str]], *, max_tokens: int = MAX_TOKENS) -> str:
        return await complete(self.client, self.backend, messages, TIMEOUT, max_tokens=max_tokens,
                              thinking=False)


def stored_settings(value: dict | None) -> dict:
    """Read a stored section as the fields the setting owns, ignoring anything else."""
    stored = value or {}
    return {
        "enabled": stored.get("enabled", False),
        "hour": stored.get("hour", DEFAULT_HOUR),
    }


def stored_reflection(value: dict | None) -> ReflectionSettings | None:
    """Return the saved schedule, or nothing when its value cannot be read."""
    try:
        return ReflectionSettings.model_validate(stored_settings(value))
    except ValidationError:
        return None


def stored_stamps(value: dict | None) -> dict[str, datetime]:
    """Read the run stamps under the state key: the night each assistant last reflected on."""
    stored = (value or {}).get("last_run_at")
    if not isinstance(stored, dict):
        return {}
    stamps = {}
    for assistant_id, stamp in stored.items():
        parsed = parse_stamp(stamp)
        if parsed is not None:
            stamps[str(assistant_id)] = parsed
    return stamps


async def read_reflection(engine: AsyncEngine) -> ReflectionSettings:
    """The saved reflection schedule, off when nothing is stored or it cannot be read."""
    async with engine.connect() as connection:
        row = (await connection.execute(
            text("SELECT value FROM settings WHERE key = :key"), {"key": KEY},
        )).mappings().one_or_none()
    if row is None:
        return ReflectionSettings()
    settings = stored_reflection(row["value"])
    if settings is None:
        logger.warning("Biflok could not read the saved reflection schedule; reflections are paused")
        return ReflectionSettings()
    return settings


def due(
    settings: ReflectionSettings, last_run_at: datetime | None, now: datetime, zone: str | None = None,
) -> bool:
    """Whether tonight is owed: past the hour where the house lives, and not yet reflected on.

    The hour is the house's rather than the database's, because "four in the morning" is a
    time in a kitchen and not a time in UTC, and a day is the date there. A stamp from the
    future means the clock moved under us, and the night is treated as unspent rather than
    waited out until the stamp catches up.
    """
    if not settings.enabled:
        return False
    local = now.astimezone(zone_of(zone))
    if local.hour < settings.hour:
        return False
    if last_run_at is None or last_run_at > now:
        return True
    return last_run_at.astimezone(local.tzinfo).date() < local.date()


def titled(assistant_id: str) -> str:
    """An assistant id as the name its self is written with: "old-mate" is Old Mate."""
    return " ".join(word.capitalize() for word in re.split(r"[-_\s]+", assistant_id) if word)


def words_of(kept: dict | None) -> str:
    """What a change kept, as words the next night can read it by: a trait, or a section."""
    if not kept:
        return ""
    if kept.get("text"):
        return f"\"{kept['text']}\""
    if kept.get("section"):
        return f"the {kept['section']} section"
    return ""


def render_events(events: list[SelfEvent]) -> str:
    """The last changes to the self, newest first, one line each."""
    lines = []
    for event in events:
        kept = words_of(event.after if isinstance(event.after, dict) else None) or words_of(
            event.before if isinstance(event.before, dict) else None)
        line = f"- {event.at:%Y-%m-%d %H:%M} {event.actor} {event.action}"
        if kept:
            line = f"{line} {kept}"
        if event.reason:
            line = f"{line} ({event.reason})"
        lines.append(line)
    return "\n".join(lines)


def listed(traits: list[Trait]) -> str:
    """The traits as the ids a change or a drop has to name them by."""
    lines = []
    for trait in traits:
        about = f" about {trait.about_person}" if trait.about_person else ""
        lines.append(f"{trait.id}: {trait.section}{about} - {trait.text} (weight {trait.weight:g})")
    return "\n".join(lines)


def capped(day: str, limit: int = DAY_LIMIT) -> str:
    """The day cut to what a reflection reads: its end, from the start of a whole line."""
    if len(day) <= limit:
        return day
    kept = day[-limit:]
    whole = kept.partition("\n")[2]
    return f"{OMITTED}\n{whole or kept}"


def render_turns(rows, zone: str | None = None) -> str:
    """A day of turns as one line per message, oldest first, in the house's own time."""
    place = zone_of(zone)
    lines = []
    for row in rows:
        stamp = row["created_at"].astimezone(place).strftime("%H:%M")
        if row["user_text"]:
            lines.append(f"{stamp} {row['person'] or 'Someone'}: {row['user_text']}")
        if row["reply_text"]:
            lines.append(f"{stamp} You: {row['reply_text']}")
    return capped("\n".join(lines))


def material(
    name: str, traits: list[Trait], events: list[SelfEvent], day: str,
) -> str:
    """Everything one night reads before it answers: its self, its ids, its day, its changes."""
    return "\n\n".join((
        f"Your self as it reads now:\n{render_self(name, traits, None)}",
        f"Your traits, with the ids a change or a drop needs:\n{listed(traits) or 'None yet.'}",
        f"Today's conversations:\n{day or 'Nobody spoke to you today.'}",
        f"Your last changes to yourself:\n{render_events(events) or 'Nothing has changed yet.'}",
    ))


async def evolving_assistants(engine: AsyncEngine) -> list[str]:
    """The assistants whose character grows, in a fixed order so a pass is reproducible."""
    async with engine.connect() as connection:
        rows = await connection.scalars(text(
            "SELECT assistant_id FROM assistant_modes WHERE mode = 'evolving' ORDER BY assistant_id"
        ))
        return list(rows)


async def day_turns(engine: AsyncEngine, assistant_id: str) -> list:
    """The last day of one assistant's turns, newest first and no more than a night's worth.

    The newest are the ones kept when a busy day runs past the limit, because the evening is
    what an end-of-day reflection is about. A name comes from the person's profile, and the
    key stands in when they have none.
    """
    async with engine.connect() as connection:
        rows = await connection.execute(text("""
            SELECT t.created_at, t.user_text, t.reply_text,
                   COALESCE(p.display_name, t.person_key) AS person
            FROM conversation_turns t LEFT JOIN people p ON p.key = t.person_key
            WHERE t.assistant_id = :assistant_id
                AND t.created_at >= now() - make_interval(hours => :hours)
            ORDER BY t.created_at DESC, t.id DESC LIMIT :limit
        """), {"assistant_id": assistant_id, "hours": WINDOW_HOURS, "limit": MAX_TURNS})
        return list(rows.mappings())[::-1]


async def claim(
    engine: AsyncEngine, assistant_id: str, *, now: datetime | None = None, zone: str | None = None,
) -> bool:
    """Take a night's reflection for one assistant, or say it has already been had.

    The lock, the read of the setting and the stamp are one transaction, so two workers
    cannot both decide the night is unspent; the stamp is written before the model is asked,
    which is what keeps a second pass on the same day from costing a second answer. A night
    that ends badly stays spent: a reflection that failed is worth catching tomorrow, not
    worth retrying until it works.
    """
    stamp = now or datetime.now(timezone.utc)
    async with engine.begin() as connection:
        taken = await connection.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(CAST(:name AS text)))"),
            {"name": f"{KEY}:{assistant_id}"},
        )
        if not taken:
            return False
        rows = await connection.execute(text(
            "SELECT key, value FROM settings WHERE key IN (:key, :state_key)"
        ), {"key": KEY, "state_key": STATE_KEY})
        stored = {row["key"]: row["value"] for row in rows.mappings()}
        settings = stored_reflection(stored.get(KEY)) or ReflectionSettings()
        stamps = stored_stamps(stored.get(STATE_KEY))
        if not due(settings, stamps.get(assistant_id), stamp, zone):
            return False
        value = {"last_run_at": {
            **{key: moment.isoformat() for key, moment in stamps.items()},
            assistant_id: stamp.isoformat(),
        }}
        await connection.execute(text(UPSERT_SETTINGS), {
            "key": STATE_KEY, "value": json.dumps(value, separators=(",", ":"), ensure_ascii=False),
            "author": WORKER,
        })
    return True


def until_of(edit: Edit, zone: str | None, now: datetime | None) -> datetime | None:
    """When a passing trait stops being true, read the way a person's "until" is read."""
    if edit.until is None:
        return None
    resolved = timeparse.resolve_until(edit.until, zone_of(zone), now)
    if resolved is None:
        raise SelfRefused(f"I could not tell when {edit.until!r} ends, so I left that change out.")
    return resolved


async def apply_edit(
    store: SelfStore, edit: Edit, *, zone: str | None = None, now: datetime | None = None,
) -> Trait:
    """Make one proposed change through the store, as the reflection every change is filed under.

    The store is the only door: it checks the section, the words, the ceilings, the day's
    ration and the guard against a trait about permissions, and it records the change in the
    same transaction. What it refuses is raised as `SelfRefused`, which the night skips.
    """
    reason = edit.reason or REASON
    if edit.action == "add":
        if edit.section is None or edit.text is None:
            raise SelfRefused("An added trait says which section it belongs to and what it says.")
        return await store.add(
            edit.section, edit.text, actor=ACTOR, source=SOURCE,
            weight=DEFAULT_WEIGHT if edit.weight is None else edit.weight,
            reason=reason, valid_until=until_of(edit, zone, now),
        )
    if edit.id is None:
        raise SelfRefused(f"A change that {edit.action}s a trait has to say which one, by its id.")
    if edit.action == "change":
        if edit.text is None and edit.weight is None:
            raise SelfRefused("A change says what to change: new words or a new weight.")
        return await store.change(edit.id, text=edit.text, weight=edit.weight, actor=ACTOR, reason=reason)
    return await store.retire(edit.id, actor=ACTOR, reason=reason)


async def reflect(
    engine: AsyncEngine, assistant_id: str, model: Model, *,
    zone: str | None = None, now: datetime | None = None,
) -> dict:
    """Ask one assistant what its day did to it, and make the changes it noticed.

    An answer that does not validate changes nothing and is said so in the log: a night is
    not worth retrying, and an assistant whose model cannot hold a shape is better left as
    it is than edited by whatever could be scraped out of the answer.
    """
    store = SelfStore(engine, assistant_id)
    traits = await store.list()
    events = await store.events(limit=MAX_EVENTS)
    day = render_turns(await day_turns(engine, assistant_id), zone)
    try:
        answer = await model.complete([
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": material(titled(assistant_id), traits, events, day)},
        ], max_tokens=MAX_TOKENS)
        reflection = Reflection.model_validate_json(unfenced(answer))
    except (ModelError, ValidationError) as error:
        logger.warning("The reflection for %s answered nothing usable: %s", assistant_id, type(error).__name__)
        return {"outcome": "unusable", "edits": 0, "refused": 0}
    if len(reflection.edits) > REFLECTION_EDITS:
        logger.info("The reflection for %s proposed %d changes; the first %d were made",
                    assistant_id, len(reflection.edits), REFLECTION_EDITS)
    made = refused = 0
    for edit in reflection.edits[:REFLECTION_EDITS]:
        try:
            await apply_edit(store, edit, zone=zone, now=now)
        except SelfRefused as error:
            refused += 1
            logger.info("The reflection for %s left a change out: %s", assistant_id, error)
        else:
            made += 1
    logger.info("persona.reflection assistant=%s proposed=%d applied=%d refused=%d",
                assistant_id, len(reflection.edits), made, refused)
    return {"outcome": "ok", "edits": made, "refused": refused}


async def reflection_pass(
    engine: AsyncEngine, model: Model, *, now: datetime | None = None, zone: str | None = None,
) -> dict:
    """Reflect once for every evolving assistant whose night has come.

    A deployment that has not turned this on, and an assistant that is still static, are
    both left exactly as they were: no model is asked and nothing is written.
    """
    stamp = now or datetime.now(timezone.utc)
    settings = await read_reflection(engine)
    if not settings.enabled:
        return {"ran": False, "assistants": {}}
    outcomes = {}
    for assistant_id in await evolving_assistants(engine):
        if not await claim(engine, assistant_id, now=stamp, zone=zone):
            continue
        outcomes[assistant_id] = await reflect(engine, assistant_id, model, zone=zone, now=stamp)
    return {"ran": bool(outcomes), "assistants": outcomes}


class ReflectionLoop:
    """Reflect on each evolving assistant's day, beside the queue rather than inside it.

    A reflection waits on a model, so it runs as its own task: a reminder due at four in the
    morning is not held up by a night's thinking. The pass reads the setting itself, so the
    console can turn it on without restarting the worker, and a worker with no model
    configured hears so once instead of every few minutes.
    """

    def __init__(
        self, engine: AsyncEngine, *, client: httpx.AsyncClient | None = None,
        backend: Backend | None = None,
        refresh_seconds: float = REFRESH_SECONDS,
    ) -> None:
        self.engine = engine
        self.client = client
        self.backend = backend
        self.refresh_seconds = refresh_seconds
        self.reported_off = False

    async def run(self, stopping: asyncio.Event) -> None:
        while not stopping.is_set():
            await self.run_once()
            try:
                await asyncio.wait_for(stopping.wait(), self.refresh_seconds)
            except TimeoutError:
                continue

    async def run_once(self) -> None:
        """One pass, with the primary backend and the house's own timezone."""
        try:
            settings = Settings.from_env()
        except (KeyError, ValueError):
            if not self.reported_off:
                logger.info("Biflok has no model configured; reflections are off in this worker")
                self.reported_off = True
            return
        if self.client is None:
            self.client = httpx.AsyncClient(trust_env=False)
        try:
            await reflection_pass(self.engine, PrimaryModel(self.client, self.backend or settings.primary),
                                  zone=settings.timezone)
        except SQLAlchemyError:
            logger.warning("Biflok could not reflect on an assistant's day; retrying later")

    async def close(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            await client.aclose()
