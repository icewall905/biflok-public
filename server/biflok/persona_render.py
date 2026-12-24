"""Write an assistant's self out as the first block of its prompt.

An evolving assistant is no longer one fixed paragraph: it is rows of traits in
`assistant_self`, and this turns them back into the second-person sentences the model
reads. Two properties matter more here than the exact wording.

The same self always renders as the same string. The prompt prefix is cached, so a self
that comes out in a different order from one turn to the next throws that cache away and
pays for it on every turn.

A self that has grown past its budget loses its lightest rows, never its identity. The
assistant has to stay recognisably itself however busy its weeks were; what goes first is
the mood, the new quirk and the small thing it liked on Tuesday.

Nothing here reads a clock or a database: the store hands over the rows that are still
active and still valid, and the renderer is a pure function of what it is given.
"""

from __future__ import annotations

from datetime import datetime
import re
from typing import Protocol

from .persona_vocab import SECTIONS

# The label that introduces each section. Rows are written as second-person sentences, so
# the label says which part of the assistant they are part of and the row says what it is.
# Identity is not here: it is read as the rest of "You are <name>." instead.
HEADINGS: dict[str, str] = {
    "voice": "How you speak:",
    "quirk": "Your quirks:",
    "like": "You like:",
    "dislike": "You dislike:",
    "opinion": "Your opinions:",
    "habit": "Your habits:",
    "backstory": "Your story so far:",
    "relationship": "With {person}:",
    "mood": "Lately:",
}

# The self sits at the head of the prompt and most of the prompt is other things: the
# house, the guidelines, the runtime paragraph. Two thousand characters is a full
# character and still a small share of the window.
BUDGET = 2000

SPACES = re.compile(r"\s+")
# An identity row that begins by naming the assistant again ("you are warm") only repeats
# what "You are Mycroft." has just said, so identity rows are read as the rest of it.
SELF_START = re.compile(r"^you(?:'re|\s+are)\s+", re.IGNORECASE)
SENTENCE_ENDS = (".", "!", "?")


class Trait(Protocol):
    """The parts of an `assistant_self` row that the renderer reads.

    The store and the renderer are written apart from each other, so the renderer asks for
    the attributes it needs rather than for the store's own row type, and a handful of
    fakes in a test is all it takes to render a self.
    """

    id: int
    assistant_id: str
    section: str
    text: str
    about_person: str | None
    weight: float
    source: str
    valid_until: datetime | None


def render_self(
    name: str, traits: list[Trait], speaker_key: str | None, budget: int = BUDGET
) -> str:
    """One assistant's self, as the prompt reads it to whoever is speaking now.

    `speaker_key` is who the self is being read to: only the relationship rows about that
    person are rendered, and with nobody identified none of them are, because a self read
    aloud to somebody is not a place to talk about other people.
    """
    shown = [trait for trait in traits if _shown(trait, speaker_key)]
    rendered = _compose(name, shown, speaker_key)
    while len(rendered) > budget:
        drop = _lightest(shown)
        if drop is None:
            # Identity alone is over budget, and identity is the one part that stays.
            break
        shown = [trait for trait in shown if trait is not drop]
        rendered = _compose(name, shown, speaker_key)
    return rendered


def _shown(trait: Trait, speaker_key: str | None) -> bool:
    """Whether this row belongs in the self the current speaker hears."""
    if trait.section == "relationship":
        return _person(speaker_key) != "" and trait.about_person == speaker_key
    return True


def _lightest(traits: list[Trait]) -> Trait | None:
    """The row an over-long self loses next, or None when only identity is left.

    The lightest row goes first, and identity is never a candidate however light it is.
    Between rows that weigh the same, the later section and then the newer row go first,
    so trimming takes the least established part of the self and leaves the character the
    assistant has carried longest.
    """
    candidates = [t for t in traits if t.section in SECTIONS and t.section != "identity"]
    if not candidates:
        return None
    return min(candidates, key=lambda t: (t.weight, -SECTIONS.index(t.section), -t.id))


def _compose(name: str, traits: list[Trait], speaker_key: str | None) -> str:
    """The whole self as lines of prose, in the fixed order of the sections."""
    grouped: dict[str, list[Trait]] = {section: [] for section in SECTIONS}
    for trait in traits:
        # A section the vocabulary does not know has no heading to render it under; the
        # database refuses one anyway, so there is nothing to invent words for here.
        grouped.get(trait.section, []).append(trait)
    for rows in grouped.values():
        rows.sort(key=lambda t: (-t.weight, t.id))

    introduction = f"You are {name.strip()}."
    identity = [_sentence(trait.text, predicate=True) for trait in grouped["identity"]]
    lines = [" ".join([introduction, *(sentence for sentence in identity if sentence)])]
    for section in SECTIONS:
        if section == "identity":
            continue
        sentences = [s for s in (_sentence(trait.text) for trait in grouped[section]) if s]
        if not sentences:
            continue
        heading = HEADINGS[section]
        if section == "relationship":
            heading = heading.format(person=_person(speaker_key))
        lines.append(f"{heading} {' '.join(sentences)}")
    return "\n".join(lines)


def _sentence(text: str, *, predicate: bool = False) -> str:
    """One row as a plain spoken sentence, or "" when it has no words left in it.

    Rows are typed into a console and written by a model, so they arrive with stray
    newlines and without their full stop. Spoken output cannot carry a line break, and a
    row that ends mid-sentence reads as though the self had stopped there.
    """
    collapsed = SPACES.sub(" ", text).strip()
    if predicate:
        collapsed = SELF_START.sub("", collapsed)
    if not collapsed:
        return ""
    sentence = collapsed[0].upper() + collapsed[1:]
    return sentence if sentence.endswith(SENTENCE_ENDS) else f"{sentence}."


def _person(speaker_key: str | None) -> str:
    """A person key as the name the self would say: "mila" is Mila, "old-mate" is Old Mate.

    People are keyed by a lowercase slug, and the prompt is the only place the renderer
    names anybody; the store's own display name is not on a trait row.
    """
    words = re.split(r"[-_\s]+", speaker_key or "")
    return " ".join(word.capitalize() for word in words if word)
