"""Work out who "text my wife ..." is for, and what it says.

The people registry is the only list of recipients: a person is named by their key, their
display name, the name the house hears for them, or what they are to the speaker. Nothing
here is configured per household, and an answer that fits two people is no answer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .routing.personal import BODY_LEAD, POLITE, QUESTION, SINGLE_RECIPIENT, retracted

SPOUSE = {"wife": "female", "husband": "male", "hubby": "male", "spouse": None, "partner": None}
PARENT = {"mum": "female", "mom": "female", "mummy": "female", "mommy": "female", "mother": "female",
          "dad": "male", "daddy": "male", "father": "male"}
# "tell Mila a joke" and "text Mila about dinner" ask for words to be made up, "text Mila at
# five that ..." is for later, and a second command after the message is not part of it. The model has the same tool for all of them.
COMPOSE = re.compile(r"^(?:an?|some|about|if|whether|at|in|tomorrow|tonight|later|what|when|where|who|how|why)\b", re.I)
DICTATED = re.compile(r"^(?:that|saying)\b|^[\"“']", re.I)
ANOTHER_COMMAND = re.compile(
    r"\b(?:and|then)\s+(?:also\s+)?(?:please\s+)?(?:turn|switch|set|play|pause|stop|add|remind|start|dim|"
    r"lock|unlock|announce|broadcast|text|message|tell)\b", re.I,
)
# A misheard name is accepted only when it is this long and this close to exactly one person.
CLOSE_LENGTH, CLOSE = 5, 0.85


@dataclass(frozen=True)
class Person:
    key: str
    name: str
    kind: str
    gender: str | None = None
    alias: str | None = None
    reachable: bool = True

    @property
    def names(self) -> set[str]:
        return {word.casefold().strip() for word in (self.key, self.name, self.name.split(" ")[0], self.alias or "")
                if word.strip()}


@dataclass(frozen=True)
class Request:
    recipient: str
    body: str
    retracted: bool = False
    # "text" and "message" can only mean this; "tell" and "let" may mean something else.
    explicit: bool = True


def parse(spoken: str) -> Request | None:
    """One dictated message for one person, or None when it is anything else."""
    command = POLITE.sub("", " ".join(spoken.split()))
    for rule in SINGLE_RECIPIENT:
        if (match := rule.fullmatch(command)) is None:
            continue
        recipient, said = match.groups()
        body = BODY_LEAD.sub("", said).strip()
        if retracted(said):
            return Request(recipient, body, retracted=True)
        if len(body) < 2 or re.fullmatch(r"(?:a )?(?:message|text)[.!]?", body, re.I) \
                or ANOTHER_COMMAND.search(body):
            return None
        explicit = not command.casefold().startswith(("tell ", "let "))
        # Punctuation after the name ("text my wife, did you say beer?") starts the dictation.
        dictated = DICTATED.match(said) or re.search(r"[,.:;!–—-]\s*$", command[:match.start(2)])
        question = explicit and body.endswith("?") and QUESTION.match(body)
        if not (dictated or question) and COMPOSE.match(body):
            return None
        return Request(recipient, body.strip("\"“”"), explicit=explicit)
    return None


async def household(engine: AsyncEngine) -> list[Person]:
    """Everyone the household knows, and whether they have a channel a message can use."""
    async with engine.connect() as connection:
        rows = (await connection.execute(text("""
            SELECT p.key, p.display_name AS name, p.kind, p.gender,
                (SELECT value #>> '{}' FROM person_preferences
                    WHERE person_key = p.key AND key = 'announce_name') AS alias,
                EXISTS (SELECT 1 FROM person_channels c WHERE c.person_key = p.key AND c.enabled
                    AND c.kind <> 'speaker_area') AS reachable
            FROM people p WHERE p.enabled ORDER BY p.key
        """))).mappings().all()
    return [Person(**row) for row in rows]


def find(spoken: str, people: Sequence[Person], sender: str) -> Person | None:
    """The one person these words name for this speaker, or None when nobody or several fit."""
    word = re.sub(r"^(?:my|the|our)\s+", "", " ".join(spoken.casefold().split())).strip(" .,!?")
    others = [person for person in people if person.key != sender]
    named = [person for person in people if word in person.names]
    if named:
        return named[0] if len(named) == 1 else None
    speaker = next((person for person in people if person.key == sender), None)
    adults = [person for person in others if person.kind == "adult"]
    if word in SPOUSE and speaker is not None and speaker.kind == "adult":
        # Only a household with exactly one other adult says who that is.
        wanted = SPOUSE[word]
        return adults[0] if len(adults) == 1 and (wanted is None or adults[0].gender in {None, wanted}) else None
    if word in PARENT:
        fits = [person for person in adults if person.gender == PARENT[word]]
        return fits[0] if len(fits) == 1 else None
    if len(word) < CLOSE_LENGTH:
        return None
    close = [person for person in others if any(
        SequenceMatcher(None, word, name).ratio() >= CLOSE for name in person.names)]
    return close[0] if len(close) == 1 else None
