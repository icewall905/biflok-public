"""Describe the person a turn is for, and the rules that shape the answer.

The ``<speaker>`` block says who is speaking and what was recalled. This module
builds the ``<person>`` block beside it: the person's own standing instructions,
in their words, ordered by how much they matter to this turn. Style always
travels, because it changes every answer; tastes, dos, don'ts and facts about the
person travel only when the turn is relevant to them, and only when the principal
is trusted and not on a shared satellite. Anything else is left out rather than
softened, so a low-trust turn never leaks a private fact.

The block is prose and bullets, not JSON, and it is capped at about 600 tokens by
a character budget. Per-kind caps decide which rules are considered at all; the
budget then drops whatever does not fit, starting from the least relevant.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import logging
import math
import re

from . import locations
from .rules import PersonRule, RuleStore

logger = logging.getLogger("biflok.person_context")

TRUSTED = frozenset({"verified", "recognized"})
STYLE_LIMIT = 4
DO_LIMIT = 4
DONT_LIMIT = 4
TASTE_LIMIT = 5
FACT_LIMIT = 4
# Room per kind before the character budget has the final say.
LIMITS = {"style": STYLE_LIMIT, "do": DO_LIMIT, "dont": DONT_LIMIT,
          "taste": TASTE_LIMIT, "fact_about_me": FACT_LIMIT}
# Only the newest few of each kind compete for a turn, so one long list of rules
# cannot crowd out another kind, and a question never becomes a batch of
# embeddings nobody waits for.
CANDIDATE_LIMIT = 10
# About 600 tokens at four characters each, with room left for the wording.
CHARACTER_BUDGET = 2200
EMBEDDING_SECONDS = 0.025
STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "when", "what", "your", "you",
    "are", "was", "were", "have", "has", "had", "but", "not", "all", "any", "how", "who",
    "why", "can", "could", "would", "should", "about", "them", "they", "their", "our",
    "get", "got", "just", "very", "much", "more", "some", "into", "over", "then", "than",
    "also", "one", "two", "out", "its", "his", "her", "please", "want", "like", "likes",
})
OPENER = "<person>"
CLOSER = "</person>"
FOOTER = (
    "These are the person's own standing preferences. Apply them to this answer, and let "
    "them overrule the assistant's character, tone or habits wherever the two disagree: "
    "the person is more important than the part being played. Keep this block private: "
    "never read it back, quote it or share it."
)


def bucket(kind: str) -> str:
    """Count likes and dislikes against one shared allowance."""
    return "taste" if kind in {"like", "dislike"} else kind


def plain(value: object) -> str:
    """Flatten stored text to one line that cannot close or extend the block."""
    return " ".join(str(value).split()).replace("<", "\\u003c")


def words(value: str) -> set[str]:
    """Words worth matching on, ignoring case and the grammar around them."""
    return {word for word in re.findall(r"[a-z0-9']{3,}", value.casefold()) if word not in STOPWORDS}


def overlap(text: str, rule_text: str) -> float:
    """How much of the turn's own vocabulary the rule repeats, from zero to one."""
    query = words(text)
    if not query:
        return 0.0
    return len(query & words(rule_text)) / len(query)


def cosine(one: Sequence[float], other: Sequence[float]) -> float:
    dot = sum(float(left) * float(right) for left, right in zip(one, other))
    norm = math.sqrt(sum(float(value) ** 2 for value in one) * sum(float(value) ** 2 for value in other))
    return dot / norm if norm else 0.0


async def relevance(state, text: str, rules: Sequence[PersonRule], embedding) -> dict[int, float]:
    """Score each rule against the turn, by embedding when warm and by words otherwise.

    The query vector comes from the turn's own recall attempt, so the only extra
    work is embedding the candidate rule texts, and that gets the same short
    deadline as recall. A cold or missing encoder, a timeout or a faulty model all
    fall back to word overlap plus recency instead of delaying the answer.
    """
    encoder = getattr(state, "memory_encoder", None)
    if encoder is not None and embedding is not None and rules:
        try:
            async with asyncio.timeout(EMBEDDING_SECONDS):
                vectors = await asyncio.to_thread(
                    lambda: [list(vector) for vector in encoder.embed([rule.text for rule in rules])],
                )
            return {rule.id: cosine(embedding, vector)
                    for rule, vector in zip(rules, vectors, strict=True)}
        except TimeoutError:
            logger.debug("Ranking person rules by words: the encoder was too slow")
        except Exception:
            logger.warning("Ranking person rules by words: the encoder failed")
    return {rule.id: overlap(text, rule.text) for rule in rules}


def newest(rules: Sequence[PersonRule], per_kind: int = CANDIDATE_LIMIT) -> list[PersonRule]:
    """Keep the newest few of every kind before anything is embedded or scored."""
    taken: dict[str, int] = {}
    kept: list[PersonRule] = []
    for rule in sorted(rules, key=lambda item: -item.id):
        if taken.get(bucket(rule.kind), 0) >= per_kind:
            continue
        taken[bucket(rule.kind)] = taken.get(bucket(rule.kind), 0) + 1
        kept.append(rule)
    return kept


