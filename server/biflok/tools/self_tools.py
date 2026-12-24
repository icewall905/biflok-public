"""The tools an evolving assistant reads and rewrites its own self with.

An assistant whose character grows keeps that character as rows of traits, and these
five tools are the only door the model has onto them. Three things about a change never
come from the model, because they are what decides whether the change belongs to the
person or to the assistant: the actor is the person the turn was resolved to, the source
is ``told`` only when their own words asked for the change, and the turn's ration is
counted here on the turn, since the store has no conversation to count against.

A refusal is always a sentence rather than an error, so the model reads why the change
did not happen and can answer in character instead of claiming it did. The one rule of
the plan holds here too: these tools change who the assistant is, never what it may do,
and a trait that reaches for a permission is refused by the store before it is written.
"""

from __future__ import annotations

import re
from time import perf_counter
from typing import Annotated

from pydantic import Field, StringConstraints, field_validator
from sqlalchemy import text

from .. import identity, timeparse
from ..persona_self import SelfRefused, SelfStore, Trait, checked_section
from ..persona_vocab import CHILD_SECTIONS, SECTION_LIMITS, SECTIONS
from .personal import UNTIL_HELP, readable_until
from .registry import Tool, ToolArguments, ToolOutput

SELF_TOOL_IDS = frozenset({"self.read", "self.add", "self.change", "self.drop", "self.rewrite"})

# The words that bring the self into a turn: somebody telling the assistant what it is,
# asking it to sound different, or asking what it is like. They are matched on whole
# words, so a miss only means the model is offered the tools later rather than never.
KEYWORDS = ("your personality", "be more", "be less", "you like", "you love", "you hate",
            "stop being", "from now on you", "talk like", "sound like", "your favourite",
            "call me", "you're", "you are")

# "You like jazz" is somebody telling the assistant who to be, and the change is theirs;
# "grumpy today" is the assistant noticing something about itself, and it is its own. One
# pronoun and one trait-ish verb is enough to tell the two apart, and a miss only files a
# told change as its own, which is why the test stays this small.
TOLD = re.compile(r"\byou\s+(?:are|be|like|love|hate|call|talk|sound)\b", re.IGNORECASE)

# A child may add a like and a word about how the assistant feels about them, and that is
# the whole of what they may write: the sections that say who the assistant is to
# everyone stay the adult's to set, and editing, dropping and rewriting stay shut.
CHILD_REFUSAL = "A child may add what I like and how I feel about them, and nothing else about me."

SECTIONS_HELP = f"One of: {', '.join(SECTIONS)}."

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                        max_length=SECTION_LIMITS.per_text)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def refused(message: str) -> ToolOutput:
    """A change the tools will not make, in the words the model answers with next."""
    return ToolOutput({"outcome": "refused", "message": message}, verified=False)


def described(trait: Trait) -> dict:
    """One trait as the model reads it: the id it is changed by, and what it says."""
    data = {"id": trait.id, "section": trait.section, "text": trait.text, "weight": trait.weight}
    if trait.about_person:
        data["about_person"] = trait.about_person
    return data


def told(text: str) -> bool:
    """Whether the speaker's own words asked for the change rather than the assistant choosing it."""
    spoken = text.lower().replace("\u2019", "'").replace("you're", "you are")
    return TOLD.search(spoken) is not None


class Read(ToolArguments):
    """Which part of the self to list, all of it if none is named."""

    section: str | None = Field(default=None, max_length=40,
                                description=f"Only this part of me. {SECTIONS_HELP}")


class Add(ToolArguments):
    """One new trait: who the assistant is, or how it feels for a while."""

    section: str = Field(max_length=40, description=SECTIONS_HELP)
    text: Text = Field(description="The trait itself, in your own words, as one short sentence.")
    about_person: str | None = Field(
        default=None, max_length=200,
        description="The person key this is about, for a relationship trait only. Leave it out to mean "
                    "the person you are talking to.")
    weight: float | None = Field(
        default=None, ge=0, le=1,
        description="How much this matters to you, from 0 to 1. Leave it out for 0.5.")
    until: str | None = Field(default=None, max_length=60, description=UNTIL_HELP)

    @field_validator("until")
    @classmethod
    def readable(cls, value: str | None) -> str | None:
        return readable_until(value)


