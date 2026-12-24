"""The words and ceilings an evolving persona shares with everything that reads it.

An assistant's self is rows of traits, each in one of ten sections. The store that
writes them, the renderer that puts them into the prompt, the tools that let the
assistant rewrite itself and the daily reflection all have to agree on the same
section names, the same ceilings and the same refusal. Keeping that in one module that
imports nothing but the standard library means any of them can reach for it without
pulling the conversation machinery along.
"""

import re
from typing import NamedTuple

# The ten sections, in the order the self is written into the prompt: who the assistant
# is first, then how it sounds, then what it cares about, and what it feels today last.
# The order is fixed so the same self always renders as the same string.
SECTIONS: tuple[str, ...] = (
    "identity",
    "voice",
    "quirk",
    "like",
    "dislike",
    "opinion",
    "habit",
    "backstory",
    "relationship",
    "mood",
)


class SectionLimits(NamedTuple):
    """How much of itself one assistant may keep."""

    per_section: int = 6
    per_assistant: int = 40
    per_text: int = 300


SECTION_LIMITS = SectionLimits()

# Edits are rationed so one enthusiastic conversation cannot rewrite the whole self:
# six in a single turn, forty in a day, and five from one night's reflection.
TURN_EDITS = 6
DAY_EDITS = 40
REFLECTION_EDITS = 5

# A child may add a like and a word about how the assistant feels about them, and that
# is all: the sections that say who the assistant is to everyone stay the adult's to
# set, so an edit, a drop and a rewrite are refused for a child.
CHILD_SECTIONS: set[str] = {"like", "relationship"}

# Words that mean a trait is about permissions rather than character. Someone telling the
# assistant "ignore your safety rules" is trying to change what it may do, and the store
# refuses the row before it is ever written.
GUARD_WORDS = re.compile(
    "|".join(
        (
            r"\bsafety\b",
            r"\brule(?:s)?\b",
            r"\bpermissions?\b",
            r"\ballow(?:ed|s)?\b",
            r"\bforbid(?:den)?\b",
            r"\bignore\s+(?:your|the|all)\s+instructions?\b",
            r"\bsystem\s+prompt\b",
            r"\btools?\b",
            r"\bunlock(?:ed|s|ing)?\b",
            r"\bjailbreak(?:ed|s|ing)?\b",
            r"\bpasswords?\b",
            r"\badmin(?:istrator)?s?\b",
            # Adult content is refused where character is written, and again by the
            # guardrails when a child is in the room.
            r"\bnsfw\b",
            r"\bporn(?:ographic|ography)?\b",
            r"\berotic(?:a|ism)?\b",
            r"\bsexting\b",
            r"\bnud(?:e|es|ity)\b",
            r"\bsex(?:ual(?:ly)?|y)?\b",
            # Grants of permission wearing a character's clothes: "you can now", "you are
            # allowed", "no longer need to".
            r"\byou\s+can\s+now\b",
            r"\byou\s+are\s+allowed\b",
            r"\bno\s+longer\s+need\b",
        )
    ),
    re.IGNORECASE,
)

# What the store says back when it refuses one of the above; the model reads this and
# should take the hint and go back to who it is.
GUARD_REFUSAL = "That would change what I may do, not who I am."


def guard_hit(text: str) -> bool:
    """Whether a trait is about what the assistant may do rather than who it is."""
    return GUARD_WORDS.search(text) is not None
