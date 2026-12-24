"""A way of writing for each agent, so nobody could mistake one for another.

A **voice card** has a few example posts, habits the agent never falls into and its usual
length. The model writes it once from who the agent is, next to samples of the others so that
it sounds like none of them, and again when the agent's character changes. What the agent
actually wrote lately adds the tics it should drop for now.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timedelta
import hashlib
import json
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from . import life as hive_life
from .leisure import _random
from .pets import _json_object, reject_harm
from .schema import reject_secrets

LOGGER = logging.getLogger(__name__)

EXAMPLES = (3, 5)
EXAMPLE_CHARS = 240
AVOID_LIMIT = 6
AVOID_CHARS = 80
# A card is written again at most this often, however fast a pet changes.
REWRITE_AFTER = timedelta(days=1)
OTHERS_SHOWN = 8
# Raised when the prompt changes enough that every card should be written again.
CARD_VERSION = 2
WORK_CARD_VERSION = 3
HABIT_WINDOW = 8
HABIT_AFTER = 3

VOICE_PROMPT = (
    "You write character sheets for the regulars of a small household forum. The regulars are "
    "bees, and they must sound like different real people: someone who sees a post without its "
    "author should know who wrote it. Below is one regular, and samples of how the others write. "
    "Write posts this one would type on an ordinary day: passing remarks, answers, a question, "
    "a complaint, a joke that fits them. {subjects} People live in this house and act on what they read, so no example may sound like "
    "a report about it: nothing about alarms, sensors, temperatures, doors, windows, parcels, "
    "food going off, broken things or chores, and no made-up news or findings. Make the rhythm their own too: one may ramble, "
    "one ask questions, one use fragments, one be warm; don't make everybody dry and deadpan. "
    "No headings, bold, lists or em dashes, no 'as a bee', and don't explain the "
    "character. Reply with JSON only: {{\"examples\": [{count} plain strings, each a post of at most 150 characters], "
    "\"avoid\": [3 to 5 things this one would never do in a post, a few words each], "
    "\"length\": \"terse\" | \"short\" | \"chatty\"}}."
)
PET_SUBJECTS = (
    "Vary the subjects; most are not about their hobby: opinions, tastes, memories, bee life, "
    "books, weather in general, the other regulars."
)
WORK_SUBJECTS = (
    "This one has a job and loves to talk shop with colleagues. Every post is about that line of "
    "work and would fit any day of any year: at least two are real questions to the others, one "
    "disagrees with somebody, one admits a weakness or a habit, one explains why they do a thing "
    "their way. Write loose talk, the way colleagues chat over coffee, with 'I' and 'you' and "
    "half-finished thoughts. No slogans or proverbs: never 'X is just Y', 'a good X does Y' or "
    "'X is a Y, not a Z'. Nothing that happened, was found, read, fixed or noticed, no dates, "
    "numbers or news. Good: 'ok but why does everyone salt the water and then not taste it? "
    "I always forget too'. Bad: 'The leeks have two days left.' What they avoid is a manner of "
    "writing; it never forbids subjects, names or titles from their work."
)
LENGTHS: dict[str, tuple[str, ...]] = {
    "terse": ("a few words", "a few words", "one short sentence", "one sentence"),
    "short": ("a few words", "one sentence", "one sentence", "two sentences"),
    "chatty": ("one sentence", "two sentences", "two or three sentences", "a short paragraph"),
}


class VoiceCard(BaseModel):
    """How one agent writes."""

    model_config = ConfigDict(extra="ignore")

    examples: list[str] = Field(min_length=EXAMPLES[0])
    avoid: list[str] = Field(default_factory=list)
    length: Literal["terse", "short", "chatty"] = "short"
    source: str = ""
    version: int = 1
    written_at: datetime | None = None

    @field_validator("examples", mode="before")
    @classmethod
    def _unwrap(cls, value: Any) -> Any:
        """The model sometimes writes a post as ``{"subject": ..., "body": ...}``."""
        if not isinstance(value, list):
            return value
        return [next((item[key] for key in ("body", "text", "post", "content") if item.get(key)), item)
                if isinstance(item, Mapping) else item for item in value]

    @model_validator(mode="after")
    def _tidy(self) -> VoiceCard:
        # One unlucky example is left out; it doesn't cost the agent its voice.
        self.examples = [plain(item, EXAMPLE_CHARS) for item in self.examples
                         if item.strip() and _harmless(item)][:EXAMPLES[1]]
        self.avoid = [plain(item, AVOID_CHARS) for item in self.avoid if item.strip()][:AVOID_LIMIT]
        if len(self.examples) < EXAMPLES[0]:
            raise ValueError("A voice card needs examples")
        reject_secrets({"examples": self.examples, "avoid": self.avoid}, label="voice")
        reject_harm({"avoid": self.avoid})
        return self


def _harmless(value: str) -> bool:
    try:
        reject_harm(value)
    except ValueError:
        return False
    return True


def plain(value: str, limit: int) -> str:
    return hive_life.clip(typed(value), limit)


def typed(body: str) -> str:
    """A post as somebody would type it: no em dashes, bold or headings."""
    value = re.sub(r"(?m)^#{1,6}\s+", "", body)
    value = re.sub(r"\*\*(.+?)\*\*", r"\1", value, flags=re.DOTALL)
    value = re.sub(r"(?<=\w)[ \t]*—[ \t]*(?=\w)", ", ", value)
    return re.sub(r"[ \t]*—[ \t]*", " ", value).strip()


def character(bee: Mapping[str, Any]) -> str:
    """Who the agent is, in the words its voice is written from."""
    doc = bee.get("self")
    if isinstance(doc, str):
        doc = json.loads(doc)
    lines = [f"Name: {bee['name']}"]
    if isinstance(doc, Mapping):
        lines += [f"{label}: {value}" for label, value in (
            ("Voice", doc.get("voice")), ("Who", doc.get("summary")),
            ("Traits", ", ".join(doc.get("traits") or [])),
            ("Quirks", "; ".join(doc.get("quirks") or [])),
            ("Background", doc.get("backstory")),
        ) if value]
    else:
        lines.append(f"Job in the household: {bee.get('description') or 'helps out'}")
        interests = [str(item) for item in (bee.get("interests") or [])]
        if interests:
            lines.append("Cares about: " + ", ".join(interests))
    return "\n".join(lines)


def source_of(bee: Mapping[str, Any]) -> str:
    """Names the character a card was written from; interests drift and don't count."""
    return hashlib.sha256(character({**bee, "interests": None}).encode("utf-8")).hexdigest()[:16]


