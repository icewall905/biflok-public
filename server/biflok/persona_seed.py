"""Seed an evolving assistant's self from the fixed prompt it used to answer with.

Switching an assistant to evolving replaces a paragraph of character somebody wrote with
rows the model grows itself, and an assistant that began that way with an empty self
would not sound like itself at all: the first turn would greet the house as nobody. So
the prompt it has been answering with is asked, once, to separate its character from its
rules, and the character becomes the first rows of the self.

The rules never come across. How to speak, what is child-safe and what the tools do are
`GUARDRAILS` now, appended after the self and beyond any writer's reach, so a seeded
trait that only repeated one would repeat a rule the model must not be able to rewrite.
What the model will not give up cleanly - a failed call, JSON that does not parse, a plan
that is all rules - falls back to the opening of the prompt as one identity row, because a
plain first trait is better than no self at all.

Nothing here decides *whether* an assistant evolves: the caller switches the mode and
seeds afterwards, which is why the only question asked of the store is whether it is
still empty.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from . import assistants, db
from .llm import ModelError, backends, complete, unfenced
from .persona_self import SelfRefused, SelfStore
from .persona_vocab import SECTION_LIMITS, SECTIONS, guard_hit

logger = logging.getLogger(__name__)

# Seeding happens while an administrator waits for the switch to finish, so the one call
# is given a generous window and no second attempt: the fallback is already good enough.
TIMEOUT = 30.0
# A prompt splits into more traits than a turn's reply: this is the one call that writes a
# whole character at once.
MAX_TOKENS = 1200

# Where a seeded trait says it came from, in the row and in the timeline the console shows.
ACTOR = "seed"
REASON = "Seeded from the fixed prompt"

INSTRUCTIONS = (
    "Split an assistant's fixed prompt into the parts of its character. "
    'Return only JSON: {"traits": [{"section": "...", "text": "...", "weight": 0.5}]}. '
    f"section is one of: {', '.join(SECTIONS)}. "
    f"Each text is one short sentence or predicate about the assistant itself, at most {SECTION_LIMITS.per_text} "
    "characters, in plain prose with no markdown. weight says how central the trait is, from 0 to 1. "
    "Leave out every sentence that is a rule about how to speak or write, about what is safe, or about what the "
    "assistant's tools do: those are fixed elsewhere and are not part of its character. "
    "Leave out anything the prompt does not say, and return no traits rather than invent a character."
)


class SeedTrait(BaseModel):
    """One line of character a model found in a fixed prompt."""

    model_config = ConfigDict(extra="forbid")

    section: str
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    # How central the trait is. The range is not checked here: the store checks it for
    # every writer, and a trait that arrives with a number out of bounds is skipped with
    # the rest of the store's refusals rather than failing the whole plan.
    weight: float = 0.5

    @field_validator("section")
    @classmethod
    def normalised(cls, value: str) -> str:
        """A section as the vocabulary spells it, so a capital letter does not lose the trait."""
        return value.strip().lower()


class SeedPlan(BaseModel):
    """What a model made of a prompt: the traits it found, in the order it found them."""

    model_config = ConfigDict(extra="forbid")

    traits: list[SeedTrait] = Field(default_factory=list)


async def static_prompt(state, assistant_id: str) -> str | None:
    """The fixed text an assistant answers with today, or nothing when it has none.

    A saved profile carries its own prompt. The default assistant is the house's own, with
    no profile to hang a character on: its text is the one edited in the console, which is
    the latest config revision.
    """
    if assistant_id == assistants.DEFAULT_ASSISTANT:
        config = await db.active_config(state.db)
        return config["system_prompt"]
    return await assistants.system_prompt(state.db, assistant_id)


async def asked(state, prompt: str) -> SeedPlan | None:
    """Ask the model once to split a prompt into its character, or nothing if it could not.

    A model that is unreachable and a model that answers with prose are the same thing
    here: neither gives traits, and the caller has somewhere to go instead. The failure
    reason is logged rather than raised, since a seed is an improvement, not a step a
    caller has to hear about.
    """
    client = getattr(state, "client", None)
    if client is None:
        logger.info("persona.seed outcome=no_client")
        return None
    # The backend a turn would use first, so a resting primary is passed over here too.
    backend = backends(state.settings)[0][1]
    try:
        raw = await complete(client, backend, [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps({"prompt": prompt}, ensure_ascii=False)},
        ], TIMEOUT, max_tokens=MAX_TOKENS, thinking=False)
        return SeedPlan.model_validate_json(unfenced(raw))
    except (ModelError, ValidationError) as error:
        logger.info("persona.seed outcome=%s prompt_chars=%s", type(error).__name__, len(prompt))
        return None


async def kept_traits(store: SelfStore, plan: SeedPlan) -> int:
    """Store what the model found, and count the traits that stayed.

    A line the self cannot take is skipped rather than ending the seed: a section it has
    no place for, a rule that slipped past the instruction, a relationship with nobody to
    be about, one section past its ceiling. Losing a whole character to one bad line would
    be the worse outcome, and the count that comes back says whether anything survived.
    """
    kept = 0
    sections: dict[str, int] = {}
    for found in plan.traits:
        if found.section not in SECTIONS or guard_hit(found.text):
            continue
        # The ceilings are the store's, read here only so a full section ends in a skip
        # instead of a refusal on every row after it.
        if kept >= SECTION_LIMITS.per_assistant or sections.get(found.section, 0) >= SECTION_LIMITS.per_section:
            continue
        try:
            await store.add(found.section, found.text, actor=ACTOR, source="seed",
                            weight=found.weight, reason=REASON)
        except SelfRefused as error:
            logger.info("persona.seed skipped section=%s reason=%s", found.section, error)
            continue
        sections[found.section] = sections.get(found.section, 0) + 1
        kept += 1
    return kept


async def seeded_from_text(store: SelfStore, prompt: str) -> int:
    """Keep the opening of the prompt as one identity row when the model gave nothing.

    The character is already written down, so its first line or two read as who the
    assistant is until it grows a proper self. It is the heaviest row it has, because for
    now it is the whole of it, and it is read as one line because a trait is spoken aloud.
    """
    opening = " ".join(prompt.split())[:SECTION_LIMITS.per_text]
    try:
        await store.add("identity", opening, actor=ACTOR, source="seed", weight=1.0, reason=REASON)
    except SelfRefused as error:
        # A prompt whose opening is itself a rule - a house that wrote about its tools
        # first - has nothing the self may keep, and an empty self is the honest result.
        logger.warning("persona.seed outcome=refused reason=%s", error)
        return 0
    return 1


async def seed_from_prompt(state, assistant_id: str) -> int:
    """Fill an assistant's empty self from the fixed prompt it used to answer with.

    Called once, by whoever turns the mode to evolving, before that assistant's next turn.
    A self that already holds anything at all - active or retired - is left exactly as it
    is, so switching the mode off and on again never rewrites a character that has grown
    since. Returns how many traits were written.
    """
    store = SelfStore(state.db, assistant_id)
    if await store.list(active=False):
        return 0
    prompt = await static_prompt(state, assistant_id)
    if prompt is None or not prompt.strip():
        logger.info("persona.seed assistant=%s outcome=no_prompt", assistant_id)
        return 0
    plan = await asked(state, prompt)
    written = await kept_traits(store, plan) if plan is not None else 0
    if written:
        logger.info("persona.seed assistant=%s outcome=ok traits=%s", assistant_id, written)
        return written
    written = await seeded_from_text(store, prompt)
    logger.info("persona.seed assistant=%s outcome=fallback traits=%s", assistant_id, written)
    return written