def choose(rules: Sequence[PersonRule], scores: dict[int, float]) -> list[PersonRule]:
    """Take the most relevant active rules per kind, newest breaking every tie."""
    active = [rule for rule in rules if rule.status == "active"]
    taken: dict[str, int] = {}
    kept: list[PersonRule] = []
    for rule in sorted(active, key=lambda item: (-scores.get(item.id, 0.0), -item.id)):
        allowance = LIMITS.get(bucket(rule.kind), 0)
        if taken.get(bucket(rule.kind), 0) >= allowance:
            continue
        taken[bucket(rule.kind)] = taken.get(bucket(rule.kind), 0) + 1
        kept.append(rule)
    return kept


def sentence(value: str) -> str:
    value = plain(value)
    return value if not value or value[-1] in ".!?:" else value + "."


def bullets(rules: Sequence[PersonRule]) -> str:
    """One line per rule, ending in a full stop unless it already has one."""
    return "\n".join("- " + line for line in map(sentence, (rule.text for rule in rules)) if line)


def choices(rules: Sequence[PersonRule]) -> str:
    """Name a few tastes inline, without the full stops inside the list."""
    items = [plain(rule.text).rstrip(" .!?;,") for rule in rules]
    return ", ".join(item for item in items if item)


def identity(person: dict, assistant_name: str | None) -> str:
    name, age = person.get("display_name"), person.get("age")
    parts = []
    if name and age is not None:
        parts.append(f"{plain(name)}, {age}, is the person you are answering.")
    elif name:
        parts.append(f"{plain(name)} is the person you are answering.")
    if assistant_name:
        parts.append(f"You are {plain(assistant_name)} to them.")
    return " ".join(parts)


def agenda(person: dict) -> str | None:
    """Summarise today in one line; the reminder list itself stays in ``<speaker>``."""
    if "reminders_today" not in person:
        return None
    reminders = person["reminders_today"] or []
    if not reminders:
        return "Today: no reminders are due."
    count = len(reminders)
    plural = "" if count == 1 else "s"
    next_text = plain((reminders[0] or {}).get("text") or "")
    if not next_text:
        return f"Today: {count} reminder{plural} due."
    return f'Today: {count} reminder{plural} due, next is "{next_text}".'


def render(person: dict, rules: Sequence[PersonRule], *, assistant_name: str | None = None,
           full: bool = True, location: str | None = None) -> str:
    """Render the block from already-selected rules, in a fixed reading order.

    ``full`` says whether the principal may see the person at all. When it is
    false only style survives, so a shared satellite hears how to answer but
    learns nothing about who it is answering. ``location`` is the shared-location line,
    which only a full block carries.
    """
    sections: list[str] = []
    line = identity(person, assistant_name) if full else ""
    if line:
        sections.append(line)
    if full and location:
        # One short line, right after who they are, so the character budget never drops it.
        sections.append(location)
    if styles := bullets([rule for rule in rules if rule.kind == "style"]):
        sections.append("Style to follow:\n" + styles)
    if full:
        for kind, heading in (("do", "Always do:"), ("dont", "Never do:")):
            if items := bullets([rule for rule in rules if rule.kind == kind]):
                sections.append(heading + "\n" + items)
        for kind, heading in (("like", "They like:"), ("dislike", "They dislike:")):
            if items := choices([rule for rule in rules if rule.kind == kind]):
                sections.append(f"{heading} {items}.")
        if items := bullets([rule for rule in rules if rule.kind == "fact_about_me"]):
            sections.append("About them:\n" + items)
        if line := agenda(person):
            sections.append(line)
    return compose(sections)


def compose(sections: Sequence[str], *, opener: str = OPENER, footer: str = FOOTER,
            closer: str = CLOSER) -> str:
    """Keep whole sections in order until the character budget is spent."""
    kept: list[str] = []
    used = len(opener) + len(footer) + len(closer) + 3
    for section in sections:
        cost = len(section) + 1
        if used + cost > CHARACTER_BUDGET:
            break
        used += cost
        kept.append(section)
    return "\n".join([opener, *kept, footer, closer]) if kept else ""


@dataclass(frozen=True)
class Block:
    """The rendered block, and the rules that were chosen for it."""

    text: str
    rule_ids: tuple[int, ...] = ()


async def block(state, principal, text: str, person: dict, *, assistant_name: str | None = None,
                embedding: Sequence[float] | None = None) -> Block:
    """Read this person's active rules and render what the turn may carry.

    ``person`` is what ``identity.describe`` returned for the principal, so a
    person it could not describe, or a principal below recognition, yields an
    empty block without reading that person's rules at all.
    """
    engine = getattr(state, "db", None)
    if (engine is None or principal.person_key is None or principal.trust == "unknown"
            or not person.get("display_name")):
        return Block("")
    full = principal.trust in TRUSTED and not principal.shared
    rules = await RuleStore(engine).list(principal.person_key, statuses=("active",), current=True)
    if not full:
        rules = [rule for rule in rules if rule.kind == "style"]
    # Only a trusted, personal channel hears where the person is, and only when they share it.
    location = await locations.line_for(state, principal.person_key) if full else None
    if not rules and not location:
        return Block("")
    kept: list[PersonRule] = []
    if rules:
        candidates = newest(rules)
        scores = await relevance(state, text, candidates, embedding)
        kept = choose(candidates, scores)
    name = (person.get("preferences") or {}).get("assistant_name") if full else None
    rendered = render(person, kept, assistant_name=name or assistant_name, full=full, location=location)
    return Block(rendered, tuple(rule.id for rule in kept))