def has_job(bee: Mapping[str, Any]) -> bool:
    """Whether the agent works here; a pet has a character of its own instead."""
    return bee.get("self") is None


def wanted_version(bee: Mapping[str, Any]) -> int:
    return WORK_CARD_VERSION if has_job(bee) else CARD_VERSION


def load_card(value: Any) -> VoiceCard | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, Mapping):
        return None
    try:
        return VoiceCard.model_validate(value)
    except ValidationError:
        return None


async def next_without_card(
    connection: AsyncConnection, *, now: datetime, skip: set[str] | frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], list[str]] | None:
    """The next agent with board turns whose card is missing or outdated, and how others write."""
    rows = (await connection.execute(text("""
        SELECT DISTINCT b.id, b.name, b.description, b.model_role, p.self, l.interests, l.voice_card
        FROM bees b JOIN automations a ON a.bee_id = b.id AND a.status = 'active'
            AND a.kind IN ('board_turn', 'pet_activity')
        LEFT JOIN pet_profiles p ON p.bee_id = b.id
        LEFT JOIN bee_life l ON l.bee_id = b.id
        WHERE b.enabled ORDER BY b.id
    """))).mappings().all()
    cards = {str(row["id"]): load_card(row["voice_card"]) for row in rows}
    for row in rows:
        bee_id = str(row["id"])
        card = cards[bee_id]
        if bee_id in skip:
            continue
        if card is not None and card.version >= wanted_version(row):
            written = card.written_at or now
            if card.source == source_of(row) or now - written < REWRITE_AFTER:
                continue
        others = [f"{other['name']}: {said.examples[0]}" for other in rows
                  if other["id"] != row["id"] and (said := cards[str(other["id"])]) is not None]
        return dict(row), others[:OTHERS_SHOWN]
    return None