class Change(ToolArguments):
    """Different words or a different weight for a trait that is already there."""

    id: int = Field(description="The trait's id, as self.read showed it.")
    text: Text | None = Field(default=None, description="The trait in its new words.")
    weight: float | None = Field(default=None, ge=0, le=1, description="How much this now matters, from 0 to 1.")


class Drop(ToolArguments):
    """One trait that stops being true, and why."""

    id: int = Field(description="The trait's id, as self.read showed it.")
    reason: Reason = Field(description="Why it no longer belongs to you, in a few words.")


class Rewrite(ToolArguments):
    """A whole part of the self replaced at once, as somebody has just described it."""

    section: str = Field(max_length=40, description=SECTIONS_HELP)
    texts: list[Text] = Field(
        min_length=1, max_length=SECTION_LIMITS.per_section,
        description="One line per trait, in your own words, up to six.")
    reason: Reason = Field(description="What brought this on, in a few words.")


def self_tools(state, turn, trace) -> list[Tool]:
    """The self tools for an evolving assistant speaking with one person it knows.

    Nothing here is offered in static mode, to a voice the house has not identified, or
    in a text room other people read: who the assistant is stays between it and the
    person it is talking to.
    """
    principal = getattr(turn, "_principal", None)
    if principal is None or principal.kind not in {"adult", "child"} or not principal.person_key:
        return []
    if principal.group_chat:
        return []
    if getattr(turn, "_persona_mode", "static") != "evolving":
        return []
    assistant = getattr(turn, "persona", None) or getattr(turn, "assistant_id", None)
    if not assistant:
        return []
    person = principal.person_key
    child = principal.kind == "child"
    roles = frozenset({"adult", "child"})
    store = SelfStore(state.db, assistant)

    def counted() -> int:
        """How many changes this turn has already made to the self."""
        return int(getattr(turn, "_persona_edits", 0) or 0)

    def edited() -> None:
        # The ration belongs to the turn, so the count rides on the turn: the store reads it
        # as the turn allowance and the next write on this turn adds to it.
        turn._persona_edits = counted() + 1

    def span(stage: str, started: float, outcome: str = "ok") -> None:
        if trace is not None:
            trace.record(stage, started, outcome)

    def noted(action: str, **detail) -> None:
        """What the console reads back about a change: which trait, and where it came from."""
        if trace is not None:
            trace.diagnostic("persona.edit", action=action, **detail)

    def source() -> str:
        """Whether the speaker's words asked for this change, or the assistant chose it."""
        return "told" if told(getattr(turn, "text", "") or "") else "self"

    async def zone() -> str:
        settings = await identity.person_settings(state, person)
        return (settings.timezone if settings is not None else None) or "UTC"

    async def ending(phrase: str | None):
        """The moment a passing trait stops being true, in the speaker's own day."""
        return timeparse.resolve_until(phrase, await zone()) if phrase else None

    async def known(key: str) -> bool:
        """Whether this is somebody the house knows, so a trait can be about them."""
        async with state.db.connect() as connection:
            return await connection.scalar(
                text("SELECT key FROM people WHERE key = :key"), {"key": key}) is not None

    async def read(arguments: Read) -> ToolOutput:
        started = perf_counter()
        wanted = None
        if arguments.section is not None:
            try:
                wanted = checked_section(arguments.section)
            except SelfRefused as error:
                span("self.read", started, "refused")
                return refused(str(error))
        # What the self says about other people is kept from the person in the room, the
        # same way the prompt keeps it: the model reads its own self as this person's.
        traits = await store.list(speaker=person)
        grouped: dict[str, list[dict]] = {}
        for trait in traits:
            if wanted is None or trait.section == wanted:
                grouped.setdefault(trait.section, []).append(described(trait))
        span("self.read", started)
        return ToolOutput({"traits": grouped, "count": sum(len(rows) for rows in grouped.values())},
                          verified=True)

    async def add_trait(arguments: Add) -> ToolOutput:
        started = perf_counter()
        if child and arguments.section not in CHILD_SECTIONS:
            span("self.add", started, "refused")
            return refused(CHILD_REFUSAL)
        about = arguments.about_person
        if arguments.section == "relationship" and about is None:
            # A relationship the speaker starts is about them, unless the model names someone.
            about = person
        if about is not None and arguments.section == "relationship" and not await known(about):
            span("self.add", started, "refused")
            return refused(f"I do not know anyone here by the key {about}.")
        try:
            trait = await store.add(
                arguments.section, arguments.text, actor=person, source=source(), about_person=about,
                weight=0.5 if arguments.weight is None else arguments.weight,
                valid_until=await ending(arguments.until), turn_edits=counted(),
            )
        except SelfRefused as error:
            span("self.add", started, "refused")
            return refused(str(error))
        edited()
        span("self.add", started)
        noted("add", trait=trait.id, section=trait.section, source=trait.source)
        return ToolOutput({"outcome": "added", "trait": described(trait),
                           "message": f"That is part of me now, as trait {trait.id}."}, verified=True)

    async def change_trait(arguments: Change) -> ToolOutput:
        started = perf_counter()
        if arguments.text is None and arguments.weight is None:
            span("self.change", started, "refused")
            return refused("Say what should change: the words, the weight, or both.")
        try:
            trait = await store.change(arguments.id, text=arguments.text, weight=arguments.weight,
                                       actor=person, turn_edits=counted())
        except SelfRefused as error:
            span("self.change", started, "refused")
            return refused(str(error))
        edited()
        span("self.change", started)
        noted("edit", trait=trait.id, section=trait.section)
        return ToolOutput({"outcome": "changed", "trait": described(trait),
                           "message": f"Trait {trait.id} says something different now."}, verified=True)

    async def drop_trait(arguments: Drop) -> ToolOutput:
        started = perf_counter()
        try:
            trait = await store.retire(arguments.id, actor=person, reason=arguments.reason,
                                       turn_edits=counted())
        except SelfRefused as error:
            span("self.drop", started, "refused")
            return refused(str(error))
        edited()
        span("self.drop", started)
        noted("retire", trait=trait.id, section=trait.section)
        return ToolOutput({"outcome": "dropped", "trait": described(trait),
                           "message": f"Trait {trait.id} is no longer part of me."}, verified=True)

    async def rewrite(arguments: Rewrite) -> ToolOutput:
        started = perf_counter()
        try:
            traits = await store.rewrite_section(arguments.section, arguments.texts, actor=person,
                                                 source=source(), reason=arguments.reason,
                                                 turn_edits=counted())
        except SelfRefused as error:
            span("self.rewrite", started, "refused")
            return refused(str(error))
        edited()
        span("self.rewrite", started)
        noted("rewrite", section=arguments.section, traits=[trait.id for trait in traits])
        return ToolOutput({"outcome": "rewrote", "traits": [described(trait) for trait in traits],
                           "message": f"That is what I am like now, in {len(traits)} traits."},
                          verified=True)

    tools = [
        Tool("self.read",
             "Read your own self: the traits that make you who you are, with their ids, kept by section. "
             "Look before you change anything, and when someone asks what you are like.",
             Read, read, "read", roles, target_source="context", keywords=KEYWORDS),
        Tool("self.add",
             "Add one trait to your self: how you speak, a quirk, something you like or dislike, an opinion, "
             "a habit, a piece of your story, how you feel about one person, or a mood. A mood, or anything "
             "true only for a while, carries until. Use it when someone tells you who to be, or you notice "
             "something new about yourself.",
             Add, add_trait, "write", roles, target_source="context", keywords=KEYWORDS),
    ]
    if not child:
        tools.extend((
            Tool("self.change",
                 "Reword or reweight one trait of your self, by its id, when it is nearly right.",
                 Change, change_trait, "write", roles, target_source="context", keywords=KEYWORDS),
            Tool("self.drop",
                 "Take one trait out of your self, by its id, when it stops being true, and say why.",
                 Drop, drop_trait, "write", roles, target_source="context", keywords=KEYWORDS),
            Tool("self.rewrite",
                 "Replace one whole part of your self at once, one line per trait, when someone tells you to "
                 "sound or behave differently from now on. A relationship is written one trait at a time "
                 "with self.add instead.",
                 Rewrite, rewrite, "write", roles, target_source="context", keywords=KEYWORDS),
        ))
    return tools
