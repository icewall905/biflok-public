"""Match communications and identity-dependent proposals without dispatch."""

from dataclasses import dataclass
import re

from .catalog import Catalog
from .devices import IntentCandidate

POLITE = re.compile(r"^(?:(?:please|could you|can you|would you|will you|i want you to)[, ]+)+", re.I)
DOOR = re.compile(r"^(lock|unlock)(?: up)? (?:the |my |our )?((?:[\w-]+ ){0,4}door)\b", re.I)
NOTE = re.compile(
    r"^(?:(?:make|take|add|leave|write) (?:me )?(?:a )?note(?: that| saying| about| of)?|"
    r"(?:write|jot) (?:this |that )?down(?: that)?|note (?:to self|that|down))[, :]+(.+)$", re.I,
)
FILING = re.compile(
    r"^(ideas?|notes?|shopping(?: list)?|groceries|buy|bye)(?:\s*([:,–—-])\s*|\s+)(.+)$", re.I,
)
PANTRY_DESTINATION = re.compile(r"\b(?:pantry[\s-]*nanny|pantry shopping list)\b", re.I)
HOUSE_LIST_DESTINATION = re.compile(r"\b(?:home assistant|todo\.[a-z0-9_]+)\b", re.I)


def pantry_destination(text: str) -> bool:
    """The request explicitly names PantryNanny as its only list provider."""
    return bool(PANTRY_DESTINATION.search(text) and not HOUSE_LIST_DESTINATION.search(text))


SHOPPING_ADD = re.compile(r"^add (.+) to (?:the |my |our )?(?:shopping|grocery|todo|to-do) list[.!]?$", re.I)
QUESTION = re.compile(r"^(?:what|when|where|why|how|who|which|is|are|can|could|would|should|do|does|any|for)\b", re.I)
FAREWELL = re.compile(r"^(?:bye|for now|now|then|love|see you|take care|talk later|good ?night|have a)\b", re.I)
SINGLE_RECIPIENT = (
    re.compile(r"^(?:text|message|notify|tell|send (?:a )?(?:message|text) to) (?:my |the )?([\w-]+)"
               r"(?: know)?[\s,.:;!–—-]+(.+)$", re.I),
    re.compile(r"^let (?:my )?([\w-]+) know[\s,.:;!–—-]+(.+)$", re.I),
    re.compile(r"^send (?:my )?([\w-]+) (?:a )?(?:message|text)[\s,.:;!–—-]+(.+)$", re.I),
)
BROADCAST = re.compile(
    r"^(?:announce|broadcast|tell everyone|let everyone know|make an? announcement|everyone should (?:know|hear))"
    r"[,:\s]+(.+)$", re.I,
)
# "Please remind everyone to make their lunches" with no time named is said to the house
# now, not a reminder kept for people who never asked for one (turn 751).
EVERYONE_REMINDER = re.compile(
    r"^(?:please\s+)?remind (?:everyone|everybody|the (?:whole )?(?:family|house|household)|all of us|us all)"
    r" (?P<how>to|that|about) (?P<body>.+?)[.!]*$", re.I,
)
TIMED = re.compile(
    r"\b(?:at|in|on|by|before|after|tomorrow|tonight|today|every|each|morning|evening|afternoon|noon|midnight|"
    r"later|o'?clock|\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", re.I,
)
OWN = {"their": "your", "theirs": "yours", "themselves": "yourselves", "they": "you", "them": "you"}


def everyone_reminder(text: str) -> str | None:
    """What to announce for "remind everyone to ...", or None when it names a time or is anything else."""
    match = EVERYONE_REMINDER.fullmatch(" ".join(text.split()))
    if match is None or TIMED.search(match["body"]):
        return None
    body = re.sub(r"\b(?:their|theirs|themselves|they|them)\b", lambda word: OWN[word[0].casefold()], match["body"],
                  flags=re.I)
    lead = {"to": "Remember to", "that": "Remember that", "about": "A reminder about"}[match["how"].casefold()]
    return f"{lead} {body}."


RETRACTION = re.compile(
    r"(?:^|[\s,.;:!?–—-]+)(?:(?:oh|no|actually|wait|sorry|um+|uh+)[\s,.]+)*"
    r"(?:never\s*mind|forget (?:it|that|about it)|scratch that|cancel (?:it|that|the message)|don['’]t send (?:it|that))"
    r"[\s.!?]*$", re.I,
)
BODY_LEAD = re.compile(r"^(?:that\s+|saying(?:[:,]\s*|\s+))", re.I)