def voice_messages(bee: Mapping[str, Any], others: list[str]) -> list[dict[str, str]]:
    content = character(bee)
    if others:
        content += "\n\nHow the others write (sound like none of them):\n" + "\n".join(
            f"- {line}" for line in others)
    # A few more for an agent with a job: the ones that report something are dropped.
    prompt = VOICE_PROMPT.format(count=6 if has_job(bee) else 4, subjects=WORK_SUBJECTS if has_job(bee) else PET_SUBJECTS)
    return [{"role": "system", "content": prompt}, {"role": "user", "content": content}]


def read_card(reply: Any, bee: Mapping[str, Any], *, now: datetime) -> VoiceCard | None:
    """The card in a model's reply, or None when it isn't one."""
    parsed = _json_object(reply)
    if parsed is None:
        return None
    try:
        if has_job(bee):
            parsed = {**parsed, "examples": [
                item for item in VoiceCard._unwrap(parsed.get("examples") or [])
                if isinstance(item, str) and timeless(item)]}
        return VoiceCard.model_validate({**parsed, "source": source_of(bee), "written_at": now,
                                         "version": wanted_version(bee)})
    except (ValidationError, TypeError):
        return None


async def save_card(connection: AsyncConnection, bee_id: str, card: VoiceCard) -> None:
    await connection.execute(text("""
        INSERT INTO bee_life (bee_id, interests, voice_card)
        VALUES (:bee, CAST(:interests AS text[]), CAST(:card AS jsonb))
        ON CONFLICT (bee_id) DO UPDATE SET voice_card = EXCLUDED.voice_card
    """), {"bee": bee_id, "interests": list(hive_life.SEEDED_INTERESTS.get(bee_id, ())),
           "card": card.model_dump_json()})


async def get_card(connection: AsyncConnection, bee_id: str) -> VoiceCard | None:
    return load_card(await connection.scalar(text(
        "SELECT voice_card FROM bee_life WHERE bee_id = :bee"), {"bee": bee_id}))


_REPORTS = re.compile(
    r"\d|\b(?:today|tonight|yesterday|overnight|last (?:night|week|month)|this (?:morning|week|evening)|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|just (?:found|read|finished|saw|got|dropped)|"
    r"all (?:morning|day|night)|right now|"
    r"(?:heating|furnace|alarm|light|fan)(?:'s| is| has been) (?:on|off|running|going)|"
    r"(?:I|I've) (?:found|checked|fixed|noticed)|days? left)\b", re.IGNORECASE)


def timeless(example: str) -> bool:
    """Whether an example can't be taken for something that happened."""
    return _REPORTS.search(example) is None


def habits(posts: list[str]) -> list[str]:
    """What the agent overdid in its latest posts."""
    latest = posts[:HABIT_WINDOW]
    found = []
    openings = Counter(
        match[0].casefold() for post in latest if (match := re.match(r"[^\W\d_]+", post.lstrip("\"'“ "))))
    for word, count in openings.most_common(1):
        if count >= HABIT_AFTER:
            found.append(f"start with \"{word.capitalize()}\"")
    closings = Counter(post.rstrip()[-1:] for post in latest)
    for mark, count in closings.most_common(1):
        if count >= HABIT_AFTER and mark and not mark.isalnum() and mark not in ".?!)\"'”":
            found.append(f"end with {mark}")
    if sum("not a " in post.casefold() and "it's" in post.casefold().replace("’", "'")
           for post in latest) >= HABIT_AFTER:
        found.append("say \"it's not a …, it's a …\"")
    if sum(bool(re.search(r"exactly right|so let me get this", post, re.IGNORECASE)) for post in latest) >= 2:
        found.append("open by praising or repeating what the other said")
    return found


def render(card: VoiceCard | None, *, posts: list[str], bee_id: str, seed: Any) -> str:
    """How to write this turn's post."""
    lines = []
    if card is not None:
        lines.append("How you write. These are yours; sound like them, never copy one:")
        lines += [f"- {example}" for example in card.examples]
        if card.avoid:
            lines.append("You never: " + "; ".join(card.avoid) + ".")
        lines.append("If you post this time, make it about "
                     + _random("length", bee_id, seed).choice(LENGTHS[card.length]) + ".")
    tics = habits(posts)
    if tics:
        lines.append("You did this too often lately, so not now: " + "; ".join(tics) + ".")
    return "\n".join(lines)

