"""Keep what a person says about themselves, in the words they said it.

The recogniser here is deliberately narrow: it only answers sentences that state a
standing instruction, a taste, or a preference about how to be spoken to. Everything
else falls through to the normal turn. Recognising is a pure function, so the words
are testable without a database; storing goes straight through ``RuleStore`` rather
than the tool executor, because saying "from now on ..." must work even when tools
are switched off.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from sqlalchemy.exc import SQLAlchemyError

from . import identity
from .rules import MAXIMUM_TEXT, NewRule, PersonRule, RuleKind, RuleStore, bounded, confirmation
from .tools.personal import Preference, save_preference

STAGE = "route.fast.profile"
SHORT_ANSWER_TEXT = "Answer briefly"
EMOJI_TEXT = "Do not use emojis"
TRUSTED = frozenset({"verified", "recognized"})
TRAILING = re.compile(r"[\s.!?,;:]+$")
# A rule is a sentence, so a longer utterance is a conversation, not an instruction.
MAXIMUM_UTTERANCE = 240
CALL_ME = re.compile(r"^call me (?P<thing>.+?)[.!?]*$", re.I)
SHORT_ANSWERS = re.compile(
    r"^(?:please )?(?:"
    r"(?:answer|reply|respond)(?: me)? (?:more )?(?:shorter|briefly|brief|concisely)"
    r"|keep (?:your |the )?answers? (?:short|brief|shorter)"
    r"|shorter answers?"
    r"|be (?:more )?(?:brief|concise)"
    r")[.!?]*$",
    re.I,
)
LANGUAGE = re.compile(
    r"^(?:please )?(?:answer|reply|respond|speak|talk)(?: to me| me)? in "
    r"(?P<language>[a-z][\w '-]{1,34}?)(?: please)?[.!?]*$",
    re.I,
)
EMOJI = re.compile(
    r"^(?:please )?(?:"
    r"(?:(?:answer|reply|respond)(?: to me| me)? )?(?:with no|without any|without|using no|no) emojis?"
    r"|(?:do not|don'?t|never) (?:use|add) (?:any )?emojis?"
    r")[.!?]*$",
    re.I,
)
FROM_NOW_ON = re.compile(r"^from now on[,:]? (?P<thing>.+?)[.!?]*$", re.I)
LIKE = re.compile(r"^i (?:also |really |kinda |kind of )?(?:like|love|adore) (?P<thing>.+?)[.!?]*$", re.I)
DISLIKE = re.compile(
    r"^i (?:also |really |absolutely )?"
    r"(?:hate|dislike|don'?t like|do not like|can'?t stand) (?P<thing>.+?)[.!?]*$",
    re.I,
)
DONT = re.compile(r"^(?:please )?(?:don'?t ever|do not ever|never) (?P<thing>.+?)[.!?]*$", re.I)
# "Never mind" answers the conversation; it does not teach Biflok anything.
GUARD_WORDS = frozenset({"mind"})


@dataclass(frozen=True)
class Instruction:
    """One standing instruction, with the sentence Biflok says back."""

    kind: RuleKind
    text: str
    reply: str
    emoji: bool | None = None


def clean(text: str) -> str:
    """Read an utterance as one line with single spaces, keeping the speaker's casing."""
    plain = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    return " ".join(plain.split())


def tidy(value: str) -> str:
    """Take the closing punctuation off what the speaker offered as the rule."""
    return TRAILING.sub("", value.strip())


def instruction(kind: RuleKind, text: str) -> Instruction | None:
    """Keep a rule only if it is short enough to be one, and say it back."""
    if not text or len(text) > MAXIMUM_TEXT:
        return None
    return Instruction(kind, text, confirmation(kind, text))


def style_for(spoken: str) -> Instruction | None:
    """Hold the ways to ask for a different answer apart from ordinary tastes."""
    if SHORT_ANSWERS.fullmatch(spoken):
        return Instruction("style", SHORT_ANSWER_TEXT, "Okay, I'll keep my answers short.")
    if EMOJI.fullmatch(spoken):
        return Instruction("style", EMOJI_TEXT, "Okay, I won't use emojis.", emoji=False)
    if match := LANGUAGE.fullmatch(spoken):
        language = tidy(match["language"])
        return Instruction("style", f"Answer in {language}", f"Okay, I'll answer in {language}.")
    return None


def parse(text: str) -> Instruction | None:
    """Read a sentence Biflok can keep as a rule, or nothing at all."""
    spoken = clean(text)
    if not spoken or len(spoken) > MAXIMUM_UTTERANCE:
        return None
    if match := CALL_ME.fullmatch(spoken):
        name = tidy(match["thing"])
        return Instruction("fact_about_me", f"Call me {name}", f"Okay, I'll call you {name}.")
    if (style := style_for(spoken)) is not None:
        return style
    if match := FROM_NOW_ON.fullmatch(spoken):
        standing = tidy(match["thing"])
        # "From now on keep answers short" asks for a different answer, not a task.
        return style_for(standing) or instruction("do", standing)
    if match := LIKE.fullmatch(spoken):
        return instruction("like", tidy(match["thing"]))
    if match := DISLIKE.fullmatch(spoken):
        return instruction("dislike", tidy(match["thing"]))
    if match := DONT.fullmatch(spoken):
        forbidden = tidy(match["thing"])
        if forbidden.split(maxsplit=1)[0].casefold().strip(",.!?;:-") in GUARD_WORDS:
            return None
        return instruction("dont", forbidden)
    return None


def owner(turn) -> str | None:
    """Say whose rule this is, taking the owner from the turn and never from the model."""
    principal = getattr(turn, "_principal", None)
    if principal is None or principal.shared or principal.trust not in TRUSTED:
        return None
    return principal.person_key if principal.person_key and principal.person_key != "household" else None


def answer(found: Instruction, rule: PersonRule) -> str:
    """Say the rule back in the words that were kept, not the ones just heard."""
    return found.reply if rule.text == found.text else confirmation(rule.kind, rule.text)


async def keep(engine, person: str, found: Instruction, zone: str = "UTC") -> tuple[PersonRule, bool]:
    """Store the rule without replacing anything; a repeat keeps the row already there.

    A rule whose words name an end ("until January") ends then.
    """
    return await RuleStore(engine).add_new(bounded(NewRule(
        person_key=person, kind=found.kind, text=found.text, source="explicit",
        confidence=1, status="active", source_turn_id=None,
    ), zone))


async def reply(state, turn, mode: str, record, started: float) -> str | None:
    """Answer a sentence that states a rule; None leaves the turn to the model."""
    found = parse(turn.text)
    if found is None:
        return None
    if mode != "active":
        record(STAGE, started, "observed")
        return None
    person = owner(turn)
    if person is None or state.db is None:
        record(STAGE, started, "identity_required" if person is None else "unavailable")
        return None
    try:
        settings = await identity.person_settings(state, person)
        rule, created = await keep(state.db, person, found,
                                   (settings.timezone if settings is not None else None) or "UTC")
        if found.emoji is not None:
            # The same request is also the emoji preference the rest of the prompt reads.
            await save_preference(state, turn, Preference(key="emoji", value="no"))
    except (SQLAlchemyError, TypeError, ValueError):
        # A busy database must not fail a spoken request; the model answers instead.
        record(STAGE, started, "error")
        return None
    record(STAGE, started, "stored" if created else "already_stored")
    return answer(found, rule)