def retracted(body: str, custom: re.Pattern | None = None) -> bool:
    return bool(RETRACTION.search(body) or (custom and custom.search(body)))


def message_was_retracted(text: str, custom: re.Pattern | None = None) -> bool:
    command = POLITE.sub("", " ".join(text.split()))
    for rule in (BROADCAST, *SINGLE_RECIPIENT):
        if (match := rule.fullmatch(command)) and retracted(match.groups()[-1], custom):
            return True
    return False


@dataclass(frozen=True)
class PersonalMatch:
    capability: str
    reason: str
    candidate: IntentCandidate | None = None


def proposal(operation: str, capability: str, *, target: str | None = None, **parameters) -> PersonalMatch:
    return PersonalMatch(capability, "deterministic", IntentCandidate(
        operation=operation, capability=capability, target=target, parameters=parameters,
    ))


def shopping(body: str) -> PersonalMatch | None:
    parts = re.split(r"\s*(?:[,;&]|\band\b)\s*", body.rstrip(".!"), flags=re.I)
    items = [item for item in (part.strip() for part in parts) if 0 < len(item) <= 60]
    return proposal("list.append", "lists", items=items[:25]) if items else None


def notebook(catalog: Catalog, person: str | None, body: str, *, idea: bool = False) -> PersonalMatch:
    owner = catalog.notebooks.get(person) if person else None
    if not owner:
        return PersonalMatch("notes", "identity_required")
    name = "ideas" if idea else "notes"
    return proposal(f"{'idea' if idea else 'note'}.append", "notes", target=f"{name}.{owner}", text=body)


def personal_candidate(text: str, catalog: Catalog, person: str | None) -> PersonalMatch | None:
    command = POLITE.sub("", text)
    door_command = POLITE.sub("", " ".join(text.split()))
    if match := DOOR.match(door_command):
        action, door = (value.casefold() for value in match.groups())
        if person not in catalog.door_people:
            return PersonalMatch("openings", "identity_required")
        target = catalog.door_targets.get(action)
        trailing = door_command[match.end():].strip(" ,.!?").casefold()
        if door not in {"door", "front door"} or not target or trailing not in {"", "please"}:
            return PersonalMatch("openings", "target_unresolved")
        return proposal("door.request", "openings", target=target, action=action)

    separate_pantry = pantry_destination(command)
    if not separate_pantry and (match := SHOPPING_ADD.fullmatch(command)):
        return shopping(match[1])
    if match := NOTE.fullmatch(command):
        return notebook(catalog, person, match[1].strip())
    if match := FILING.fullmatch(command):
        key, separator, body = match.groups()
        key, body = key.casefold(), body.strip()
        explicit = separator is not None
        if len(body) > 2 and (explicit or not (QUESTION.match(body) or body.endswith("?"))):
            if key.startswith(("note", "idea")):
                return notebook(catalog, person, body, idea=key.startswith("idea"))
            if not separate_pantry and not (key == "bye" and FAREWELL.match(body)):
                return shopping(body)

    if announcement := everyone_reminder(text):
        return proposal("broadcast.request", "messaging", text=announcement)
    # "Tell everyone ..." is a broadcast, never a lookup for a single recipient.
    if match := BROADCAST.fullmatch(command):
        body = BODY_LEAD.sub("", match[1]).strip()
        if retracted(body, catalog.message_retraction):
            return PersonalMatch("messaging", "message_retracted")
        if len(body) > 2:
            return proposal("broadcast.request", "messaging", text=body)
    for rule in SINGLE_RECIPIENT:
        if match := rule.fullmatch(command):
            recipient, body = match.groups()
            target = catalog.recipients.get(recipient.casefold())
            if not target and command.casefold().startswith(("tell ", "let ")):
                return None
            body = BODY_LEAD.sub("", body).strip()
            if retracted(body, catalog.message_retraction):
                return PersonalMatch("messaging", "message_retracted")
            if len(body) < 2 or re.fullmatch(r"(?:a )?(?:message|text)[.!]?", body, re.I):
                return None
            if not target:
                return PersonalMatch("messaging", "target_unresolved")
            return proposal("message.request", "messaging", target=f"person.{target}", text=body)
    return None
