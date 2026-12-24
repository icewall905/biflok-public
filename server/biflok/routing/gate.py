"""The deterministic noise gate: a voice turn that cannot be a request goes silent.

The gate reads one turn, its intake and the catalog, and answers either with the
silent route it decided or with nothing, so the router carries on. It never calls a
model, so a turn that is not for the assistant costs a few regular expressions.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING

from .devices import ACTIVE_PLAYBACK

if TYPE_CHECKING:
    from .catalog import Catalog
    from .engine import Intake, RouteResult, RoutingInput

FILLER = re.compile(r"^(?:uh+|um+|ah+|hm+|mm+|er+|mhm)$", re.I)
REQUEST_OPENING = re.compile(
    r"^(?:please|what|what's|where|when|who|why|which|how|is|are|was|were|can|could|would|will|"
    r"do|does|did|tell|show|find|look|give|get|play|pause|skip|resume|add|remove|open|close|"
    r"remind|turn|switch|toggle|set|start|stop|cancel|lock|unlock|hello|hi|"
    r"i need you to|i'd like you to|hvad|hvor|hvornår|hvem|hvorfor|hvordan|hvilken|er|kan|kunne|"
    r"vil|vis|tænd|sluk|hej)\b"
)
# What a person puts in front of a request while changing their mind.
AFTERTHOUGHT = re.compile(r"^(?:(?:actually|no|ok|okay|oh|wait|sorry|now|then|also|and|so|hey|well)\b[ ,.]*)+", re.I)
# Other people talking to each other: a third-person subject, a story about the day, or
# a name in the room followed by "you". None of it is a request, whatever the words name.
THIRD_PERSON_NARRATIVE = re.compile(
    r"\b(?:he|she|they|him|her|them|his|hers|their|theirs)\b"
    r"|\bthere(?:'s| is| was| are| were)\b"
    r"|\b(?:a|the) (?:guy|man|woman|girl|boy|lady|kid|fella|bloke)\b"
    r"|\b(?:said|says|told|tells|thinks?|thought|went|goes|came|got|took|made)\b",
    re.I,
)
# A clause the transcription stopped mid-word, whatever the sentence began with.
DANGLING_TAIL = re.compile(
    r"(?:\b(?:it's|its|that's|there's|i'm|we're|you're|he's|she's|they're)|,\s*oh)\s*[.!?,]*$", re.I)
# Words a sentence does not end on. Prepositions are left out on purpose: "What is this
# for?" and "What are you up to?" are whole questions that end on one.
STOPWORD_TAIL = re.compile(
    r"\b(?:the|a|an|and|but|or|so|when|if|because|my|your|is|are|was|were)\s*[.!?,]*$", re.I)
# Two or more sentences with the marks of people talking to each other: a name after a
# comma, a yes/no reply, or a statement aimed at another person in the room.
DIALOGUE_SENTENCE = re.compile(r"[.!?]+")
DIALOGUE_VOCATIVE = re.compile(r",\s+[A-Z][a-z]+")
DIALOGUE_REPLY = re.compile(
    r"\b(?:no|yes|yeah|nope|nah),? (?:it|that|i|we|you|they|he|she)\b|\bi (?:did|didn't|do|don't)\b", re.I)
DIALOGUE_STATEMENT = re.compile(
    r"(?:^|[.!?]\s+)you(?:'re| are| need| were| get| know| should| must)\b", re.I)
# A turn that ends on the assistant's name was meant for it even without the wake word.
TRAILING_NAME = re.compile(r"[,.]?\s*(?:mycroft|microft|archer|bob|biflok)\s*[.!?]*$", re.I)
# Someone checking the assistant is there: "Please confirm you're working", "Can you hear
# me?", "Are you there?". Nobody on television asks a speaker that (turn 903).
CHECKING_IN = re.compile(
    r"\b(?:(?:please )?confirm (?:that )?you(?:'re| are) (?:working|there|listening|on|awake|alive)"
    r"|are you (?:there|working|listening|awake|alive|on)\b"
    r"|can you hear me"
    r"|is this (?:thing )?(?:working|on)\b"
    r"|(?:just )?(?:me )?saying hi to you"
    r"|testing,? testing)",
    re.I,
)
NAME_ADDRESS = re.compile(r"^\s*(?:hey |oh |hi )?[A-Z][a-z]+\s*,.*\b(?:you|your|you're)\b")
# Past thirty words a voice turn is a paragraph, not a request: the classifier has to name
# what it is about before anything answers it.
MAX_UTTERANCE_WORDS = 30
# An interjection only stands alone for a few words; a swear word carries further.
MAX_EXCLAMATION_WORDS = 5
MAX_REACTION_WORDS = 8
# The shapes that ask the assistant, or ask about one thing it can name. A question the
# transcription punctuated is not automatically a question to us.
SECOND_PERSON = re.compile(
    r"\b(?:can|could|would|will|do|did|are|were|have|has) (?:you|your)\b"
    r"|\bhow (?:do|can|should|would) i\b"
    r"|\bwhat(?:'s| is| was) the\b"
    r"|\bwhere(?:'s| is) the\b",
    re.I,
)
# Words that answer nothing on their own: a follow-up sharing only these relates to no
# question. What is left of two utterances is what they are about.
UNSAID = frozenset({
    "the", "a", "an", "and", "or", "but", "if", "so", "then", "it", "is", "are", "was", "were", "be",
    "been", "to", "of", "in", "on", "at", "for", "with", "from", "by", "that", "this", "these", "those",
    "one", "ones", "do", "does", "did", "have", "has", "had", "can", "could", "would", "will", "should",
    "you", "your", "yours", "i", "me", "my", "we", "us", "our", "he", "she", "they", "them", "there",
    "please", "yes", "no", "not", "just", "any", "some", "what", "which", "who", "how", "when", "where",
})
# How many words of what the assistant just said a turn must take up before it reads as a
# reply to it: one shared word is a coincidence a television makes all the time.
REPLY_TOPIC_WORDS = 2


@dataclass(frozen=True)
class GateSignals:
    """What the gate reads about one turn, computed once and shared with diagnostics.

    A transcription punctuates television dialogue as a question too, so no rule here turns on
    ``has_question_mark``; the engine reads it only in a quiet room without a classifier.
    """

    addressed: bool
    has_question_mark: bool
    request_opening: bool
    second_person: bool
    imperative_verb: bool
    word_count: int
    followup: str
    media_active: bool
    speaker_status: str | None
    seconds_since_reply: float | None
    decisive: bool = False
    third_person_narrative: bool = False
    media_catchphrase: bool = False
    # The words take up what the assistant just said: "What if I want rally dirt?" after a
    # reply that ended "...circuits or rally dirt." (turn 1432).
    continues_reply: bool = False

    @property
    def request(self) -> bool:
        """Whether the words ask us for something, whatever the punctuation says.

        An opening question word alone is weak evidence: a television asks "is there a
        hard place to move?" too. What counts is a command, a question aimed at the
        assistant, or an opening word with a topic the catalog can act on.
        """
        return self.imperative_verb or self.second_person or (self.request_opening and self.decisive)

    @property
    def long_utterance(self) -> bool:
        """A paragraph of speech with nothing in it the catalog knows is not for us."""
        return (self.word_count > MAX_UTTERANCE_WORDS and not self.addressed and not self.decisive
                and self.followup != "fresh")

    @property
    def background(self) -> bool:
        """Whether overheard speech is likelier than a request, so the classifier decides."""
        if self.addressed or self.followup == "fresh" or self.continues_reply:
            return False
        if self.third_person_narrative and not self.decisive:
            return True
        if self.media_catchphrase:
            return True
        return not self.request


# A question about what a word means, not a request to the player: "What is a swan song?"
# names a song and asks nothing of the speakers (turn 993).
# The term is three words at most: "a good song for running" asks for a song, not a meaning.
TERM = r"[\w'-]+(?: [\w'-]+){0,2}"
DEFINITION = re.compile(
    rf"^(?:what(?:'s| is| are) (?:an?|the meaning of|the definition of) {TERM}"
    rf"|what does {TERM} mean|define {TERM}|meaning of {TERM})[?.!]?$"
)


def keyword_hits(catalog: Catalog, text: str) -> set[str]:
    """The capabilities the words name, before any score is applied."""
    explicit = {name for rule, names in catalog.keywords if rule.search(text) for name in names}
    legacy = {name for rule, names in catalog.legacy_keywords if rule.search(text) for name in names}
    hits = explicit | (legacy & catalog.config.capabilities.keys())
    if "calendar" in hits and "calendar" not in explicit and hits & {"weather", "nutrition", "timers"}:
        hits.remove("calendar")
    if "tv" in hits and not re.search(r"\b(?:music|songs?|audio|spotify|headphones)\b", text):
        hits.discard("media")
    if "frontdoor" in hits and re.search(r"^(who|what)\b", text):
        hits.discard("openings")
    if "media" in hits and DEFINITION.match(text) and not re.search(r"\b(?:playing|this|now)\b", text):
        hits.discard("media")
    return hits


def content_words(text: str | None) -> set[str]:
    """What an utterance is about: its words, less the ones that answer nothing alone."""
    return {word for word in re.findall(r"\w+", (text or "").casefold()) if word not in UNSAID}


def continues_reply(request: RoutingInput, text: str, catalog: Catalog) -> bool:
    """Whether the words pick up the assistant's last reply while it is still fresh.

    Single characters are left out, so "Dirt Rally 2.0" shares its name and not its digits.
    """
    age = request.previous_turn_age_seconds
    if age is None or age > catalog.challenge_seconds or not request.previous_reply:
        return False
    said = {word for word in content_words(text) if len(word) > 1}
    return len(said & content_words(request.previous_reply)) >= REPLY_TOPIC_WORDS


def repeated(request: RoutingInput, text: str, catalog: Catalog) -> bool:
    """Whether this satellite heard the very same words a moment ago."""
    previous = " ".join((request.previous_text or "").casefold().split())
    age = request.previous_text_age_seconds
    if age is None:
        age = request.previous_turn_age_seconds
    return bool(previous) and previous == text and age is not None and age <= catalog.repeat_seconds


def addressed_again(request: RoutingInput, text: str, catalog: Catalog) -> bool:
    """Someone who has already said this, or is calling us, is not background noise."""
    return (repeated(request, text, catalog) or bool(catalog.complaints.match(text)) or bool(TRAILING_NAME.search(text))
            or bool(CHECKING_IN.search(text)))


def household_language(language: str | None, catalog: Catalog) -> bool:
    """Whether the transcript is in a language the household speaks. Unknown is not foreign."""
    return not language or language.split("-")[0].casefold() in catalog.languages


def asks_for_an_answer(request: RoutingInput, catalog: Catalog) -> bool:
    """Whether the assistant just asked something, so a one-word answer belongs to it.

    "Kitchen." is a room after "Which room?" and noise ten minutes later, and the two
    cannot be told apart from the word alone.
    """
    age = request.previous_turn_age_seconds
    return (age is not None and age <= catalog.short_seconds
            and bool((request.previous_reply or "").rstrip().endswith("?")))


def signals(request: RoutingInput, normalized: Intake, continuation: str, catalog: Catalog,
            playback_states: Mapping[str, str] | None = None) -> GateSignals:
    text = normalized.text
    # "Actually, set it back to warm white" is the command that follows its first word.
    asked = AFTERTHOUGHT.sub("", text)
    return GateSignals(
        addressed=normalized.addressed or addressed_again(request, text, catalog),
        has_question_mark=text.endswith("?"),
        request_opening=bool(REQUEST_OPENING.match(asked)),
        second_person=bool(SECOND_PERSON.search(text)),
        imperative_verb=bool(catalog.controls.match(asked)),
        word_count=len(re.findall(r"\w+", text)),
        followup=continuation,
        media_active=any(state.casefold() in ACTIVE_PLAYBACK for state in (playback_states or {}).values()),
        speaker_status=request.speaker_status,
        seconds_since_reply=request.previous_turn_age_seconds,
        decisive=bool(keyword_hits(catalog, text) - {"chitchat"}),
        third_person_narrative=bool(THIRD_PERSON_NARRATIVE.search(text)
                                    or NAME_ADDRESS.match(normalized.raw)),
        media_catchphrase=bool(catalog.catchphrases.match(text)),
        continues_reply=continues_reply(request, text, catalog),
    )


def silent(reason: str, **fields) -> RouteResult:
    from .engine import RouteResult  # imported here because the engine imports this module

    return RouteResult(lane="silent", reason=reason, **fields)


def candidate(request: RoutingInput, text: str, catalog: Catalog):
    from .engine import fast_candidate  # imported here because the engine imports this module

    return fast_candidate(text, request.area, catalog)


def gate(request: RoutingInput, normalized: Intake, continuation: str, catalog: Catalog,
         gate_signals: GateSignals | None = None) -> RouteResult | None:
    text = normalized.text
    read = gate_signals or signals(request, normalized, continuation, catalog)
    if not any(char.isalnum() for char in text) or all(FILLER.fullmatch(word) for word in re.findall(r"\w+", text)):
        return silent("noise")
    # "Never mind" takes the last turn back, so nothing answers it.
    if request.voice and catalog.not_for_me.match(text):
        return silent("not_for_me")
    # "What the fuck?" and "Wow" are reactions to the room, not a turn to answer.
    reaction = (read.word_count <= MAX_EXCLAMATION_WORDS and catalog.exclamations.match(text)) or (
        read.word_count <= MAX_REACTION_WORDS and catalog.profanity.search(text))
    if request.voice and not read.addressed and not read.request and not read.decisive \
            and read.followup != "fresh" and reaction:
        return silent("reaction")
    # Speech in another language is the television, not a request to us.
    if request.voice and not read.addressed and not household_language(request.language, catalog):
        return silent("not_household_language")
    # A lone word survives only when it is a word that means something on its own or when
    # the conversation just asked for it.
    if (request.voice and not read.addressed and read.word_count == 1
            and not keyword_hits(catalog, text)
            and not catalog.standalone.fullmatch(text.rstrip(".?!"))
            and candidate(request, text, catalog) is None
            and not asks_for_an_answer(request, catalog)):
        return silent("isolated_word")
    # Two people talking to each other, not to us.
    dialogue = len([part for part in DIALOGUE_SENTENCE.split(text) if part.strip()]) >= 2 and (
        bool(DIALOGUE_VOCATIVE.search(normalized.raw)) or bool(DIALOGUE_REPLY.search(text))
        or bool(DIALOGUE_STATEMENT.search(text)))
    if request.voice and not read.addressed and not read.decisive and dialogue:
        return silent("dialogue")
    # A sentence that stops mid-clause is a transcript of somebody else's talking.
    if request.voice and not read.addressed and (DANGLING_TAIL.search(text) or STOPWORD_TAIL.search(text)):
        return silent("fragment")
    if request.voice and continuation == "stale" and request.previous_reply:
        return silent("stale_followup", followup=continuation)
    return None
